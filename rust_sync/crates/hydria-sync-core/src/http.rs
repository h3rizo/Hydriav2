//! Client HTTP reel (`reqwest` + `rustls`, racines Mozilla embarquees), comme les widgets Rust.
//!
//! Renouvelle le jeton d'acces une fois en cas de 401. Repli sur un client lie a IPv4 au premier echec de TRANSPORT
//! (jamais apres une reponse HTTP). Les erreurs reseau deviennent `ErreurSync::Reseau`, un jeton refuse `Authentification`.

use std::io::Write;
use std::net::{IpAddr, Ipv4Addr};
use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use reqwest::header::{AUTHORIZATION, CONTENT_TYPE, IF_MATCH};
use reqwest::multipart::{Form, Part};
use reqwest::{RequestBuilder, Response, StatusCode};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};

use crate::api::Serveur;
use crate::modeles::{ApiErreur, Cible, ErreurSync, FichierDto, PageChangements, PaireJetons, Resultat};

const DELAI_CONNEXION: Duration = Duration::from_secs(15);
/// Silence maximal pendant un transfert (le transfert lui-meme peut durer longtemps).
const DELAI_LECTURE: Duration = Duration::from_secs(90);
const DELAI_JSON: Duration = Duration::from_secs(180);

fn tls() -> Result<rustls::ClientConfig, ErreurSync> {
    let racines = rustls::RootCertStore::from_iter(webpki_roots::TLS_SERVER_ROOTS.iter().cloned());
    let fournisseur = Arc::new(rustls::crypto::ring::default_provider());
    rustls::ClientConfig::builder_with_provider(fournisseur)
        .with_safe_default_protocol_versions()
        .map_err(|e| ErreurSync::Reseau(format!("TLS : {e}")))
        .map(|b| b.with_root_certificates(racines).with_no_client_auth())
}

fn construire(ipv4: bool) -> Result<reqwest::Client, ErreurSync> {
    let mut b = reqwest::Client::builder()
        .tls_backend_preconfigured(tls()?)
        .user_agent(concat!("HydriaSync/", env!("CARGO_PKG_VERSION")))
        .connect_timeout(DELAI_CONNEXION)
        .read_timeout(DELAI_LECTURE);
    if ipv4 {
        b = b.local_address(IpAddr::V4(Ipv4Addr::UNSPECIFIED));
    }
    b.build().map_err(|e| ErreurSync::Reseau(format!("client HTTP : {e}")))
}

#[derive(Default)]
struct Jetons {
    acces: Option<String>,
    renouvellement: Option<String>,
}

type SurJetons = Box<dyn Fn(&PaireJetons) -> Result<(), String> + Send + Sync>;

pub struct ClientHttp {
    base: String,
    principal: reqwest::Client,
    ipv4: reqwest::Client,
    route_principale: AtomicBool,
    jetons: Mutex<Jetons>,
    sur_jetons: SurJetons,
    /// Derniere erreur d'enregistrement d'un jeton renouvele (a journaliser par l'appelant).
    pub persistance_echouee: Mutex<Option<String>>,
}

fn reseau(e: reqwest::Error) -> ErreurSync {
    // la cause la plus profonde est la plus parlante (message du systeme : « Aucune connexion n'a pu etre etablie... »)
    let mut cause = e.to_string();
    let mut source = std::error::Error::source(&e);
    while let Some(s) = source {
        cause = s.to_string();
        source = s.source();
    }
    let cause = cause.split(" (os error").next().unwrap_or(&cause).trim().trim_end_matches('.').to_string();
    let quoi = if e.is_timeout() { "le serveur ne répond pas".to_string() } else { cause };
    ErreurSync::Reseau(format!("Serveur injoignable : {quoi}. Nouvel essai à la prochaine synchronisation."))
}

async fn message(r: Response) -> String {
    let statut = r.status().as_u16();
    let texte = r.text().await.unwrap_or_default();
    serde_json::from_str::<ApiErreur>(&texte).ok().and_then(|e| e.message).unwrap_or_else(|| format!("HTTP {statut}"))
}

