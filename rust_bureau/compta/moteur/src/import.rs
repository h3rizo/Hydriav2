//! Import DiameX : lecture d'Access, envoi par lots au serveur, puis envoi des scans. Suivi interrogeable par la page.

use std::collections::{HashMap, HashSet};
use std::path::Path;
use std::sync::Mutex;

use chrono::Utc;
use serde_json::{json, Map, Value};

use crate::hydria::Hydria;
use crate::lecture::{self, Contenu, Ligne};
use crate::scans::{self, Lots, Scan, Suivi};
use crate::{chemins, Erreur, Resultat};

const LOT_LIGNES: usize = 1000;
const EVENEMENTS_MAX: usize = 500;

pub struct Demande {
    fichiers: Vec<Value>,
    employe: String,
    avec_scans: bool,
    mois: Vec<String>,
    lots: Lots,
}

impl Demande {
    pub fn lire(corps: &Value) -> Resultat<Self> {
        let fichiers = corps["files"].as_array().filter(|f| !f.is_empty()).cloned().ok_or_else(|| Erreur::Demande("Aucun fichier à importer".into()))?;
        Ok(Self {
            fichiers,
            employe: corps["employe_surnom"].as_str().map(str::trim).filter(|s| !s.is_empty()).unwrap_or("INCONNU").to_string(),
            avec_scans: corps["import_scans"].as_bool().unwrap_or(false),
            mois: corps["selected_months"].as_array().into_iter().flatten().filter_map(|m| Some(m.as_str()?.to_string())).collect(),
            lots: Lots::lire(&corps["scan_batch_size"], &corps["scan_batch_retries"]),
        })
    }

    pub fn total(&self) -> usize {
        self.fichiers.len()
    }
}

/// Envoie les lignes par lots de 1 000. Le dernier lot porte la liste complète, pour que le serveur retire les lignes supprimées d'Access.
fn envoyer(hydria: &Hydria, chemin: &Path, nom: &str, contenu: &Contenu, demande: &Demande) -> Value {
    let cles: Vec<_> = contenu
        .data
        .iter()
        .filter(|l| l.get("ID").is_some_and(|v| !v.is_null()))
        .map(|l| json!({"prog": l.get("Prog"), "id_access": l["ID"]}))
        .collect();
    let lots: Vec<&[Ligne]> = if contenu.data.is_empty() { vec![&[]] } else { contenu.data.chunks(LOT_LIGNES).collect() };
    let mut dernier = Map::new();
    for (i, lot) in lots.iter().enumerate() {
        let soldes: &[Ligne] = if i == 0 { &contenu.soldes } else { &[] };
        let mut champs = vec![
            ("file_path", chemin.to_string_lossy().into_owned()),
            ("fichier_nom", nom.to_string()),
            ("data_rows", json!(lot).to_string()),
            ("soldes_rows", json!(soldes).to_string()),
            ("employe_surnom", demande.employe.clone()),
            ("chunk_index", (i + 1).to_string()),
            ("chunk_count", lots.len().to_string()),
            ("selected_months", demande.mois.join(",")),
        ];
        if i + 1 == lots.len() {
            champs.push(("all_entry_keys", Value::Array(cles.clone()).to_string()));
        }
        let mut resultat = Map::from_iter([("success".to_string(), json!(false)), ("chunk_index".into(), json!(i + 1)), ("chunk_count".into(), json!(lots.len()))]);
        match hydria.multipart("/comptabilite/api/import-from-access/", &champs, &[], 300) {
            Err(e) => {
                resultat.insert("text".into(), e.to_string().into());
                resultat.insert("error".into(), e.to_string().into());
                return Value::Object(resultat);
            }
            Ok(r) => {
                resultat.insert("status_code".into(), r.code.into());
                resultat.insert("text".into(), r.texte.chars().take(1000).collect::<String>().into());
                match r.json() {
                    Some(Value::Object(corps)) if r.code == 200 => resultat.extend(corps),
                    _ => {
                        let erreur = if r.code == 200 { "Réponse du serveur illisible".to_string() } else { format!("HTTP {}", r.code) };
                        resultat.insert("error".into(), erreur.into());
                    }
                }
            }
        }
        if resultat["success"] != true {
            return Value::Object(resultat);
        }
        dernier = resultat;
    }
    Value::Object(dernier)
}

