//! Synchronisation bidirectionnelle entre le dossier du PC et le serveur. Portage de `SyncEngine.kt`, memes regles :
//!
//! - un fichier modifie des deux cotes n'est JAMAIS ecrase : la version locale est conservee et celle du serveur est
//!   enregistree a cote (« nom (conflit serveur vN).ext ») ;
//! - un fichier supprime sur le serveur est deplace dans `.hydria-sync/corbeille`, jamais detruit ;
//! - une suppression locale n'est pas propagee au serveur (sauf `propager_suppressions`) ;
//! - tout telechargement est verifie par SHA-256 avant d'etre place.
//!
//! Ajouts : un fichier deja present et identique a celui du serveur est adopte (pas de retelechargement) ; si l'etat a ete
//! perdu, la synchronisation se fait en mode prudent (rien n'est envoye comme nouveau fichier tant que l'etat n'est pas reconstruit).

use std::collections::{HashMap, HashSet};
use std::fs;
use std::io::{self, Read};
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use serde::Serialize;
use sha2::{Digest, Sha256};

use crate::api::{chemin_telechargement, Serveur};
use crate::arbre::{assainir, egal_sans_casse, Arbre, LONGUEUR_MAX};
use crate::modeles::{ChangeDto, ErreurSync, FichierDto, PageChangements, Resultat};
use crate::progression::{Phase, Progression};
use crate::protection;
use crate::stockage::{Config, Etat, FichierSuivi, OrigineEtat, DOSSIER_ETAT};

/// Les `seq` sont attribues avant le commit cote serveur : on relit les derniers pour ne rien rater.
pub const RECOUVREMENT: i64 = 100;
/// Dossier a la racine ou l'on depose un fichier pour demander sa suppression sur Hydria.
pub const A_SUPPRIMER: &str = "À supprimer sur Hydria";
const TAILLE_PAGE: usize = 500;

#[derive(Debug, Clone, Default, Serialize)]
pub struct Rapport {
    pub telecharges: usize,
    pub envoyes: usize,
    pub mis_a_jour: usize,
    pub corbeille: usize,
    /// Fichiers remis en place parce que deplaces, renommes ou supprimes sur le PC.
    pub retablis: usize,
    /// Fichiers supprimes sur Hydria a la demande de l'utilisateur.
    pub supprimes: usize,
    /// Fichiers deja presents et identiques a ceux du serveur, repris sans telechargement.
    pub adoptes: usize,
    pub conflits: Vec<String>,
    pub erreurs: Vec<String>,
    pub ignores: Vec<String>,
    /// Fichiers suivis et leur poids, a la fin de la synchronisation.
    pub suivis: usize,
    pub octets_suivis: u64,
    /// Etat repris de la copie de secours ou reconstruit (message explicatif).
    pub alerte_etat: Option<String>,
}

impl Rapport {
    pub fn propre(&self) -> bool {
        self.erreurs.is_empty() && self.conflits.is_empty()
    }

    /// Quelque chose a ete fait ou signale pendant la synchronisation.
    pub fn actif(&self) -> bool {
        self.telecharges + self.envoyes + self.mis_a_jour + self.corbeille + self.retablis + self.supprimes + self.adoptes > 0
            || !self.conflits.is_empty()
            || !self.erreurs.is_empty()
    }

    /// « Synchronisation terminée : 4 reçus, 1 envoyé » (liste d'activite).
    pub fn resume_court(&self) -> String {
        let mut parties = Vec::new();
        let mut ajouter = |n: usize, un: &str, plusieurs: &str| {
            if n > 0 {
                parties.push(format!("{n} {}", if n > 1 { plusieurs } else { un }));
            }
        };
        ajouter(self.telecharges, "reçu", "reçus");
        ajouter(self.envoyes, "envoyé", "envoyés");
        ajouter(self.mis_a_jour, "mis à jour sur Hydria", "mis à jour sur Hydria");
        ajouter(self.adoptes, "déjà présent", "déjà présents");
        ajouter(self.retablis, "rétabli", "rétablis");
        ajouter(self.corbeille, "mis en corbeille", "mis en corbeille");
        ajouter(self.supprimes, "supprimé sur Hydria", "supprimés sur Hydria");
        ajouter(self.conflits.len(), "conflit", "conflits");
        ajouter(self.erreurs.len(), "erreur", "erreurs");
        if parties.is_empty() { "Synchronisation terminée.".into() } else { format!("Synchronisation terminée : {}.", parties.join(", ")) }
    }

    pub fn resume(&self) -> String {
        let mut s = format!(
            "Téléchargés : {} | Envoyés : {} | Mis à jour sur le serveur : {} | Mis en corbeille : {}",
            self.telecharges, self.envoyes, self.mis_a_jour, self.corbeille
        );
        if self.retablis > 0 {
            s += &format!(" | Rétablis : {}", self.retablis);
        }
        if self.supprimes > 0 {
            s += &format!(" | Supprimés sur Hydria : {}", self.supprimes);
        }
        if self.adoptes > 0 {
            s += &format!(" | Déjà présents : {}", self.adoptes);
        }
        s += &format!(" | Conflits : {} | Erreurs : {}", self.conflits.len(), self.erreurs.len());
        s
    }
}

/// Nature d'une ligne du journal (l'interface en fait une liste d'activite avec icones).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Genre {
    Info,
    Recu,
    Envoye,
    MisAJour,
    Renomme,
    Corbeille,
    Retabli,
    Conflit,
    Resolu,
    Supprime,
    Avertissement,
}

pub fn sha256_octets(octets: &[u8]) -> String {
    hex(&Sha256::digest(octets))
}

pub fn sha256_fichier(p: &Path) -> io::Result<String> {
    let mut f = fs::File::open(p)?;
    let mut e = Sha256::new();
    let mut tampon = vec![0u8; 1 << 16];
    loop {
        let lu = f.read(&mut tampon)?;
        if lu == 0 {
            break;
        }
        e.update(&tampon[..lu]);
    }
    Ok(hex(&e.finalize()))
}

fn hex(octets: &[u8]) -> String {
    octets.iter().map(|b| format!("{b:02x}")).collect()
}

pub fn mtime_ms(p: &Path) -> io::Result<i64> {
    let m = fs::metadata(p)?.modified()?;
    Ok(m.duration_since(UNIX_EPOCH).map(|d| d.as_millis() as i64).unwrap_or(0))
}

fn maintenant_ms() -> i64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_millis() as i64).unwrap_or(0)
}

fn horodatage() -> String {
    chrono::Local::now().format("%Y%m%d-%H%M%S").to_string()
}