/// Nom ASCII de la partie fichier (le vrai nom passe par le champ `nom`, en UTF-8).
fn nom_partie(nom_pour_extension: &str) -> String {
    let extension: String = nom_pour_extension
        .rsplit_once('.')
        .map(|(_, e)| e.chars().filter(|c| c.is_ascii_alphanumeric()).take(10).collect())
        .unwrap_or_default();
    if extension.is_empty() { "fichier".into() } else { format!("fichier.{extension}") }
}

fn type_mime(nom: &str) -> &'static str {
    match nom.rsplit_once('.').map(|(_, e)| e.to_ascii_lowercase()).as_deref() {
        Some("pdf") => "application/pdf",
        Some("jpg" | "jpeg") => "image/jpeg",
        Some("png") => "image/png",
        Some("gif") => "image/gif",
        Some("webp") => "image/webp",
        Some("txt") => "text/plain",
        Some("csv") => "text/csv",
        Some("xlsx") => "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        Some("xls") => "application/vnd.ms-excel",
        Some("docx") => "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        Some("doc") => "application/msword",
        Some("zip") => "application/zip",
        _ => "application/octet-stream",
    }
}

fn partie_fichier(nom_pour_extension: &str, contenu: Vec<u8>) -> Part {
    let sur = nom_partie(nom_pour_extension);
    let mime = type_mime(&sur);
    Part::bytes(contenu).file_name(sur).mime_str(mime).unwrap_or_else(|_| Part::bytes(Vec::new()))
}

impl ClientHttp {
    pub fn new(base_url: &str, renouvellement: Option<String>, sur_jetons: SurJetons) -> Result<Self, ErreurSync> {
        Ok(Self {
            base: base_url.trim_end_matches('/').to_string(),
            principal: construire(false)?,
            ipv4: construire(true)?,
            route_principale: AtomicBool::new(true),
            jetons: Mutex::new(Jetons { acces: None, renouvellement }),
            sur_jetons,
            persistance_echouee: Mutex::new(None),
        })
    }

    fn client(&self) -> &reqwest::Client {
        if self.route_principale.load(Ordering::Relaxed) { &self.principal } else { &self.ipv4 }
    }

