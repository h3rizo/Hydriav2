//! Icone de la zone de notification : couleur selon l'etat, rotation pendant une synchronisation, menu, notifications.

use std::collections::HashMap;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use tauri::image::Image;
use tauri::menu::{Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIcon, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Manager, Wry};
use tauri_plugin_notification::NotificationExt as _;

use crate::controleur::Controleur;
use crate::icone::{dessiner, EtatIcone, IMAGES_PAR_TOUR};

const TAILLE: u32 = 32;

pub struct Zone {
    icone: TrayIcon<Wry>,
    item_sync: MenuItem<Wry>,
    item_pause: MenuItem<Wry>,
    item_dossier: MenuItem<Wry>,
    images: HashMap<(EtatIcone, usize), Image<'static>>,
    affiche: Mutex<Option<EtatIcone>>,
    image: AtomicUsize,
}

fn image(etat: EtatIcone, n: usize) -> Image<'static> {
    let angle = n as f32 * 360.0 / IMAGES_PAR_TOUR as f32;
    Image::new_owned(dessiner(TAILLE, etat, angle), TAILLE, TAILLE)
}

pub fn montrer_fenetre(app: &AppHandle) {
    if let Some(f) = app.get_webview_window("principale") {
        // show() d'abord : le premier affichage suit le mode de lancement (« Réduite »), unminimize() le corrige ensuite
        let _ = f.show();
        let _ = f.unminimize();
        let _ = f.set_focus();
    }
}

pub fn creer(app: &AppHandle) -> tauri::Result<()> {
    let ouvrir = MenuItem::with_id(app, "ouvrir", "Ouvrir Hydria Sync", true, None::<&str>)?;
    let item_sync = MenuItem::with_id(app, "sync", "Synchroniser maintenant", false, None::<&str>)?;
    let item_pause = MenuItem::with_id(app, "pause", "Mettre en pause 1 h", true, None::<&str>)?;
    let item_dossier = MenuItem::with_id(app, "dossier", "Ouvrir le dossier", false, None::<&str>)?;
    let quitter = MenuItem::with_id(app, "quitter", "Quitter Hydria Sync", true, None::<&str>)?;
    let separateur = PredefinedMenuItem::separator(app)?;
    let menu = Menu::with_items(app, &[&ouvrir, &item_sync, &item_pause, &item_dossier, &separateur, &quitter])?;

    let mut images = HashMap::new();
    for etat in [EtatIcone::Ok, EtatIcone::Attention, EtatIcone::Erreur, EtatIcone::Pause] {
        images.insert((etat, 0), image(etat, 0));
    }
    for n in 0..IMAGES_PAR_TOUR {
        images.insert((EtatIcone::EnCours, n), image(EtatIcone::EnCours, n));
    }

    let icone = TrayIconBuilder::with_id("principal")
        .icon(images[&(EtatIcone::Ok, 0)].clone())
        .tooltip("Hydria Sync")
        .menu(&menu)
        .show_menu_on_left_click(false)
        .on_menu_event(|app, evenement| {
            let ctrl = app.state::<Arc<Controleur>>().inner().clone();
            match evenement.id().as_ref() {
                "ouvrir" => montrer_fenetre(app),
                "sync" => {
                    tauri::async_runtime::spawn(async move { ctrl.synchroniser().await });
                }
                "pause" => {
                    if ctrl.en_pause() { ctrl.pause(None) } else { ctrl.pause(Some(60)) }
                }
                "dossier" => {
                    if let Some(p) = ctrl.chemin_absolu(None) {
                        use tauri_plugin_opener::OpenerExt as _;
                        let _ = std::fs::create_dir_all(&p);
                        let _ = app.opener().open_path(p.to_string_lossy(), None::<&str>);
                    }
                }
                "quitter" => app.exit(0),
                _ => {}
            }
        })
        .on_tray_icon_event(|icone, evenement| {
            if let TrayIconEvent::Click { button: MouseButton::Left, button_state: MouseButtonState::Up, .. } = evenement {
                montrer_fenetre(icone.app_handle());
            }
        })
        .build(app)?;

    app.manage(Zone { icone, item_sync, item_pause, item_dossier, images, affiche: Mutex::new(None), image: AtomicUsize::new(0) });
    actualiser(app);
    Ok(())
}