/// Fichiers jamais synchronises (temporaires d'Office, vignettes de Windows...).
pub fn ignore(nom: &str) -> bool {
    let m = nom.to_lowercase();
    nom.starts_with("~$") || nom.starts_with(".~lock") || m.ends_with(".tmp") || m.ends_with(".hydria-tmp")
        || matches!(m.as_str(), "desktop.ini" | "thumbs.db" | ".ds_store")
}

fn deplacer(de: &Path, vers: &Path) -> io::Result<()> {
    let mut derniere = None;
    for essai in 1..=4u64 {
        match fs::rename(de, vers) {
            Ok(()) => return Ok(()),
            Err(e) => {
                derniere = Some(e);
                std::thread::sleep(Duration::from_millis(80 * essai));
            }
        }
    }
    Err(derniere.unwrap_or_else(|| io::Error::other("déplacement impossible")))
}

fn extension_et_base(nom: &str) -> (String, Option<String>) {
    match nom.rsplit_once('.') {
        Some((base, ext)) if !ext.is_empty() && ext.encode_utf16().count() <= 10 => (base.to_string(), Some(ext.to_string())),
        _ => (nom.to_string(), None),
    }
}

/// Nom de fichier valable sous Windows (l'extension est conservee a part).
pub fn nom_fichier(nom: &str) -> String {
    let (base, ext) = extension_et_base(nom);
    let propre: String = assainir(&base).chars().take(LONGUEUR_MAX + 20).collect();
    match ext {
        Some(e) => format!("{propre}.{}", assainir(&e)),
        None => propre,
    }
}

fn avec_id(nom: &str, id: &str) -> String {
    let court: String = id.chars().take(8).collect();
    match nom.rfind('.') {
        Some(p) if p > 0 => format!("{} ({court}){}", &nom[..p], &nom[p..]),
        _ => format!("{nom} ({court})"),
    }
}

pub fn chemin_copie_conflit(rel: &str, version: i64) -> String {
    let point = rel.rfind('.');
    let sep = rel.rfind('/');
    match point {
        Some(p) if sep.is_none_or(|s| p > s) => format!("{} (conflit serveur v{version}){}", &rel[..p], &rel[p..]),
        _ => format!("{rel} (conflit serveur v{version})"),
    }
}

type Rappel<'a, T> = Box<dyn Fn(T) + Send + Sync + 'a>;

pub struct Moteur<'a, S: Serveur> {
    api: &'a S,
    racine: PathBuf,
    config: Config,
    progression: Rappel<'a, Progression>,
    journal: Box<dyn Fn(Genre, &str) + Send + Sync + 'a>,
    etat: Etat,
    arbre: Arbre,
    rapport: Rapport,
    raisons: HashMap<String, String>,
    conflits_signales: HashSet<String>,
    a_recevoir: usize,
    recus: usize,
    octets_a_recevoir: u64,
    octets_recus: u64,
    debut_reception: i64,
    protege: bool,
    dossiers_geres: HashSet<PathBuf>,
    /// Etat perdu : aucun nouveau fichier n'est envoye pendant cette synchronisation.
    reconstruction: bool,
}

impl<'a, S: Serveur> Moteur<'a, S> {
    pub fn new(api: &'a S, config: Config) -> Self {
        Self {
            api,
            racine: PathBuf::from(&config.root),
            config,
            progression: Box::new(|_| {}),
            journal: Box::new(|_, _| {}),
            etat: Etat::default(),
            arbre: Arbre::new(Default::default()),
            rapport: Rapport::default(),
            raisons: HashMap::new(),
            conflits_signales: HashSet::new(),
            a_recevoir: 0,
            recus: 0,
            octets_a_recevoir: 0,
            octets_recus: 0,
            debut_reception: 0,
            protege: false,
            dossiers_geres: HashSet::new(),
            reconstruction: false,
        }
    }

    pub fn avec_progression(mut self, f: impl Fn(Progression) + Send + Sync + 'a) -> Self {
        self.progression = Box::new(f);
        self
    }

    pub fn avec_journal(mut self, f: impl Fn(Genre, &str) + Send + Sync + 'a) -> Self {
        self.journal = Box::new(f);
        self
    }

    fn noter(&self, genre: Genre, texte: &str) {
        (self.journal)(genre, texte);
    }

    pub async fn synchroniser(&mut self) -> Result<Rapport, ErreurSync> {
        self.rapport = Rapport::default();
        self.raisons.clear();
        self.conflits_signales.clear();
        self.a_recevoir = 0;
        self.recus = 0;
        self.octets_a_recevoir = 0;
        self.octets_recus = 0;
        self.debut_reception = maintenant_ms();
        self.signaler(Phase::Preparation, None);
        fs::create_dir_all(&self.racine)?;

        let (mut etat, origine) = Etat::charger(&self.racine);
        self.reconstruction = match &origine {
            OrigineEtat::Perdu(_) => true,
            OrigineEtat::Absent => self.contient_des_fichiers(),
            _ => false,
        };
        match &origine {
            OrigineEtat::Secours(m) | OrigineEtat::Perdu(m) => {
                self.noter(Genre::Avertissement, m);
                self.rapport.alerte_etat = Some(m.clone());
            }
            _ => {}
        }
        if self.reconstruction {
            let m = "État de synchronisation reconstruit : les fichiers déjà présents sont reconnus, aucun nouveau fichier n'est envoyé pendant cette synchronisation.";
            self.noter(Genre::Avertissement, m);
            self.rapport.alerte_etat.get_or_insert_with(|| m.to_string());
        }
        self.arbre = Arbre::new(std::mem::take(&mut etat.noms));
        self.etat = etat;
        let arborescence = self.api.arborescence(self.config.organisation.as_deref()).await?;
        self.arbre.charger(&arborescence);
        self.dossiers_geres.clear();
        self.protege = self.config.proteger_arborescence && protection::disponible(&self.racine);
        if !self.config.proteger_arborescence && self.etat.protection {
            protection::lever_tout(&self.racine);
            self.etat.protection = false;
        }
        self.creer_dossiers()?;
        fs::create_dir_all(self.racine.join(A_SUPPRIMER))?;

        let resultat = self.etapes().await;
        let sauvegarde = self.enregistrer();
        resultat?;
        sauvegarde?;

        let attente: Vec<FichierDto> = self.etat.en_attente.values().cloned().collect();
        for f in attente {
            let raison = self.raisons.get(&f.id).cloned().unwrap_or_else(|| "téléchargement non terminé".into());
            self.rapport.erreurs.push(format!("{} : {raison} (sera repris à la prochaine synchronisation)", f.nom));
        }
        self.rapport.suivis = self.etat.fichiers.len();
        self.rapport.octets_suivis = self.etat.fichiers.values().map(|f| f.taille.max(0) as u64).sum();
        if self.rapport.actif() {
            let resume = self.rapport.resume_court();
            self.noter(Genre::Info, &resume);
        }
        Ok(self.rapport.clone())
    }

