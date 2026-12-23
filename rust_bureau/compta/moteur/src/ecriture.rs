//! Écritures dans DATA : export des transactions temporaires et modification d'une ligne.

use std::collections::HashMap;
use std::path::Path;

use chrono::{Datelike, NaiveDate};
use serde_json::{json, Map, Value};

use crate::access::{bornes_mois, marques, Base, Valeur};
use crate::erreur::demande;
use crate::fournisseurs::{Fiche, Tiers};
use crate::rapprochement::verifier_modification;
use crate::{Erreur, Resultat};

const MODIFIABLES: &[&str] = &["Description", "Info", "Detail", "Cat", "Fournisseur", "DateM", "Rec", "In", "Out", "BankRec"];

fn nombre(v: &Value) -> Option<f64> {
    v.as_f64().or_else(|| v.as_str()?.trim().parse().ok()).filter(|n: &f64| n.is_finite())
}

fn centime(n: f64) -> f64 {
    (n * 100.0).round() / 100.0
}

fn date(v: &Value) -> Option<NaiveDate> {
    NaiveDate::parse_from_str(v.as_str()?.trim().get(..10)?, "%Y-%m-%d").ok()
}

/// Texte d'un champ JSON, les nombres étant acceptés ; `None` si absent, nul.
fn texte(t: &Map<String, Value>, cle: &str) -> Option<String> {
    match t.get(cle)? {
        Value::Null => None,
        Value::String(s) => Some(s.clone()),
        autre => Some(autre.to_string()),
    }
}

/// Programme (PROG) de la base : première colonne de la table Programme.
pub fn prog(base: &Base) -> String {
    base.lire("SELECT TOP 1 * FROM Programme", &[]).ok().and_then(|t| t.lignes.first().and_then(|l| l.first().map(Valeur::texte))).unwrap_or_default()
}

/// Ajoute les transactions à DATA. Une ligne refusée n'empêche pas les autres : chaque résultat est rendu à la page.
pub fn exporter(chemin: &Path, transactions: &[Value]) -> Resultat<Value> {
    if transactions.is_empty() {
        return demande("Aucune transaction à exporter");
    }
    let base = Base::ecriture(chemin)?;
    let prog = prog(&base);
    let colonnes: Vec<String> = base.lire("SELECT * FROM DATA WHERE 1=0", &[])?.colonnes.iter().map(|c| c.to_lowercase()).collect();
    let mut tiers = None;
    let mut recs = HashMap::new();
    let mut resultats = Vec::with_capacity(transactions.len());
    for t in transactions {
        let identifiant = t.get("transaction_id").cloned().unwrap_or(Value::Null);
        let resultat = t.as_object().ok_or_else(|| Erreur::Demande("Transaction invalide".into())).and_then(|t| inserer(&base, &prog, &colonnes, &mut tiers, &mut recs, t));
        resultats.push(match resultat {
            Ok((id, fournisseur)) => json!({"transaction_id": identifiant, "access_id": id, "success": true, "fournisseur_access": fournisseur}),
            Err(e) => json!({"transaction_id": identifiant, "success": false, "error": e.to_string()}),
        });
    }
    base.valider()?;
    let inserees = resultats.iter().filter(|r| r["success"] == true).count();
    let erreur = match resultats.iter().find(|r| r["success"] == false) {
        Some(r) if inserees == 0 => r["error"].clone(),
        _ => Value::Null,
    };
    Ok(json!({"ok": true, "success": inserees > 0, "inserted": inserees, "prog": prog, "results": resultats, "error": erreur}))
}

