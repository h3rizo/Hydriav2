//! Échanges avec le serveur Hydria : mêmes routes que l'agent, avec la session de l'utilisateur.

use std::time::Duration;

use serde_json::Value;

use crate::{Erreur, Resultat};

pub const SERVEUR: &str = "https://compta.hydria.mg";
/// Le serveur n'accepte l'import des écritures que sur le site principal, et les scans que sur compta. La session vaut pour les deux.
pub const SITE_PRINCIPAL: &str = "https://www.hydria.mg";
const ROUTE_IMPORT: &str = "/comptabilite/api/import-from-access/";

/// En-têtes d'authentification du moment (cookies de la fenêtre) ; une erreur explique quoi faire.
pub type Identite = Box<dyn Fn() -> Resultat<Vec<(String, String)>> + Send + Sync>;

pub struct Hydria {
    pub adresse: String,
    principal: String,
    identite: Identite,
    agent: ureq::Agent,
}

pub struct Fichier {
    pub champ: String,
    pub nom: String,
    pub nature: String,
    pub contenu: Vec<u8>,
}

pub struct Reponse {
    pub code: u16,
    pub texte: String,
}

impl Reponse {
    pub fn json(&self) -> Option<Value> {
        serde_json::from_str(&self.texte).ok()
    }
}

impl Hydria {
    pub fn new(adresse: &str, principal: &str, identite: Identite) -> Self {
        let agent = ureq::AgentBuilder::new()
            .timeout_connect(Duration::from_secs(20))
            // Une redirection signifie « page de connexion » : à signaler, pas à suivre.
            .redirects(0)
            .user_agent(concat!("HydriaCompta/", env!("CARGO_PKG_VERSION")))
            .build();
        let propre = |a: &str| a.trim_end_matches('/').to_string();
        Self { adresse: propre(adresse), principal: propre(principal), identite, agent }
    }

    /// Sans corps : simple lecture (GET).
    fn envoyer(&self, chemin: &str, corps: Option<(&str, &[u8])>, delai: u64) -> Resultat<Reponse> {
        let hote = if chemin == ROUTE_IMPORT { &self.principal } else { &self.adresse };
        let adresse = format!("{hote}{chemin}");
        let mut requete = if corps.is_some() { self.agent.post(&adresse) } else { self.agent.get(&adresse) }.timeout(Duration::from_secs(delai)).set("Accept", "application/json");
        for (nom, valeur) in (self.identite)()? {
            requete = requete.set(&nom, &valeur);
        }
        let resultat = match corps {
            Some((nature, octets)) => requete.set("Content-Type", nature).send_bytes(octets),
            None => requete.call(),
        };
        let reponse = match resultat {
            Ok(r) | Err(ureq::Error::Status(_, r)) => r,
            Err(e) => return Err(Erreur::Interne(format!("Serveur Hydria injoignable : {e}"))),
        };
        let code = reponse.status();
        if code == 401 || (300..400).contains(&code) {
            return Err(Erreur::Refus("Session Hydria expirée : reconnectez-vous dans la fenêtre, puis recommencez".into()));
        }
        Ok(Reponse { code, texte: reponse.into_string().map_err(|e| Erreur::Interne(format!("Réponse du serveur illisible : {e}")))? })
    }

    pub fn json(&self, chemin: &str, corps: &Value, delai: u64) -> Resultat<Reponse> {
        self.envoyer(chemin, Some(("application/json", corps.to_string().as_bytes())), delai)
    }

    pub fn lire(&self, chemin: &str) -> Resultat<Reponse> {
        self.envoyer(chemin, None, 60)
    }

    pub fn multipart(&self, chemin: &str, champs: &[(&str, String)], fichiers: &[Fichier], delai: u64) -> Resultat<Reponse> {
        let frontiere = format!("hydria-{:x}", chrono::Utc::now().timestamp_nanos_opt().unwrap_or(0));
        let mut corps = Vec::new();
        for (nom, valeur) in champs {
            corps.extend(format!("--{frontiere}\r\nContent-Disposition: form-data; name=\"{nom}\"\r\n\r\n{valeur}\r\n").bytes());
        }
        for f in fichiers {
            corps.extend(
                format!("--{frontiere}\r\nContent-Disposition: form-data; name=\"{}\"; filename=\"{}\"\r\nContent-Type: {}\r\n\r\n", f.champ, f.nom, f.nature).bytes(),
            );
            corps.extend(&f.contenu);
            corps.extend(b"\r\n");
        }
        corps.extend(format!("--{frontiere}--\r\n").bytes());
        self.envoyer(chemin, Some((&format!("multipart/form-data; boundary={frontiere}"), &corps)), delai)
    }
}
