//! Compta d'avant 2025 : liste des classeurs Excel verrouillés et correction d'une cellule.
//!
//! Le XML de la feuille est modifié sur place et les autres parties du classeur recopiées telles quelles : macros et mise en forme intactes.

use std::fs::{self, File};
use std::io::{Read, Seek, Write};
use std::path::{Path, PathBuf};
use std::sync::Mutex;

use chrono::Local;
use quick_xml::events::Event;
use quick_xml::Reader;
use serde_json::{json, Value};
use unicode_normalization::UnicodeNormalization;
use zip::{ZipArchive, ZipWriter};

use crate::erreur::demande;
use crate::{chemins, Erreur, Resultat};

pub const DOSSIER: &str = r"C:\Dropbox\Ancien compta vérouillé";
const FEUILLES: &[&str] = &["GrandJournal", "Saisie compta"];
const CHAMPS: &[(&str, &str)] = &[("libelle", "Libellé"), ("numero_ouvrage", "N° ouvrage"), ("numero_pdo", "N° pdo")];

/// Une modification à la fois : deux écritures simultanées perdraient l'une des deux.
static VERROU: Mutex<()> = Mutex::new(());

pub fn classeurs(dossier: &Path) -> Vec<Value> {
    let mut fichiers: Vec<_> = fs::read_dir(dossier)
        .into_iter()
        .flatten()
        .filter_map(|e| Some(e.ok()?.path()))
        .filter(|p| p.is_file() && matches!(chemins::extension(p).as_str(), ".xlsx" | ".xlsm"))
        .collect();
    fichiers.sort_by_key(|p| chemins::nom(p).to_lowercase());
    fichiers.iter().map(|p| json!({"name": chemins::nom(p), "size": p.metadata().map(|m| m.len()).unwrap_or(0)})).collect()
}

/// Classeur de la liste, y compris si sa casse, ses accents ou son extension ont changé, à condition d'être seul à correspondre.
pub fn trouver(dossier: &Path, nom: &str) -> Option<PathBuf> {
    if nom.is_empty() || nom.contains(['/', '\\']) {
        return None;
    }
    let noms: Vec<String> = classeurs(dossier).iter().filter_map(|c| Some(c["name"].as_str()?.to_string())).collect();
    if noms.iter().any(|n| n == nom) {
        return Some(dossier.join(nom));
    }
    let cle = |n: &str| Path::new(n).file_stem().map(|s| s.to_string_lossy().nfkc().flat_map(char::to_lowercase).filter(|c| c.is_alphanumeric()).collect::<String>());
    let mut memes = noms.iter().filter(|n| cle(n) == cle(nom));
    let trouve = memes.next()?;
    memes.next().is_none().then(|| dossier.join(trouve))
}

fn excel(e: impl std::fmt::Display) -> Erreur {
    Erreur::Demande(format!("Classeur Excel illisible ({e}) ; l'original est intact"))
}

fn partie<R: Read + Seek>(zip: &mut ZipArchive<R>, nom: &str) -> Resultat<Vec<u8>> {
    let mut contenu = Vec::new();
    zip.by_name(nom).map_err(excel)?.read_to_end(&mut contenu)?;
    Ok(contenu)
}

/// Attributs d'une balise, noms sans préfixe.
fn attributs(e: &quick_xml::events::BytesStart) -> Vec<(String, String)> {
    e.attributes()
        .flatten()
        .map(|a| {
            let valeur = a.value.to_string();
            let valeur = quick_xml::escape::unescape(&valeur).map(|v| v.into_owned()).unwrap_or(valeur);
            (a.key.local_name().as_ref().to_string(), valeur)
        })
        .collect()
}

fn attribut(liste: &[(String, String)], nom: &str) -> Option<String> {
    liste.iter().find(|(n, _)| n == nom).map(|(_, v)| v.clone())
}

/// Parcourt le XML ; `action` reçoit chaque événement et rend `false` pour s'arrêter.
fn parcourir(xml: &[u8], mut action: impl FnMut(&Event) -> bool) -> Resultat<()> {
    let mut lecteur = Reader::from_reader(xml);
    let mut tampon = Vec::new();
    loop {
        let evenement = lecteur.read_event_into(&mut tampon).map_err(excel)?;
        if matches!(evenement, Event::Eof) || !action(&evenement) {
            return Ok(());
        }
        tampon.clear();
    }
}

fn texte(e: &Event) -> Option<String> {
    match e {
        Event::Text(t) => Some(t.to_string()),
        Event::CData(t) => Some(t.to_string()),
        Event::GeneralRef(r) => quick_xml::escape::unescape(&format!("&{};", &**r)).ok().map(|t| t.into_owned()),
        _ => None,
    }
}