    async fn etapes(&mut self) -> Result<(), ErreurSync> {
        let pages = self.lire_pages().await?;
        self.annoncer(&pages);
        self.reprendre().await?;
        self.tirer(pages).await?;
        self.pousser().await?;
        if self.protege && !self.etat.protection {
            self.sceller();
        }
        Ok(())
    }

    fn enregistrer(&mut self) -> Result<(), ErreurSync> {
        self.etat.noms = self.arbre.noms.clone();
        self.etat.enregistrer(&self.racine).map_err(|e| ErreurSync::Locale(format!("état de synchronisation non enregistré : {e}")))
    }

    fn contient_des_fichiers(&self) -> bool {
        ["Territoire", "Organisation"].iter().any(|d| {
            walkdir::WalkDir::new(self.racine.join(d)).into_iter().filter_map(Result::ok).any(|e| e.file_type().is_file())
        })
    }

    // ================================================================== chemins et dossiers

    fn absolu(&self, rel: &str) -> PathBuf {
        rel.split('/').filter(|s| !s.is_empty()).fold(self.racine.clone(), |p, s| p.join(s))
    }

    fn relatif(&self, p: &Path) -> String {
        p.strip_prefix(&self.racine).map(|r| r.to_string_lossy().replace('\\', "/")).unwrap_or_default()
    }

    fn est_interne(&self, p: &Path) -> bool {
        p.strip_prefix(&self.racine)
            .ok()
            .and_then(|r| r.components().next())
            .map(|c| {
                let n = c.as_os_str().to_string_lossy();
                n == DOSSIER_ETAT || n == A_SUPPRIMER
            })
            .unwrap_or(true)
    }

    /// Fichiers de l'utilisateur sous la racine (hors etat interne, dossier « A supprimer » et fichiers ignores), tries.
    fn fichiers_du_disque(&self) -> Vec<PathBuf> {
        let mut v: Vec<PathBuf> = walkdir::WalkDir::new(&self.racine)
            .into_iter()
            .filter_entry(|e| e.depth() == 0 || !self.est_interne(e.path()))
            .filter_map(Result::ok)
            .filter(|e| e.file_type().is_file())
            .filter(|e| !ignore(&e.file_name().to_string_lossy()))
            .map(|e| e.into_path())
            .collect();
        v.sort();
        v
    }

    fn creer_dossier(&mut self, segments: &[String]) -> io::Result<()> {
        let d = segments.iter().fold(self.racine.clone(), |p, s| p.join(s));
        self.creer_et_gerer(&d)
    }

    /// Cree `dossier` (et ses parents manquants) et l'enregistre dans l'arborescence geree.
    fn creer_et_gerer(&mut self, dossier: &Path) -> io::Result<()> {
        let mut nouveaux = HashSet::new();
        let mut p = Some(dossier.to_path_buf());
        while let Some(c) = p {
            if !c.starts_with(&self.racine) || c.exists() {
                break;
            }
            p = c.parent().map(Path::to_path_buf);
            nouveaux.insert(c);
        }
        fs::create_dir_all(dossier)?;
        self.marquer_gere(dossier, &nouveaux);
        Ok(())
    }

    /// Enregistre `dossier` et ses parents comme dossiers geres ; verrouille ceux qui viennent d'etre crees
    /// (tous tant que l'arbre n'est pas scelle). S'arrete au premier dossier deja vu.
    fn marquer_gere(&mut self, dossier: &Path, nouveaux: &HashSet<PathBuf>) {
        let mut p = Some(dossier.to_path_buf());
        while let Some(c) = p {
            if !c.starts_with(&self.racine) || !self.dossiers_geres.insert(c.clone()) {
                break;
            }
            if self.protege && (!self.etat.protection || nouveaux.contains(&c)) {
                protection::verrouiller(&c);
            }
            if c == self.racine {
                break;
            }
            p = c.parent().map(Path::to_path_buf);
        }
    }

    /// (Re)verrouille tous les dossiers geres, y compris ceux des fichiers suivis. Idempotent.
    fn sceller(&mut self) {
        let dossiers: Vec<PathBuf> =
            self.etat.fichiers.values().filter_map(|s| self.absolu(&s.rel_path).parent().map(Path::to_path_buf)).collect();
        for d in dossiers {
            if d.is_dir() {
                self.marquer_gere(&d, &HashSet::new());
            }
        }
        for d in &self.dossiers_geres {
            if d.is_dir() {
                protection::verrouiller(d);
            }
        }
        self.etat.protection = true;
    }

    /// Dossiers prets a recevoir des fichiers : un par domaine lisible et par ouvrage visible (avec ses categories).
    fn creer_dossiers(&mut self) -> io::Result<()> {
        let domaines: Vec<_> = self.arbre.domaines.iter().filter(|d| d.lecture).cloned().collect();
        for d in domaines {
            for c in &d.categories {
                let segs = vec!["Organisation".to_string(), self.arbre.libelle_domaine(&d.code), self.arbre.libelle_categorie_organisation(&d.code, &c.code)];
                self.creer_dossier(&segs)?;
            }
        }
        let categories: Vec<String> = self
            .arbre
            .categories_entite
            .iter()
            .filter(|c| c.types_entite.is_empty() || c.types_entite.iter().any(|t| t == "ouvrage"))
            .map(|c| c.code.clone())
            .collect();
        for o in self.arbre.ouvrages() {
            let segs = self.arbre.segments(o);
            self.creer_dossier(&segs)?;
            for c in &categories {
                let mut s = segs.clone();
                s.push(self.arbre.libelle_categorie_entite(c));
                self.creer_dossier(&s)?;
            }
        }
        Ok(())
    }

    // ================================================================== serveur -> PC

    fn signaler(&self, phase: Phase, courant: Option<&str>) {
        (self.progression)(Progression {
            phase,
            fait: self.recus,
            total: self.a_recevoir,
            octets_faits: self.octets_recus,
            octets_total: self.octets_a_recevoir,
            courant: courant.map(str::to_string),
            debut_ms: self.debut_reception,
            maintenant_ms: maintenant_ms(),
            envoyes: self.rapport.envoyes + self.rapport.mis_a_jour,
        });
    }

    async fn reprendre(&mut self) -> Result<(), ErreurSync> {
        let attente: Vec<(String, FichierDto)> = self.etat.en_attente.iter().map(|(k, v)| (k.clone(), v.clone())).collect();
        for (id, f) in attente {
            match self.recevoir(&f).await {
                Ok(()) => {
                    self.etat.en_attente.remove(&id);
                }
                Err(e) if e.bloquante() => return Err(e),
                Err(e) => {
                    self.raisons.insert(id, e.to_string());
                }
            }
        }
        Ok(())
    }