    fn jetons(&self) -> std::sync::MutexGuard<'_, Jetons> {
        self.jetons.lock().unwrap_or_else(|e| e.into_inner())
    }

    /// Envoie une requete construite par `f` ; au premier echec de transport, rebascule sur IPv4 et reessaie une fois.
    async fn envoyer(&self, f: &(dyn Fn(&reqwest::Client) -> RequestBuilder + Sync)) -> Result<Response, ErreurSync> {
        match f(self.client()).send().await {
            Ok(r) => Ok(r),
            Err(e) if self.route_principale.load(Ordering::Relaxed) && (e.is_connect() || e.is_timeout()) => {
                self.route_principale.store(false, Ordering::Relaxed);
                f(&self.ipv4).send().await.map_err(reseau)
            }
            Err(e) => Err(reseau(e)),
        }
    }

    fn appliquer(&self, paire: PaireJetons) -> PaireJetons {
        {
            let mut j = self.jetons();
            j.acces = Some(paire.access_token.clone());
            j.renouvellement = Some(paire.refresh_token.clone());
        }
        // Echec d'enregistrement : le jeton reste en memoire pour finir la session en cours.
        if let Err(e) = (self.sur_jetons)(&paire) {
            *self.persistance_echouee.lock().unwrap_or_else(|e| e.into_inner()) = Some(e);
        }
        paire
    }

    pub async fn connecter(&self, utilisateur: &str, mot_de_passe: &str, device_id: &str, libelle: &str) -> Result<PaireJetons, ErreurSync> {
        let url = format!("{}/api/sync/auth/login", self.base);
        let corps = json!({"username": utilisateur, "password": mot_de_passe, "device_id": device_id, "device_label": libelle});
        let r = self.envoyer(&|c: &reqwest::Client| c.post(&url).timeout(DELAI_JSON).json(&corps)).await?;
        if r.status() != StatusCode::OK {
            return Err(ErreurSync::Authentification(message(r).await));
        }
        let paire: PaireJetons = r.json().await.map_err(|e| ErreurSync::Reseau(format!("réponse de connexion illisible : {e}")))?;
        Ok(self.appliquer(paire))
    }

    async fn renouveler(&self) -> Result<String, ErreurSync> {
        let Some(refresh) = self.jetons().renouvellement.clone() else {
            return Err(ErreurSync::Authentification("Session expirée : reconnectez-vous.".into()));
        };
        let url = format!("{}/api/sync/auth/refresh", self.base);
        let corps = json!({"refresh_token": refresh});
        let r = self.envoyer(&|c: &reqwest::Client| c.post(&url).timeout(DELAI_JSON).json(&corps)).await?;
        if r.status() != StatusCode::OK {
            self.jetons().acces = None;
            return Err(ErreurSync::Authentification(format!("Session expirée : reconnectez-vous. ({})", message(r).await)));
        }
        let paire: PaireJetons = r.json().await.map_err(|e| ErreurSync::Reseau(format!("jeton illisible : {e}")))?;
        Ok(self.appliquer(paire).access_token)
    }

    async fn authentifie(&self, f: &(dyn Fn(&reqwest::Client, &str) -> RequestBuilder + Sync)) -> Result<Response, ErreurSync> {
        let acces = self.jetons().acces.clone();
        let jeton = match acces {
            Some(j) => j,
            None => self.renouveler().await?,
        };
        let mut r = self.envoyer(&|c: &reqwest::Client| f(c, &jeton)).await?;
        if r.status() == StatusCode::UNAUTHORIZED && self.jetons().renouvellement.is_some() {
            let jeton = self.renouveler().await?;
            r = self.envoyer(&|c: &reqwest::Client| f(c, &jeton)).await?;
        }
        if r.status() == StatusCode::UNAUTHORIZED {
            return Err(ErreurSync::Authentification(message(r).await));
        }
        Ok(r)
    }

    async fn exiger(r: Response) -> Result<Response, ErreurSync> {
        if r.status().is_success() {
            Ok(r)
        } else {
            let statut = r.status().as_u16();
            Err(ErreurSync::Reseau(format!("HTTP {statut} : {}", message(r).await)))
        }
    }

    async fn interpreter(r: Response) -> Result<Resultat, ErreurSync> {
        let statut = r.status().as_u16();
        let texte = r.text().await.map_err(reseau)?;
        Ok(match statut {
            200 | 201 => Resultat::Ok(
                serde_json::from_str::<FichierDto>(&texte).map_err(|e| ErreurSync::Reseau(format!("réponse illisible : {e}")))?,
            ),
            409 => {
                let e = serde_json::from_str::<ApiErreur>(&texte).unwrap_or_default();
                Resultat::Conflit { fichier_serveur: e.fichier, version_actuelle: e.version_actuelle }
            }
            _ => {
                let e = serde_json::from_str::<ApiErreur>(&texte).unwrap_or_default();
                Resultat::Refus { statut, code: e.code, message: e.message.unwrap_or_else(|| texte.chars().take(200).collect()) }
            }
        })
    }
}

fn bearer(b: RequestBuilder, jeton: &str) -> RequestBuilder {
    b.header(AUTHORIZATION, format!("Bearer {jeton}"))
}

impl Serveur for ClientHttp {
    async fn arborescence(&self, organisation: Option<&str>) -> Result<Value, ErreurSync> {
        let url = format!("{}/api/sync/arborescence", self.base);
        let r = self
            .authentifie(&|c: &reqwest::Client, j: &str| {
                let mut b = bearer(c.get(&url).timeout(DELAI_JSON), j);
                if let Some(o) = organisation {
                    b = b.query(&[("organisation", o)]);
                }
                b
            })
            .await?;
        Self::exiger(r).await?.json().await.map_err(|e| ErreurSync::Reseau(format!("arborescence illisible : {e}")))
    }

