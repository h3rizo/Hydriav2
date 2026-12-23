//! Pointage des tiers (DATA.Match) et soldes réels (SoldesReels) : port de `diamex_access_rapprochement.py`.
//!
//! Les contrôles sont refaits sur Access : la copie d'Hydria peut dater du dernier import.

use chrono::{Days, Local, Timelike};
use serde_json::{json, Value};

use crate::access::{bornes_mois, marques, Base, Valeur};
use crate::erreur::demande;
use crate::{Erreur, Resultat};

fn centimes(v: &Valeur) -> i64 {
    (v.nombre().unwrap_or(0.0) * 100.0).round() as i64
}

/// Compte 00PERS : Out - In ; journal 00PERS : In - Out (même règle qu'Hydria).
fn impact(journal: &str, cat: &str, entree: i64, sortie: i64) -> i64 {
    if cat.contains("00PERS") {
        sortie - entree
    } else if journal.contains("00PERS") {
        entree - sortie
    } else {
        0
    }
}

fn liste(ids: impl IntoIterator<Item = i64>) -> String {
    ids.into_iter().map(|i| i.to_string()).collect::<Vec<_>>().join(", ")
}

fn entier(v: &Value) -> Option<i64> {
    v.as_i64().or_else(|| v.as_f64().map(|f| f as i64)).or_else(|| v.as_str()?.trim().parse().ok())
}

fn lire_match(v: &Value) -> Resultat<i64> {
    entier(v).ok_or_else(|| Erreur::Demande("Match invalide".into()))
}

/// Pointe les lignes `ids` ; Match = ID de la première ligne cochée.
pub fn pointer(base: &Base, ids: &Value, lettrage: &Value) -> Resultat<Value> {
    let recus = ids.as_array().cloned().unwrap_or_default();
    let mut ids = Vec::with_capacity(recus.len());
    for v in &recus {
        let id = entier(v).ok_or_else(|| Erreur::Demande(format!("ID Access invalide : {v}")))?;
        if ids.contains(&id) {
            return demande("ID Access en double dans la sélection");
        }
        ids.push(id);
    }
    if ids.len() < 2 {
        return demande("Il faut au moins deux lignes pour un pointage");
    }
    let lettrage = lire_match(lettrage)?;
    if !ids.contains(&lettrage) {
        return demande("Le Match doit être l'ID d'une des lignes pointées");
    }
    let parametres: Vec<_> = ids.iter().map(|i| Valeur::Entier(*i)).collect();
    let dans = marques(ids.len());
    let lignes = base.lire(&format!("SELECT [ID], [Journal], [Cat], [PERS], [In], [Out], [Match] FROM [DATA] WHERE [ID] IN ({dans})"), &parametres)?.lignes;
    let trouves: Vec<i64> = lignes.iter().filter_map(|l| l[0].entier()).collect();
    let manquants: Vec<i64> = ids.iter().copied().filter(|i| !trouves.contains(i)).collect();
    if !manquants.is_empty() {
        return demande(format!("Lignes absentes du fichier Access : {}", liste(manquants)));
    }
    let deja: Vec<i64> = lignes.iter().filter(|l| !l[6].est_vide()).filter_map(|l| l[0].entier()).collect();
    if !deja.is_empty() {
        return demande(format!("Lignes déjà pointées dans Access : {}", liste(deja)));
    }
    let mut tiers: Vec<String> = lignes.iter().map(|l| l[3].texte().split_whitespace().collect::<Vec<_>>().join(" ").to_uppercase()).collect();
    tiers.sort();
    tiers.dedup();
    if tiers.len() != 1 {
        return demande(format!("Le pointage doit concerner un seul PERS (Access : {})", tiers.join(", ")));
    }
    let hors: Vec<i64> = lignes.iter().filter(|l| !l[1].texte().contains("00PERS") && !l[2].texte().contains("00PERS")).filter_map(|l| l[0].entier()).collect();
    if !hors.is_empty() {
        return demande(format!("Lignes hors compte de tiers 00PERS : {}", liste(hors)));
    }
    let solde: i64 = lignes.iter().map(|l| impact(&l[1].texte(), &l[2].texte(), centimes(&l[4]), centimes(&l[5]))).sum();
    if solde != 0 {
        return demande(format!("Total non nul dans Access : {:.2}", solde as f64 / 100.0));
    }
    let mut valeurs = vec![Valeur::Entier(lettrage)];
    valeurs.extend(parametres);
    let modifiees = base.executer(&format!("UPDATE [DATA] SET [Match] = ? WHERE [Match] IS NULL AND [ID] IN ({dans})"), &valeurs)?;
    if modifiees != ids.len() {
        return demande(format!("{modifiees} ligne(s) modifiée(s) sur {} : pointage annulé", ids.len()));
    }
    Ok(json!({"match": lettrage, "ids": ids, "updated": ids.len()}))
}