    /// Lit toute la liste des changements avant de traiter : c'est ce qui donne le total de la progression.
    async fn lire_pages(&mut self) -> Result<Vec<PageChangements>, ErreurSync> {
        let mut pages = Vec::new();
        let mut depuis = (self.etat.curseur - RECOUVREMENT).max(0);
        loop {
            let page = self.api.changements(depuis, TAILLE_PAGE, self.config.organisation.as_deref(), Some(&self.config.device_label)).await?;
            let suite = page.has_more;
            let prochain = page.next_seq;
            pages.push(page);
            if !suite || prochain <= depuis {
                break;
            }
            depuis = prochain;
        }
        Ok(pages)
    }

    fn annoncer(&mut self, pages: &[PageChangements]) {
        let mut a_telecharger: HashMap<String, i64> = self.etat.en_attente.values().map(|f| (f.id.clone(), f.taille)).collect();
        for page in pages {
            for c in &page.changes {
                let Some(f) = &c.fichier else { continue };
                if c.action == "delete" || f.deleted_at.is_some() || f.statut != "complet" {
                    continue;
                }
                if self.etat.fichiers.get(&f.id).is_some_and(|s| s.version >= f.version) {
                    continue;
                }
                a_telecharger.insert(f.id.clone(), f.taille);
            }
        }
        self.a_recevoir = a_telecharger.len();
        self.octets_a_recevoir = a_telecharger.values().map(|t| (*t).max(0) as u64).sum();
        self.debut_reception = maintenant_ms();
        self.signaler(Phase::Reception, None);
    }

    async fn tirer(&mut self, pages: Vec<PageChangements>) -> Result<(), ErreurSync> {
        for page in pages {
            for c in &page.changes {
                match self.traiter(c).await {
                    Ok(()) => {}
                    Err(e) if e.bloquante() => return Err(e),
                    Err(e) => match &c.fichier {
                        Some(f) => {
                            self.etat.en_attente.insert(f.id.clone(), f.clone());
                            self.raisons.insert(f.id.clone(), e.to_string());
                        }
                        None => self.rapport.erreurs.push(format!("{} : {e}", c.entity_type.clone().unwrap_or_default())),
                    },
                }
            }
            self.etat.curseur = self.etat.curseur.max(page.next_seq);
            self.enregistrer()?;
        }
        Ok(())
    }

    async fn traiter(&mut self, c: &ChangeDto) -> Result<(), ErreurSync> {
        if let Some(chemin) = &c.chemin {
            self.arbre.assurer_chemin(chemin);
        }
        let Some(f) = &c.fichier else {
            if c.entity_type.as_deref() == Some("ouvrage") && c.action != "delete" {
                if let Some(i) = c.entity_id.as_deref().and_then(|id| self.arbre.element(id)) {
                    let segs = self.arbre.segments(i);
                    self.creer_dossier(&segs)?;
                }
            }
            return Ok(());
        };
        if c.action == "delete" || f.deleted_at.is_some() {
            return self.mettre_en_corbeille(&f.id);
        }
        if f.statut == "complet" {
            self.recevoir(f).await?;
        }
        Ok(())
    }

    /// Dossier local de destination d'un fichier du serveur.
    fn dossier_de(&mut self, f: &FichierDto) -> Vec<String> {
        if f.portee == "organisation" {
            let domaine = f.domaine.clone().unwrap_or_else(|| "operationnel".into());
            vec!["Organisation".into(), self.arbre.libelle_domaine(&domaine), self.arbre.libelle_categorie_organisation(&domaine, &f.categorie)]
        } else {
            let element = f.entity_id.as_deref().and_then(|id| self.arbre.element(id));
            let mut base = match element {
                Some(i) => self.arbre.segments(i),
                None => {
                    let court: String = f.entity_id.clone().unwrap_or_default().chars().take(8).collect();
                    vec!["Territoire".into(), "Emplacement inconnu".into(), format!("{}_{court}", f.entity_type.clone().unwrap_or_default())]
                }
            };
            base.push(self.arbre.libelle_categorie_entite(&f.categorie));
            base
        }
    }

    fn chemin_occupe(&self, candidat: &str, id: &str) -> bool {
        self.etat.fichiers.values().any(|s| s.id != id && egal_sans_casse(&s.rel_path, candidat))
    }

    /// Chemin relatif libre pour ce fichier : suffixe « (id) » si un autre fichier occupe deja le nom.
    fn chemin_pour(&mut self, f: &FichierDto, courant: Option<&str>) -> String {
        let dossier = self.dossier_de(f).join("/");
        let nom = nom_fichier(&f.nom);
        let direct = format!("{dossier}/{nom}");
        let libre = courant.is_some_and(|c| egal_sans_casse(&direct, c)) || (!self.chemin_occupe(&direct, &f.id) && !self.absolu(&direct).exists());
        if libre {
            direct
        } else {
            format!("{dossier}/{}", avec_id(&nom, &f.id))
        }
    }

    /// Fichier deja a sa place sur le disque, identique a celui du serveur (meme taille, meme SHA-256) : on le reprend.
    fn adopter(&mut self, f: &FichierDto) -> Result<Option<String>, ErreurSync> {
        let dossier = self.dossier_de(f).join("/");
        let nom = nom_fichier(&f.nom);
        for rel in [format!("{dossier}/{nom}"), format!("{dossier}/{}", avec_id(&nom, &f.id))] {
            if self.chemin_occupe(&rel, &f.id) {
                continue;
            }
            let p = self.absolu(&rel);
            let Ok(meta) = fs::metadata(&p) else { continue };
            if meta.is_file() && meta.len() as i64 == f.taille && sha256_fichier(&p)? == f.sha256 {
                return Ok(Some(rel));
            }
        }
        Ok(None)
    }

    fn modifie_localement(&self, s: &FichierSuivi) -> io::Result<bool> {
        let p = self.absolu(&s.rel_path);
        if !p.is_file() {
            return Ok(false);
        }
        if fs::metadata(&p)?.len() as i64 == s.taille && mtime_ms(&p)? == s.mtime {
            return Ok(false);
        }
        Ok(sha256_fichier(&p)? != s.sha256)
    }

    fn temporaire(&self) -> io::Result<PathBuf> {
        let d = self.racine.join(DOSSIER_ETAT).join("tmp");
        fs::create_dir_all(&d)?;
        Ok(d.join(uuid::Uuid::new_v4().to_string()))
    }

    /// Telecharge `f` dans un fichier temporaire et verifie son empreinte ; renvoie (temporaire, taille).
    async fn telecharger_verifie(&self, chemin: &str, sha_attendu: &str, message_integrite: &str) -> Result<(PathBuf, u64), ErreurSync> {
        let temp = self.temporaire()?;
        match self.api.telecharger(chemin, &temp).await {
            Ok((sha, taille)) if sha == sha_attendu => Ok((temp, taille)),
            Ok(_) => {
                let _ = fs::remove_file(&temp);
                Err(ErreurSync::Locale(message_integrite.to_string()))
            }
            Err(e) => {
                let _ = fs::remove_file(&temp);
                Err(e)
            }
        }
    }

