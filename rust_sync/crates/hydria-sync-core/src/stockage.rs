//! Fichiers de l'application : configuration, etat de synchronisation, preferences ; ecriture sure.
//!
//! Formats identiques a la version Kotlin (champs en camelCase) : la version Rust reprend la configuration et l'etat existants.

use std::collections::BTreeMap;
use std::fs::{self, File, OpenOptions};
use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::thread;
use std::time::Duration;

use serde::de::DeserializeOwned;
use serde::{Deserialize, Serialize};

use crate::modeles::FichierDto;

/// « Kind: message » : le type d'erreur suffit souvent a distinguer « acces refuse » de « fichier introuvable ».
pub fn decrire_io(e: &io::Error) -> String {
    format!("{:?}: {}", e.kind(), e)
}

fn vrai() -> bool {
    true
}

fn nouvel_identifiant() -> String {
    uuid::Uuid::new_v4().to_string()
}

fn pc() -> String {
    "PC".to_string()
}

/// Reglages du compte, stockes HORS du dossier synchronise (`%APPDATA%\\HydriaSync\\config.json`).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Config {
    pub base_url: String,
    pub root: String,
    pub username: String,
    #[serde(default = "nouvel_identifiant")]
    pub device_id: String,
    #[serde(default = "pc")]
    pub device_label: String,
    #[serde(default)]
    pub refresh_token: Option<String>,
    /// Organisation a utiliser (comptes superutilisateurs sans organisation propre).
    #[serde(default)]
    pub organisation: Option<String>,
    /// Propager au serveur les fichiers supprimes localement. Desactive par defaut (securite).
    #[serde(default)]
    pub propager_suppressions: bool,
    /// Dossiers verrouilles + retablissement automatique des fichiers deplaces ou supprimes. Active par defaut.
    #[serde(default = "vrai")]
    pub proteger_arborescence: bool,
}

impl Config {
    pub fn nouvelle(base_url: &str, root: &str, username: &str, device_label: &str) -> Self {
        Self {
            base_url: base_url.to_string(),
            root: root.to_string(),
            username: username.to_string(),
            device_id: nouvel_identifiant(),
            device_label: device_label.to_string(),
            refresh_token: None,
            organisation: None,
            propager_suppressions: false,
            proteger_arborescence: true,
        }
    }

    pub fn charger(dossier: &Path) -> Option<Config> {
        lire_json(&dossier.join("config.json")).ok().flatten()
    }

    pub fn enregistrer(&self, dossier: &Path) -> io::Result<()> {
        fs::create_dir_all(dossier)?;
        ecrire_json(&dossier.join("config.json"), self)
    }
}

/// Dossier de configuration : `HYDRIA_SYNC_DIR` (installation portable, essais), sinon `%APPDATA%\\HydriaSync`.
pub fn dossier_config_par_defaut() -> PathBuf {
    if let Ok(d) = std::env::var("HYDRIA_SYNC_DIR") {
        if !d.trim().is_empty() {
            return PathBuf::from(d);
        }
    }
    match std::env::var("APPDATA") {
        Ok(a) => PathBuf::from(a).join("HydriaSync"),
        Err(_) => dossier_personnel().join(".hydria-sync"),
    }
}

pub fn dossier_personnel() -> PathBuf {
    std::env::var("USERPROFILE").or_else(|_| std::env::var("HOME")).map(PathBuf::from).unwrap_or_else(|_| PathBuf::from("."))
}

/// Ce que l'on sait d'un fichier deja synchronise (par identifiant serveur).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct FichierSuivi {
    pub id: String,
    /// Chemin relatif au dossier racine, separateur '/'.
    pub rel_path: String,
    pub version: i64,
    pub sha256: String,
    pub taille: i64,
    pub mtime: i64,
    /// Supprime localement par l'utilisateur : on ne le retelecharge pas tant que le serveur n'a pas change.
    #[serde(default)]
    pub supprime_localement: bool,
    /// Conflit non resolu : le local a ete modifie ET le serveur aussi.
    #[serde(default)]
    pub conflit: bool,
    #[serde(default)]
    pub conflit_version_serveur: Option<i64>,
    #[serde(default)]
    pub conflit_sha_serveur: Option<String>,
    #[serde(default)]
    pub conflit_copie: Option<String>,
}

