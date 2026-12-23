//! Lecture des tables DATA et SoldesReels pour l'import (équivalent de `lire_access_local`).

use std::collections::HashSet;
use std::path::Path;

use serde_json::{Map, Value};

use crate::access::{Base, Table, Valeur};
use crate::Resultat;

pub type Ligne = Map<String, Value>;

#[derive(Debug, Default)]
pub struct Contenu {
    pub data: Vec<Ligne>,
    pub soldes: Vec<Ligne>,
}

/// « AAAA-MM » valides ; une liste vide veut dire « tous les mois ».
pub fn mois_choisis(mois: &[String]) -> HashSet<String> {
    mois.iter().map(|m| m.trim().to_string()).filter(|m| m.len() == 7 && m.as_bytes()[4] == b'-').collect()
}

fn convertir(table: Table, mois: &HashSet<String>) -> Vec<Ligne> {
    let date_m = table.colonnes.iter().position(|c| c == "DateM");
    table
        .lignes
        .into_iter()
        .filter(|l| {
            mois.is_empty()
                || matches!(date_m.map(|i| &l[i]), Some(Valeur::Date(d)) if mois.contains(&d.format("%Y-%m").to_string()))
        })
        .map(|l| table.colonnes.iter().cloned().zip(l.iter().map(Valeur::json)).collect())
        .collect()
}

pub fn lire(chemin: &Path, mois: &[String]) -> Resultat<Contenu> {
    let mois = mois_choisis(mois);
    let base = Base::lecture(chemin)?;
    let data = convertir(base.lire("SELECT * FROM DATA", &[])?, &mois);
    // Certaines bases anciennes n'ont pas de table SoldesReels.
    let soldes = base.lire("SELECT * FROM SoldesReels", &[]).map(|t| convertir(t, &mois)).unwrap_or_default();
    Ok(Contenu { data, soldes })
}