fn inserer(
    base: &Base,
    prog: &str,
    colonnes: &[String],
    tiers: &mut Option<Tiers>,
    recs: &mut HashMap<String, i64>,
    t: &Map<String, Value>,
) -> Resultat<(i64, Option<Value>)> {
    let lu = |cle: &str| texte(t, cle).unwrap_or_default();
    let code = Some(lu("fournisseur_code")).filter(|c| !c.is_empty()).unwrap_or_else(|| lu("fournisseur"));
    let nom = lu("fournisseur_nom");
    let fournisseur = if code.trim().is_empty() && nom.trim().is_empty() {
        None
    } else {
        if tiers.is_none() {
            *tiers = Some(Tiers::lire(base)?);
        }
        let fiche = Fiche {
            code: &code,
            nom: &nom,
            adresse: &lu("fournisseur_adresse"),
            ville: &lu("fournisseur_ville"),
            pays: &lu("fournisseur_pays"),
            nature: &lu("fournisseur_type"),
        };
        tiers.as_mut().expect("chargé").assurer(base, &fiche).map_err(|e| Erreur::Demande(format!("Fournisseur Access : {e}")))?
    };

    let date_rec = t.get("date_rec").and_then(date).ok_or_else(|| Erreur::Demande("Date de la pièce manquante ou invalide".into()))?;
    if !(2000..=2100).contains(&date_rec.year()) {
        return demande(format!("Année de la pièce invalide : {}", date_rec.year()));
    }
    let mois = date_rec.format("%Y-%m").to_string();
    let (debut, fin) = bornes_mois(&mois)?;
    let rec = match recs.get(&mois) {
        Some(dernier) => dernier + 1,
        None => {
            let table = base.lire("SELECT MAX([Rec]) FROM [DATA] WHERE [DateM] >= ? AND [DateM] < ?", &[Valeur::jour(debut), Valeur::jour(fin)])?;
            // Partie entière : après une ligne 00SPLIT 149.01, le Rec suivant est 150 et non 150.01.
            table.lignes.first().and_then(|l| l[0].nombre()).unwrap_or(0.0).floor() as i64 + 1
        }
    };

    let ou_vide = |cle: &str| Valeur::Texte(lu(cle));
    let ou_nul = |cle: &str| texte(t, cle).map_or(Valeur::Nul, Valeur::Texte);
    let montant = |cle: &str| match t.get(cle) {
        None | Some(Value::Null) => Ok(Valeur::Reel(0.0)),
        Some(Value::String(s)) if s.trim().is_empty() => Ok(Valeur::Reel(0.0)),
        Some(v) => nombre(v).map(Valeur::Reel).ok_or_else(|| Erreur::Demande(format!("Montant invalide : {v}"))),
    };
    let champs = [
        ("Journal", ou_vide("journal")),
        ("DateM", Valeur::jour(debut)),
        ("Rec", Valeur::Reel(rec as f64)),
        ("DateRec", Valeur::jour(date_rec)),
        ("Description", ou_vide("description")),
        ("In", montant("montant_in")?),
        ("Out", montant("montant_out")?),
        ("Cat", ou_vide("compte")),
        ("PERS", ou_nul("pers")),
        ("Detail", ou_vide("detail")),
        ("Info", ou_vide("info")),
        ("Fin", ou_vide("fin")),
        ("Scan", ou_vide("scan")),
        ("Prog", Valeur::from(prog)),
        ("Activ", ou_nul("activ")),
        ("Fournisseur", if fournisseur.is_some() { Valeur::Texte(code) } else { ou_nul("fournisseur") }),
    ];
    let (noms, valeurs): (Vec<_>, Vec<_>) = champs.into_iter().filter(|(nom, _)| colonnes.contains(&nom.to_lowercase())).unzip();
    base.executer(&format!("INSERT INTO DATA ([{}]) VALUES ({})", noms.join("], ["), marques(valeurs.len())), &valeurs)?;
    let id = base.dernier_id()?.ok_or_else(|| Erreur::Interne("Access n'a pas rendu l'identifiant de la ligne".into()))?;
    recs.insert(mois, rec);
    Ok((id, fournisseur))
}

/// Modifie une ligne de DATA, champs autorisés seulement.
pub fn modifier(chemin: &Path, id: i64, modifications: &Map<String, Value>) -> Resultat<Value> {
    let mut sets = Vec::new();
    let mut valeurs = Vec::new();
    for (champ, valeur) in modifications.iter().filter(|(c, _)| MODIFIABLES.contains(&c.as_str())) {
        let vide = valeur.is_null() || valeur.as_str().is_some_and(|s| s.trim().is_empty());
        let propre = match champ.as_str() {
            "In" | "Out" if vide => Valeur::Reel(0.0),
            "In" | "Out" | "Rec" => Valeur::Reel(centime(nombre(valeur).ok_or_else(|| Erreur::Demande(format!("{champ} invalide (nombre attendu)")))?)),
            "BankRec" if vide => Valeur::Nul,
            "BankRec" | "DateM" => Valeur::jour(date(valeur).ok_or_else(|| Erreur::Demande(format!("{champ} invalide (AAAA-MM-JJ attendu)")))?),
            _ => texte(modifications, champ).map_or(Valeur::Nul, Valeur::Texte),
        };
        sets.push(format!("[{champ}]=?"));
        valeurs.push(propre);
    }
    if sets.is_empty() {
        return demande("Aucun champ modifiable dans la demande");
    }
    let base = Base::ecriture(chemin)?;
    verifier_modification(&base, id, modifications.contains_key("In") || modifications.contains_key("Out"))?;
    valeurs.push(Valeur::Entier(id));
    let modifiees = base.executer(&format!("UPDATE DATA SET {} WHERE ID=?", sets.join(", ")), &valeurs)?;
    base.valider()?;
    Ok(json!({"ok": true, "success": true, "updated": modifiees}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn dates_et_nombres_recus_des_pages() {
        assert_eq!(date(&json!("2026-12-31T21:00:00+00:00")), NaiveDate::from_ymd_opt(2026, 12, 31));
        assert_eq!(date(&json!("31/12/2026")), None);
        assert_eq!(nombre(&json!("1500.50")), Some(1500.5));
        assert_eq!(nombre(&json!("abc")), None);
        assert_eq!(centime(22.019999999), 22.02);
    }
}
