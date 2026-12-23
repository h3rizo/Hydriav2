//! Commandes de l'écran « Outils DiameX » (page locale uniquement).

use std::path::{Path, PathBuf};
use std::time::Duration;

use diamex_moteur::rangement::{self, Apercu, Bilan, Demande};
use diamex_moteur::{access, scans, Resultat};
use serde_json::{json, Value};
use tauri::{AppHandle, Manager, State};

use crate::Etat;

type Reponse<T> = Result<T, String>;

/// Disque et réseau hors du fil de l'interface.
async fn hors_interface<T: Send + 'static>(app: AppHandle, travail: impl FnOnce(&Etat) -> Resultat<T> + Send + 'static) -> Reponse<T> {
    tauri::async_runtime::spawn_blocking(move || travail(&app.state::<Etat>())).await.map_err(|e| e.to_string())?.map_err(|e| e.to_string())
}

/// Qui répond sur le port du moteur quand ce n'est pas nous.
pub fn occupant() -> Option<String> {
    let reponse = ureq::get(&format!("http://127.0.0.1:{}/health", crate::port())).timeout(Duration::from_secs(3)).call().ok()?;
    let sante: Value = serde_json::from_str(&reponse.into_string().ok()?).ok()?;
    Some(format!("{} {}", sante["programme"].as_str().unwrap_or("Ancien agent DiameX"), sante["version"].as_str().unwrap_or("")).trim().to_string())
}

#[tauri::command]
pub async fn etat(app: AppHandle) -> Reponse<Value> {
    hors_interface(app, |etat| {
        let obstacle = etat.obstacle.lock().unwrap_or_else(|e| e.into_inner()).clone();
        let session = bases_du_serveur(etat);
        Ok(json!({
            "version": env!("CARGO_PKG_VERSION"), "serveur": etat.moteur.hydria.adresse, "obstacle": obstacle, "pilote": access::pilote_present(),
            "occupe": etat.moteur.occupe(), "session": session.as_ref().err().map_or(String::new(), |e| e.to_string()),
            "historique": etat.moteur.historique.is_dir(), "dossier_historique": etat.moteur.historique.to_string_lossy(),
        }))
    })
    .await
}

fn bases_du_serveur(etat: &Etat) -> Resultat<Vec<Value>> {
    let corps = etat.moteur.hydria.lire("/api/bases-diamex/")?.json().unwrap_or_default();
    Ok(corps["fichiers"].as_array().cloned().unwrap_or_default())
}

/// Bases DiameX déclarées dans Hydria et présentes sur ce PC.
#[tauri::command]
pub async fn bases(app: AppHandle) -> Reponse<Vec<Value>> {
    hors_interface(app, |etat| {
        let mut bases = bases_du_serveur(etat)?;
        bases.retain(|b| b["path"].as_str().is_some_and(|p| Path::new(p).is_file()));
        bases.sort_by_key(|b| b["nom"].to_string());
        bases.dedup_by_key(|b| b["path"].to_string());
        Ok(bases)
    })
    .await
}

/// Choix d'un dossier ou d'une base dans la fenêtre de Windows. Vide si la personne annule.
#[tauri::command]
pub async fn choisir(fenetre: tauri::WebviewWindow, base: bool, depart: String) -> Reponse<String> {
    let dialogue = rfd::AsyncFileDialog::new().set_parent(&fenetre).set_directory(depart);
    let choix = if base {
        dialogue.set_title("Base DiameX").add_filter("Bases Access", &["accde", "accdb", "mdb"]).pick_file().await
    } else {
        dialogue.set_title("Dossier des scans").pick_folder().await
    };
    Ok(choix.map(|c| c.path().to_string_lossy().into_owned()).unwrap_or_default())
}

#[tauri::command]
pub async fn ouvrir(app: AppHandle, chemin: String) -> Reponse<()> {
    hors_interface(app, move |_| scans::ouvrir(&chemin).map(|_| ())).await
}

/// Lecture seule.
#[tauri::command]
pub async fn analyser(app: AppHandle, demande: Demande) -> Reponse<Apercu> {
    hors_interface(app, move |etat| rangement::analyser(&etat.moteur.hydria, &demande)).await
}

#[tauri::command]
pub async fn ranger(app: AppHandle, demande: Demande) -> Reponse<Bilan> {
    let sauvegardes: PathBuf = app.path().document_dir().map_err(|e| e.to_string())?.join("Sauvegardes DiameX");
    hors_interface(app, move |etat| {
        let _travail = etat.moteur.travail();
        let noter = |valeur: Value| *etat.etape.lock().unwrap_or_else(|e| e.into_inner()) = valeur;
        let bilan = rangement::executer(&etat.moteur.hydria, &demande, &sauvegardes, &|nature, details| noter(json!({"etape": nature, "details": details})));
        noter(Value::Null);
        bilan
    })
    .await
}

#[tauri::command]
pub fn avancement(etat: State<'_, Etat>) -> Value {
    etat.etape.lock().unwrap_or_else(|e| e.into_inner()).clone()
}
