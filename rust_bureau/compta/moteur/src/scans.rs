//! Envoi des justificatifs dans le scan cloud d'Hydria (`BaseDiameX.scan_importe`) et ouverture d'un document.

use std::collections::HashSet;
use std::ffi::OsStr;
use std::fs::File;
use std::io::BufReader;
use std::path::{Path, PathBuf};
use std::time::Duration;

use serde_json::{json, Value};

use crate::hydria::{Fichier, Hydria};
use crate::{chemins, tiff_pdf, Erreur, Resultat};

const LOT_STATUT: usize = 200;
const LOT_ENVOI: usize = 5;
const REPRISES: u64 = 2;
/// nginx refuse les requêtes de plus de 100 Mo.
const TAILLE_LOT_MAX: usize = 80 * 1024 * 1024;
const OUVRABLES: &[&str] = &[".pdf", ".tif", ".tiff", ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".doc", ".docx", ".xls", ".xlsx", ".csv", ".txt"];

/// Reçoit les étapes : type d'événement et détails, comme l'agent.
pub type Suivi<'a> = &'a (dyn Fn(&str, Value) + Sync);

pub struct Scan {
    pub id: i64,
    /// Contenu de DATA.Scan.
    pub valeur: String,
    pub fichier: PathBuf,
}

/// Réglages choisis dans la page d'import.
#[derive(Clone, Copy)]
pub struct Lots {
    pub taille: usize,
    pub reprises: u64,
}

impl Lots {
    pub fn lire(taille: &Value, reprises: &Value) -> Self {
        let entier = |v: &Value| v.as_u64().or_else(|| v.as_str()?.trim().parse().ok());
        Self { taille: entier(taille).map_or(LOT_ENVOI, |n| n.clamp(1, 20) as usize), reprises: entier(reprises).map_or(REPRISES, |n| n.min(5)) }
    }
}

fn est_tiff(chemin: &Path) -> bool {
    matches!(chemins::extension(chemin).as_str(), ".tif" | ".tiff")
}

fn nature(extension: &str) -> &'static str {
    match extension {
        ".pdf" => "application/pdf",
        ".jpg" | ".jpeg" => "image/jpeg",
        ".png" => "image/png",
        ".gif" => "image/gif",
        ".tif" | ".tiff" => "image/tiff",
        _ => "application/octet-stream",
    }
}

/// Identifiants dont le scan est déjà sur le serveur. Une panne est une erreur, jamais une liste vide.
pub fn presents(hydria: &Hydria, fichier_nom: &str, scans: &[Scan], suivi: Suivi) -> Resultat<HashSet<i64>> {
    let mut connus = HashSet::new();
    let lots = scans.len().div_ceil(LOT_STATUT).max(1);
    for (i, lot) in scans.chunks(LOT_STATUT).enumerate() {
        suivi("scan_check_existing", json!({"checked": (i * LOT_STATUT + lot.len()), "total_candidates": scans.len(), "batch_index": i + 1, "batch_count": lots}));
        let entrees: Vec<_> = lot.iter().map(|s| json!({"id_access": s.id, "scan_value": s.valeur, "local_extension": chemins::extension(&s.fichier)})).collect();
        let reponse = hydria.json("/comptabilite/api/imported-scans-status/", &json!({"fichier_nom": fichier_nom, "entries": entrees}), 60)?;
        let corps = reponse.json().filter(|c| c["success"] == true).ok_or_else(|| Erreur::Interne(format!("Contrôle des scans impossible (HTTP {})", reponse.code)))?;
        connus.extend(corps["existing_ids"].as_array().into_iter().flatten().filter_map(Value::as_i64));
    }
    Ok(connus)
}

/// Contenu à envoyer ; un TIFF devient un PDF lisible dans le navigateur.
fn preparer(scan: &Scan, champ: String) -> Resultat<(Fichier, bool)> {
    let extension = chemins::extension(&scan.fichier);
    if est_tiff(&scan.fichier) {
        let contenu = tiff_pdf::convertir(BufReader::new(File::open(&scan.fichier)?))?;
        return Ok((Fichier { champ, nom: format!("{}.pdf", scan.id), nature: "application/pdf".into(), contenu }, true));
    }
    let contenu = std::fs::read(&scan.fichier)?;
    let suffixe = if extension.is_empty() { ".bin" } else { &extension };
    Ok((Fichier { champ, nom: format!("{}{suffixe}", scan.id), nature: nature(&extension).into(), contenu }, false))
}

