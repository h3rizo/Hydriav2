//! Range les scans nommés par numéro Rec et les rattache aux écritures d'un mois : port de `ranger_scans_diamex.py`.
//!
//! `analyser` ne modifie rien. `executer` refait l'analyse, puis : sauvegarde de la base, copie vérifiée, lien dans DATA.Scan, envoi au serveur.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::fs::{self, File};
use std::io::Read;
use std::path::{Path, PathBuf};

use chrono::{Datelike, Local};
use serde::Serialize;
use serde_json::Value;
use sha2::{Digest, Sha256};

use crate::access::{bornes_mois, Base, Valeur};
use crate::erreur::demande;
use crate::hydria::Hydria;
use crate::scans::{self, Lots, Scan, Suivi};
use crate::{chemins, Erreur, Resultat};

const EXTENSIONS: &[&str] = &[".pdf", ".tif", ".tiff", ".jpg", ".jpeg", ".png"];

/// Numéro Rec en centièmes : 149 = 14900, 207,01 = 20701.
type Rec = i64;

pub fn lire_rec(texte: &str) -> Option<Rec> {
    let texte = texte.trim().replace(',', ".");
    let (entier, decimales) = texte.split_once('.').unwrap_or((&texte, "0"));
    let chiffres = |t: &str| !t.is_empty() && t.bytes().all(|b| b.is_ascii_digit());
    if !chiffres(entier) || !chiffres(decimales) || decimales.len() > 2 || entier.len() > 9 {
        return None;
    }
    let centiemes: i64 = decimales.parse().ok()?;
    Some(entier.parse::<i64>().ok()? * 100 + if decimales.len() == 1 { centiemes * 10 } else { centiemes })
}

/// Usage DiameX : 149, ou 207,01 pour une ligne 00SPLIT.
pub fn format_rec(rec: Rec) -> String {
    if rec % 100 == 0 { (rec / 100).to_string() } else { format!("{},{:02}", rec / 100, rec % 100) }
}

/// « 142,218 207.01 » : la virgule sépare, le point marque les décimales.
fn lire_exclus(texte: &str) -> Resultat<BTreeSet<Rec>> {
    texte
        .split([',', ';', ' ', '\t', '\n'])
        .filter(|m| !m.is_empty())
        .map(|m| lire_rec(m).ok_or_else(|| Erreur::Demande(format!("Rec à exclure invalide : {m}"))))
        .collect()
}

fn normaliser_lien(valeur: &str) -> String {
    valeur.trim().trim_matches('#').replace('/', "\\").to_lowercase()
}

fn empreinte(fichier: &Path) -> Resultat<String> {
    let mut lecture = File::open(fichier)?;
    let mut calcul = Sha256::new();
    let mut bloc = vec![0; 1024 * 1024];
    loop {
        let n = lecture.read(&mut bloc)?;
        if n == 0 {
            return Ok(calcul.finalize().iter().map(|o| format!("{o:02x}")).collect());
        }
        calcul.update(&bloc[..n]);
    }
}

#[derive(Debug, Clone)]
struct LigneData {
    id: i64,
    rec: Option<Rec>,
    prog: String,
    cat: String,
    description: String,
    montant: f64,
    scan: String,
}

impl LigneData {
    /// Même règle qu'Hydria : 00BOOK et 00PERS n'exigent pas de justificatif.
    fn exige_scan(&self) -> bool {
        !self.cat.contains("00BOOK") && !self.cat.contains("00PERS")
    }
}

#[derive(Debug, Clone, PartialEq)]
struct Element {
    id: i64,
    rec: Rec,
    rec_scan: Rec,
    source: PathBuf,
    lien: String,
    description: String,
    montant: f64,
}

#[derive(Debug, Default)]
struct Plan {
    rattacher: Vec<Element>,
    deja: Vec<Element>,
    autre_lien: Vec<(Element, String)>,
    sans_ligne: Vec<Rec>,
    identiques: Vec<Vec<Rec>>,
    sans_scan: Vec<LigneData>,
    erreurs: Vec<String>,
}