/// Chemin de la feuille comptable dans le classeur.
fn feuille<R: Read + Seek>(zip: &mut ZipArchive<R>) -> Resultat<String> {
    let mut feuilles = Vec::new();
    parcourir(&partie(zip, "xl/workbook.xml")?, |e| {
        if let Event::Start(b) | Event::Empty(b) = e {
            if b.local_name().as_ref() == "sheet" {
                let a = attributs(b);
                // « id » est r:id, à distinguer de sheetId.
                feuilles.extend(attribut(&a, "name").zip(attribut(&a, "id")));
            }
        }
        true
    })?;
    let relation = FEUILLES.iter().find_map(|n| feuilles.iter().find(|(nom, _)| nom == n)).map(|(_, id)| id.clone());
    let relation = relation.ok_or_else(|| Erreur::Demande("Feuille comptable introuvable dans le classeur ; l'original est intact".into()))?;
    let mut cible = None;
    parcourir(&partie(zip, "xl/_rels/workbook.xml.rels")?, |e| {
        if let Event::Start(b) | Event::Empty(b) = e {
            let a = attributs(b);
            if attribut(&a, "Id").as_deref() == Some(&relation) {
                cible = attribut(&a, "Target");
            }
        }
        cible.is_none()
    })?;
    let cible = cible.ok_or_else(|| excel("relation de la feuille absente"))?;
    Ok(cible.strip_prefix('/').map_or_else(|| format!("xl/{cible}"), String::from))
}

/// Lettres de colonne des titres de la première ligne : « Libellé » -> « F ».
fn titres<R: Read + Seek>(zip: &mut ZipArchive<R>, xml: &[u8]) -> Resultat<Vec<(String, String)>> {
    // (colonne, texte, index dans les textes partagés ?)
    let mut cellules: Vec<(String, String, bool)> = Vec::new();
    let mut dans_valeur = false;
    parcourir(xml, |e| {
        match e {
            Event::Start(b) if b.local_name().as_ref() == "c" => {
                let a = attributs(b);
                let colonne = attribut(&a, "r").unwrap_or_default().trim_end_matches(|c: char| c.is_ascii_digit()).to_string();
                cellules.push((colonne, String::new(), attribut(&a, "t").as_deref() == Some("s")));
            }
            Event::Start(b) if matches!(b.local_name().as_ref(), "v" | "t") => dans_valeur = true,
            Event::End(b) if matches!(b.local_name().as_ref(), "v" | "t") => dans_valeur = false,
            Event::End(b) if b.local_name().as_ref() == "row" => return false,
            autre if dans_valeur => {
                if let (Some(t), Some(c)) = (texte(autre), cellules.last_mut()) {
                    c.1.push_str(&t);
                }
            }
            _ => {}
        }
        true
    })?;
    let mut partages = Vec::new();
    if let Some(dernier) = cellules.iter().filter(|c| c.2).filter_map(|c| c.1.trim().parse::<usize>().ok()).max() {
        let mut dans_texte = false;
        parcourir(&partie(zip, "xl/sharedStrings.xml")?, |e| {
            match e {
                Event::Start(b) if b.local_name().as_ref() == "si" => partages.push(String::new()),
                Event::Start(b) if b.local_name().as_ref() == "t" => dans_texte = true,
                Event::End(b) if b.local_name().as_ref() == "t" => dans_texte = false,
                Event::End(b) if b.local_name().as_ref() == "si" => return partages.len() <= dernier,
                autre if dans_texte => {
                    if let (Some(t), Some(p)) = (texte(autre), partages.last_mut()) {
                        p.push_str(&t);
                    }
                }
                _ => {}
            }
            true
        })?;
    }
    Ok(cellules
        .into_iter()
        .map(|(colonne, brut, partage)| {
            let titre = if partage { brut.trim().parse::<usize>().ok().and_then(|i| partages.get(i).cloned()).unwrap_or_default() } else { brut };
            (titre.trim().to_lowercase(), colonne)
        })
        .collect())
}

fn chercher(foin: &[u8], aiguille: &[u8], depuis: usize) -> Option<usize> {
    let premier = *aiguille.first()?;
    let mut i = depuis;
    while let Some(p) = foin.get(i..)?.iter().position(|o| *o == premier) {
        if foin[i + p..].starts_with(aiguille) {
            return Some(i + p);
        }
        i += p + 1;
    }
    None
}