/// Envoie les scans absents du serveur. Un fichier illisible est signalé sans bloquer les autres.
pub fn envoyer(hydria: &Hydria, fichier_nom: &str, scans: Vec<Scan>, manquants: usize, lots: Lots, suivi: Suivi) -> Value {
    let termine = |succes: bool, envoyes: usize, total: usize, deja: usize, convertis: usize, erreurs: &[String]| {
        let erreurs = &erreurs[..erreurs.len().min(20)];
        suivi(
            "scan_done",
            json!({"success": succes, "uploaded": envoyes, "total_to_upload": total, "missing_files": manquants, "skipped_existing": deja,
                "converted": convertis, "errors_count": erreurs.len()}),
        );
        json!({"success": succes, "uploaded": envoyes, "missing_files": manquants, "skipped_existing": deja, "converted": convertis, "errors": erreurs})
    };
    suivi("scan_resolved", json!({"found_scans": scans.len(), "missing_files": manquants}));
    if scans.is_empty() {
        return termine(true, 0, 0, 0, 0, &[]);
    }
    let connus = match presents(hydria, fichier_nom, &scans, suivi) {
        Ok(connus) => connus,
        Err(e) => return termine(false, 0, scans.len(), 0, 0, &[e.to_string()]),
    };
    let candidats = scans.len();
    let a_envoyer: Vec<_> = scans.into_iter().filter(|s| !connus.contains(&s.id)).collect();
    let (total, deja) = (a_envoyer.len(), candidats - a_envoyer.len());
    suivi("scan_plan", json!({"total_candidates": candidats, "total_to_upload": total, "skipped_existing": deja, "missing_files": manquants}));

    let (mut envoyes, mut convertis, mut erreurs) = (0, 0, Vec::new());
    let nombre_lots = total.div_ceil(lots.taille);
    for (i, lot) in a_envoyer.chunks(lots.taille).enumerate() {
        let mut fichiers = Vec::new();
        let mut details = Vec::new();
        for (j, scan) in lot.iter().enumerate() {
            match preparer(scan, format!("scan_file_{}", i * lots.taille + j)) {
                Ok((fichier, converti)) => {
                    convertis += converti as usize;
                    details.push(json!({"field_name": fichier.champ, "id_access": scan.id, "scan_value": scan.valeur, "upload_name": fichier.nom,
                        "local_extension": chemins::extension(&scan.fichier)}));
                    fichiers.push(fichier);
                }
                Err(e) => erreurs.push(format!("Scan illisible, ignoré (ID {}) : {} - {e}", scan.id, scan.fichier.display())),
            }
        }
        // De gros TIFF peuvent dépasser la limite du serveur à cinq : l'envoi est alors coupé en morceaux.
        while !fichiers.is_empty() {
            let mut taille = 0;
            let coupe = fichiers.iter().take_while(|f| { taille += f.contenu.len(); taille <= TAILLE_LOT_MAX }).count().max(1);
            let reste = fichiers.split_off(coupe);
            let reste_details = details.split_off(coupe);
            let etape = |stage: &str, essai: u64, envoyes: usize, erreurs: usize, erreur: &str| {
                suivi(
                    "scan_upload_progress",
                    json!({"batch_index": i + 1, "batch_count": nombre_lots, "uploaded_so_far": envoyes, "total_to_upload": total,
                        "remaining": total.saturating_sub(envoyes), "converted": convertis, "errors_count": erreurs, "stage": stage,
                        "attempt": essai, "max_attempts": lots.reprises + 1, "error": erreur}),
                )
            };
            let champs = [("fichier_nom", fichier_nom.to_string()), ("scans_metadata", Value::Array(details).to_string())];
            for essai in 1..=lots.reprises + 1 {
                etape("uploading", essai, envoyes, erreurs.len(), "");
                let resultat = hydria.multipart("/comptabilite/api/upload-imported-scans/", &champs, &fichiers, 300).and_then(|r| {
                    r.json().filter(|_| r.code == 200).ok_or_else(|| Erreur::Interne(format!("HTTP {} pendant l'envoi des scans", r.code)))
                });
                match resultat {
                    Ok(corps) => {
                        envoyes += corps["uploaded"].as_u64().unwrap_or(0) as usize;
                        erreurs.extend(corps["errors"].as_array().into_iter().flatten().map(|e| e.as_str().map_or_else(|| e.to_string(), String::from)));
                        if corps["success"] != true && corps["errors"].as_array().is_none_or(Vec::is_empty) {
                            erreurs.push(corps["error"].as_str().unwrap_or("Envoi refusé par le serveur").to_string());
                        }
                        etape("uploaded", essai, envoyes, erreurs.len(), "");
                        break;
                    }
                    // Session expirée : recommencer ne servirait à rien.
                    Err(e @ Erreur::Refus(_)) => {
                        erreurs.push(e.to_string());
                        return termine(false, envoyes, total, deja, convertis, &erreurs);
                    }
                    Err(e) if essai <= lots.reprises => {
                        etape("retry", essai, envoyes, erreurs.len(), &e.to_string());
                        // Laisser le réseau revenir après une sortie de veille.
                        std::thread::sleep(Duration::from_secs((1 << essai).min(10)));
                    }
                    Err(e) => {
                        erreurs.push(e.to_string());
                        etape("error", essai, envoyes, erreurs.len(), &e.to_string());
                    }
                }
            }
            (fichiers, details) = (reste, reste_details);
        }
    }
    termine(erreurs.is_empty(), envoyes, total, deja, convertis, &erreurs)
}