    fn placer(&mut self, rel: &str, temp: &Path) -> io::Result<()> {
        let cible = self.absolu(rel);
        if let Some(parent) = cible.parent() {
            self.creer_et_gerer(parent)?;
        }
        deplacer(temp, &cible)
    }

    fn lien(f: &FichierDto) -> String {
        if f.telechargement.is_empty() { chemin_telechargement(&f.id) } else { f.telechargement.clone() }
    }

    async fn recevoir(&mut self, f: &FichierDto) -> Result<(), ErreurSync> {
        let suivi = self.etat.fichiers.get(&f.id).cloned();
        if let Some(s) = &suivi {
            if s.version >= f.version {
                return Ok(()); // deja a jour (ou relecture du recouvrement)
            }
            if s.conflit {
                let mut maj = s.clone();
                maj.conflit_version_serveur = Some(f.version);
                maj.conflit_sha_serveur = Some(f.sha256.clone());
                self.etat.fichiers.insert(f.id.clone(), maj);
                return Ok(());
            }
            if f.sha256 == s.sha256 && self.absolu(&s.rel_path).is_file() {
                return self.renommer_si_besoin(s, f).map_err(Into::into); // le serveur n'a change que le nom
            }
            if self.modifie_localement(s)? {
                return self.declarer_conflit(s, f).await;
            }
        } else if let Some(rel) = self.adopter(f)? {
            let p = self.absolu(&rel);
            self.etat.fichiers.insert(f.id.clone(), FichierSuivi::nouveau(&f.id, &rel, f.version, &f.sha256, f.taille, mtime_ms(&p)?));
            self.etat.en_attente.remove(&f.id);
            if let Some(parent) = p.parent() {
                self.marquer_gere(parent, &HashSet::new());
            }
            self.rapport.adoptes += 1;
            self.recus += 1;
            self.octets_recus += f.taille.max(0) as u64;
            self.signaler(Phase::Reception, Some(&f.nom));
            return Ok(());
        }

        self.signaler(Phase::Reception, Some(&f.nom));
        let (temp, taille) = self.telecharger_verifie(&Self::lien(f), &f.sha256, "intégrité : SHA-256 reçu différent de celui annoncé").await?;
        let rel = self.chemin_pour(f, suivi.as_ref().map(|s| s.rel_path.as_str()));
        if let Err(e) = self.placer(&rel, &temp) {
            let _ = fs::remove_file(&temp);
            return Err(e.into());
        }
        if let Some(s) = &suivi {
            if !egal_sans_casse(&s.rel_path, &rel) {
                let _ = fs::remove_file(self.absolu(&s.rel_path));
            }
        }
        let mtime = mtime_ms(&self.absolu(&rel))?;
        self.etat.fichiers.insert(f.id.clone(), FichierSuivi::nouveau(&f.id, &rel, f.version, &f.sha256, taille as i64, mtime));
        self.etat.en_attente.remove(&f.id);
        self.rapport.telecharges += 1;
        self.recus += 1;
        self.octets_recus += taille;
        self.noter(Genre::Recu, &rel);
        let nom = rel.rsplit('/').next().unwrap_or(&rel).to_string();
        self.signaler(Phase::Reception, Some(&nom));
        Ok(())
    }

    fn renommer_si_besoin(&mut self, s: &FichierSuivi, f: &FichierDto) -> io::Result<()> {
        let rel = self.chemin_pour(f, Some(&s.rel_path));
        if !egal_sans_casse(&rel, &s.rel_path) {
            let cible = self.absolu(&rel);
            if let Some(parent) = cible.parent() {
                self.creer_et_gerer(parent)?;
            }
            deplacer(&self.absolu(&s.rel_path), &cible)?;
            self.noter(Genre::Renomme, &format!("{} → {rel}", s.rel_path));
        }
        let mut maj = s.clone();
        maj.rel_path = rel.clone();
        maj.version = f.version;
        maj.mtime = mtime_ms(&self.absolu(&rel))?;
        self.etat.fichiers.insert(f.id.clone(), maj);
        Ok(())
    }

    async fn declarer_conflit(&mut self, s: &FichierSuivi, serveur: &FichierDto) -> Result<(), ErreurSync> {
        let (temp, _) = self.telecharger_verifie(&Self::lien(serveur), &serveur.sha256, "intégrité : copie de conflit corrompue").await?;
        let copie = chemin_copie_conflit(&s.rel_path, serveur.version);
        if let Err(e) = self.placer(&copie, &temp) {
            let _ = fs::remove_file(&temp);
            return Err(e.into());
        }
        let mut maj = s.clone();
        maj.conflit = true;
        maj.conflit_version_serveur = Some(serveur.version);
        maj.conflit_sha_serveur = Some(serveur.sha256.clone());
        maj.conflit_copie = Some(copie.clone());
        self.etat.fichiers.insert(s.id.clone(), maj);
        self.signaler_conflit(&s.id, format!("{} : modifié ici ET sur le serveur. Version du serveur enregistrée dans « {copie} ».", s.rel_path));
        self.noter(Genre::Conflit, &s.rel_path);
        Ok(())
    }

    fn dossier_corbeille(&self) -> PathBuf {
        self.racine.join(DOSSIER_ETAT).join("corbeille").join(horodatage())
    }

    fn mettre_en_corbeille(&mut self, id: &str) -> Result<(), ErreurSync> {
        let Some(s) = self.etat.fichiers.get(id).cloned() else {
            self.etat.en_attente.remove(id);
            return Ok(());
        };
        let p = self.absolu(&s.rel_path);
        if p.is_file() {
            if self.modifie_localement(&s)? {
                self.rapport.ignores.push(format!("{} : supprimé sur le serveur mais modifié ici, conservé (il sera renvoyé comme nouveau fichier).", s.rel_path));
            } else {
                let destination = s.rel_path.split('/').fold(self.dossier_corbeille(), |d, seg| d.join(seg));
                if let Some(parent) = destination.parent() {
                    fs::create_dir_all(parent)?;
                }
                deplacer(&p, &destination)?;
                self.rapport.corbeille += 1;
                self.noter(Genre::Corbeille, &s.rel_path);
            }
        }
        self.etat.fichiers.remove(id);
        Ok(())
    }

    // ================================================================== protection : retablissement