/// Scans présents sur le disque, et nombre de fichiers introuvables.
pub fn scans_des_lignes(base: &Path, lignes: &[Ligne]) -> (Vec<Scan>, usize) {
    let (mut trouves, mut absents, mut vus) = (Vec::new(), 0, HashSet::new());
    for ligne in lignes {
        let (Some(id), Some(valeur)) = (ligne.get("ID").and_then(Value::as_i64), ligne.get("Scan").and_then(Value::as_str)) else { continue };
        if vus.contains(&id) {
            continue;
        }
        let Some(fichier) = chemins::scan(base, valeur) else { continue };
        if fichier.is_file() {
            vus.insert(id);
            trouves.push(Scan { id, valeur: valeur.trim().to_string(), fichier });
        } else {
            absents += 1;
        }
    }
    (trouves, absents)
}

pub fn traiter(hydria: &Hydria, demande: &Demande, suivi: Suivi) -> Value {
    let total = demande.total();
    suivi(
        "start",
        json!({"total_files": total, "import_scans": demande.avec_scans, "selected_months": demande.mois, "scan_batch_size": demande.lots.taille,
            "scan_batch_retries": demande.lots.reprises}),
    );
    let mut resultats = Vec::with_capacity(total);
    for (i, element) in demande.fichiers.iter().enumerate() {
        let brut = element["path"].as_str().unwrap_or("");
        let chemin = chemins::normaliser(brut);
        let nom = element["nom"].as_str().filter(|n| !n.is_empty()).map_or_else(|| chemins::nom(&chemin), String::from);
        let commun = |details: Value| {
            let mut tout = json!({"file_index": i + 1, "total_files": total, "nom": nom});
            if let (Some(t), Value::Object(d)) = (tout.as_object_mut(), details) {
                t.extend(d);
            }
            tout
        };
        let mut resultat = Map::from_iter([("nom".to_string(), json!(nom)), ("path".into(), json!(chemin.to_string_lossy())), ("success".into(), json!(false))]);
        suivi("file_start", commun(json!({"path": chemin.to_string_lossy()})));
        suivi("file_reading", commun(json!({})));
        match lecture::lire(&chemin, &demande.mois) {
            Err(e) => {
                resultat.insert("error".into(), e.to_string().into());
            }
            Ok(contenu) => {
                suivi("file_read", commun(json!({"data_rows": contenu.data.len(), "soldes_rows": contenu.soldes.len()})));
                let reponse = envoyer(hydria, &chemin, &nom, &contenu, demande);
                let succes = reponse["success"] == true;
                let erreur = if succes { json!("") } else { reponse.get("error").or(reponse.get("text")).cloned().unwrap_or_default() };
                suivi("file_imported", commun(json!({"success": succes, "status_code": reponse["status_code"], "error": erreur})));
                if let Value::Object(r) = reponse {
                    resultat.extend(r);
                }
                if succes && demande.avec_scans {
                    let (trouves, absents) = scans_des_lignes(&chemin, &contenu.data);
                    let bilan = scans::envoyer(hydria, &nom, trouves, absents, demande.lots, &|nature, details| suivi(nature, commun(details)));
                    if bilan["success"] != true {
                        resultat.insert("success".into(), json!(false));
                    }
                    resultat.insert("scan_upload".into(), bilan);
                } else if succes || demande.avec_scans {
                    suivi("scan_skipped", commun(json!({"reason": if succes { "disabled" } else { "accounting_error" }})));
                }
            }
        }
        suivi(
            "file_done",
            commun(json!({"success": resultat["success"], "error": resultat.get("error").cloned().unwrap_or(json!("")), "scan_upload": resultat.get("scan_upload")})),
        );
        resultats.push(Value::Object(resultat));
    }
    let succes = resultats.iter().all(|r| r["success"] == true);
    suivi("done", json!({"success": succes, "results": resultats}));
    json!({"ok": true, "success": succes, "results": resultats})
}