#[derive(serde::Deserialize)]
pub struct Demande {
    pub dossier: String,
    pub base: String,
    /// AAAA-MM.
    pub mois: String,
    #[serde(default)]
    pub exclure: String,
}

#[derive(Debug, Serialize)]
pub struct LigneVue {
    pub id: i64,
    pub rec: String,
    pub description: String,
    pub montant: f64,
    pub fichier: String,
}

/// Ce qui sera fait, ce qui ne le sera pas et pourquoi : l'écran affiche tout avant le bouton « Lancer ».
#[derive(Debug, Default, Serialize)]
pub struct Apercu {
    pub scans: usize,
    pub a_rattacher: Vec<LigneVue>,
    /// Scans liés dans Access mais absents du serveur (import fait à la main, envoi interrompu).
    pub a_envoyer: Vec<LigneVue>,
    pub deja: usize,
    /// Scans liés dans Access mais absents du dossier DiameX : ils seront recopiés.
    pub a_recopier: Vec<LigneVue>,
    pub sans_justificatif: Vec<LigneVue>,
    pub sans_ligne: Vec<String>,
    pub identiques: Vec<Vec<String>>,
    pub autre_lien: Vec<LigneVue>,
    pub problemes: Vec<String>,
    /// Scans déjà en place mais différents : base ou mois sans doute erroné, exécution refusée.
    pub bloquants: Vec<String>,
    /// Vide si le serveur a répondu.
    pub serveur: String,
}

impl Apercu {
    pub fn rien_a_faire(&self) -> bool {
        self.a_rattacher.is_empty() && self.a_envoyer.is_empty() && self.a_recopier.is_empty()
    }
}

#[derive(Debug, Serialize)]
pub struct Bilan {
    pub sauvegarde: String,
    pub copies: usize,
    pub liens: usize,
    pub envoyes: u64,
    pub restent_a_envoyer: Vec<String>,
    pub erreurs: Vec<String>,
}

type Scans = BTreeMap<Rec, PathBuf>;

fn lister(dossier: &Path) -> Resultat<(Scans, Vec<String>)> {
    if !dossier.is_dir() {
        return Err(Erreur::Introuvable(format!("Dossier introuvable : {}", dossier.display())));
    }
    let mut fichiers: Vec<PathBuf> = fs::read_dir(dossier)?.filter_map(|e| Some(e.ok()?.path())).filter(|p| p.is_file()).collect();
    fichiers.sort();
    let (mut retenus, mut problemes) = (Scans::new(), Vec::new());
    for fichier in fichiers {
        let extension = chemins::extension(&fichier);
        if !EXTENSIONS.contains(&extension.as_str()) {
            continue;
        }
        let nom = chemins::nom(&fichier);
        let Some(rec) = fichier.file_stem().and_then(|n| lire_rec(&n.to_string_lossy())) else {
            problemes.push(format!("{nom} : le nom n'est pas un numéro Rec"));
            continue;
        };
        if let Some(premier) = retenus.get(&rec) {
            problemes.push(format!("{nom} : Rec {} déjà fourni par {}", format_rec(rec), chemins::nom(premier)));
            continue;
        }
        let mut debut = Vec::new();
        File::open(&fichier)?.take(1024).read_to_end(&mut debut)?;
        if debut.is_empty() {
            problemes.push(format!("{nom} : fichier vide"));
        } else if extension == ".pdf" && !debut.trim_ascii_start().starts_with(b"%PDF-") {
            problemes.push(format!("{nom} : ce n'est pas un PDF valide"));
        } else {
            retenus.insert(rec, fichier);
        }
    }
    Ok((retenus, problemes))
}

fn lire_lignes(base: &Path, mois: &str) -> Resultat<Vec<LigneData>> {
    let (debut, fin) = bornes_mois(mois)?;
    let table = Base::lecture(base)?.lire(
        "SELECT [ID], [Rec], [Prog], [Cat], [Description], [In], [Out], [Scan] FROM [DATA] WHERE [DateM] >= ? AND [DateM] < ? ORDER BY [Rec], [ID]",
        &[Valeur::jour(debut), Valeur::jour(fin)],
    )?;
    Ok(table
        .lignes
        .iter()
        .map(|l| LigneData {
            id: l[0].entier().unwrap_or(0),
            rec: l[1].nombre().map(|n| (n * 100.0).round() as i64),
            prog: l[2].texte().trim().to_string(),
            cat: l[3].texte(),
            description: l[4].texte(),
            montant: l[5].nombre().filter(|m| *m != 0.0).or(l[6].nombre()).unwrap_or(0.0),
            scan: l[7].texte(),
        })
        .collect())
}