    /// Un fichier suivi qui n'est plus a sa place est remis en place AVANT toute analyse du disque :
    /// 1. retrouve ailleurs dans le dossier (meme taille, meme SHA-256) : ramene a sa place ;
    /// 2. sinon : version courante retelechargee ;
    /// 3. un dossier renomme par l'utilisateur et devenu vide est supprime.
    /// Rien n'est jamais envoye au serveur par ce chemin.
    async fn retablir(&mut self) -> Result<(), ErreurSync> {
        let mut restants: Vec<FichierSuivi> = self
            .etat
            .fichiers
            .values()
            .filter(|s| !s.conflit && !s.supprime_localement && !self.absolu(&s.rel_path).exists())
            .cloned()
            .collect();
        if restants.is_empty() {
            return Ok(());
        }
        let mut sources: HashSet<PathBuf> = HashSet::new();
        let connus: HashSet<String> = self.etat.fichiers.values().map(|s| s.rel_path.to_lowercase()).collect();
        let copies: HashSet<String> = self.etat.fichiers.values().filter_map(|s| s.conflit_copie.as_ref().map(|c| c.to_lowercase())).collect();
        let mut par_taille: HashMap<u64, Vec<PathBuf>> = HashMap::new();
        for p in self.fichiers_du_disque() {
            let rel = self.relatif(&p).to_lowercase();
            if connus.contains(&rel) || copies.contains(&rel) {
                continue;
            }
            if let Ok(m) = fs::metadata(&p) {
                par_taille.entry(m.len()).or_default().push(p);
            }
        }

        // 1) deplaces ou renommes
        let mut i = 0;
        while i < restants.len() {
            let s = restants[i].clone();
            let mut trouve = None;
            if let Some(liste) = par_taille.get(&(s.taille.max(0) as u64)) {
                for c in liste {
                    if sha256_fichier(c).ok().as_deref() == Some(s.sha256.as_str()) {
                        trouve = Some(c.clone());
                        break;
                    }
                }
            }
            let Some(source) = trouve else {
                i += 1;
                continue;
            };
            let cible = self.absolu(&s.rel_path);
            let resultat = (|| -> io::Result<()> {
                if let Some(parent) = cible.parent() {
                    self.creer_et_gerer(parent)?;
                }
                if cible.exists() {
                    return Err(io::Error::new(io::ErrorKind::AlreadyExists, "place déjà prise"));
                }
                deplacer(&source, &cible)
            })();
            if let Err(e) = resultat {
                self.rapport.erreurs.push(format!("{} : impossible de le remettre en place ({e})", s.rel_path));
                i += 1;
                continue;
            }
            if let Some(liste) = par_taille.get_mut(&(s.taille.max(0) as u64)) {
                liste.retain(|c| c != &source);
            }
            if let Some(parent) = source.parent() {
                sources.insert(parent.to_path_buf());
            }
            let mut maj = s.clone();
            maj.mtime = mtime_ms(&cible)?;
            self.etat.fichiers.insert(s.id.clone(), maj);
            self.rapport.retablis += 1;
            self.noter(Genre::Retabli, &s.rel_path);
            restants.remove(i);
        }

        // 2) supprimes : version courante retelechargee
        if !restants.is_empty() {
            self.a_recevoir += restants.len();
            self.octets_a_recevoir += restants.iter().map(|s| s.taille.max(0) as u64).sum::<u64>();
        }
        for s in restants {
            let nom = s.rel_path.rsplit('/').next().unwrap_or(&s.rel_path).to_string();
            self.signaler(Phase::Reception, Some(&nom));
            let essai = self
                .telecharger_verifie(&chemin_telechargement(&s.id), &s.sha256, "le fichier du serveur a changé depuis la dernière synchronisation")
                .await;
            match essai {
                Ok((temp, taille)) => {
                    if let Err(e) = self.placer(&s.rel_path, &temp) {
                        let _ = fs::remove_file(&temp);
                        self.rapport.erreurs.push(format!("{} : impossible de le rétablir ({e}) ; nouvel essai à la prochaine synchronisation.", s.rel_path));
                        continue;
                    }
                    let mut maj = s.clone();
                    maj.mtime = mtime_ms(&self.absolu(&s.rel_path))?;
                    self.etat.fichiers.insert(s.id.clone(), maj);
                    self.recus += 1;
                    self.octets_recus += taille;
                    self.rapport.retablis += 1;
                    self.noter(Genre::Retabli, &s.rel_path);
                    self.signaler(Phase::Reception, Some(&nom));
                }
                Err(e @ ErreurSync::Authentification(_)) => return Err(e),
                Err(e @ ErreurSync::Reseau(_)) => {
                    // on n'insiste pas : le reste de la synchronisation poursuit (et signalera une vraie panne reseau)
                    self.rapport.erreurs.push(format!("{} : impossible de le rétablir ({e}) ; nouvel essai à la prochaine synchronisation.", s.rel_path));
                    break;
                }
                Err(e) => {
                    self.rapport.erreurs.push(format!("{} : impossible de le rétablir ({e}) ; nouvel essai à la prochaine synchronisation.", s.rel_path));
                }
            }
        }

        // 3) dossiers renommes par l'utilisateur : l'arbre fantome est supprime s'il ne contient plus aucun fichier
        let fantomes: HashSet<PathBuf> = sources.iter().filter_map(|s| self.fantome_de(s)).collect();
        for f in fantomes {
            self.supprimer_si_sans_fichier(&f);
        }
        if self.rapport.retablis > 0 {
            self.etat.protection = false; // quelqu'un a contourne le verrou : on le repose a la fin
        }
        Ok(())
    }

    /// Dossier le plus haut, en remontant depuis `dossier`, qui ne fait pas partie de l'arborescence Hydria.
    fn fantome_de(&self, dossier: &Path) -> Option<PathBuf> {
        let mut p = dossier.to_path_buf();
        let mut haut = None;
        while p != self.racine && p.starts_with(&self.racine) && !self.dossiers_geres.contains(&p) {
            haut = Some(p.clone());
            match p.parent() {
                Some(parent) => p = parent.to_path_buf(),
                None => break,
            }
        }
        haut
    }

    /// Supprime l'arbre `dossier` seulement s'il n'y reste que des dossiers vides.
    fn supprimer_si_sans_fichier(&mut self, dossier: &Path) {
        if !dossier.is_dir() {
            return;
        }
        let tout: Vec<walkdir::DirEntry> = walkdir::WalkDir::new(dossier).into_iter().filter_map(Result::ok).collect();
        if tout.iter().any(|e| !e.file_type().is_dir()) {
            return;
        }
        let mut dossiers: Vec<PathBuf> = tout.into_iter().map(|e| e.into_path()).collect();
        dossiers.sort_by_key(|d| std::cmp::Reverse(d.components().count()));
        for d in dossiers {
            if let Err(e) = protection::sans_verrou(&d, || fs::remove_dir(&d)) {
                self.rapport.ignores.push(format!("{} : ancien nom de dossier, à supprimer à la main ({e}).", self.relatif(&d)));
                return;
            }
        }
    }

