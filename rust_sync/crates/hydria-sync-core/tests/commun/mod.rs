//! Faux serveur Hydria en memoire : reproduit le contrat de /api/sync/... et /api/fichiers/... (comme FauxServeur.kt).
#![allow(dead_code)]

use std::collections::{BTreeMap, HashMap};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::{Mutex, MutexGuard};

use hydria_sync_core::api::Serveur;
use hydria_sync_core::modeles::{Cible, ChangeDto, ErreurSync, FichierDto, Noeud, PageChangements, Resultat};
use hydria_sync_core::moteur::{sha256_octets, Moteur, Rapport};
use hydria_sync_core::stockage::Config;
use serde_json::Value;

pub const DOSSIER_OUVRAGE: &str = "Territoire/Analanjirofo/Soanierana/Ampasina/Fkt 1/Village 1/Ouvrage A";

pub const ARBORESCENCE: &str = r#"
{"organisation":{"id":"org1","nom":"Org"},
 "territoire":{"regions":[{"id":"r1","nom":"Analanjirofo","districts":[{"id":"d1","nom":"Soanierana","communes":[
   {"id":"c1","nom":"Ampasina","fokontany":[{"id":"f1","nom":"Fkt 1","villages":[
     {"id":"v1","nom":"Village 1","ouvrages":[{"id":"o1","nom":"Ouvrage A",
        "equipements":[{"id":"e1","nom":"Pompe A"}],"points_eau":[{"id":"p1","nom":"Abonne A"}]}],"points_eau":[]}]}]}]}]}],
   "ouvrages_sans_village":[],"activites":[]},
 "organisation_branche":{"domaines":[
   {"code":"operationnel","acces":{"lecture":true,"ecriture":true},"categories":[{"code":"procedure","libelle":"Procédure","extensions":["pdf","txt"]}]},
   {"code":"financier","acces":{"lecture":false,"ecriture":false},"categories":[{"code":"facture","libelle":"Facture","extensions":["pdf"]}]}]},
 "categories_entite":[
   {"code":"dossier_technique","libelle":"Dossier technique","entity_types":["ouvrage","equipement"],"extensions":["xlsx","pdf"]},
   {"code":"photos_equipement","libelle":"Photos d'équipement","entity_types":["equipement"],"extensions":["jpg"]}]}
"#;

fn chemin_ouvrage() -> Vec<Noeud> {
    [("region", "r1", "Analanjirofo"), ("district", "d1", "Soanierana"), ("commune", "c1", "Ampasina"), ("fokontany", "f1", "Fkt 1"), ("village", "v1", "Village 1"), ("ouvrage", "o1", "Ouvrage A")]
        .iter()
        .map(|(g, i, n)| Noeud { genre: g.to_string(), id: i.to_string(), nom: n.to_string() })
        .collect()
}

#[derive(Default)]
pub struct Interne {
    pub fichiers: BTreeMap<String, FichierDto>,
    pub contenus: HashMap<String, Vec<u8>>,
    pub changes: Vec<ChangeDto>,
    pub requetes: Vec<String>,
    pub if_match: Vec<String>,
    pub refuser_depots: bool,
    pub refuser_telechargements: bool,
    pub refuser_suppressions: bool,
    seq: i64,
    compteur: u64,
}

pub struct FauxServeur(pub Mutex<Interne>);

impl FauxServeur {
    pub fn new() -> Self {
        FauxServeur(Mutex::new(Interne::default()))
    }

