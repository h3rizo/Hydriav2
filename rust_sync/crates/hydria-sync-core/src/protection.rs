//! Verrou des dossiers de l'arborescence Hydria (NTFS) : sur chaque dossier gere, un REFUS pour l'utilisateur des droits
//! « Supprimer » ET « Supprimer les sous-dossiers et fichiers » (sans heritage). Windows refuse alors de supprimer, renommer ou
//! deplacer ce dossier. Les fichiers ne sont volontairement pas verrouilles (Word et Excel enregistrent par renommage).
//!
//! Meme entree que la version Kotlin (`AclFileAttributeView`) : un dossier verrouille par l'une est reconnu par l'autre.
//! Meilleur effort : hors NTFS ou sans droit, les fonctions renvoient `false` sans erreur.

use std::path::Path;

#[cfg(windows)]
mod imp {
    use std::os::windows::ffi::OsStrExt;
    use std::path::Path;
    use std::ptr::{null, null_mut};
    use std::sync::OnceLock;

    use windows_sys::Win32::Foundation::{CloseHandle, LocalFree, ERROR_SUCCESS, HANDLE};
    use windows_sys::Win32::Security::Authorization::{
        GetNamedSecurityInfoW, SetEntriesInAclW, SetNamedSecurityInfoW, DENY_ACCESS, EXPLICIT_ACCESS_W, NO_MULTIPLE_TRUSTEE,
        SE_FILE_OBJECT, TRUSTEE_IS_SID, TRUSTEE_IS_USER, TRUSTEE_W,
    };
    use windows_sys::Win32::Security::{
        CopySid, DeleteAce, EqualSid, GetAce, GetLengthSid, GetTokenInformation, TokenUser, ACCESS_DENIED_ACE, ACE_HEADER, ACL,
        DACL_SECURITY_INFORMATION, NO_INHERITANCE, PSECURITY_DESCRIPTOR, PSID, TOKEN_QUERY, TOKEN_USER,
    };
    use windows_sys::Win32::Storage::FileSystem::{DELETE, FILE_DELETE_CHILD};
    use windows_sys::Win32::System::Threading::{GetCurrentProcess, OpenProcessToken};

    const ACCESS_DENIED_ACE_TYPE: u8 = 1;
    const DROITS: u32 = DELETE | FILE_DELETE_CHILD;

    fn large(p: &Path) -> Vec<u16> {
        p.as_os_str().encode_wide().chain(std::iter::once(0)).collect()
    }