    // ================================================================== dossier « A supprimer sur Hydria »

    async fn traiter_suppressions(&mut self) -> Result<(), ErreurSync> {
        let dossier = self.racine.join(A_SUPPRIMER);
        if !dossier.is_dir() {
            return Ok(());
        }
        let mut deposes: Vec<PathBuf> = walkdir::WalkDir::new(&dossier)
            .into_iter()
            .filter_map(Result::ok)
            .filter(|e| e.file_type().is_file() && !ignore(&e.file_name().to_string_lossy()))
            .map(|e| e.into_path())
            .collect();
        deposes.sort();
        for p in deposes {
            let nom = self.relatif(&p);
            match self.supprimer_depose(&dossier, &p, &nom).await {
                Ok(()) => {}
                Err(e) if e.bloquante() => return Err(e),
                Err(e) => self.rapport.erreurs.push(format!("{nom} : {e}")),
            }
        }
        Ok(())
    }

    async fn supprimer_depose(&mut self, dossier: &Path, p: &Path, nom: &str) -> Result<(), ErreurSync> {
        let sha = sha256_fichier(p)?;
        let taille = fs::metadata(p)?.len() as i64;
        let candidats: Vec<FichierSuivi> = self.etat.fichiers.values().filter(|s| !s.conflit && s.taille == taille && s.sha256 == sha).cloned().collect();
        let Some(s) = self.choisir_cible(&candidats) else {
            self.rapport.ignores.push(if candidats.is_empty() {
                format!("{nom} : ce fichier n'est pas reconnu parmi les fichiers Hydria, il n'a pas été supprimé.")
            } else {
                format!("{nom} : {} fichiers Hydria identiques, impossible de savoir lequel supprimer (à vérifier sur le site).", candidats.len())
            });
            return Ok(());
        };
        match self.api.supprimer(&s.id, s.version).await? {
            Resultat::Ok(_) => {
                self.etat.fichiers.remove(&s.id);
                self.etat.en_attente.remove(&s.id);
                let relatif_depose = p.strip_prefix(dossier).map(Path::to_path_buf).unwrap_or_default();
                let destination = self.dossier_corbeille().join(A_SUPPRIMER).join(relatif_depose);
                if let Some(parent) = destination.parent() {
                    fs::create_dir_all(parent)?;
                }
                deplacer(p, &destination)?;
                // copie laissee a son ancienne place : elle part aussi
                let ancien = self.absolu(&s.rel_path);
                if ancien.is_file() && sha256_fichier(&ancien).ok().as_deref() == Some(s.sha256.as_str()) {
                    let nom_ancien = ancien.file_name().map(|n| n.to_string_lossy().into_owned()).unwrap_or_default();
                    let _ = deplacer(&ancien, &destination.with_file_name(format!("copie - {nom_ancien}")));
                }
                self.rapport.supprimes += 1;
                self.noter(Genre::Supprime, &s.rel_path);
            }
            Resultat::Conflit { .. } => {
                self.remettre(p, &s)?;
                self.rapport.erreurs.push(format!("{} : suppression refusée, le fichier a une version plus récente sur Hydria (remis à sa place).", s.rel_path));
            }
            Resultat::Refus { message, .. } => {
                self.remettre(p, &s)?;
                self.rapport.erreurs.push(format!("{} : suppression refusée ({message}) ; fichier remis à sa place.", s.rel_path));
            }
        }
        Ok(())
    }

    /// Prudence avant tout : `None` = on ne supprime rien.
    fn choisir_cible(&self, candidats: &[FichierSuivi]) -> Option<FichierSuivi> {
        if candidats.len() == 1 {
            return Some(candidats[0].clone());
        }
        // plusieurs jumeaux : celui dont la place est vide est celui que l'utilisateur a sorti de son dossier
        let absents: Vec<&FichierSuivi> = candidats.iter().filter(|s| !self.absolu(&s.rel_path).exists()).collect();
        (absents.len() == 1).then(|| absents[0].clone())
    }

    fn remettre(&mut self, p: &Path, s: &FichierSuivi) -> io::Result<()> {
        let cible = self.absolu(&s.rel_path);
        if cible.exists() {
            return Ok(()); // la place est prise : le fichier reste dans le dossier, signale par l'erreur
        }
        if let Some(parent) = cible.parent() {
            self.creer_et_gerer(parent)?;
        }
        deplacer(p, &cible)?;
        let mut maj = s.clone();
        maj.mtime = mtime_ms(&cible)?;
        self.etat.fichiers.insert(s.id.clone(), maj);
        Ok(())
    }

    // ================================================================== PC -> serveur

    async fn pousser(&mut self) -> Result<(), ErreurSync> {
        self.traiter_suppressions().await?;
        if self.config.proteger_arborescence {
            self.retablir().await?;
        }
        // 1) fichiers suivis qui ont disparu du disque
        let suivis: Vec<FichierSuivi> = self.etat.fichiers.values().cloned().collect();
        for s in suivis {
            if s.conflit || s.supprime_localement || self.absolu(&s.rel_path).exists() {
                continue;
            }
            // protection active : un fichier encore absent n'a pas pu etre retabli, on retentera
            if self.config.proteger_arborescence {
                continue;
            }
            if self.config.propager_suppressions {
                match self.api.supprimer(&s.id, s.version).await? {
                    Resultat::Ok(_) => {
                        self.etat.fichiers.remove(&s.id);
                        self.noter(Genre::Supprime, &s.rel_path);
                    }
                    Resultat::Conflit { .. } => {
                        self.signaler_conflit(&s.id, format!("{} : suppression refusée, le serveur a une version plus récente.", s.rel_path))
                    }
                    Resultat::Refus { message, .. } => self.rapport.erreurs.push(format!("{} : suppression refusée ({message})", s.rel_path)),
                }
            } else {
                let mut maj = s.clone();
                maj.supprime_localement = true;
                self.etat.fichiers.insert(s.id.clone(), maj);
                self.rapport.ignores.push(format!("{} : supprimé ici, conservé sur le serveur (suppressions non propagées).", s.rel_path));
            }
        }

        // 2) parcours du disque
        let par_chemin: HashMap<String, FichierSuivi> = self.etat.fichiers.values().map(|s| (s.rel_path.to_lowercase(), s.clone())).collect();
        let copies: HashSet<String> = self.etat.fichiers.values().filter_map(|s| s.conflit_copie.as_ref().map(|c| c.to_lowercase())).collect();
        for p in self.fichiers_du_disque() {
            let rel = self.relatif(&p);
            if copies.contains(&rel.to_lowercase()) {
                continue;
            }
            let r = match par_chemin.get(&rel.to_lowercase()) {
                Some(s) => {
                    let actuel = self.etat.fichiers.get(&s.id).cloned().unwrap_or_else(|| s.clone());
                    self.examiner(&actuel, &p).await
                }
                None => self.deposer(&rel, &p).await,
            };
            match r {
                Ok(()) => {}
                Err(e) if e.bloquante() => return Err(e),
                Err(e) => self.rapport.erreurs.push(format!("{rel} : {e}")),
            }
        }
        Ok(())
    }

