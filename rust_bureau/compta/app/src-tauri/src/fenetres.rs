//! Fenêtres et menu. Les pages distantes n'ont accès à aucune commande de l'appli : elles ne parlent qu'au moteur, par 127.0.0.1.

use std::sync::atomic::{AtomicUsize, Ordering};

use diamex_moteur::{hydria::SERVEUR, scans};
use tauri::menu::{Menu, MenuBuilder, SubmenuBuilder};
use tauri::webview::{NewWindowFeatures, NewWindowResponse, PageLoadEvent};
use tauri::{AppHandle, Manager, Url, WebviewUrl, WebviewWindow, WebviewWindowBuilder, WindowEvent, Wry};

use crate::{serveur, Etat};

pub const PRINCIPALE: &str = "principale";
pub const OUTILS: &str = "outils";
const TITRE: &str = "Hydria Compta";

/// Les trois premières options sont celles de Tauri. La dernière laisse les pages d'Hydria joindre le moteur local sans demande
/// d'autorisation ; le moteur contrôle lui-même l'origine de chaque écriture, et la fenêtre n'ouvre que les sites de `permise`.
const OPTIONS: &str = "--disable-features=msWebOOUI,msPdfOOUI,msSmartScreenProtection,LocalNetworkAccessChecks";

/// (menu, [(libellé, page)]) : raccourcis vers les pages les plus utilisées ; le menu du site donne les autres.
const PAGES: &[(&str, &[(&str, &str)])] = &[
    ("Saisie", &[
        ("Saisie guidée", "/comptabilite/saisie-workflow/"),
        ("Pré-remplissage d'un justificatif", "/comptabilite/justificatifs/scan/"),
        ("Transactions temporaires", "/comptabilite/temporaire/"),
        ("Export paie et charges", "/comptabilite/temporaire/salaires/"),
        ("Fournisseurs", "/facturation/fournisseurs/"),
        ("Demandes de fonds", "/comptabilite/demandes-fonds/"),
    ]),
    ("Contrôles", &[
        ("Rapprochement caisse et banque", "/comptabilite/rapprochement-caisse/"),
        ("Pointage des tiers", "/comptabilite/pointage-tiers/"),
        ("Pointage et validation mensuelle", "/comptabilite/pointage-mensuel/"),
        ("Soldes réels", "/comptabilite/soldes-reels/"),
        ("Vérification unifiée", "/comptabilite/verification-unifiee/"),
        ("Vérification des scans", "/comptabilite/verification-scans/"),
        ("Vérification des fournisseurs", "/comptabilite/verification-fournisseurs/"),
        ("Évaluation de la saisie", "/comptabilite/evaluation-saisie/"),
    ]),
];

static NUMERO: AtomicUsize = AtomicUsize::new(1);

/// Sites ouverts dans l'appli : Hydria et la connexion Google. Le reste part dans le navigateur.
fn permise(url: &Url) -> bool {
    let hote = url.host_str().unwrap_or("");
    match url.scheme() {
        "https" => hote == "hydria.mg" || hote.ends_with(".hydria.mg") || matches!(hote, "accounts.google.com" | "accounts.youtube.com"),
        "http" => hote == "tauri.localhost" || cfg!(debug_assertions) && serveur().0.parse::<Url>().is_ok_and(|s| s.origin() == url.origin()),
        "about" | "blob" => true,
        _ => false,
    }
}

fn naviguer(url: &Url) -> bool {
    let ok = permise(url);
    if !ok {
        let _ = scans::ouvrir_lien(url.as_str());
    }
    ok
}

fn page(chemin: &str) -> Option<Url> {
    format!("{}{chemin}", serveur().0).parse().ok()
}

pub fn montrer(app: &AppHandle, nom: &str) {
    if let Some(fenetre) = app.get_webview_window(nom) {
        let _ = fenetre.unminimize();
        let _ = fenetre.show();
        let _ = fenetre.set_focus();
    }
}

fn construire<'a>(app: &'a AppHandle, nom: &str, adresse: WebviewUrl) -> WebviewWindowBuilder<'a, Wry, AppHandle> {
    let poignee = app.clone();
    WebviewWindowBuilder::new(app, nom, adresse)
        .title(TITRE)
        .inner_size(1280.0, 820.0)
        .min_inner_size(760.0, 520.0)
        .additional_browser_args(OPTIONS)
        .on_navigation(naviguer)
        .on_document_title_changed(|fenetre, titre| {
            let titre = titre.trim();
            let _ = fenetre.set_title(&if titre.is_empty() || titre.contains(TITRE) { TITRE.to_string() } else { format!("{titre} - {TITRE}") });
        })
        .on_new_window(move |url, options| ouvrir(&poignee, url, options))
}

/// Impressions, aperçus et liens « nouvel onglet » des pages.
fn ouvrir(app: &AppHandle, url: Url, options: NewWindowFeatures) -> NewWindowResponse<Wry> {
    if !naviguer(&url) {
        return NewWindowResponse::Deny;
    }
    let nom = format!("page-{}", NUMERO.fetch_add(1, Ordering::Relaxed));
    match construire(app, &nom, WebviewUrl::External(Url::parse("about:blank").expect("adresse fixe"))).window_features(options).build() {
        Ok(window) => NewWindowResponse::Create { window },
        // Mieux vaut la petite fenêtre de WebView2 que rien.
        Err(e) => {
            eprintln!("[WARNING] fenêtre {nom} : {e}");
            NewWindowResponse::Allow
        }
    }
}

