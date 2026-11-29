//! Hydria Sync (Rust) : remplace le client Kotlin/Java (`android_app/HydriaAppAndroid/syncclient`).
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod controleur;
mod icone;
mod systeme;
mod zone;

use std::fs::{self, File, TryLockError};
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::Duration;

use hydria_sync_core::stockage::{dossier_config_par_defaut, Config, Etat};
use tauri::{Manager, State, WindowEvent};
use tauri_plugin_dialog::DialogExt as _;
use tauri_plugin_opener::OpenerExt as _;

use controleur::{Controleur, EtatUi};
use systeme::journaliser;

type Ctrl<'a> = State<'a, Arc<Controleur>>;

// ---------------------------------------------------------------------------------------------------------------
// Commandes appelees par l'interface
// ---------------------------------------------------------------------------------------------------------------

#[tauri::command]
fn etat(c: Ctrl<'_>) -> EtatUi {
    c.etat()
}

#[tauri::command]
async fn connexion(
    c: Ctrl<'_>,
    url: String,
    dossier: String,
    utilisateur: String,
    mot_de_passe: String,
    organisation: Option<String>,
) -> Result<(), String> {
    let c = c.inner().clone();
    c.se_connecter(url, dossier, utilisateur, mot_de_passe, organisation).await;
    Ok(())
}

/// Confirmation par la boite de message de Windows (OK / Annuler). Ni `confirm()` (ne s'affiche pas dans la fenetre Tauri)
/// ni les boutons personnalises du plugin de dialogue (renvoient le premier libelle quel que soit le bouton, constate le 2026-11-29).
async fn confirmer(_app: &tauri::AppHandle, message: &str, ok: &str) -> bool {
    let (message, ok) = (message.to_string(), ok.to_string());
    tauri::async_runtime::spawn_blocking(move || {
        let accepte = systeme::confirmer("Hydria Sync", &message);
        journaliser(&format!("[INFO] confirmation « {ok} » : {}", if accepte { "acceptée" } else { "annulée" }));
        accepte
    })
    .await
    .unwrap_or(false)
}

#[tauri::command]
async fn deconnexion(app: tauri::AppHandle, c: Ctrl<'_>) -> Result<(), String> {
    let message = "Se déconnecter ?\n\nLes fichiers restent sur le PC ; la synchronisation s'arrête et les dossiers sont déverrouillés.";
    if confirmer(&app, message, "Se déconnecter").await {
        c.deconnecter();
    }
    Ok(())
}

#[tauri::command]
fn synchroniser(c: Ctrl<'_>) {
    let c = c.inner().clone();
    tauri::async_runtime::spawn(async move { c.synchroniser().await });
}

#[tauri::command]
fn pause(c: Ctrl<'_>, minutes: Option<u32>) {
    c.pause(minutes);
}

#[tauri::command]
fn intervalle(c: Ctrl<'_>, minutes: u32) {
    c.choisir_intervalle(minutes);
}

#[tauri::command]
fn protection(c: Ctrl<'_>, actif: bool) {
    c.basculer_protection(actif);
}

#[tauri::command]
fn theme(c: Ctrl<'_>) {
    c.basculer_theme();
}

#[tauri::command]
fn demarrage(c: Ctrl<'_>, actif: bool) {
    c.regler_demarrage(actif);
}

#[tauri::command]
async fn garder(app: tauri::AppHandle, c: Ctrl<'_>, id: String, nom: String) -> Result<(), String> {
    let message = format!("Garder votre version de « {nom} » ?\n\nElle remplacera celle du serveur sur Hydria ; la copie du serveur est supprimée du PC.");
    if !confirmer(&app, &message, "Garder ma version").await {
        return Ok(());
    }
    let c = c.inner().clone();
    c.garder_ma_version(id).await;
    Ok(())
}