impl FichierSuivi {
    pub fn nouveau(id: &str, rel_path: &str, version: i64, sha256: &str, taille: i64, mtime: i64) -> Self {
        Self {
            id: id.to_string(),
            rel_path: rel_path.to_string(),
            version,
            sha256: sha256.to_string(),
            taille,
            mtime,
            supprime_localement: false,
            conflit: false,
            conflit_version_serveur: None,
            conflit_sha_serveur: None,
            conflit_copie: None,
        }
    }

    pub fn sans_conflit(mut self) -> Self {
        self.conflit = false;
        self.conflit_version_serveur = None;
        self.conflit_sha_serveur = None;
        self.conflit_copie = None;
        self
    }
}

/// Etat de synchronisation, stocke DANS le dossier racine (`.hydria-sync/state.json`).
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Etat {
    #[serde(default)]
    pub curseur: i64,
    #[serde(default)]
    pub fichiers: BTreeMap<String, FichierSuivi>,
    /// Nom de dossier attribue a chaque noeud (identifiant -> nom), fige des la premiere attribution.
    #[serde(default)]
    pub noms: BTreeMap<String, String>,
    /// Fichiers locaux refuses par le serveur : chemin -> sha256 refuse (on n'insiste pas tant qu'il ne change pas).
    #[serde(default)]
    pub refuses: BTreeMap<String, String>,
    /// Telechargements echoues a reprendre a la prochaine synchronisation.
    #[serde(default)]
    pub en_attente: BTreeMap<String, FichierDto>,
    /// Tous les dossiers de l'arborescence sont verrouilles.
    #[serde(default)]
    pub protection: bool,
}

pub const DOSSIER_ETAT: &str = ".hydria-sync";

/// D'ou vient l'etat charge.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum OrigineEtat {
    /// `state.json` lu normalement.
    Normal,
    /// Aucun etat : premiere synchronisation de ce dossier.
    Absent,
    /// `state.json` illisible ou manquant : repris de la copie de secours (message = explication).
    Secours(String),
    /// Aucun etat lisible : on repart de zero, en mode prudent (message = explication).
    Perdu(String),
}

impl Etat {
    pub fn fichier(racine: &Path) -> PathBuf {
        racine.join(DOSSIER_ETAT).join("state.json")
    }

    /// Lecture tolerante : `state.json`, sinon la copie de secours `state.json.bak`. Un fichier illisible est mis de cote
    /// (`state.json.illisible-<date>`), jamais supprime. Ne leve jamais d'erreur : l'application doit toujours demarrer.
    pub fn charger(racine: &Path) -> (Etat, OrigineEtat) {
        let principal = Etat::fichier(racine);
        let secours = avec_suffixe(&principal, ".bak");
        let probleme = match lire_json::<Etat>(&principal) {
            Ok(Some(etat)) => return (etat, OrigineEtat::Normal),
            Ok(None) => None,
            Err(e) => {
                let mis_de_cote = avec_suffixe(&principal, &format!(".illisible-{}", horodatage()));
                let _ = fs::rename(&principal, &mis_de_cote);
                Some(format!("state.json illisible ({e}), mis de côté sous {}", nom(&mis_de_cote)))
            }
        };
        match lire_json::<Etat>(&secours) {
            Ok(Some(etat)) => {
                let raison = probleme.unwrap_or_else(|| "state.json absent".to_string());
                (etat, OrigineEtat::Secours(format!("{raison} : état repris de la copie de secours")))
            }
            _ => match probleme {
                None => (Etat::default(), OrigineEtat::Absent),
                Some(p) => (Etat::default(), OrigineEtat::Perdu(format!("{p} ; aucune copie de secours lisible"))),
            },
        }
    }