/// Associe les scans aux lignes. Une ligne 00SPLIT (149,01) sans fichier propre prend le scan du Rec entier (149).
fn construire(lignes: &[LigneData], scans: &Scans, empreintes: &HashMap<Rec, String>, periode: &str, exclus: &BTreeSet<Rec>) -> Plan {
    let mut plan = Plan::default();
    let mut groupes: BTreeMap<&str, Vec<Rec>> = BTreeMap::new();
    for rec in scans.keys().filter(|r| !exclus.contains(r)) {
        groupes.entry(&empreintes[rec]).or_default().push(*rec);
    }
    plan.identiques = groupes.into_values().filter(|g| g.len() > 1).collect();
    plan.identiques.sort();
    let ecartes: HashSet<Rec> = plan.identiques.iter().flatten().chain(exclus).copied().collect();
    let mut servis = HashSet::new();
    for ligne in lignes {
        let Some(rec) = ligne.rec else { continue };
        let entier = rec - rec % 100;
        let source = [rec, entier].into_iter().find(|r| scans.contains_key(r));
        servis.extend(source);
        let actuel = normaliser_lien(&ligne.scan);
        let Some(rec_scan) = source.filter(|r| !ecartes.contains(r)) else {
            if actuel.is_empty() && ligne.exige_scan() {
                plan.sans_scan.push(ligne.clone());
            }
            continue;
        };
        if ligne.prog.is_empty() || ligne.prog.contains(['\\', '/', ':', '*', '?', '"', '<', '>', '|']) {
            plan.erreurs.push(format!("Rec {} (ligne {}) : Prog vide ou invalide", format_rec(rec), ligne.id));
            continue;
        }
        let (fichier, prog) = (&scans[&rec_scan], &ligne.prog);
        let lien = format!(".\\{prog}.Scan\\{periode}\\{prog}.{periode}.{}{}", format_rec(rec_scan), chemins::extension(fichier));
        let element = Element { id: ligne.id, rec, rec_scan, source: fichier.clone(), lien, description: ligne.description.clone(), montant: ligne.montant };
        if actuel.is_empty() {
            plan.rattacher.push(element);
        } else if actuel == normaliser_lien(&element.lien) {
            plan.deja.push(element);
        } else {
            plan.autre_lien.push((element, ligne.scan.clone()));
        }
    }
    plan.sans_ligne = scans.keys().copied().filter(|r| !servis.contains(r) && !exclus.contains(r)).collect();
    plan
}

struct Analyse {
    base: PathBuf,
    plan: Plan,
    empreintes: HashMap<Rec, String>,
    /// Lignes liées dont le scan n'est pas sur le serveur.
    absents: Vec<Element>,
    /// Lignes liées dont le scan n'est pas dans le dossier.
    a_recopier: Vec<Element>,
    apercu: Apercu,
}

fn vue(e: &Element) -> LigneVue {
    LigneVue { id: e.id, rec: format_rec(e.rec), description: e.description.clone(), montant: e.montant, fichier: chemins::nom(&e.source) }
}

fn vers_scans(base: &Path, elements: &[Element]) -> Vec<Scan> {
    elements.iter().filter_map(|e| Some(Scan { id: e.id, valeur: e.lien.clone(), fichier: chemins::scan(base, &e.lien)? })).collect()
}