#[tauri::command]
async fn prendre(app: tauri::AppHandle, c: Ctrl<'_>, id: String, nom: String) -> Result<(), String> {
    let message = format!("Prendre la version du serveur pour « {nom} » ?\n\nVotre version sur le PC sera remplacée par celle d'Hydria.");
    if !confirmer(&app, &message, "Prendre celle du serveur").await {
        return Ok(());
    }
    let c = c.inner().clone();
    c.prendre_version_serveur(id).await;
    Ok(())
}

#[tauri::command]
fn effacer_message(c: Ctrl<'_>) {
    c.effacer_message();
}

/// Ouvre un dossier dans l'Explorateur (`rel` absent : la racine).
#[tauri::command]
fn ouvrir_dossier(app: tauri::AppHandle, c: Ctrl<'_>, rel: Option<String>) -> Result<(), String> {
    let p = c.chemin_absolu(rel.as_deref()).ok_or("non connecté")?;
    let _ = fs::create_dir_all(&p);
    app.opener().open_path(p.to_string_lossy(), None::<&str>).map_err(|e| e.to_string())
}

/// Montre un fichier dans l'Explorateur (selectionne), ou son dossier s'il n'existe plus.
#[tauri::command]
fn montrer(app: tauri::AppHandle, c: Ctrl<'_>, rel: String) -> Result<(), String> {
    let p = c.chemin_absolu(Some(&rel)).ok_or("non connecté")?;
    if p.exists() {
        app.opener().reveal_item_in_dir(&p).map_err(|e| e.to_string())
    } else {
        let dossier = p.parent().map(Path::to_path_buf).unwrap_or(p);
        app.opener().open_path(dossier.to_string_lossy(), None::<&str>).map_err(|e| e.to_string())
    }
}

#[tauri::command]
fn ouvrir_fichier(app: tauri::AppHandle, c: Ctrl<'_>, rel: String) -> Result<(), String> {
    let p = c.chemin_absolu(Some(&rel)).ok_or("non connecté")?;
    app.opener().open_path(p.to_string_lossy(), None::<&str>).map_err(|e| e.to_string())
}

#[tauri::command]
fn ouvrir_journal(app: tauri::AppHandle) -> Result<(), String> {
    let p = systeme::chemin_journal().ok_or("journal indisponible")?;
    app.opener().open_path(p.to_string_lossy(), None::<&str>).map_err(|e| e.to_string())
}

#[tauri::command]
async fn choisir_dossier(app: tauri::AppHandle, actuel: String) -> Result<Option<String>, String> {
    let depart = PathBuf::from(&actuel);
    let choix = tauri::async_runtime::spawn_blocking(move || {
        let mut d = app.dialog().file().set_title("Dossier de synchronisation Hydria");
        if depart.is_dir() {
            d = d.set_directory(&depart);
        }
        d.blocking_pick_folder()
    })
    .await
    .map_err(|e| e.to_string())?;
    Ok(choix.and_then(|f| f.into_path().ok()).map(|p| p.to_string_lossy().into_owned()))
}

// ---------------------------------------------------------------------------------------------------------------
// Demarrage
// ---------------------------------------------------------------------------------------------------------------

/// Une seule instance par session (meme verrou `instance.lock` que la version Kotlin : jamais deux moteurs sur le meme dossier).
fn obtenir_instance(dossier: &Path) -> Option<File> {
    let _ = fs::create_dir_all(dossier);
    let f = match File::options().create(true).truncate(false).write(true).open(dossier.join("instance.lock")) {
        Ok(f) => f,
        Err(e) => {
            journaliser(&format!("[ATTENTION] verrou d'instance unique inutilisable (ignoré) : {e}"));
            return Some(File::open(dossier).ok().unwrap_or_else(|| File::create(std::env::temp_dir().join("hydria-sync.lock")).unwrap()));
        }
    };
    match f.try_lock() {
        Ok(()) => Some(f),
        Err(TryLockError::WouldBlock) => None,
        Err(TryLockError::Error(e)) => {
            journaliser(&format!("[ATTENTION] verrou d'instance unique inutilisable (ignoré) : {e}"));
            Some(f)
        }
    }
}