/// Début, fin de la balise ouvrante et fin de la cellule `reference` (ex. F12).
fn cellule(xml: &[u8], reference: &str) -> Resultat<(usize, usize, usize)> {
    let motif = format!(" r=\"{reference}\"");
    let absente = || Erreur::Demande(format!("Cellule Excel {reference} absente de la ligne source ; l'original est intact"));
    let mut depuis = 0;
    while let Some(p) = chercher(xml, motif.as_bytes(), depuis) {
        let debut = xml[..p].iter().rposition(|o| *o == b'<').ok_or_else(absente)?;
        if xml[debut..].starts_with(b"<c ") {
            let balise = chercher(xml, b">", p).ok_or_else(absente)? + 1;
            let fin = if xml[balise - 2] == b'/' { balise } else { chercher(xml, b"</c>", balise).ok_or_else(absente)? + 4 };
            return Ok((debut, balise, fin));
        }
        depuis = p + 1;
    }
    Err(absente())
}

fn remplacer(xml: &[u8], reference: &str, valeur: &Value) -> Resultat<Vec<u8>> {
    let (debut, balise, fin) = cellule(xml, reference)?;
    let ouverture = String::from_utf8_lossy(&xml[debut..balise]).into_owned();
    let mut ouverture = ouverture.trim_end_matches('>').trim_end_matches('/').trim_end().to_string();
    if let Some(p) = ouverture.find(" t=\"") {
        let suite = ouverture[p + 4..].find('"').map_or(ouverture.len(), |q| p + 4 + q + 1);
        ouverture.replace_range(p..suite, "");
    }
    let contenu = match valeur {
        Value::String(t) => {
            // Sans t="inlineStr", Excel ignore le texte écrit dans la cellule.
            ouverture.push_str(" t=\"inlineStr\"");
            let propre: String = t.chars().filter(|c| matches!(*c as u32, 9 | 10 | 13 | 32..=0xD7FF | 0xE000..=0xFFFD | 0x10000..)).collect();
            let propre = propre.replace('&', "&amp;").replace('<', "&lt;").replace('>', "&gt;");
            format!("<is><t xml:space=\"preserve\">{propre}</t></is>")
        }
        Value::Null => String::new(),
        nombre => format!("<v>{nombre}</v>"),
    };
    Ok([&xml[..debut], format!("{ouverture}>{contenu}</c>").as_bytes(), &xml[fin..]].concat())
}

/// Valeur demandée pour un champ : libellé non vide, ou numéro positif (vide = effacer).
fn valeur(champ: &str, v: &Value) -> Resultat<Value> {
    if champ == "libelle" {
        let t = v.as_str().unwrap_or("").trim();
        if t.is_empty() || t.chars().count() > 500 {
            return demande("Le libellé doit contenir entre 1 et 500 caractères");
        }
        return Ok(t.into());
    }
    if v.is_null() || v.as_str().is_some_and(|s| s.trim().is_empty()) || v.as_i64() == Some(0) {
        return Ok(Value::Null);
    }
    let n = v.as_i64().or_else(|| v.as_str()?.trim().parse().ok()).filter(|n| *n > 0);
    n.map(Value::from).ok_or_else(|| Erreur::Demande("Les numéros ouvrage et pdo doivent être des entiers positifs".into()))
}