fn etudier(hydria: &Hydria, d: &Demande) -> Resultat<Analyse> {
    let base = chemins::normaliser(d.base.trim().trim_matches('"'));
    let (debut, _) = bornes_mois(&d.mois)?;
    // DiameX nomme ses dossiers « 2026-9 », sans zéro.
    let periode = format!("{}-{}", debut.year(), debut.month());
    let exclus = lire_exclus(&d.exclure)?;
    let (trouves, problemes) = lister(&chemins::normaliser(d.dossier.trim().trim_matches('"')))?;
    let empreintes = trouves.iter().map(|(r, f)| Ok((*r, empreinte(f)?))).collect::<Resultat<HashMap<_, _>>>()?;
    let lignes = lire_lignes(&base, &d.mois)?;
    if lignes.is_empty() {
        return demande(format!("Aucune écriture en {} dans cette base", d.mois));
    }
    let plan = construire(&lignes, &trouves, &empreintes, &periode, &exclus);

    let mut bloquants = BTreeSet::new();
    let a_recopier: Vec<Element> = plan.deja.iter().filter(|e| chemins::scan(&base, &e.lien).is_some_and(|c| !c.exists())).cloned().collect();
    for e in plan.deja.iter().chain(&plan.rattacher) {
        let taille = |p: &Path| p.metadata().map(|m| m.len()).ok();
        let en_place = chemins::scan(&base, &e.lien).and_then(|c| taille(&c));
        if en_place.is_some() && en_place != taille(&e.source) {
            bloquants.insert(e.rec_scan);
        }
    }
    let (absents, serveur) = match scans::presents(hydria, &chemins::nom(&base), &vers_scans(&base, &plan.deja), &|_, _| {}) {
        Ok(presents) => (plan.deja.iter().filter(|e| !presents.contains(&e.id)).cloned().collect(), String::new()),
        Err(e) => (Vec::new(), e.to_string()),
    };
    let recs = |r: &[Rec]| r.iter().copied().map(format_rec).collect::<Vec<_>>();
    let apercu = Apercu {
        scans: trouves.len(),
        a_rattacher: plan.rattacher.iter().map(vue).collect(),
        a_envoyer: absents.iter().map(vue).collect(),
        deja: plan.deja.len(),
        a_recopier: a_recopier.iter().map(vue).collect(),
        sans_justificatif: plan
            .sans_scan
            .iter()
            .map(|l| LigneVue { id: l.id, rec: format_rec(l.rec.unwrap_or(0)), description: l.description.clone(), montant: l.montant, fichier: String::new() })
            .collect(),
        sans_ligne: recs(&plan.sans_ligne),
        identiques: plan.identiques.iter().map(|g| recs(g)).collect(),
        autre_lien: plan.autre_lien.iter().map(|(e, actuel)| LigneVue { fichier: actuel.clone(), ..vue(e) }).collect(),
        problemes: problemes.into_iter().chain(plan.erreurs.iter().cloned()).collect(),
        bloquants: bloquants.into_iter().map(format_rec).collect(),
        serveur,
    };
    Ok(Analyse { base, plan, empreintes, absents, a_recopier, apercu })
}

/// Lecture seule.
pub fn analyser(hydria: &Hydria, d: &Demande) -> Resultat<Apercu> {
    Ok(etudier(hydria, d)?.apercu)
}

fn sauvegarder(base: &Path, dossier: &Path) -> Resultat<PathBuf> {
    fs::create_dir_all(dossier)?;
    let nom = base.file_stem().map(|n| n.to_string_lossy().into_owned()).unwrap_or_default();
    let cible = dossier.join(format!("{nom}.{}{}", Local::now().format("%Y%m%d-%H%M%S"), chemins::extension(base)));
    if fs::copy(base, &cible)? != base.metadata()?.len() {
        return Err(Erreur::Interne("Sauvegarde de la base incomplète : rien n'a été modifié".into()));
    }
    Ok(cible)
}

/// Copie vérifiée ; un fichier différent déjà en place n'est jamais remplacé.
fn copier(source: &Path, cible: &Path, attendue: &str) -> Resultat<bool> {
    if cible.exists() {
        return if empreinte(cible)? == attendue { Ok(false) } else { Err(Erreur::Conflit(format!("{} existe déjà avec un autre contenu", chemins::nom(cible)))) };
    }
    if let Some(dossier) = cible.parent() {
        fs::create_dir_all(dossier)?;
    }
    let provisoire = cible.with_extension("part");
    fs::copy(source, &provisoire)?;
    if empreinte(&provisoire)? != attendue {
        let _ = fs::remove_file(&provisoire);
        return Err(Erreur::Interne(format!("Copie incorrecte de {}", chemins::nom(source))));
    }
    fs::rename(&provisoire, cible)?;
    Ok(true)
}