/// Imports en cours ou finis : la page interroge `/import-status/`, même après une mise en veille.
#[derive(Default)]
pub struct Travaux(Mutex<HashMap<String, Travail>>);

struct Travail {
    fini: bool,
    debut: f64,
    maj: f64,
    total: usize,
    avec_scans: bool,
    evenements: Vec<Value>,
    /// Événements déjà retirés du début : les numéros demandés par la page restent valables.
    retires: usize,
    resultat: Option<Value>,
    erreur: String,
}

fn instant() -> f64 {
    Utc::now().timestamp_millis() as f64 / 1000.0
}

pub fn evenement(nature: &str, details: Value) -> Value {
    let mut e = json!({"type": nature, "timestamp": instant()});
    if let (Some(e), Value::Object(d)) = (e.as_object_mut(), details) {
        e.extend(d);
    }
    e
}

impl Travaux {
    fn avec<T>(&self, id: &str, action: impl FnOnce(&mut Travail) -> T) -> Option<T> {
        self.0.lock().unwrap_or_else(|e| e.into_inner()).get_mut(id).map(action)
    }

    pub fn demarrer(&self, id: &str, demande: &Demande) -> Resultat<()> {
        let mut travaux = self.0.lock().unwrap_or_else(|e| e.into_inner());
        if travaux.get(id).is_some_and(|t| !t.fini) {
            return Err(Erreur::Conflit("Cet import est déjà en cours".into()));
        }
        let debut = instant();
        travaux.insert(
            id.to_string(),
            Travail { fini: false, debut, maj: debut, total: demande.total(), avec_scans: demande.avec_scans, evenements: vec![], retires: 0, resultat: None, erreur: String::new() },
        );
        Ok(())
    }

    pub fn noter(&self, id: &str, nature: &str, details: Value) {
        self.avec(id, |t| {
            t.maj = instant();
            t.evenements.push(evenement(nature, details));
            let trop = t.evenements.len().saturating_sub(EVENEMENTS_MAX);
            t.evenements.drain(..trop);
            t.retires += trop;
        });
    }

    pub fn finir(&self, id: &str, resultat: Value) {
        self.avec(id, |t| {
            t.maj = instant();
            t.fini = true;
            t.erreur = resultat["error"].as_str().unwrap_or("").to_string();
            t.resultat = Some(resultat);
        });
    }

    pub fn etat(&self, id: &str, apres: usize) -> Option<Value> {
        self.avec(id, |t| {
            let depuis = apres.saturating_sub(t.retires).min(t.evenements.len());
            let mut etat = json!({"ok": true, "job_id": id, "status": if t.fini { "done" } else { "running" }, "total_files": t.total,
                "import_scans": t.avec_scans, "started_at": t.debut, "updated_at": t.maj, "error": t.erreur, "events": t.evenements[depuis..],
                "next_index": t.retires + t.evenements.len(), "done": t.fini});
            if let Some(r) = &t.resultat {
                etat["result"] = r.clone();
            }
            etat
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn la_page_ne_perd_ni_ne_revoit_d_evenement() {
        let demande = Demande::lire(&json!({"files": [{"path": "x"}]})).unwrap();
        let travaux = Travaux::default();
        travaux.demarrer("a", &demande).unwrap();
        assert!(travaux.demarrer("a", &demande).is_err(), "double clic");
        for n in 0..EVENEMENTS_MAX + 10 {
            travaux.noter("a", "scan_upload_progress", json!({"n": n}));
        }
        let etat = travaux.etat("a", 505).unwrap();
        assert_eq!(etat["events"].as_array().unwrap().len(), 5);
        assert_eq!(etat["events"][0]["n"], 505);
        assert_eq!(etat["next_index"], 510);
        assert!(travaux.etat("b", 0).is_none());
    }
}