/// Corps : `{fichier, ligne_source, updates: {libelle?, numero_ouvrage?, numero_pdo?}}`.
pub fn modifier(dossier: &Path, corps: &Value) -> Resultat<Value> {
    let _verrou = VERROU.lock().unwrap_or_else(|e| e.into_inner());
    let chemin = trouver(dossier, corps["fichier"].as_str().unwrap_or("")).ok_or_else(|| Erreur::Demande("Classeur historique non autorisé ou introuvable".into()))?;
    let ligne = corps["ligne_source"].as_i64().or_else(|| corps["ligne_source"].as_str()?.parse().ok()).filter(|l| *l >= 2);
    let ligne = ligne.ok_or_else(|| Erreur::Demande("Numéro de ligne Excel invalide".into()))?;
    let demandes = corps["updates"].as_object().filter(|u| !u.is_empty() && u.keys().all(|c| CHAMPS.iter().any(|(n, _)| n == c)));
    let demandes = demandes.ok_or_else(|| Erreur::Demande("Champs de modification invalides".into()))?;

    let mut zip = ZipArchive::new(File::open(&chemin)?).map_err(excel)?;
    let feuille = feuille(&mut zip)?;
    let mut xml = partie(&mut zip, &feuille)?;
    let titres = titres(&mut zip, &xml)?;
    let mut attendus = Vec::new();
    for (champ, titre) in CHAMPS.iter().filter(|(c, _)| demandes.contains_key(*c)) {
        let colonne = titres.iter().find(|(t, _)| *t == titre.to_lowercase()).map(|(_, c)| c.clone());
        let reference = format!("{}{ligne}", colonne.ok_or_else(|| Erreur::Demande(format!("Colonne Excel manquante : {titre}")))?);
        xml = remplacer(&xml, &reference, &valeur(champ, &demandes[*champ])?)?;
        let (debut, _, fin) = cellule(&xml, &reference)?;
        attendus.push((reference, xml[debut..fin].to_vec()));
    }

    let sauvegarde = PathBuf::from(format!("{}.backup-{}", chemin.display(), Local::now().format("%Y%m%d-%H%M%S-%6f")));
    fs::copy(&chemin, &sauvegarde)?;
    let provisoire = dossier.join(format!(".hydria-edit-{}{}", Local::now().format("%H%M%S%6f"), chemins::extension(&chemin)));
    let resultat = ecrire(&mut zip, &provisoire, &feuille, &xml).and_then(|_| verifier(&provisoire, &feuille, zip.len(), &attendus));
    drop(zip);
    if let Err(e) = resultat.and_then(|_| Ok(fs::rename(&provisoire, &chemin)?)) {
        let _ = fs::remove_file(&provisoire);
        return Err(e);
    }
    Ok(json!({"success": true, "backup": chemins::nom(&sauvegarde), "fichier": chemins::nom(&chemin), "ligne_source": ligne}))
}

fn ecrire<R: Read + Seek>(zip: &mut ZipArchive<R>, cible: &Path, feuille: &str, xml: &[u8]) -> Resultat<()> {
    let mut sortie = ZipWriter::new(File::create(cible)?);
    for i in 0..zip.len() {
        let element = zip.by_index_raw(i).map_err(excel)?;
        if element.name().is_ok_and(|n| n == feuille) {
            let options = zip::write::SimpleFileOptions::default().compression_method(zip::CompressionMethod::Deflated).large_file(xml.len() > u32::MAX as usize);
            drop(element);
            sortie.start_file(feuille, options).map_err(excel)?;
            sortie.write_all(xml)?;
        } else {
            sortie.raw_copy_file(element).map_err(excel)?;
        }
    }
    sortie.finish().map_err(excel)?.sync_all()?;
    Ok(())
}

fn verifier(fichier: &Path, feuille: &str, nombre: usize, attendus: &[(String, Vec<u8>)]) -> Resultat<()> {
    let mut zip = ZipArchive::new(File::open(fichier)?).map_err(excel)?;
    // La lecture complète de chaque partie contrôle sa somme CRC.
    for i in 0..zip.len() {
        std::io::copy(&mut zip.by_index(i).map_err(excel)?, &mut std::io::sink())?;
    }
    let xml = partie(&mut zip, feuille)?;
    let conforme = zip.len() == nombre && attendus.iter().all(|(r, contenu)| cellule(&xml, r).is_ok_and(|(debut, _, fin)| xml[debut..fin] == contenu[..]));
    if conforme { Ok(()) } else { Err(Erreur::Interne("La vérification après écriture a échoué ; l'original est intact".into())) }
}

#[cfg(test)]
mod tests {
    use super::*;

    const XML: &[u8] = br#"<row r="1"><c r="A1" t="s"><v>0</v></c></row><row r="2"><c r="A2" s="4" t="s"><v>7</v></c><c r="B2" s="5"/><c r="B22"><v>1</v></c></row>"#;

    #[test]
    fn remplace_la_bonne_cellule() {
        let xml = remplacer(XML, "A2", &json!("a < b & c")).unwrap();
        assert!(String::from_utf8_lossy(&xml).contains(r#"<c r="A2" s="4" t="inlineStr"><is><t xml:space="preserve">a &lt; b &amp; c</t></is></c><c r="B2" s="5"/>"#));
        let xml = remplacer(XML, "B2", &json!(12)).unwrap();
        assert!(String::from_utf8_lossy(&xml).contains(r#"<c r="B2" s="5"><v>12</v></c><c r="B22"><v>1</v></c>"#));
        assert!(remplacer(XML, "C2", &json!(1)).is_err());
    }

    #[test]
    fn valeurs_controlees() {
        assert!(valeur("libelle", &json!("  ")).is_err());
        assert_eq!(valeur("numero_pdo", &json!("12")).unwrap(), json!(12));
        assert_eq!(valeur("numero_pdo", &json!("")).unwrap(), Value::Null);
        assert!(valeur("numero_ouvrage", &json!(-1)).is_err());
    }
}