    pub fn i(&self) -> MutexGuard<'_, Interne> {
        self.0.lock().unwrap()
    }

    pub fn nouveau(&self, nom: &str, contenu: &[u8], categorie: &str, entity_type: Option<&str>, entity_id: Option<&str>, domaine: Option<&str>) -> FichierDto {
        self.nouveau_avec_sha(nom, contenu, categorie, entity_type, entity_id, domaine, None)
    }

    #[allow(clippy::too_many_arguments)]
    pub fn nouveau_avec_sha(&self, nom: &str, contenu: &[u8], categorie: &str, entity_type: Option<&str>, entity_id: Option<&str>, domaine: Option<&str>, sha: Option<&str>) -> FichierDto {
        let mut i = self.i();
        i.compteur += 1;
        let id = format!("{:08x}-0000-4000-8000-{:012x}", i.compteur, i.compteur);
        let f = FichierDto {
            id: id.clone(),
            nom: nom.into(),
            organisation: "org1".into(),
            portee: if domaine.is_some() { "organisation".into() } else { "entite".into() },
            entity_type: entity_type.map(Into::into),
            entity_id: entity_id.map(Into::into),
            domaine: domaine.map(Into::into),
            categorie: categorie.into(),
            sha256: sha.map(Into::into).unwrap_or_else(|| sha256_octets(contenu)),
            taille: contenu.len() as i64,
            version: 1,
            statut: "complet".into(),
            deleted_at: None,
            telechargement: format!("/api/fichiers/{id}/telechargement"),
        };
        i.fichiers.insert(id.clone(), f.clone());
        i.contenus.insert(id, contenu.to_vec());
        Self::enregistrer(&mut i, "insert", &f);
        f
    }

    pub fn fiche_ouvrage(&self, contenu: &str) -> FichierDto {
        self.nouveau("Fiche A.xlsx", contenu.as_bytes(), "dossier_technique", Some("ouvrage"), Some("o1"), None)
    }

    pub fn modifier(&self, id: &str, contenu: Option<&[u8]>, nom: Option<&str>) {
        let mut i = self.i();
        Self::modifier_interne(&mut i, id, contenu.map(<[u8]>::to_vec), nom);
    }

    fn modifier_interne(i: &mut Interne, id: &str, contenu: Option<Vec<u8>>, nom: Option<&str>) {
        if let Some(c) = contenu {
            i.contenus.insert(id.to_string(), c);
        }
        let octets = i.contenus[id].clone();
        let mut f = i.fichiers[id].clone();
        if let Some(n) = nom {
            f.nom = n.into();
        }
        f.sha256 = sha256_octets(&octets);
        f.taille = octets.len() as i64;
        f.version += 1;
        i.fichiers.insert(id.to_string(), f.clone());
        Self::enregistrer(i, "update", &f);
    }

    pub fn supprimer(&self, id: &str) {
        let mut i = self.i();
        Self::supprimer_interne(&mut i, id);
    }

    fn supprimer_interne(i: &mut Interne, id: &str) {
        let mut f = i.fichiers[id].clone();
        f.version += 1;
        f.deleted_at = Some("2026-10-26T10:00:00+00:00".into());
        i.fichiers.insert(id.to_string(), f.clone());
        Self::enregistrer(i, "delete", &f);
    }

    fn enregistrer(i: &mut Interne, action: &str, f: &FichierDto) {
        i.seq += 1;
        let chemin = (f.entity_type.as_deref() == Some("ouvrage")).then(chemin_ouvrage);
        i.changes.push(ChangeDto {
            seq: i.seq,
            action: action.into(),
            portee: f.portee.clone(),
            organisation: Some("org1".into()),
            domaine: f.domaine.clone(),
            entity_type: f.entity_type.clone(),
            entity_id: f.entity_id.clone(),
            chemin,
            fichier: Some(f.clone()),
        });
    }

    pub fn telechargements(&self) -> usize {
        self.i().requetes.iter().filter(|r| r.ends_with("/telechargement")).count()
    }

    pub fn compter(&self, prefixe: &str) -> usize {
        self.i().requetes.iter().filter(|r| r.starts_with(prefixe)).count()
    }

    pub fn par_nom(&self, nom: &str) -> FichierDto {
        self.i().fichiers.values().find(|f| f.nom == nom).cloned().expect("fichier present sur le serveur")
    }
}

impl Serveur for FauxServeur {
    async fn arborescence(&self, _organisation: Option<&str>) -> Result<Value, ErreurSync> {
        self.i().requetes.push("GET /api/sync/arborescence".into());
        Ok(serde_json::from_str(ARBORESCENCE).unwrap())
    }

    async fn changements(&self, depuis: i64, limite: usize, _o: Option<&str>, _a: Option<&str>) -> Result<PageChangements, ErreurSync> {
        let mut i = self.i();
        i.requetes.push("GET /api/sync/changes".into());
        let restants: Vec<ChangeDto> = i.changes.iter().filter(|c| c.seq > depuis).cloned().collect();
        // comme le vrai serveur : la fiche renvoyee est l'etat COURANT, pas un instantane
        let page: Vec<ChangeDto> = restants
            .iter()
            .take(limite)
            .map(|c| {
                let mut c = c.clone();
                c.fichier = c.fichier.as_ref().map(|f| i.fichiers[&f.id].clone());
                c
            })
            .collect();
        Ok(PageChangements { since: depuis, next_seq: page.last().map(|c| c.seq).unwrap_or(depuis), has_more: restants.len() > limite, changes: page })
    }

    async fn telecharger(&self, chemin: &str, destination: &Path) -> Result<(String, u64), ErreurSync> {
        let mut i = self.i();
        i.requetes.push(format!("GET {chemin}"));
        if i.refuser_telechargements {
            return Err(ErreurSync::Reseau("HTTP 500 : refus de test".into()));
        }
        let id = chemin.trim_start_matches("/api/fichiers/").split('/').next().unwrap().to_string();
        let octets = i.contenus.get(&id).cloned().ok_or_else(|| ErreurSync::Reseau("HTTP 404".into()))?;
        fs::write(destination, &octets).unwrap();
        Ok((sha256_octets(&octets), octets.len() as u64))
    }