/// Tout ou rien, et seulement sur les lignes sans scan.
fn ecrire_liens(base: &Path, elements: &[Element]) -> Resultat<()> {
    let base = Base::ecriture(base)?;
    for e in elements {
        let n = base.executer("UPDATE [DATA] SET [Scan] = ? WHERE [ID] = ? AND ([Scan] IS NULL OR [Scan] = '')", &[Valeur::from(e.lien.as_str()), Valeur::Entier(e.id)])?;
        if n != 1 {
            return Err(Erreur::Conflit(format!("Rec {} modifié entre-temps dans Access : aucun lien écrit", format_rec(e.rec))));
        }
    }
    base.valider()
}

pub fn executer(hydria: &Hydria, d: &Demande, sauvegardes: &Path, suivi: Suivi) -> Resultat<Bilan> {
    let a = etudier(hydria, d)?;
    if !a.apercu.bloquants.is_empty() {
        return Err(Erreur::Conflit(format!("Des scans différents sont déjà en place (Rec {}) : mauvaise base ou mauvais mois ? Rien n'a été modifié", a.apercu.bloquants.join(", "))));
    }
    if a.apercu.rien_a_faire() && a.apercu.serveur.is_empty() {
        return demande("Rien à faire : tout est déjà rangé, lié et envoyé");
    }
    let mut bilan = Bilan { sauvegarde: String::new(), copies: 0, liens: 0, envoyes: 0, restent_a_envoyer: vec![], erreurs: vec![] };
    if !a.plan.rattacher.is_empty() {
        suivi("sauvegarde", Value::Null);
        bilan.sauvegarde = sauvegarder(&a.base, sauvegardes)?.to_string_lossy().into_owned();
    }
    suivi("copie", Value::Null);
    let uniques: BTreeMap<&str, &Element> = a.plan.rattacher.iter().chain(&a.a_recopier).map(|e| (e.lien.as_str(), e)).collect();
    for (lien, e) in uniques {
        let cible = chemins::scan(&a.base, lien).ok_or_else(|| Erreur::Interne("Lien de scan vide".into()))?;
        bilan.copies += copier(&e.source, &cible, &a.empreintes[&e.rec_scan])? as usize;
    }
    if !a.plan.rattacher.is_empty() {
        suivi("liens", Value::Null);
        ecrire_liens(&a.base, &a.plan.rattacher)?;
        bilan.liens = a.plan.rattacher.len();
    }
    suivi("envoi", Value::Null);
    // Serveur injoignable pendant l'analyse : tout ce qui est lié est à revérifier.
    let liees: &[Element] = if a.apercu.serveur.is_empty() { &a.absents } else { &a.plan.deja };
    let elements: Vec<Element> = a.plan.rattacher.iter().chain(liees).cloned().collect();
    let nom = chemins::nom(&a.base);
    let envoi = scans::envoyer(hydria, &nom, vers_scans(&a.base, &elements), 0, Lots::lire(&Value::Null, &Value::Null), suivi);
    bilan.envoyes = envoi["uploaded"].as_u64().unwrap_or(0);
    bilan.erreurs = envoi["errors"].as_array().into_iter().flatten().filter_map(|e| Some(e.as_str()?.to_string())).collect();
    // Le serveur est relu : seul un scan réellement présent compte comme envoyé.
    match scans::presents(hydria, &nom, &vers_scans(&a.base, &elements), &|_, _| {}) {
        Ok(presents) => bilan.restent_a_envoyer = elements.iter().filter(|e| !presents.contains(&e.id)).map(|e| format_rec(e.rec)).collect(),
        Err(e) => bilan.erreurs.push(e.to_string()),
    }
    Ok(bilan)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ligne(id: i64, rec: Rec, cat: &str, scan: &str) -> LigneData {
        LigneData { id, rec: Some(rec), prog: "EHA-X".into(), cat: cat.into(), description: String::new(), montant: 0.0, scan: scan.into() }
    }

    fn plan(lignes: &[LigneData], scans: &[(Rec, &str, &str)], exclus: &[Rec]) -> Plan {
        let fichiers = scans.iter().map(|(r, f, _)| (*r, PathBuf::from(f))).collect();
        let empreintes = scans.iter().map(|(r, _, e)| (*r, e.to_string())).collect();
        construire(lignes, &fichiers, &empreintes, "2026-9", &exclus.iter().copied().collect())
    }

    #[test]
    fn numeros_rec() {
        assert_eq!(lire_rec("149"), Some(14900));
        assert_eq!(lire_rec("207,01"), Some(20701));
        assert_eq!(lire_rec("207.1"), Some(20710));
        for faux in ["", "a", "1.234", "-3", "3 bis", "1,"] {
            assert_eq!(lire_rec(faux), None, "{faux}");
        }
        assert_eq!((format_rec(14900), format_rec(20701)), ("149".into(), "207,01".into()));
        assert_eq!(lire_exclus("142,218 207.01").unwrap(), BTreeSet::from([14200, 21800, 20701]));
        assert!(lire_exclus("abc").is_err());
    }

    #[test]
    fn une_ligne_decoupee_prend_le_scan_du_rec_entier() {
        let p = plan(&[ligne(1, 14900, "606100", ""), ligne(2, 14901, "606100", "")], &[(14900, "149.PDF", "a")], &[]);
        assert_eq!(p.rattacher.iter().map(|e| (e.id, e.lien.as_str())).collect::<Vec<_>>(), [
            (1, ".\\EHA-X.Scan\\2026-9\\EHA-X.2026-9.149.pdf"),
            (2, ".\\EHA-X.Scan\\2026-9\\EHA-X.2026-9.149.pdf"),
        ]);
    }

    #[test]
    fn un_scan_deja_lie_n_est_jamais_remplace() {
        let lien = "#./EHA-X.Scan/2026-9/EHA-X.2026-9.1.pdf#";
        let p = plan(&[ligne(1, 100, "606100", lien), ligne(2, 200, "606100", ".\\autre.pdf")], &[(100, "1.pdf", "a"), (200, "2.pdf", "b")], &[]);
        assert_eq!((p.rattacher.len(), p.deja.len(), p.autre_lien.len()), (0, 1, 1));
    }

    #[test]
    fn fichiers_identiques_exclus_et_sans_ligne() {
        let lignes = [ligne(1, 100, "606100", ""), ligne(2, 200, "00PERS", ""), ligne(3, 300, "606100", "")];
        let scans = [(100, "1.pdf", "x"), (200, "2.pdf", "x"), (300, "3.pdf", "y"), (900, "9.pdf", "z")];
        let p = plan(&lignes, &scans, &[]);
        assert_eq!(p.identiques, [[100, 200]]);
        assert_eq!(p.rattacher.iter().map(|e| e.id).collect::<Vec<_>>(), [3]);
        assert_eq!(p.sans_scan.iter().map(|l| l.id).collect::<Vec<_>>(), [1], "00PERS n'exige pas de justificatif");
        assert_eq!(p.sans_ligne, [900]);
        let p = plan(&lignes, &scans, &[200]);
        assert_eq!(p.rattacher.iter().map(|e| e.id).collect::<Vec<_>>(), [1, 3]);
    }

    #[test]
    fn la_copie_refuse_d_ecraser() {
        let dossier = tempfile::tempdir().unwrap();
        let (source, cible) = (dossier.path().join("1.pdf"), dossier.path().join("rangé/1.pdf"));
        fs::write(&source, b"%PDF-1").unwrap();
        let attendue = empreinte(&source).unwrap();
        assert!(copier(&source, &cible, &attendue).unwrap());
        assert!(!copier(&source, &cible, &attendue).unwrap(), "déjà en place");
        fs::write(&cible, b"autre").unwrap();
        assert!(matches!(copier(&source, &cible, &attendue), Err(Erreur::Conflit(_))));
        assert_eq!(fs::read(&cible).unwrap(), b"autre");
    }
}