pub fn depointer(base: &Base, lettrage: &Value) -> Resultat<Value> {
    let lettrage = lire_match(lettrage)?;
    let ids: Vec<i64> = base.lire("SELECT [ID] FROM [DATA] WHERE [Match] = ?", &[Valeur::Entier(lettrage)])?.lignes.iter().filter_map(|l| l[0].entier()).collect();
    if ids.is_empty() {
        return demande(format!("Aucune ligne avec Match = {lettrage} dans Access"));
    }
    base.executer("UPDATE [DATA] SET [Match] = NULL WHERE [Match] = ?", &[Valeur::Entier(lettrage)])?;
    Ok(json!({"match": lettrage, "ids": ids, "updated": ids.len()}))
}

/// Montants figés sur une ligne pointée ou validée ; la ligne doit exister.
pub fn verifier_modification(base: &Base, id: i64, montants: bool) -> Resultat<()> {
    let lignes = base.lire("SELECT [Match], [Validation] FROM [DATA] WHERE [ID] = ?", &[Valeur::Entier(id)])?.lignes;
    let Some(ligne) = lignes.first() else {
        return Err(Erreur::Conflit(format!("Ligne {id} absente du fichier Access")));
    };
    if !montants {
        return Ok(());
    }
    if !ligne[0].est_vide() && ligne[0].entier() != Some(0) {
        return Err(Erreur::Conflit(format!("Montant non modifiable : ligne pointée (Match {})", ligne[0].texte())));
    }
    let validation = ligne[1].texte().trim().to_string();
    if ["1.RP", "2.RAF"].contains(&validation.to_uppercase().as_str()) {
        return Err(Erreur::Conflit(format!("Montant non modifiable : ligne validée ({validation})")));
    }
    Ok(())
}

/// Crée ou met à jour SoldesReels pour (journal, mois). DateRec = dernier jour du mois.
pub fn solde_reel(base: &Base, journal: &Value, mois: &Value, montant: &Value, description: &Value) -> Resultat<Value> {
    let journal = journal.as_str().unwrap_or("").trim().to_string();
    if journal.is_empty() {
        return demande("Journal manquant");
    }
    let mois: String = mois.as_str().unwrap_or("").chars().take(7).collect();
    let (debut, fin) = bornes_mois(&mois)?;
    let montant = montant.as_f64().or_else(|| montant.as_str()?.trim().parse().ok()).filter(|m| m.is_finite());
    let montant = (montant.ok_or_else(|| Erreur::Demande("Montant invalide".into()))? * 100.0).round() / 100.0;
    let maintenant = Valeur::Date(Local::now().naive_local().with_nanosecond(0).expect("seconde entière"));
    let description = (!description.is_null()).then(|| description.as_str().filter(|t| !t.is_empty()).map_or(Valeur::Nul, Valeur::from));
    let cle = [Valeur::Texte(journal.clone()), Valeur::jour(debut)];
    let existants: Vec<i64> =
        base.lire("SELECT [Id] FROM [SoldesReels] WHERE [Journal] = ? AND [DateM] = ? ORDER BY [Id] DESC", &cle)?.lignes.iter().filter_map(|l| l[0].entier()).collect();
    let texte = format!("{montant:.2}");
    if let Some((id, doublons)) = existants.split_first() {
        let mut sql = "UPDATE [SoldesReels] SET [CCY] = ?, [DateInput] = ?".to_string();
        let mut valeurs = vec![Valeur::Reel(montant), maintenant];
        if let Some(d) = description {
            sql.push_str(", [Description] = ?");
            valeurs.push(d);
        }
        valeurs.push(Valeur::Entier(*id));
        base.executer(&format!("{sql} WHERE [Id] = ?"), &valeurs)?;
        return Ok(json!({"id": id, "created": false, "journal": journal, "mois": mois, "montant": texte, "doublons": doublons}));
    }
    let [cle_journal, date_m] = cle;
    base.executer(
        "INSERT INTO [SoldesReels] ([Journal], [DateM], [Rec], [DateRec], [Description], [CCY], [DateInput]) VALUES (?, ?, ?, ?, ?, ?, ?)",
        &[cle_journal, date_m, Valeur::Reel(0.0), Valeur::jour(fin - Days::new(1)), description.unwrap_or(Valeur::Nul), Valeur::Reel(montant), maintenant],
    )?;
    Ok(json!({"id": base.dernier_id()?, "created": true, "journal": journal, "mois": mois, "montant": texte, "doublons": []}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn impact_sur_le_compte_du_tiers() {
        assert_eq!(impact("CAISSE", "00PERS", 0, 500), 500);
        assert_eq!(impact("00PERS", "606100", 0, 500), -500);
        assert_eq!(impact("00PERS", "00PERS", 300, 0), -300, "le compte prime sur le journal");
        assert_eq!(impact("CAISSE", "606100", 300, 0), 0);
    }

    #[test]
    fn entiers_recus_en_texte_ou_en_nombre() {
        assert_eq!(entier(&json!("16310")), Some(16310));
        assert_eq!(entier(&json!(16310)), Some(16310));
        assert_eq!(entier(&json!("x")), None);
    }
}