    /// SID de l'utilisateur courant (copie stable, lue une fois).
    fn moi() -> Option<&'static [u8]> {
        static SID: OnceLock<Option<Vec<u8>>> = OnceLock::new();
        SID.get_or_init(|| unsafe {
            let mut jeton: HANDLE = null_mut();
            if OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &mut jeton) == 0 {
                return None;
            }
            let mut taille = 0u32;
            GetTokenInformation(jeton, TokenUser, null_mut(), 0, &mut taille);
            let mut tampon = vec![0u8; taille as usize];
            let ok = GetTokenInformation(jeton, TokenUser, tampon.as_mut_ptr().cast(), taille, &mut taille);
            CloseHandle(jeton);
            if ok == 0 {
                return None;
            }
            let utilisateur = &*(tampon.as_ptr() as *const TOKEN_USER);
            let sid = utilisateur.User.Sid;
            let longueur = GetLengthSid(sid);
            let mut copie = vec![0u8; longueur as usize];
            if CopySid(longueur, copie.as_mut_ptr().cast(), sid) == 0 {
                return None;
            }
            Some(copie)
        })
        .as_deref()
    }

    struct Descripteur {
        sd: PSECURITY_DESCRIPTOR,
        dacl: *mut ACL,
    }

    impl Drop for Descripteur {
        fn drop(&mut self) {
            if !self.sd.is_null() {
                unsafe { LocalFree(self.sd as _) };
            }
        }
    }

    fn lire(p: &Path) -> Option<Descripteur> {
        let chemin = large(p);
        let mut dacl: *mut ACL = null_mut();
        let mut sd: PSECURITY_DESCRIPTOR = null_mut();
        let r = unsafe {
            GetNamedSecurityInfoW(chemin.as_ptr(), SE_FILE_OBJECT, DACL_SECURITY_INFORMATION, null_mut(), null_mut(), &mut dacl, null_mut(), &mut sd)
        };
        (r == ERROR_SUCCESS && !dacl.is_null()).then_some(Descripteur { sd, dacl })
    }

    /// Index des entrees « refus Supprimer + Supprimer les enfants, sans heritage » pour `sid`.
    fn nos_entrees(dacl: *mut ACL, sid: &[u8]) -> Vec<u32> {
        let mut trouves = Vec::new();
        let nombre = unsafe { (*dacl).AceCount } as u32;
        for i in 0..nombre {
            let mut ace: *mut core::ffi::c_void = null_mut();
            if unsafe { GetAce(dacl, i, &mut ace) } == 0 || ace.is_null() {
                continue;
            }
            let entete = unsafe { &*(ace as *const ACE_HEADER) };
            if entete.AceType != ACCESS_DENIED_ACE_TYPE || entete.AceFlags != 0 {
                continue;
            }
            let refus = unsafe { &*(ace as *const ACCESS_DENIED_ACE) };
            if refus.Mask != DROITS {
                continue;
            }
            let sid_ace = unsafe { (ace as *const u8).add(8) } as PSID;
            if unsafe { EqualSid(sid_ace, sid.as_ptr() as PSID) } != 0 {
                trouves.push(i);
            }
        }
        trouves
    }

    fn appliquer(p: &Path, dacl: *mut ACL) -> bool {
        let chemin = large(p);
        let r = unsafe { SetNamedSecurityInfoW(chemin.as_ptr(), SE_FILE_OBJECT, DACL_SECURITY_INFORMATION, null_mut(), null_mut(), dacl, null()) };
        r == ERROR_SUCCESS
    }

    pub fn disponible(p: &Path) -> bool {
        p.is_dir() && moi().is_some() && lire(p).is_some()
    }

    pub fn est_verrouille(p: &Path) -> bool {
        match (moi(), lire(p)) {
            (Some(sid), Some(d)) => !nos_entrees(d.dacl, sid).is_empty(),
            _ => false,
        }
    }

    pub fn verrouiller(p: &Path) -> bool {
        if !p.is_dir() {
            return false;
        }
        let (Some(sid), Some(d)) = (moi(), lire(p)) else { return false };
        if !nos_entrees(d.dacl, sid).is_empty() {
            return true;
        }
        let mut sid_copie = sid.to_vec();
        let acces = EXPLICIT_ACCESS_W {
            grfAccessPermissions: DROITS,
            grfAccessMode: DENY_ACCESS,
            grfInheritance: NO_INHERITANCE,
            Trustee: TRUSTEE_W {
                pMultipleTrustee: null_mut(),
                MultipleTrusteeOperation: NO_MULTIPLE_TRUSTEE,
                TrusteeForm: TRUSTEE_IS_SID,
                TrusteeType: TRUSTEE_IS_USER,
                ptstrName: sid_copie.as_mut_ptr().cast(),
            },
        };
        let mut nouvelle: *mut ACL = null_mut();
        // SetEntriesInAcl range les refus explicites avant les autorisations (ordre canonique).
        if unsafe { SetEntriesInAclW(1, &acces, d.dacl, &mut nouvelle) } != ERROR_SUCCESS || nouvelle.is_null() {
            return false;
        }
        let ok = appliquer(p, nouvelle);
        unsafe { LocalFree(nouvelle as _) };
        ok
    }

    pub fn deverrouiller(p: &Path) -> bool {
        let (Some(sid), Some(d)) = (moi(), lire(p)) else { return false };
        let entrees = nos_entrees(d.dacl, sid);
        if entrees.is_empty() {
            return false;
        }
        for &i in entrees.iter().rev() {
            unsafe { DeleteAce(d.dacl, i) };
        }
        appliquer(p, d.dacl)
    }
}