pub fn principale(app: &AppHandle) -> tauri::Result<()> {
    // La page locale vérifie la connexion Internet avant d'ouvrir le site ; un serveur d'essai s'ouvre directement.
    let essai = (serveur().0 != SERVEUR).then(|| page("/")).flatten();
    let fenetre = construire(app, PRINCIPALE, essai.map_or(WebviewUrl::App("index.html".into()), WebviewUrl::External))
        .maximized(true)
        .menu(menu(app)?)
        .on_menu_event(|fenetre, evenement| choisir(fenetre.app_handle(), evenement.id().as_ref()))
        .on_page_load(|_, charge| {
            #[cfg(debug_assertions)]
            if charge.event() == PageLoadEvent::Finished {
                println!("[INFO] page {}", charge.url());
            }
            #[cfg(not(debug_assertions))]
            let _ = matches!(charge.event(), PageLoadEvent::Finished);
        })
        .build()?;
    let app = app.clone();
    fenetre.on_window_event(move |evenement| match evenement {
        WindowEvent::CloseRequested { api, .. } if app.state::<Etat>().moteur.occupe() => {
            api.prevent_close();
            confirmer_fermeture(app.clone());
        }
        WindowEvent::Destroyed => app.exit(0),
        _ => {}
    });
    Ok(())
}

/// Hors du fil de l'interface, pour que la page continue de s'afficher derrière la question.
fn confirmer_fermeture(app: AppHandle) {
    std::thread::spawn(move || {
        let reponse = rfd::MessageDialog::new()
            .set_title(TITRE)
            .set_description("Un travail est en cours dans DiameX (import, export ou rangement des scans).\n\nFermer quand même ? Il faudra le relancer.")
            .set_level(rfd::MessageLevel::Warning)
            .set_buttons(rfd::MessageButtons::YesNo)
            .show();
        if reponse == rfd::MessageDialogResult::Yes {
            app.exit(0);
        }
    });
}

fn menu(app: &AppHandle) -> tauri::Result<Menu<Wry>> {
    let mut menu = MenuBuilder::new(app).item(
        &SubmenuBuilder::new(app, "Page")
            .text("/", "Accueil de la compta")
            .text("retour", "Page précédente")
            .text("recharger", "Recharger")
            .separator()
            .text("imprimer", "Imprimer...")
            .text("fenetre", "Nouvelle fenêtre")
            .separator()
            .text("quitter", "Quitter")
            .build()?,
    );
    for (titre, pages) in PAGES {
        let mut sous_menu = SubmenuBuilder::new(app, *titre);
        for (libelle, chemin) in *pages {
            sous_menu = sous_menu.text(*chemin, *libelle);
        }
        menu = menu.item(&sous_menu.build()?);
    }
    menu.item(
        &SubmenuBuilder::new(app, "DiameX")
            .text("scans", "Ranger les scans...")
            .separator()
            .text("/comptabilite/import/", "Import DiameX")
            .text("/comptabilite/entries/", "Écritures comptables")
            .text("/comptabilite/historique-avant-2025/", "Compta avant 2025")
            .separator()
            .text("etat", "État du moteur DiameX...")
            .build()?,
    )
    .build()
}

fn choisir(app: &AppHandle, action: &str) {
    let Some(fenetre) = app.get_webview_window(PRINCIPALE) else { return };
    let _ = match action {
        "retour" => fenetre.eval("history.back()"),
        "recharger" => fenetre.reload(),
        "imprimer" => fenetre.print(),
        "quitter" => fenetre.close(),
        "scans" | "etat" => outils(app, action).map(|_| ()),
        "fenetre" => {
            let Some(accueil) = page("/") else { return };
            construire(app, &format!("page-{}", NUMERO.fetch_add(1, Ordering::Relaxed)), WebviewUrl::External(accueil)).build().map(|_| ())
        }
        chemin => page(chemin).map_or(Ok(()), |url| fenetre.navigate(url)),
    };
}

/// Écran local : rangement des scans et état du moteur.
fn outils(app: &AppHandle, onglet: &str) -> tauri::Result<WebviewWindow> {
    if let Some(fenetre) = app.get_webview_window(OUTILS) {
        fenetre.eval(format!("location.hash = '{onglet}'"))?;
        montrer(app, OUTILS);
        return Ok(fenetre);
    }
    construire(app, OUTILS, WebviewUrl::App(format!("outils.html#{onglet}").into())).title("Outils DiameX").inner_size(1000.0, 760.0).center().build()
}

#[cfg(test)]
mod tests {
    use super::permise;

    #[test]
    fn seuls_hydria_et_la_connexion_google_s_ouvrent_ici() {
        for ok in ["https://compta.hydria.mg/x", "https://www.hydria.mg/", "https://accounts.google.com/o/oauth2", "http://tauri.localhost/index.html", "about:blank", "blob:https://compta.hydria.mg/1"] {
            assert!(permise(&ok.parse().unwrap()), "{ok}");
        }
        for non in ["https://hydria.mg.pirate.com/", "https://pirate-hydria.mg/", "http://compta.hydria.mg/", "file:///C:/x.html", "https://google.com/", "javascript:alert(1)"] {
            assert!(!permise(&non.parse().unwrap()), "{non}");
        }
    }
}
