//! Services de Windows : demarrage avec la session, theme, boite de message ; journal sur disque.

use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::Mutex;

pub const ARGUMENT_REDUIT: &str = "--minimise";
/// Meme nom de valeur que la version Kotlin : l'installation Rust remplace l'entree de l'ancienne application.
const NOM_RUN: &str = "HydriaSync";
const CLE_RUN: &str = r"Software\Microsoft\Windows\CurrentVersion\Run";

#[cfg(windows)]
pub fn activer_demarrage(exe: &Path) -> Result<(), String> {
    use winreg::enums::HKEY_CURRENT_USER;
    let (cle, _) = winreg::RegKey::predef(HKEY_CURRENT_USER).create_subkey(CLE_RUN).map_err(|e| e.to_string())?;
    // chemin entre guillemets (il contient souvent des espaces), puis l'option de demarrage reduit
    cle.set_value(NOM_RUN, &format!("\"{}\" {ARGUMENT_REDUIT}", exe.display())).map_err(|e| e.to_string())
}

#[cfg(windows)]
pub fn desactiver_demarrage() -> Result<(), String> {
    use winreg::enums::{HKEY_CURRENT_USER, KEY_SET_VALUE};
    let cle = winreg::RegKey::predef(HKEY_CURRENT_USER).open_subkey_with_flags(CLE_RUN, KEY_SET_VALUE).map_err(|e| e.to_string())?;
    match cle.delete_value(NOM_RUN) {
        Ok(()) => Ok(()),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(()),
        Err(e) => Err(e.to_string()),
    }
}

/// Mode sombre choisi dans les parametres de Windows (`AppsUseLightTheme = 0`). Toute difficulte : clair.
#[cfg(windows)]
pub fn theme_sombre() -> bool {
    use winreg::enums::HKEY_CURRENT_USER;
    winreg::RegKey::predef(HKEY_CURRENT_USER)
        .open_subkey(r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize")
        .and_then(|k| k.get_value::<u32, _>("AppsUseLightTheme"))
        .map(|v| v == 0)
        .unwrap_or(false)
}

#[cfg(windows)]
pub fn message(titre: &str, texte: &str) {
    use windows_sys::Win32::UI::WindowsAndMessaging::{MessageBoxW, MB_ICONINFORMATION, MB_OK};
    let large = |s: &str| s.encode_utf16().chain(std::iter::once(0)).collect::<Vec<u16>>();
    let (t, m) = (large(titre), large(texte));
    unsafe { MessageBoxW(std::ptr::null_mut(), m.as_ptr(), t.as_ptr(), MB_OK | MB_ICONINFORMATION) };
}

/// OK / Annuler ; `true` seulement si OK (Annuler, Echap et fermeture donnent `false`).
#[cfg(windows)]
pub fn confirmer(titre: &str, texte: &str) -> bool {
    use windows_sys::Win32::UI::WindowsAndMessaging::{MessageBoxW, IDOK, MB_DEFBUTTON2, MB_ICONWARNING, MB_OKCANCEL, MB_SETFOREGROUND, MB_TASKMODAL, MB_TOPMOST};
    let large = |s: &str| s.encode_utf16().chain(std::iter::once(0)).collect::<Vec<u16>>();
    let (t, m) = (large(titre), large(texte));
    // bouton par defaut : Annuler (un appui sur Entree par megarde ne valide rien)
    let r = unsafe { MessageBoxW(std::ptr::null_mut(), m.as_ptr(), t.as_ptr(), MB_OKCANCEL | MB_ICONWARNING | MB_DEFBUTTON2 | MB_TASKMODAL | MB_SETFOREGROUND | MB_TOPMOST) };
    r == IDOK
}

#[cfg(not(windows))]
pub fn confirmer(_titre: &str, _texte: &str) -> bool {
    false
}

#[cfg(not(windows))]
pub fn activer_demarrage(_exe: &Path) -> Result<(), String> {
    Err("indisponible".into())
}
#[cfg(not(windows))]
pub fn desactiver_demarrage() -> Result<(), String> {
    Ok(())
}
#[cfg(not(windows))]
pub fn theme_sombre() -> bool {
    false
}
#[cfg(not(windows))]
pub fn message(_titre: &str, texte: &str) {
    eprintln!("{texte}");
}

// ---------------------------------------------------------------------------------------------------------------
// Journal sur disque (sync.log), jamais de mot de passe ni de jeton. Au-dela de 1 Mo : sync.log.1 (un niveau).
// ---------------------------------------------------------------------------------------------------------------

static JOURNAL: Mutex<Option<PathBuf>> = Mutex::new(None);
const TAILLE_MAX: u64 = 1_000_000;

pub fn initialiser_journal(dossier: &Path) {
    let _ = fs::create_dir_all(dossier);
    let cible = dossier.join("sync.log");
    if fs::metadata(&cible).map(|m| m.len() > TAILLE_MAX).unwrap_or(false) {
        let _ = fs::rename(&cible, dossier.join("sync.log.1"));
    }
    *JOURNAL.lock().unwrap_or_else(|e| e.into_inner()) = Some(cible);
}

pub fn chemin_journal() -> Option<PathBuf> {
    JOURNAL.lock().unwrap_or_else(|e| e.into_inner()).clone()
}

pub fn journaliser(ligne: &str) {
    let garde = JOURNAL.lock().unwrap_or_else(|e| e.into_inner());
    let cible = garde.clone().unwrap_or_else(|| std::env::temp_dir().join("hydria-sync.log"));
    if let Ok(mut f) = OpenOptions::new().create(true).append(true).open(&cible) {
        let _ = writeln!(f, "{}  {ligne}", chrono::Local::now().format("%Y-%m-%d %H:%M:%S"));
    }
}

/// Trace aussi les plantages (pas de console : sans cela, rien ne dirait pourquoi la fenetre a disparu).
pub fn installer_trace_des_plantages() {
    let precedent = std::panic::take_hook();
    std::panic::set_hook(Box::new(move |info| {
        journaliser(&format!("[ERREUR] plantage : {info}"));
        precedent(info);
    }));
}
