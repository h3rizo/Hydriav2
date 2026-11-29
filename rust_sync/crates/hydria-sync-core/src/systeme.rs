//! Petits services du systeme : espace disque libre.

use std::path::Path;

/// Octets libres sur le volume qui contient `dossier` (`None` si inconnu).
#[cfg(windows)]
pub fn espace_libre(dossier: &Path) -> Option<u64> {
    use std::os::windows::ffi::OsStrExt;
    let mut p = dossier.to_path_buf();
    while !p.exists() {
        p = p.parent()?.to_path_buf();
    }
    let chemin: Vec<u16> = p.as_os_str().encode_wide().chain(std::iter::once(0)).collect();
    let mut libre = 0u64;
    let ok = unsafe {
        windows_sys::Win32::Storage::FileSystem::GetDiskFreeSpaceExW(chemin.as_ptr(), &mut libre, std::ptr::null_mut(), std::ptr::null_mut())
    };
    (ok != 0).then_some(libre)
}

#[cfg(not(windows))]
pub fn espace_libre(_dossier: &Path) -> Option<u64> {
    None
}