fn etat_icone(ctrl: &Controleur) -> (EtatIcone, String) {
    let e = ctrl.etat();
    let titre = if !e.connecte() {
        "non connecté".to_string()
    } else if e.en_cours {
        e.progression.as_ref().map(|p| p.libelle.clone()).unwrap_or_else(|| "synchronisation en cours…".into())
    } else if ctrl.en_pause() {
        "en pause".to_string()
    } else if !e.conflits.is_empty() {
        format!("{} conflit(s) à résoudre", e.conflits.len())
    } else if e.message.is_some() || e.rapport.as_ref().is_some_and(|r| !r.erreurs.is_empty()) {
        "à vérifier".to_string()
    } else if e.derniere_synchro_ms.is_some() {
        "à jour".to_string()
    } else {
        "pas encore synchronisé".to_string()
    };
    let etat = if e.en_cours {
        EtatIcone::EnCours
    } else if !e.connecte() || ctrl.en_pause() {
        EtatIcone::Pause
    } else if !e.conflits.is_empty() {
        EtatIcone::Attention
    } else if e.message.is_some() || e.rapport.as_ref().is_some_and(|r| !r.erreurs.is_empty()) {
        EtatIcone::Erreur
    } else {
        EtatIcone::Ok
    };
    (etat, titre)
}

/// Met l'icone, l'info-bulle et le menu en accord avec l'etat (appele a chaque changement).
pub fn actualiser(app: &AppHandle) {
    let (Some(zone), Some(ctrl)) = (app.try_state::<Zone>(), app.try_state::<Arc<Controleur>>()) else { return };
    let (etat, titre) = etat_icone(&ctrl);
    let _ = zone.icone.set_tooltip(Some(format!("Hydria Sync — {titre}")));
    let connecte = ctrl.etat().connecte();
    let en_cours = etat == EtatIcone::EnCours;
    let _ = zone.item_sync.set_enabled(connecte && !en_cours);
    let _ = zone.item_dossier.set_enabled(connecte);
    let _ = zone.item_pause.set_text(if ctrl.en_pause() { "Reprendre la synchronisation" } else { "Mettre en pause 1 h" });
    let mut affiche = zone.affiche.lock().unwrap_or_else(|e| e.into_inner());
    if *affiche != Some(etat) {
        *affiche = Some(etat);
        if !en_cours {
            let _ = zone.icone.set_icon(Some(zone.images[&(etat, 0)].clone()));
        }
    }
}

/// Fait tourner les fleches pendant une synchronisation.
pub async fn animer(app: AppHandle) {
    loop {
        tokio::time::sleep(Duration::from_millis(120)).await;
        let Some(zone) = app.try_state::<Zone>() else { continue };
        let en_cours = *zone.affiche.lock().unwrap_or_else(|e| e.into_inner()) == Some(EtatIcone::EnCours);
        if en_cours {
            let n = (zone.image.fetch_add(1, Ordering::Relaxed) + 1) % IMAGES_PAR_TOUR;
            let _ = zone.icone.set_icon(Some(zone.images[&(EtatIcone::EnCours, n)].clone()));
        }
    }
}

/// Notification Windows, seulement quand la fenetre n'est pas visible.
pub fn notifier(app: &AppHandle, texte: &str) {
    let visible = app.get_webview_window("principale").and_then(|f| f.is_visible().ok()).unwrap_or(false);
    if !visible {
        let _ = app.notification().builder().title("Hydria Sync").body(texte).show();
    }
}
