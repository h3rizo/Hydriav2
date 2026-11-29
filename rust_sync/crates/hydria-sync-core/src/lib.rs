//! Noyau de Hydria Sync : synchronisation bidirectionnelle d'un dossier du PC avec les fichiers d'Hydria.
//!
//! Reecriture du client Kotlin (`android_app/HydriaAppAndroid/syncclient`) : memes regles, memes fichiers
//! (`%APPDATA%\\HydriaSync\\config.json`, `<dossier>\\.hydria-sync\\state.json`), pour reprendre sans tout retelecharger.
//!
//! Differences voulues avec la version Kotlin :
//! - l'etat est ecrit de facon sure (vidage disque + copie de secours `state.json.bak`) et un etat illisible ne fait plus
//!   planter l'application : on repart de la copie de secours, sinon on reconstruit l'etat sans rien envoyer ;
//! - un fichier present sur le disque et identique a celui du serveur est adopte au lieu d'etre retelecharge ;
//! - les telechargements passent par un fichier temporaire (pas tout le fichier en memoire).

pub mod api;
pub mod arbre;
pub mod modeles;
pub mod moteur;
pub mod progression;
pub mod protection;
pub mod stockage;
pub mod systeme;

#[cfg(feature = "http")]
pub mod http;

pub use modeles::{ErreurSync, Resultat};
