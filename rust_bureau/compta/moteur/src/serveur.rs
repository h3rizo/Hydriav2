//! Serveur local 127.0.0.1:8765, appelé par les pages d'Hydria : mêmes routes et mêmes réponses que l'agent DiameX 1.8.

use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;

use serde_json::{json, Value};
use tiny_http::{Header, Method, Request, Response, Server};

use crate::access::Base;
use crate::import::{self, Demande, Travaux};
use crate::{chemins, ecriture, historique, hydria::Hydria, rapprochement, scans, Erreur, Resultat};

pub const PORT: u16 = 8765;
const FILS: usize = 8;
const CORPS_MAX: u64 = 64 * 1024 * 1024;

pub struct Moteur {
    pub hydria: Arc<Hydria>,
    pub historique: PathBuf,
    travaux: Travaux,
    en_cours: AtomicUsize,
}

/// Compte un travail tant qu'il existe : la fenêtre ne se ferme pas sans prévenir.
pub struct Travail<'a>(&'a AtomicUsize);

impl Drop for Travail<'_> {
    fn drop(&mut self) {
        self.0.fetch_sub(1, Ordering::Relaxed);
    }
}

impl Moteur {
    pub fn new(hydria: Arc<Hydria>, historique: impl Into<PathBuf>) -> Arc<Self> {
        Arc::new(Self { hydria, historique: historique.into(), travaux: Travaux::default(), en_cours: AtomicUsize::new(0) })
    }

