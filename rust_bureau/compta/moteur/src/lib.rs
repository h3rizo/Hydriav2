//! Moteur DiameX : lit et écrit les bases Access, importe dans Hydria, range et envoie les scans.
//!
//! Remplace l'agent Python (`backend/diamex_local_agent.py`) : mêmes routes et mêmes réponses sur 127.0.0.1:8765, voir docs/INVENTAIRE.md.

pub mod access;
pub mod chemins;
pub mod ecriture;
pub mod erreur;
pub mod fournisseurs;
pub mod historique;
pub mod hydria;
pub mod import;
pub mod lecture;
pub mod rangement;
pub mod rapprochement;
pub mod scans;
pub mod serveur;
pub mod tiff_pdf;

pub use erreur::{Erreur, Resultat};