/// `HydriaSync.exe --lever-protection` : rend le dossier libre (deverrouille tous ses dossiers) sans ouvrir la fenetre.
fn lever_protection_hors_fenetre(dossier_config: &Path) {
    let racine = Config::charger(dossier_config).map(|c| PathBuf::from(c.root)).unwrap_or_else(|| hydria_sync_core::stockage::dossier_personnel().join("Hydria"));
    let leves = hydria_sync_core::protection::lever_tout(&racine);
    let (mut etat, _) = Etat::charger(&racine);
    if etat.protection {
        etat.protection = false;
        let _ = etat.enregistrer(&racine);
    }
    let message = format!("Protection levée : {leves} dossier(s) déverrouillé(s) dans {}.", racine.display());
    journaliser(&format!("[INFO] {message}"));
    systeme::message("Hydria Sync", &message);
}

fn main() {
    let dossier = dossier_config_par_defaut();
    systeme::initialiser_journal(&dossier);
    systeme::installer_trace_des_plantages();
    journaliser(&format!("[INFO] Démarrage de Hydria Sync {} (configuration : {})", env!("CARGO_PKG_VERSION"), dossier.display()));
    let arguments: Vec<String> = std::env::args().collect();
    if arguments.iter().any(|a| a == "--lever-protection") {
        lever_protection_hors_fenetre(&dossier);
        return;
    }
    let Some(_verrou) = obtenir_instance(&dossier) else {
        journaliser("[INFO] Hydria Sync est déjà ouverte : demande d'affichage de la fenêtre existante.");
        let _ = fs::write(dossier.join("ouvrir.demande"), "1");
        return;
    };
    let reduit = arguments.iter().any(|a| a == systeme::ARGUMENT_REDUIT);
    let dossier_setup = dossier.clone();

    let resultat = tauri::Builder::default()
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_opener::init())
        .invoke_handler(tauri::generate_handler![
            etat,
            connexion,
            deconnexion,
            synchroniser,
            pause,
            intervalle,
            protection,
            theme,
            demarrage,
            garder,
            prendre,
            effacer_message,
            ouvrir_dossier,
            montrer,
            ouvrir_fichier,
            ouvrir_journal,
            choisir_dossier,
        ])
        .setup(move |app| {
            let ctrl = Controleur::new(app.handle().clone(), dossier_setup.clone());
            app.manage(ctrl.clone());
            ctrl.appliquer_demarrage();
            zone::creer(app.handle())?;
            // Lance avec Windows (--minimise) : discret, sauf s'il faut se connecter.
            if !(reduit && ctrl.etat().connecte()) {
                zone::montrer_fenetre(app.handle());
            }
            tauri::async_runtime::spawn(ctrl.clone().boucle());
            tauri::async_runtime::spawn(zone::animer(app.handle().clone()));
            // seconde instance lancee : elle a depose « ouvrir.demande »
            let app_h = app.handle().clone();
            let demande = dossier_setup.join("ouvrir.demande");
            tauri::async_runtime::spawn(async move {
                loop {
                    tokio::time::sleep(Duration::from_secs(1)).await;
                    if fs::remove_file(&demande).is_ok() {
                        zone::montrer_fenetre(&app_h);
                    }
                }
            });
            Ok(())
        })
        .on_window_event(|fenetre, evenement| {
            // fermer la fenetre la reduit dans la zone de notification : la synchronisation continue
            if let WindowEvent::CloseRequested { api, .. } = evenement {
                api.prevent_close();
                let _ = fenetre.hide();
            }
        })
        .run(tauri::generate_context!());
    if let Err(e) = resultat {
        journaliser(&format!("[ERREUR] l'application n'a pas pu démarrer : {e}"));
        systeme::message("Hydria Sync", &format!("Hydria Sync n'a pas pu démarrer : {e}"));
    }
}