#[cfg(not(windows))]
mod imp {
    use std::path::Path;
    pub fn disponible(_: &Path) -> bool {
        false
    }
    pub fn est_verrouille(_: &Path) -> bool {
        false
    }
    pub fn verrouiller(_: &Path) -> bool {
        false
    }
    pub fn deverrouiller(_: &Path) -> bool {
        false
    }
}

/// Le dossier est sur un systeme de fichiers qui gere les permissions NTFS.
pub fn disponible(dossier: &Path) -> bool {
    imp::disponible(dossier)
}

pub fn est_verrouille(dossier: &Path) -> bool {
    imp::est_verrouille(dossier)
}

/// Pose le verrou (sans effet s'il y est deja). `true` si le dossier est verrouille a la sortie.
pub fn verrouiller(dossier: &Path) -> bool {
    imp::verrouiller(dossier)
}

/// Leve le verrou. `true` si on en a retire un.
pub fn deverrouiller(dossier: &Path) -> bool {
    imp::deverrouiller(dossier)
}

/// Leve le verrou de tous les dossiers sous `racine` (desactivation, deconnexion, desinstallation).
pub fn lever_tout(racine: &Path) -> usize {
    if !racine.is_dir() {
        return 0;
    }
    walkdir::WalkDir::new(racine)
        .into_iter()
        .filter_map(Result::ok)
        .filter(|e| e.file_type().is_dir())
        .filter(|e| deverrouiller(e.path()))
        .count()
}

/// Execute `bloc` avec le verrou de `dossier` leve, puis le retablit s'il existe encore.
pub fn sans_verrou<T>(dossier: &Path, bloc: impl FnOnce() -> T) -> T {
    let etait = deverrouiller(dossier);
    let r = bloc();
    if etait && dossier.is_dir() {
        verrouiller(dossier);
    }
    r
}

#[cfg(all(test, windows))]
mod tests {
    use super::*;
    use std::fs;

    /// Dans le profil (pas %TEMP%) : les droits herites y sont ceux d'un vrai dossier Hydria.
    fn dossier_profil(nom: &str) -> std::path::PathBuf {
        let d = crate::stockage::dossier_personnel().join(format!(".hydria-sync-test-{nom}-{}", uuid::Uuid::new_v4()));
        fs::create_dir_all(&d).unwrap();
        d
    }

    #[test]
    fn un_dossier_verrouille_ne_peut_plus_etre_supprime_ni_renomme_mais_reste_modifiable() {
        let racine = dossier_profil("verrou");
        let d = racine.join("Ouvrage A");
        fs::create_dir_all(&d).unwrap();
        assert!(disponible(&d));
        // comme le moteur : le parent est verrouille aussi (sinon son « Supprimer les enfants » herite suffit a renommer)
        assert!(verrouiller(&racine));
        assert!(verrouiller(&d));
        assert!(est_verrouille(&d));
        assert!(verrouiller(&d), "idempotent");
        // un fichier peut toujours etre cree, modifie et remplace par renommage (comme Word)
        fs::write(d.join("a.txt"), b"1").unwrap();
        fs::write(d.join("a.tmp"), b"2").unwrap();
        fs::rename(d.join("a.tmp"), d.join("a.txt")).unwrap();
        // mais le dossier lui-meme ne peut plus etre renomme ni supprime
        assert!(fs::rename(&d, racine.join("Autre nom")).is_err());
        fs::remove_file(d.join("a.txt")).unwrap();
        assert!(fs::remove_dir(&d).is_err());
        assert!(deverrouiller(&d));
        assert!(deverrouiller(&racine));
        assert!(!est_verrouille(&d));
        fs::remove_dir(&d).unwrap();
        fs::remove_dir_all(&racine).unwrap();
    }

    #[test]
    fn lever_tout_rend_toute_l_arborescence() {
        let racine = dossier_profil("lever");
        let a = racine.join("A");
        let b = a.join("B");
        fs::create_dir_all(&b).unwrap();
        verrouiller(&a);
        verrouiller(&b);
        assert_eq!(lever_tout(&racine), 2);
        fs::remove_dir_all(&racine).unwrap();
    }
}