/// Ouvre un justificatif avec le programme associé. Les programmes et scripts sont refusés.
pub fn ouvrir(chemin: &str) -> Resultat<PathBuf> {
    let fichier = chemins::normaliser(chemin);
    if fichier.as_os_str().is_empty() {
        return Err(Erreur::Demande("Chemin du fichier manquant".into()));
    }
    if !OUVRABLES.contains(&chemins::extension(&fichier).as_str()) {
        return Err(Erreur::Refus(format!("Type de fichier non autorisé : {}", chemins::nom(&fichier))));
    }
    if !fichier.is_file() {
        return Err(Erreur::Introuvable(format!("Fichier introuvable : {}", fichier.display())));
    }
    let cible = if est_tiff(&fichier) { pdf_provisoire(&fichier)? } else { fichier };
    lancer(cible.as_os_str())?;
    Ok(cible)
}

/// Ouvre un lien extérieur dans le navigateur ou la messagerie de Windows.
pub fn ouvrir_lien(lien: &str) -> Resultat<()> {
    if !["https://", "http://", "mailto:", "tel:"].iter().any(|p| lien.starts_with(p)) {
        return Err(Erreur::Refus(format!("Lien non autorisé : {lien}")));
    }
    lancer(OsStr::new(lien))
}

/// PDF gardé dans le dossier temporaire tant que le TIFF n'a pas changé.
fn pdf_provisoire(tiff: &Path) -> Resultat<PathBuf> {
    use std::hash::{DefaultHasher, Hash, Hasher};
    let dossier = std::env::temp_dir().join("hydria_compta_pdf");
    std::fs::create_dir_all(&dossier)?;
    // Deux bases peuvent avoir le même nom de scan : le chemin complet distingue les copies.
    let mut empreinte = DefaultHasher::new();
    tiff.hash(&mut empreinte);
    let nom = tiff.file_stem().map(|n| n.to_string_lossy().into_owned()).unwrap_or_default();
    let pdf = dossier.join(format!("{nom}.{:08x}.pdf", empreinte.finish() as u32));
    let date = |p: &Path| p.metadata().and_then(|m| m.modified()).ok();
    if date(&pdf).is_some_and(|d| date(tiff).is_some_and(|t| d >= t)) {
        return Ok(pdf);
    }
    std::fs::write(&pdf, tiff_pdf::convertir(BufReader::new(File::open(tiff)?))?)?;
    Ok(pdf)
}

#[cfg(windows)]
fn lancer(cible: &OsStr) -> Resultat<()> {
    use std::os::windows::ffi::OsStrExt;
    use windows_sys::Win32::UI::{Shell::ShellExecuteW, WindowsAndMessaging::SW_SHOWNORMAL};
    let large: Vec<u16> = cible.encode_wide().chain([0]).collect();
    let verbe: Vec<u16> = "open\0".encode_utf16().collect();
    // SAFETY : chaînes terminées par un zéro, vivantes pendant l'appel.
    let code = unsafe { ShellExecuteW(std::ptr::null_mut(), verbe.as_ptr(), large.as_ptr(), std::ptr::null(), std::ptr::null(), SW_SHOWNORMAL) } as isize;
    if code > 32 { Ok(()) } else { Err(Erreur::Interne(format!("Windows n'a pas pu ouvrir {} (code {code})", cible.to_string_lossy()))) }
}

#[cfg(not(windows))]
fn lancer(_: &OsStr) -> Resultat<()> {
    Err(Erreur::Interne("Ouverture prévue sous Windows seulement".into()))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn les_programmes_ne_s_ouvrent_pas() {
        for nom in ["C:/x.exe", "C:/x.bat", "C:/x.pdf.lnk", "C:/x"] {
            assert!(matches!(ouvrir(nom), Err(Erreur::Refus(_))), "{nom}");
        }
        assert!(matches!(ouvrir("C:/absent-hydria.pdf"), Err(Erreur::Introuvable(_))));
        assert!(matches!(ouvrir_lien("file:///C:/x.exe"), Err(Erreur::Refus(_))));
    }

    #[test]
    fn reglages_bornes() {
        let lots = Lots::lire(&json!("50"), &json!(null));
        assert_eq!((lots.taille, lots.reprises), (20, 2));
    }
}