    async fn deposer(&self, nom: &str, contenu: Vec<u8>, cible: &Cible, _o: Option<&str>) -> Result<Resultat, ErreurSync> {
        let refus = {
            let mut i = self.i();
            i.requetes.push("POST /api/sync/upload".into());
            i.refuser_depots
        };
        if refus {
            return Ok(Resultat::Refus { statut: 403, code: Some("DOMAINE_INTERDIT".into()), message: "refus de test".into() });
        }
        let f = match cible {
            Cible::Entite { entity_type, entity_id, categorie } => self.nouveau(nom, &contenu, categorie, Some(entity_type), Some(entity_id), None),
            Cible::Organisation { domaine, categorie } => self.nouveau(nom, &contenu, categorie, None, None, Some(domaine)),
        };
        Ok(Resultat::Ok(f))
    }

    async fn remplacer(&self, id: &str, version_attendue: i64, nouveau_nom: Option<&str>, contenu: Option<Vec<u8>>, _nl: Option<&str>) -> Result<Resultat, ErreurSync> {
        let mut i = self.i();
        i.requetes.push(format!("PATCH /api/fichiers/{id}/"));
        i.if_match.push(version_attendue.to_string());
        let courant = i.fichiers[id].clone();
        if courant.version != version_attendue {
            return Ok(Resultat::Conflit { version_actuelle: Some(courant.version), fichier_serveur: Some(courant) });
        }
        Self::modifier_interne(&mut i, id, contenu, nouveau_nom);
        Ok(Resultat::Ok(i.fichiers[id].clone()))
    }

    async fn supprimer(&self, id: &str, version_attendue: i64) -> Result<Resultat, ErreurSync> {
        let mut i = self.i();
        i.requetes.push(format!("DELETE /api/fichiers/{id}/"));
        if i.refuser_suppressions {
            return Ok(Resultat::Refus { statut: 403, code: Some("INTERDIT".into()), message: "droits insuffisants".into() });
        }
        i.if_match.push(version_attendue.to_string());
        let courant = i.fichiers[id].clone();
        if courant.version != version_attendue {
            return Ok(Resultat::Conflit { version_actuelle: Some(courant.version), fichier_serveur: Some(courant) });
        }
        Self::supprimer_interne(&mut i, id);
        Ok(Resultat::Ok(i.fichiers[id].clone()))
    }
}

/// Dossier de synchronisation de test. Dans le profil quand `profil` (les verrous NTFS s'y comportent comme en vrai).
pub struct Bac {
    pub racine: PathBuf,
    pub serveur: FauxServeur,
    pub config: Config,
}

impl Bac {
    pub fn new(nom: &str) -> Self {
        Self::creer(std::env::temp_dir(), nom, false)
    }

    pub fn protege(nom: &str) -> Self {
        Self::creer(hydria_sync_core::stockage::dossier_personnel(), nom, true)
    }

    fn creer(base: PathBuf, nom: &str, protection: bool) -> Self {
        let racine = base.join(format!(".hydria-sync-test-{nom}-{}", uuid_court()));
        fs::create_dir_all(&racine).unwrap();
        let mut config = Config::nouvelle("https://hydria.test", &racine.to_string_lossy(), "agent", "PC test");
        config.proteger_arborescence = protection;
        Bac { racine, serveur: FauxServeur::new(), config }
    }

    pub async fn sync(&self) -> Rapport {
        self.sync_avec(&self.config).await
    }

    pub async fn sync_avec(&self, config: &Config) -> Rapport {
        Moteur::new(&self.serveur, config.clone()).synchroniser().await.expect("synchronisation")
    }

    pub fn chemin(&self, rel: &str) -> PathBuf {
        rel.split('/').fold(self.racine.clone(), |p, s| p.join(s))
    }

    pub fn lire(&self, rel: &str) -> String {
        fs::read_to_string(self.chemin(rel)).unwrap()
    }

    pub fn existe(&self, rel: &str) -> bool {
        self.chemin(rel).exists()
    }

    /// Ecrit un fichier avec un horodatage different (les tests vont plus vite que la milliseconde).
    pub fn ecrire(&self, rel: &str, contenu: &str) {
        let p = self.chemin(rel);
        fs::create_dir_all(p.parent().unwrap()).unwrap();
        fs::write(&p, contenu).unwrap();
        let plus_tard = std::time::SystemTime::now() + std::time::Duration::from_secs(5);
        fs::File::options().write(true).open(&p).unwrap().set_modified(plus_tard).unwrap();
    }
}

impl Drop for Bac {
    fn drop(&mut self) {
        hydria_sync_core::protection::lever_tout(&self.racine);
        let _ = fs::remove_dir_all(&self.racine);
    }
}

fn uuid_court() -> String {
    use std::time::{SystemTime, UNIX_EPOCH};
    let n = SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos();
    format!("{:x}{:x}", n, std::process::id())
}

pub const FICHE: &str = "Territoire/Analanjirofo/Soanierana/Ampasina/Fkt 1/Village 1/Ouvrage A/Dossier technique/Fiche A.xlsx";