    /// Lecture simple (resolution des conflits depuis la fenetre) : etat vide si rien n'est lisible.
    pub fn lire(racine: &Path) -> Etat {
        Etat::charger(racine).0
    }

    pub fn enregistrer(&self, racine: &Path) -> io::Result<()> {
        let dossier = racine.join(DOSSIER_ETAT);
        fs::create_dir_all(&dossier)?;
        ecrire_json(&Etat::fichier(racine), self)
    }
}

/// Reglages propres a la fenetre (`preferences.json` a cote de `config.json`). `None` = pas encore choisi.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Preferences {
    #[serde(default)]
    pub sombre: Option<bool>,
    #[serde(default)]
    pub demarrage_windows: Option<bool>,
    /// Intervalle de la synchronisation automatique, en minutes (defaut 1).
    #[serde(default)]
    pub intervalle_minutes: Option<u32>,
    /// Synchronisation en pause jusqu'a cette date (millisecondes depuis 1970), `None` = active.
    #[serde(default)]
    pub pause_jusqua: Option<i64>,
}

impl Preferences {
    /// Fichier absent ou illisible : reglages par defaut (une preference abimee ne doit jamais empecher de demarrer).
    pub fn charger(dossier: &Path) -> Preferences {
        lire_json(&dossier.join("preferences.json")).ok().flatten().unwrap_or_default()
    }

    pub fn enregistrer(&self, dossier: &Path) -> io::Result<()> {
        fs::create_dir_all(dossier)?;
        ecrire_json(&dossier.join("preferences.json"), self)
    }
}

// ---------------------------------------------------------------------------------------------------------------
// Lecture / ecriture
// ---------------------------------------------------------------------------------------------------------------

fn horodatage() -> String {
    chrono::Local::now().format("%Y%m%d-%H%M%S").to_string()
}

fn nom(p: &Path) -> String {
    p.file_name().map(|n| n.to_string_lossy().into_owned()).unwrap_or_default()
}

pub fn avec_suffixe(p: &Path, suffixe: &str) -> PathBuf {
    let mut s = p.as_os_str().to_owned();
    s.push(suffixe);
    PathBuf::from(s)
}

/// `Ok(None)` : fichier absent ; `Err` : present mais illisible (JSON tronque, droits...).
pub fn lire_json<T: DeserializeOwned>(p: &Path) -> Result<Option<T>, String> {
    match fs::read(p) {
        Ok(octets) => {
            let octets = octets.strip_prefix(b"\xEF\xBB\xBF").unwrap_or(&octets);
            serde_json::from_slice(octets).map(Some).map_err(|e| e.to_string())
        }
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(e) => Err(decrire_io(&e)),
    }
}

pub fn ecrire_json<T: Serialize>(cible: &Path, valeur: &T) -> io::Result<()> {
    let texte = serde_json::to_vec_pretty(valeur).map_err(io::Error::other)?;
    ecriture_sure(cible, &texte)
}

fn renommer_avec_essais(de: &Path, vers: &Path, essais: u32) -> io::Result<()> {
    let mut derniere = None;
    for essai in 1..=essais {
        match fs::rename(de, vers) {
            Ok(()) => return Ok(()),
            Err(e) => {
                derniere = Some(e);
                if essai < essais {
                    thread::sleep(Duration::from_millis(100 * u64::from(essai)));
                }
            }
        }
    }
    Err(derniere.unwrap_or_else(|| io::Error::other("renommage impossible")))
}

