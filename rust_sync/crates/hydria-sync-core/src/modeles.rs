//! Contrat de l'API serveur (`/api/sync/...`, `/api/fichiers/...`, voir `backend/apps/sync`).

use serde::{Deserialize, Serialize};

fn statut_complet() -> String {
    "complet".to_string()
}

fn une_heure() -> i64 {
    3600
}

#[derive(Debug, Clone, Deserialize, Serialize)]
pub struct PaireJetons {
    pub access_token: String,
    pub refresh_token: String,
    #[serde(default = "une_heure")]
    pub expires_in: i64,
}

/// Noeud de l'arborescence : un element de la hierarchie (region, district, ..., ouvrage, equipement...).
#[derive(Debug, Clone, Deserialize, Serialize, PartialEq, Eq)]
pub struct Noeud {
    #[serde(rename = "type")]
    pub genre: String,
    pub id: String,
    pub nom: String,
}

#[derive(Debug, Clone, Deserialize, Serialize, PartialEq, Eq)]
pub struct FichierDto {
    pub id: String,
    pub nom: String,
    #[serde(default)]
    pub organisation: String,
    #[serde(default)]
    pub portee: String,
    #[serde(default)]
    pub entity_type: Option<String>,
    #[serde(default)]
    pub entity_id: Option<String>,
    #[serde(default)]
    pub domaine: Option<String>,
    pub categorie: String,
    pub sha256: String,
    pub taille: i64,
    pub version: i64,
    #[serde(default = "statut_complet")]
    pub statut: String,
    #[serde(default)]
    pub deleted_at: Option<String>,
    #[serde(default)]
    pub telechargement: String,
}

#[derive(Debug, Clone, Deserialize, Serialize, PartialEq, Eq)]
pub struct ChangeDto {
    pub seq: i64,
    pub action: String,
    #[serde(default)]
    pub portee: String,
    #[serde(default)]
    pub organisation: Option<String>,
    #[serde(default)]
    pub domaine: Option<String>,
    #[serde(default)]
    pub entity_type: Option<String>,
    #[serde(default)]
    pub entity_id: Option<String>,
    #[serde(default)]
    pub chemin: Option<Vec<Noeud>>,
    #[serde(default)]
    pub fichier: Option<FichierDto>,
}

#[derive(Debug, Clone, Deserialize, Serialize)]
pub struct PageChangements {
    pub since: i64,
    pub next_seq: i64,
    pub has_more: bool,
    #[serde(default)]
    pub changes: Vec<ChangeDto>,
}

#[derive(Debug, Clone, Default, Deserialize, Serialize)]
pub struct ApiErreur {
    #[serde(default)]
    pub code: Option<String>,
    #[serde(default)]
    pub message: Option<String>,
    #[serde(default)]
    pub version_actuelle: Option<i64>,
    #[serde(default)]
    pub fichier: Option<FichierDto>,
}

/// Resultat d'un appel d'ecriture : succes, conflit de version (409) ou refus du serveur.
#[derive(Debug, Clone)]
pub enum Resultat {
    Ok(FichierDto),
    Conflit { fichier_serveur: Option<FichierDto>, version_actuelle: Option<i64> },
    Refus { statut: u16, code: Option<String>, message: String },
}

/// Destination serveur d'un fichier local, deduite de son dossier.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Cible {
    Entite { entity_type: String, entity_id: String, categorie: String },
    Organisation { domaine: String, categorie: String },
}

#[derive(Debug, Clone, thiserror::Error)]
pub enum ErreurSync {
    /// Serveur injoignable, coupure, reponse HTTP inattendue sur une lecture : la synchronisation s'arrete, on reessaiera.
    #[error("{0}")]
    Reseau(String),
    /// Jeton refuse ou expire : il faut se reconnecter.
    #[error("{0}")]
    Authentification(String),
    /// Erreur locale (disque, integrite...) : concerne un fichier, la synchronisation continue.
    #[error("{0}")]
    Locale(String),
}

impl From<std::io::Error> for ErreurSync {
    fn from(e: std::io::Error) -> Self {
        ErreurSync::Locale(crate::stockage::decrire_io(&e))
    }
}

impl ErreurSync {
    /// Erreur qui doit interrompre toute la synchronisation (et non un seul fichier).
    pub fn bloquante(&self) -> bool {
        matches!(self, ErreurSync::Reseau(_) | ErreurSync::Authentification(_))
    }
}
