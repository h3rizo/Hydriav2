//! Chemins Windows reçus des pages : même nettoyage que l'agent Python.

use std::path::{Component, Path, PathBuf};

/// Espaces insécables remplacés, séparateurs et « .. » résolus (équivalent de `os.path.normpath`).
pub fn normaliser(chemin: &str) -> PathBuf {
    let texte = chemin.replace('\u{a0}', " ").trim().replace('/', "\\");
    let mut propre = PathBuf::new();
    for morceau in Path::new(&texte).components() {
        match morceau {
            Component::CurDir => {}
            Component::ParentDir if propre.file_name().is_some() => {
                propre.pop();
            }
            autre => propre.push(autre),
        }
    }
    propre
}

pub fn extension(chemin: &Path) -> String {
    chemin.extension().map(|e| format!(".{}", e.to_string_lossy().to_lowercase())).unwrap_or_default()
}

pub fn nom(chemin: &Path) -> String {
    chemin.file_name().map(|n| n.to_string_lossy().into_owned()).unwrap_or_default()
}

/// Fichier désigné par `DATA.Scan` : relatif au dossier de la base, ou absolu.
pub fn scan(base: &Path, valeur: &str) -> Option<PathBuf> {
    let propre = valeur.trim().trim_matches('#');
    if propre.is_empty() {
        return None;
    }
    let absolu = propre.get(1..3).is_some_and(|s| s == ":\\" || s == ":/") || propre.starts_with("\\\\") || propre.starts_with('/');
    if absolu {
        return Some(normaliser(propre));
    }
    let relatif = propre.strip_prefix("./").or_else(|| propre.strip_prefix(".\\")).unwrap_or_else(|| propre.trim_start_matches('.'));
    let dossier = base.parent().unwrap_or(Path::new(""));
    Some(normaliser(&dossier.join(relatif.trim_start_matches(['\\', '/'])).to_string_lossy()))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn scan_relatif_absolu_ou_vide() {
        let base = Path::new(r"G:\SKJ\03 COMPTA\DiameX.accde");
        let attendu = PathBuf::from(r"G:\SKJ\03 COMPTA\A.Scan\2026-9\A.2026-9.1.tiff");
        assert_eq!(scan(base, r".\A.Scan\2026-9\A.2026-9.1.tiff##"), Some(attendu.clone()));
        assert_eq!(scan(base, "./A.Scan/2026-9/A.2026-9.1.tiff"), Some(attendu.clone()));
        assert_eq!(scan(base, r"#G:\SKJ\03 COMPTA\A.Scan\2026-9\A.2026-9.1.tiff#"), Some(attendu));
        assert_eq!(scan(base, " ## "), None);
    }

    #[test]
    fn normalise_comme_python() {
        assert_eq!(normaliser("G:/a\u{a0}b/./c/../d.pdf"), PathBuf::from(r"G:\a b\d.pdf"));
        assert_eq!(extension(Path::new("X.TIFF")), ".tiff");
    }
}