    async fn changements(&self, depuis: i64, limite: usize, organisation: Option<&str>, appareil: Option<&str>) -> Result<PageChangements, ErreurSync> {
        let url = format!("{}/api/sync/changes", self.base);
        let r = self
            .authentifie(&|c: &reqwest::Client, j: &str| {
                let mut b = bearer(c.get(&url).timeout(DELAI_JSON), j).query(&[("since", depuis.to_string()), ("limit", limite.to_string())]);
                if let Some(o) = organisation {
                    b = b.query(&[("organisation", o)]);
                }
                if let Some(a) = appareil {
                    b = b.query(&[("appareil", a)]);
                }
                b
            })
            .await?;
        Self::exiger(r).await?.json().await.map_err(|e| ErreurSync::Reseau(format!("changements illisibles : {e}")))
    }

    async fn telecharger(&self, chemin: &str, destination: &Path) -> Result<(String, u64), ErreurSync> {
        let url = format!("{}{}", self.base, chemin);
        let r = self.authentifie(&|c: &reqwest::Client, j: &str| bearer(c.get(&url), j)).await?;
        let mut r = Self::exiger(r).await?;
        let mut fichier = std::fs::File::create(destination)?;
        let mut empreinte = Sha256::new();
        let mut taille = 0u64;
        while let Some(morceau) = r.chunk().await.map_err(reseau)? {
            empreinte.update(&morceau);
            fichier.write_all(&morceau)?;
            taille += morceau.len() as u64;
        }
        fichier.sync_all()?;
        Ok((hex(&empreinte.finalize()), taille))
    }

    async fn deposer(&self, nom: &str, contenu: Vec<u8>, cible: &Cible, organisation: Option<&str>) -> Result<Resultat, ErreurSync> {
        let url = format!("{}/api/sync/upload", self.base);
        let r = self
            .authentifie(&|c: &reqwest::Client, j: &str| {
                let mut form = Form::new();
                match cible {
                    Cible::Entite { entity_type, entity_id, categorie } => {
                        form = form.text("categorie", categorie.clone()).text("entity_type", entity_type.clone()).text("entity_id", entity_id.clone());
                    }
                    Cible::Organisation { domaine, categorie } => {
                        form = form.text("categorie", categorie.clone()).text("domaine", domaine.clone());
                    }
                }
                if let Some(o) = organisation {
                    form = form.text("organisation", o.to_string());
                }
                form = form.text("nom", nom.to_string()).part("fichier", partie_fichier(nom, contenu.clone()));
                bearer(c.post(&url).timeout(DELAI_JSON), j).multipart(form)
            })
            .await?;
        Self::interpreter(r).await
    }

    async fn remplacer(
        &self,
        id: &str,
        version_attendue: i64,
        nouveau_nom: Option<&str>,
        contenu: Option<Vec<u8>>,
        nom_local: Option<&str>,
    ) -> Result<Resultat, ErreurSync> {
        let url = format!("{}/api/fichiers/{id}/", self.base);
        let r = self
            .authentifie(&|c: &reqwest::Client, j: &str| {
                let mut form = Form::new();
                if let Some(n) = nouveau_nom {
                    form = form.text("nom", n.to_string()); // jamais envoye pour un simple remplacement de contenu
                }
                if let Some(octets) = &contenu {
                    let nom = nom_local.or(nouveau_nom).unwrap_or("fichier");
                    form = form.part("fichier", partie_fichier(nom, octets.clone()));
                }
                bearer(c.patch(&url).timeout(DELAI_JSON), j).header(IF_MATCH, version_attendue.to_string()).multipart(form)
            })
            .await?;
        Self::interpreter(r).await
    }

    async fn supprimer(&self, id: &str, version_attendue: i64) -> Result<Resultat, ErreurSync> {
        let url = format!("{}/api/fichiers/{id}/", self.base);
        let r = self
            .authentifie(&|c: &reqwest::Client, j: &str| {
                bearer(c.delete(&url).timeout(DELAI_JSON), j).header(IF_MATCH, version_attendue.to_string()).header(CONTENT_TYPE, "application/json")
            })
            .await?;
        Self::interpreter(r).await
    }
}

pub fn hex(octets: &[u8]) -> String {
    octets.iter().map(|b| format!("{b:02x}")).collect()
}
