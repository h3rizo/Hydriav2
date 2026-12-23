//! Hydria Compta : les pages de compta.hydria.mg dans une fenêtre, avec le moteur DiameX intégré (plus d'agent Python).
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod fenetres;
mod outils;

use std::sync::{Arc, Mutex};
use std::time::Duration;

use diamex_moteur::hydria::{Hydria, SERVEUR, SITE_PRINCIPAL};
use diamex_moteur::serveur::{Moteur, PORT};
use diamex_moteur::{historique, Erreur, Resultat};
use serde_json::Value;
use tauri::{AppHandle, Manager};

pub struct Etat {
    pub moteur: Arc<Moteur>,
    /// Programme qui occupe le port 8765 à notre place ; vide si le moteur répond.
    pub obstacle: Mutex<String>,
    /// Étape du rangement en cours, lue par l'écran des outils.
    pub etape: Mutex<Value>,
}

/// Adresses de production ; un serveur d'essai en développement seulement.
pub fn serveur() -> (String, String) {
    #[cfg(debug_assertions)]
    if let Ok(adresse) = std::env::var("HYDRIA_COMPTA_SERVEUR") {
        return (adresse.clone(), adresse);
    }
    (SERVEUR.into(), SITE_PRINCIPAL.into())
}

/// Port du moteur ; un autre en développement, pour essayer à côté de l'appli ou de l'agent en service.
pub fn port() -> u16 {
    #[cfg(debug_assertions)]
    if let Some(port) = std::env::var("HYDRIA_COMPTA_PORT").ok().and_then(|p| p.parse().ok()) {
        return port;
    }
    PORT
}

/// Session de la personne connectée dans la fenêtre. À ne pas appeler depuis le fil de l'interface : WebView2 se bloquerait.
fn session(app: &AppHandle) -> Resultat<Vec<(String, String)>> {
    let fenetre = app.get_webview_window(fenetres::PRINCIPALE).ok_or_else(|| Erreur::Refus("Fenêtre Hydria fermée".into()))?;
    let adresse = serveur().0.parse().map_err(|_| Erreur::Interne("Adresse du serveur invalide".into()))?;
    let cookies = fenetre.cookies_for_url(adresse).map_err(|e| Erreur::Interne(format!("Session illisible : {e}")))?;
    if !cookies.iter().any(|c| c.name() == "sessionid") {
        return Err(Erreur::Refus("Connectez-vous à Hydria dans la fenêtre principale, puis recommencez".into()));
    }
    let valeur = cookies.iter().map(|c| format!("{}={}", c.name(), c.value())).collect::<Vec<_>>().join("; ");
    Ok(vec![("Cookie".into(), valeur)])
}

/// Prend le port dès qu'il est libre : l'ancien agent peut être fermé plus tard, sans relancer l'appli.
fn demarrer_moteur(app: AppHandle) {
    std::thread::spawn(move || {
        let etat = app.state::<Etat>();
        while let Err(e) = etat.moteur.demarrer(port()) {
            let occupant = match outils::occupant() {
                Some(nom) => nom,
                None => e.to_string(),
            };
            *etat.obstacle.lock().unwrap_or_else(|e| e.into_inner()) = occupant;
            std::thread::sleep(Duration::from_secs(5));
        }
        etat.obstacle.lock().unwrap_or_else(|e| e.into_inner()).clear();
    });
}

fn main() {
    tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _, _| fenetres::montrer(app, fenetres::PRINCIPALE)))
        .invoke_handler(tauri::generate_handler![outils::etat, outils::bases, outils::choisir, outils::ouvrir, outils::analyser, outils::ranger, outils::avancement])
        .setup(|app| {
            let poignee = app.handle().clone();
            let (adresse, principal) = serveur();
            let hydria = Hydria::new(&adresse, &principal, Box::new({
                let app = poignee.clone();
                move || session(&app)
            }));
            app.manage(Etat { moteur: Moteur::new(Arc::new(hydria), historique::DOSSIER), obstacle: Mutex::default(), etape: Mutex::default() });
            fenetres::principale(&poignee)?;
            demarrer_moteur(poignee);
            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("Hydria Compta n'a pas pu démarrer");
}