    pub fn travail(&self) -> Travail<'_> {
        self.en_cours.fetch_add(1, Ordering::Relaxed);
        Travail(&self.en_cours)
    }

    pub fn occupe(&self) -> bool {
        self.en_cours.load(Ordering::Relaxed) > 0
    }

    /// Écoute en arrière-plan. Échoue si le port est pris, par exemple par l'ancien agent.
    pub fn demarrer(self: &Arc<Self>, port: u16) -> Resultat<()> {
        let serveur = Server::http(("127.0.0.1", port)).map_err(|e| Erreur::Conflit(format!("Port {port} occupé : {e}")))?;
        let serveur = Arc::new(serveur);
        for _ in 0..FILS {
            let (moteur, serveur) = (self.clone(), serveur.clone());
            thread::spawn(move || {
                for requete in serveur.incoming_requests() {
                    moteur.repondre(requete);
                }
            });
        }
        Ok(())
    }

    fn repondre(&self, mut requete: Request) {
        let origine = entete(&requete, "Origin").filter(|o| origine_permise(o));
        let mut entetes = vec![("Access-Control-Allow-Methods", "GET,POST,OPTIONS".to_string()), ("Access-Control-Allow-Headers", "Content-Type, X-CSRFToken".into())];
        if let Some(o) = &origine {
            entetes.push(("Access-Control-Allow-Origin", o.clone()));
            entetes.push(("Vary", "Origin".into()));
        }
        if entete(&requete, "Access-Control-Request-Private-Network").as_deref() == Some("true") {
            entetes.push(("Access-Control-Allow-Private-Network", "true".into()));
        }
        let url = requete.url().to_string();
        let (route, parametres) = url.split_once('?').unwrap_or((&url, ""));
        // Un autre site ne doit pas joindre le moteur par un nom de domaine à lui pointant sur 127.0.0.1.
        let local = entete(&requete, "Host").is_some_and(|h| matches!(h.rsplit_once(':').map_or(h.as_str(), |(n, _)| n), "127.0.0.1" | "localhost"));
        if !local {
            return envoyer(requete, 403, &entetes, &json!({"ok": false, "error": "Hôte non autorisé"}));
        }
        let resultat = match requete.method() {
            Method::Options => return envoyer(requete, 204, &entetes, &Value::Null),
            Method::Get if route == "/historique-file" => return self.classeur(requete, parametres, &entetes),
            Method::Get => self.lire(route, parametres),
            Method::Post if origine.is_none() => Err(Erreur::Refus("Origine web non autorisée".into())),
            Method::Post => match corps(&mut requete) {
                Ok(corps) if route == "/import-stream" => return self.importer_en_direct(requete, &corps, &entetes),
                Ok(corps) => self.ecrire(route, &corps),
                Err(e) => Err(e),
            },
            _ => Err(Erreur::Introuvable("Route inconnue".into())),
        };
        match resultat {
            Ok(v) => envoyer(requete, 200, &entetes, &v),
            Err(e) => envoyer(requete, e.code_http(), &entetes, &json!({"ok": false, "success": false, "error": e.to_string()})),
        }
    }

    fn lire(&self, route: &str, parametres: &str) -> Resultat<Value> {
        match route {
            "/health" => Ok(json!({
                "ok": true, "version": "2.0", "programme": "Hydria Compta",
                "capacites": ["tiers_fournisseur", "tiers_lien", "pointage_tiers", "soldes_reels", "modif_ligne"],
                "server_url": self.hydria.adresse,
            })),
            "/historique-files" => Ok(json!({"ok": true, "files": historique::classeurs(&self.historique)})),
            _ => {
                let id = route.strip_prefix("/import-status/").map(|i| i.trim_matches('/')).ok_or_else(|| Erreur::Introuvable("Route inconnue".into()))?;
                let apres = parametre(parametres, "after").and_then(|a| a.parse().ok()).unwrap_or(0);
                self.travaux.etat(&decoder(id), apres).ok_or_else(|| Erreur::Introuvable("Import introuvable".into()))
            }
        }
    }

    fn ecrire(&self, route: &str, corps: &Value) -> Resultat<Value> {
        let _travail = self.travail();
        let base = || match corps["file_path"].as_str().map(chemins::normaliser) {
            Some(p) if !p.as_os_str().is_empty() => Ok(p),
            _ => Err(Erreur::Demande("Chemin de la base manquant".into())),
        };
        match route {
            "/open-file" => {
                let ouvert = scans::ouvrir(corps["file_path"].as_str().unwrap_or(""))?;
                Ok(json!({"ok": true, "success": true, "path": ouvert.to_string_lossy()}))
            }
            "/update-entry-access" => {
                let id = &corps["id_access"];
                let id = id.as_i64().or_else(|| id.as_str()?.trim().parse().ok()).filter(|i| *i > 0).ok_or_else(|| Erreur::Demande("Identifiant Access manquant".into()))?;
                match corps["updates"].as_object().filter(|u| !u.is_empty()) {
                    Some(modifications) => ecriture::modifier(&base()?, id, modifications),
                    None => Ok(json!({"ok": true, "success": true, "message": "Aucune modification Access à appliquer"})),
                }
            }
            "/export-access" => ecriture::exporter(&base()?, corps["transactions"].as_array().map_or(&[], Vec::as_slice)),
            "/pointage-tiers" => rapprocher(&base()?, |b| rapprochement::pointer(b, &corps["ids"], &corps["match"])),
            "/depointage-tiers" => rapprocher(&base()?, |b| rapprochement::depointer(b, &corps["match"])),
            "/solde-reel" => rapprocher(&base()?, |b| rapprochement::solde_reel(b, &corps["journal"], &corps["mois"], &corps["montant"], &corps["description"])),
            "/historique-edit" => {
                let mut resultat = historique::modifier(&self.historique, corps)?;
                resultat["ok"] = true.into();
                Ok(resultat)
            }
            "/import" => {
                let demande = Demande::lire(corps)?;
                let travail = corps["job_id"].as_str().map(str::trim).filter(|j| !j.is_empty());
                let Some(id) = travail else {
                    return Ok(import::traiter(&self.hydria, &demande, &|_, _| {}));
                };
                self.travaux.demarrer(id, &demande)?;
                let resultat = import::traiter(&self.hydria, &demande, &|nature, details| self.travaux.noter(id, nature, details));
                self.travaux.finir(id, resultat.clone());
                Ok(resultat)
            }
            _ => Err(Erreur::Introuvable("Route inconnue".into())),
        }
    }

    fn classeur(&self, requete: Request, parametres: &str, entetes: &[(&str, String)]) {
        let nom = parametre(parametres, "name").unwrap_or_default();
        let permis = historique::classeurs(&self.historique).iter().any(|c| c["name"] == nom.as_str());
        match std::fs::File::open(self.historique.join(&nom)) {
            Ok(fichier) if permis => {
                let mut reponse = Response::from_file(fichier).with_header(en_tete("Content-Type", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"));
                for (n, v) in entetes {
                    reponse.add_header(en_tete(n, v));
                }
                let _ = requete.respond(reponse);
            }
            _ => envoyer(requete, 404, entetes, &json!({"ok": false, "error": "Classeur introuvable"})),
        }
    }

    /// Un événement JSON par ligne, envoyé aussitôt.
    fn importer_en_direct(&self, requete: Request, corps: &Value, entetes: &[(&str, String)]) {
        let demande = match Demande::lire(corps) {
            Ok(d) => d,
            Err(e) => return envoyer(requete, e.code_http(), entetes, &json!({"ok": false, "error": e.to_string()})),
        };
        let _travail = self.travail();
        let mut sortie = requete.into_writer();
        let _ = write!(sortie, "HTTP/1.1 200 OK\r\nContent-Type: application/x-ndjson; charset=utf-8\r\nCache-Control: no-cache\r\nConnection: close\r\n");
        for (n, v) in entetes {
            let _ = write!(sortie, "{n}: {v}\r\n");
        }
        let _ = sortie.write_all(b"\r\n");
        let sortie = Mutex::new(sortie);
        // Page fermée en cours de route : l'import va quand même au bout.
        import::traiter(&self.hydria, &demande, &|nature, details| {
            let mut sortie = sortie.lock().unwrap_or_else(|e| e.into_inner());
            let _ = writeln!(sortie, "{}", import::evenement(nature, details)).and_then(|_| sortie.flush());
        });
    }
}

/// Écriture en transaction : validée seulement si tout a réussi.
fn rapprocher(chemin: &Path, action: impl FnOnce(&Base) -> Resultat<Value>) -> Resultat<Value> {
    let base = Base::ecriture(chemin)?;
    let mut resultat = action(&base)?;
    base.valider()?;
    resultat["ok"] = true.into();
    resultat["success"] = true.into();
    Ok(resultat)
}

/// Pages d'hydria.mg et serveur de développement local.
pub fn origine_permise(origine: &str) -> bool {
    let origine = origine.trim().trim_end_matches('/');
    if let Some(hote) = origine.strip_prefix("https://") {
        return hote == "hydria.mg" || hote.strip_suffix(".hydria.mg").is_some_and(|s| !s.is_empty() && s.bytes().all(|o| o.is_ascii_alphanumeric() || o == b'-' || o == b'.'));
    }
    origine.strip_prefix("http://").is_some_and(|hote| {
        let (nom, port) = hote.split_once(':').unwrap_or((hote, "80"));
        matches!(nom, "localhost" | "127.0.0.1") && port.parse::<u16>().is_ok()
    })
}

fn entete(requete: &Request, nom: &str) -> Option<String> {
    requete.headers().iter().find(|h| h.field.as_str().as_str().eq_ignore_ascii_case(nom)).map(|h| h.value.as_str().to_string())
}

fn en_tete(nom: &str, valeur: &str) -> Header {
    Header::from_bytes(nom, valeur).unwrap_or_else(|_| Header::from_bytes("X-Hydria", "1").expect("en-tête fixe"))
}

fn envoyer(requete: Request, code: u16, entetes: &[(&str, String)], corps: &Value) {
    let texte = if corps.is_null() { String::new() } else { corps.to_string() };
    let mut reponse = Response::from_string(texte).with_status_code(code).with_header(en_tete("Content-Type", "application/json"));
    for (n, v) in entetes {
        reponse.add_header(en_tete(n, v));
    }
    // Le navigateur a pu couper pendant une mise en veille ; l'état de l'import reste consultable.
    let _ = requete.respond(reponse);
}

fn corps(requete: &mut Request) -> Resultat<Value> {
    let mut brut = Vec::new();
    requete.as_reader().take(CORPS_MAX + 1).read_to_end(&mut brut)?;
    if brut.len() as u64 > CORPS_MAX {
        return Err(Erreur::Demande("Requête trop volumineuse".into()));
    }
    serde_json::from_slice(&brut).ok().filter(Value::is_object).ok_or_else(|| Erreur::Demande("JSON invalide".into()))
}

fn decoder(texte: &str) -> String {
    let octets = texte.as_bytes();
    let (mut sortie, mut i) = (Vec::with_capacity(octets.len()), 0);
    while i < octets.len() {
        let hexa = (octets[i] == b'%').then(|| texte.get(i + 1..i + 3).and_then(|h| u8::from_str_radix(h, 16).ok())).flatten();
        sortie.push(hexa.unwrap_or(if octets[i] == b'+' { b' ' } else { octets[i] }));
        i += if hexa.is_some() { 3 } else { 1 };
    }
    String::from_utf8_lossy(&sortie).into_owned()
}

fn parametre(chaine: &str, nom: &str) -> Option<String> {
    chaine.split('&').filter_map(|p| p.split_once('=')).find(|(n, _)| *n == nom).map(|(_, v)| decoder(v))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn seules_les_pages_d_hydria_passent() {
        for ok in ["https://compta.hydria.mg", "https://hydria.mg/", "http://localhost:8000", "http://127.0.0.1"] {
            assert!(origine_permise(ok), "{ok}");
        }
        for non in ["https://hydria.mg.pirate.com", "https://pirate-hydria.mg", "http://compta.hydria.mg", "http://localhost.pirate.com", "http://localhost:80@pirate.com", "https://pirate.com/.hydria.mg", "null", ""] {
            assert!(!origine_permise(non), "{non}");
        }
    }

    #[test]
    fn parametres_d_adresse() {
        assert_eq!(parametre("a=1&name=Compta%20v%C3%A9rifi%C3%A9e+2.xlsx", "name").as_deref(), Some("Compta vérifiée 2.xlsx"));
        assert_eq!(decoder("100%"), "100%");
    }
}
