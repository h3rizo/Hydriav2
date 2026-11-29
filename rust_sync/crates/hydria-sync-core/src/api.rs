//! Ce que le moteur attend du serveur. Implemente par `http::ClientHttp` (reseau) et par le faux serveur des tests.

use std::future::Future;
use std::path::Path;

use serde_json::Value;

use crate::modeles::{Cible, ErreurSync, PageChangements, Resultat};

pub trait Serveur: Send + Sync {
    fn arborescence(&self, organisation: Option<&str>) -> impl Future<Output = Result<Value, ErreurSync>> + Send;

    fn changements(
        &self,
        depuis: i64,
        limite: usize,
        organisation: Option<&str>,
        appareil: Option<&str>,
    ) -> impl Future<Output = Result<PageChangements, ErreurSync>> + Send;

    /// Telecharge `chemin` (`/api/fichiers/<id>/telechargement`) dans `destination` ; renvoie (SHA-256 hexadecimal, taille).
    fn telecharger(&self, chemin: &str, destination: &Path) -> impl Future<Output = Result<(String, u64), ErreurSync>> + Send;

    fn deposer(
        &self,
        nom: &str,
        contenu: Vec<u8>,
        cible: &Cible,
        organisation: Option<&str>,
    ) -> impl Future<Output = Result<Resultat, ErreurSync>> + Send;

    /// Remplace le contenu (et/ou le nom) d'un fichier : `If-Match` = derniere version connue.
    fn remplacer(
        &self,
        id: &str,
        version_attendue: i64,
        nouveau_nom: Option<&str>,
        contenu: Option<Vec<u8>>,
        nom_local: Option<&str>,
    ) -> impl Future<Output = Result<Resultat, ErreurSync>> + Send;

    fn supprimer(&self, id: &str, version_attendue: i64) -> impl Future<Output = Result<Resultat, ErreurSync>> + Send;
}

pub fn chemin_telechargement(id: &str) -> String {
    format!("/api/fichiers/{id}/telechargement")
}