/// Ecriture qui survit a un arret brutal du PC :
/// 1. contenu ecrit dans `<cible>.tmp` puis VIDE SUR LE DISQUE (`sync_all`) ;
/// 2. l'ancienne version devient `<cible>.bak` (copie de secours) ;
/// 3. `<cible>.tmp` est renomme en `<cible>`.
///
/// A tout instant il existe une version complete : `<cible>` ou, entre 2 et 3, `<cible>.bak` (que `Etat::charger` sait relire).
/// Sous Windows, un antivirus peut bloquer un renommage quelques instants : on reessaie, puis on copie (la copie de secours
/// existe deja). Contrairement a la version Kotlin, on n'ecrit jamais directement par-dessus le seul exemplaire.
pub fn ecriture_sure(cible: &Path, contenu: &[u8]) -> io::Result<()> {
    let temporaire = avec_suffixe(cible, ".tmp");
    let secours = avec_suffixe(cible, ".bak");
    {
        let mut f = OpenOptions::new().create(true).write(true).truncate(true).open(&temporaire)?;
        f.write_all(contenu)?;
        f.sync_all()?;
    }
    let mut secours_ok = !cible.exists();
    if cible.exists() {
        // copie (et non renommage) : `cible` reste en place si la suite echoue
        match fs::copy(cible, &secours) {
            Ok(_) => {
                if let Ok(f) = File::open(&secours) {
                    let _ = f.sync_all();
                }
                secours_ok = true;
            }
            Err(_) => secours_ok = false,
        }
    }
    match renommer_avec_essais(&temporaire, cible, 5) {
        Ok(()) => Ok(()),
        Err(e) if secours_ok => {
            fs::copy(&temporaire, cible).map_err(|e2| {
                io::Error::other(format!(
                    "impossible d'enregistrer {} : {} (renommage : {})",
                    nom(cible),
                    decrire_io(&e2),
                    decrire_io(&e)
                ))
            })?;
            if let Ok(f) = OpenOptions::new().write(true).open(cible) {
                let _ = f.sync_all();
            }
            let _ = fs::remove_file(&temporaire);
            Ok(())
        }
        Err(e) => Err(io::Error::other(format!("impossible d'enregistrer {} : {}", nom(cible), decrire_io(&e)))),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn dossier_test(nom: &str) -> PathBuf {
        let d = std::env::temp_dir().join(format!("hydria-sync-test-{nom}-{}", uuid::Uuid::new_v4()));
        fs::create_dir_all(&d).unwrap();
        d
    }

    #[test]
    fn lit_la_configuration_de_la_version_kotlin() {
        let json = r#"{
            "baseUrl": "https://www.hydria.mg", "root": "C:\\Users\\moi\\Hydria", "username": "admin",
            "deviceId": "a87f67fb", "deviceLabel": "PC", "refreshToken": "R1", "organisation": null,
            "propagerSuppressions": false, "champInconnu": 3 }"#;
        let c: Config = serde_json::from_str(json).unwrap();
        assert_eq!(c.username, "admin");
        assert_eq!(c.refresh_token.as_deref(), Some("R1"));
        assert!(c.proteger_arborescence, "absent = active par defaut");
    }

    #[test]
    fn lit_l_etat_de_la_version_kotlin() {
        let json = r#"{"curseur": 2439, "fichiers": {"f1": {"id": "f1", "relPath": "Territoire/A/x.pdf", "version": 2,
            "sha256": "ab", "taille": 3, "mtime": 1700000000000, "supprimeLocalement": false, "conflit": false,
            "conflitVersionServeur": null, "conflitShaServeur": null, "conflitCopie": null}},
            "noms": {"r1": "Analamanga"}, "refuses": {}, "enAttente": {"f2": {"id": "f2", "nom": "a.pdf", "organisation": "o",
            "portee": "entite", "entity_type": "ouvrage", "entity_id": "o1", "domaine": null, "categorie": "c", "sha256": "cd",
            "taille": 1, "version": 1, "statut": "complet", "deleted_at": null, "telechargement": "/api/fichiers/f2/telechargement"}},
            "protection": true}"#;
        let e: Etat = serde_json::from_str(json).unwrap();
        assert_eq!(e.curseur, 2439);
        assert_eq!(e.fichiers["f1"].rel_path, "Territoire/A/x.pdf");
        assert_eq!(e.en_attente["f2"].entity_id.as_deref(), Some("o1"));
        assert!(e.protection);
        // et l'ecriture garde les noms de champs attendus par la version Kotlin
        let texte = serde_json::to_string(&e).unwrap();
        assert!(texte.contains("\"relPath\"") && texte.contains("\"enAttente\"") && texte.contains("\"entity_type\""));
    }

    #[test]
    fn etat_tronque_repris_de_la_copie_de_secours() {
        let racine = dossier_test("secours");
        let mut etat = Etat { curseur: 7, ..Etat::default() };
        etat.enregistrer(&racine).unwrap();
        etat.curseur = 8;
        etat.enregistrer(&racine).unwrap(); // .bak = curseur 7
        // arret brutal : state.json coupe au milieu
        let principal = Etat::fichier(&racine);
        let texte = fs::read(&principal).unwrap();
        fs::write(&principal, &texte[..texte.len() / 2]).unwrap();
        let (lu, origine) = Etat::charger(&racine);
        assert_eq!(lu.curseur, 7);
        assert!(matches!(origine, OrigineEtat::Secours(_)), "{origine:?}");
        let mis_de_cote = fs::read_dir(racine.join(DOSSIER_ETAT)).unwrap().filter_map(|e| e.ok())
            .any(|e| e.file_name().to_string_lossy().starts_with("state.json.illisible-"));
        assert!(mis_de_cote, "le fichier abime est garde");
        fs::remove_dir_all(&racine).ok();
    }

    #[test]
    fn etat_illisible_sans_secours_repart_de_zero_sans_planter() {
        let racine = dossier_test("perdu");
        fs::create_dir_all(racine.join(DOSSIER_ETAT)).unwrap();
        fs::write(Etat::fichier(&racine), b"{\"curseur\": 12, \"noms\": {\"a\": \"b").unwrap();
        let (lu, origine) = Etat::charger(&racine);
        assert_eq!(lu, Etat::default());
        assert!(matches!(origine, OrigineEtat::Perdu(_)));
        fs::remove_dir_all(&racine).ok();
    }

    #[test]
    fn etat_absent_entre_les_deux_renommages_repris_du_secours() {
        let racine = dossier_test("entre");
        let etat = Etat { curseur: 3, ..Etat::default() };
        etat.enregistrer(&racine).unwrap();
        etat.enregistrer(&racine).unwrap();
        fs::remove_file(Etat::fichier(&racine)).unwrap();
        let (lu, origine) = Etat::charger(&racine);
        assert_eq!(lu.curseur, 3);
        assert!(matches!(origine, OrigineEtat::Secours(_)));
        fs::remove_dir_all(&racine).ok();
    }

    #[test]
    fn premiere_fois_absent() {
        let racine = dossier_test("absent");
        assert_eq!(Etat::charger(&racine).1, OrigineEtat::Absent);
        fs::remove_dir_all(&racine).ok();
    }

    /// `HYDRIA_ETAT_REEL=<dossier synchronise> cargo test -p hydria-sync-core etat_reel -- --ignored --nocapture` : lecture seule.
    #[test]
    #[ignore]
    fn etat_reel_lisible() {
        let racine = PathBuf::from(std::env::var("HYDRIA_ETAT_REEL").expect("HYDRIA_ETAT_REEL"));
        let texte = fs::read(Etat::fichier(&racine)).unwrap();
        let etat: Etat = serde_json::from_slice(&texte).expect("etat lisible");
        let conflits = etat.fichiers.values().filter(|f| f.conflit).count();
        println!("curseur {} | fichiers {} | noms {} | conflits {} | protection {}", etat.curseur, etat.fichiers.len(), etat.noms.len(), conflits, etat.protection);
    }

    #[test]
    fn preferences_abimees_donnent_les_reglages_par_defaut() {
        let d = dossier_test("prefs");
        fs::write(d.join("preferences.json"), b"{pas du json").unwrap();
        assert_eq!(Preferences::charger(&d), Preferences::default());
        fs::remove_dir_all(&d).ok();
    }
}