    async fn deposer(&mut self, rel: &str, p: &Path) -> Result<(), ErreurSync> {
        let segments: Vec<String> = rel.split('/').map(str::to_string).collect();
        let Some(cible) = self.arbre.resoudre(&segments[..segments.len() - 1]) else {
            self.rapport.ignores.push(format!("{rel} : emplacement non reconnu, non synchronisé (mettez-le dans le dossier d'une catégorie)."));
            return Ok(());
        };
        if self.reconstruction {
            self.rapport.ignores.push(format!("{rel} : pas encore envoyé (état de synchronisation en reconstruction) ; sera examiné à la prochaine synchronisation."));
            return Ok(());
        }
        let sha = sha256_fichier(p)?;
        if self.etat.refuses.get(rel) == Some(&sha) {
            return Ok(());
        }
        let nom = p.file_name().map(|n| n.to_string_lossy().into_owned()).unwrap_or_default();
        let contenu = fs::read(p)?;
        match self.api.deposer(&nom, contenu, &cible, self.config.organisation.as_deref()).await? {
            Resultat::Ok(f) => {
                self.etat.fichiers.insert(f.id.clone(), FichierSuivi::nouveau(&f.id, rel, f.version, &f.sha256, f.taille, mtime_ms(p)?));
                self.etat.refuses.remove(rel);
                self.rapport.envoyes += 1;
                self.noter(Genre::Envoye, rel);
                self.signaler(Phase::Envoi, Some(&nom));
            }
            Resultat::Refus { statut, code, message } => {
                self.etat.refuses.insert(rel.to_string(), sha);
                self.rapport.erreurs.push(format!("{rel} : refusé par le serveur ({}) {message}", code.unwrap_or_else(|| statut.to_string())));
            }
            Resultat::Conflit { .. } => self.rapport.erreurs.push(format!("{rel} : conflit inattendu au dépôt.")),
        }
        Ok(())
    }

    async fn examiner(&mut self, s: &FichierSuivi, p: &Path) -> Result<(), ErreurSync> {
        if s.conflit {
            return self.resoudre_conflit(s, p).await;
        }
        if fs::metadata(p)?.len() as i64 == s.taille && mtime_ms(p)? == s.mtime {
            return Ok(());
        }
        let sha = sha256_fichier(p)?;
        if sha == s.sha256 {
            let mut maj = s.clone();
            maj.mtime = mtime_ms(p)?;
            self.etat.fichiers.insert(s.id.clone(), maj);
            return Ok(());
        }
        if self.etat.refuses.get(&s.rel_path) == Some(&sha) {
            return Ok(());
        }
        self.envoyer_version(s, p, &sha, s.version).await
    }

    async fn envoyer_version(&mut self, s: &FichierSuivi, p: &Path, sha: &str, version_attendue: i64) -> Result<(), ErreurSync> {
        let nom_local = p.file_name().map(|n| n.to_string_lossy().into_owned()).unwrap_or_default();
        let contenu = fs::read(p)?;
        match self.api.remplacer(&s.id, version_attendue, None, Some(contenu), Some(&nom_local)).await? {
            Resultat::Ok(f) => {
                let mut maj = s.clone().sans_conflit();
                maj.version = f.version;
                maj.sha256 = f.sha256.clone();
                maj.taille = f.taille;
                maj.mtime = mtime_ms(p)?;
                self.etat.fichiers.insert(s.id.clone(), maj);
                self.etat.refuses.remove(&s.rel_path);
                self.rapport.mis_a_jour += 1;
                self.noter(Genre::MisAJour, &s.rel_path);
                self.signaler(Phase::Envoi, Some(&nom_local));
            }
            Resultat::Conflit { fichier_serveur: Some(f), .. } => self.declarer_conflit(s, &f).await?,
            Resultat::Conflit { fichier_serveur: None, .. } => {
                self.signaler_conflit(&s.id, format!("{} : le serveur a une version plus récente.", s.rel_path))
            }
            Resultat::Refus { statut, code, message } => {
                self.etat.refuses.insert(s.rel_path.clone(), sha.to_string());
                self.rapport.erreurs.push(format!("{} : refusé par le serveur ({}) {message}", s.rel_path, code.unwrap_or_else(|| statut.to_string())));
            }
        }
        Ok(())
    }

    /// Conflit en cours, deux issues choisies par l'utilisateur :
    /// - il met la version du serveur a la place de la sienne : on s'aligne ;
    /// - il supprime la copie « (conflit serveur ...) » : il garde sa version, envoyee par-dessus celle du serveur.
    async fn resoudre_conflit(&mut self, s: &FichierSuivi, p: &Path) -> Result<(), ErreurSync> {
        let sha_local = sha256_fichier(p)?;
        let copie = s.conflit_copie.as_ref().map(|c| self.absolu(c));
        if s.conflit_sha_serveur.as_deref() == Some(sha_local.as_str()) {
            let mut maj = s.clone().sans_conflit();
            maj.version = s.conflit_version_serveur.unwrap_or(s.version);
            maj.sha256 = sha_local;
            maj.taille = fs::metadata(p)?.len() as i64;
            maj.mtime = mtime_ms(p)?;
            self.etat.fichiers.insert(s.id.clone(), maj);
            if let Some(c) = copie {
                let _ = fs::remove_file(c);
            }
            self.noter(Genre::Resolu, &format!("{} (version du serveur adoptée)", s.rel_path));
        } else if copie.as_ref().is_some_and(|c| !c.exists()) {
            self.noter(Genre::Resolu, &format!("{} (version locale conservée)", s.rel_path));
            self.envoyer_version(s, p, &sha_local, s.conflit_version_serveur.unwrap_or(s.version)).await?;
        } else {
            self.signaler_conflit(
                &s.id,
                format!(
                    "{} : conflit non résolu. Supprimez « {} » pour garder votre version, ou remplacez votre fichier par cette copie pour adopter celle du serveur.",
                    s.rel_path,
                    s.conflit_copie.clone().unwrap_or_default()
                ),
            );
        }
        Ok(())
    }

    /// Un conflit n'est annonce qu'une fois par synchronisation.
    fn signaler_conflit(&mut self, id: &str, message: String) {
        if self.conflits_signales.insert(id.to_string()) {
            self.rapport.conflits.push(message);
        }
    }
}
