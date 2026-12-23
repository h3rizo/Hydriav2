//! Le fournisseur d'une ligne exportée doit exister dans la table Tiers de la base.
//!
//! Port de `diamex_access_fournisseurs.py`, sans le repli sur d'autres tables : toutes les bases DiameX ont une table Tiers, et écrire
//! dans une table devinée serait pire qu'un refus.

use std::collections::HashMap;

use serde_json::{json, Value};
use unicode_normalization::{char::is_combining_mark, UnicodeNormalization};

use crate::access::{Base, Valeur};
use crate::erreur::demande;
use crate::{Erreur, Resultat};

/// Sans accents, sans casse ni ponctuation.
pub fn normaliser(texte: &str) -> String {
    texte.nfkd().filter(|c| !is_combining_mark(*c)).flat_map(char::to_lowercase).filter(|c| c.is_alphanumeric()).collect()
}

/// Codes numériques comparés sans zéros de tête.
fn cle(code: &Valeur) -> String {
    let texte = match code {
        Valeur::Reel(n) if n.fract() == 0.0 => format!("{n:.0}"),
        autre => autre.texte(),
    };
    let texte = texte.trim();
    if !texte.is_empty() && texte.bytes().all(|b| b.is_ascii_digit()) {
        let court = texte.trim_start_matches('0');
        return if court.is_empty() { "0".into() } else { court.into() };
    }
    normaliser(texte)
}

fn colonne(colonnes: &[String], noms: &[&str]) -> Option<String> {
    noms.iter().find_map(|n| colonnes.iter().find(|c| normaliser(c) == normaliser(n)).cloned())
}

pub struct Tiers {
    colonnes: Vec<String>,
    code: String,
    libelle: String,
    code_numerique: bool,
    connus: HashMap<String, (Valeur, String)>,
}

pub struct Fiche<'a> {
    pub code: &'a str,
    pub nom: &'a str,
    pub adresse: &'a str,
    pub ville: &'a str,
    pub pays: &'a str,
    pub nature: &'a str,
}

impl Tiers {
    pub fn lire(base: &Base) -> Resultat<Self> {
        let colonnes = base.lire("SELECT * FROM [Tiers] WHERE 1=0", &[]).map_err(|e| Erreur::Demande(format!("Table Tiers illisible dans cette base ({e})")))?.colonnes;
        let (Some(code), Some(libelle)) = (colonne(&colonnes, &["code", "codefournisseur", "idxls", "id"]), colonne(&colonnes, &["description"])) else {
            return demande(format!("Table Tiers sans colonnes Code et Description (colonnes : {})", colonnes.join(", ")));
        };
        let lignes = base.lire(&format!("SELECT [{code}], [{libelle}] FROM [Tiers]"), &[])?.lignes;
        let code_numerique = lignes.iter().any(|l| matches!(l[0], Valeur::Entier(_) | Valeur::Reel(_)));
        let mut connus = HashMap::new();
        for ligne in lignes {
            // Comme l'agent : la première ligne trouvée l'emporte.
            connus.entry(cle(&ligne[0])).or_insert_with(|| (ligne[0].clone(), ligne[1].texte()));
        }
        Ok(Self { colonnes, code, libelle, code_numerique, connus })
    }

    /// Vérifie ou crée le tiers. Rien à faire sans code ni nom ; un nom sans code est refusé, le code ne s'invente pas.
    pub fn assurer(&mut self, base: &Base, fiche: &Fiche) -> Resultat<Option<Value>> {
        let (code, nom) = (fiche.code.trim(), fiche.nom.trim());
        if code.is_empty() && nom.is_empty() {
            return Ok(None);
        }
        if code.is_empty() {
            return demande("L'IDXLS du fournisseur Hydria est obligatoire pour l'export Access.");
        }
        let cle_code = cle(&Valeur::from(code));
        if let Some((trouve, libelle)) = self.connus.get(&cle_code) {
            let libelle = if libelle.is_empty() { nom } else { libelle };
            return Ok(Some(json!({"code": trouve.json(), "nom": libelle, "created": false, "table": "Tiers"})));
        }
        if nom.is_empty() {
            return demande(format!("Le fournisseur {code} n'existe pas dans Access et son nom est requis pour le créer."));
        }
        let valeur_code = match code.parse::<i64>() {
            Ok(n) if self.code_numerique => Valeur::Entier(n),
            _ => Valeur::from(code),
        };
        let ou = |texte: &str, defaut: &str| Valeur::from(if texte.trim().is_empty() { defaut } else { texte });
        let mut champs = vec![self.code.clone(), self.libelle.clone()];
        let mut valeurs = vec![valeur_code.clone(), Valeur::from(nom)];
        for (noms, valeur, libelle) in [
            (&["type", "type2"][..], ou(fiche.nature, "Type2"), "Type"),
            (&["adresse_fournisseur", "adresse"][..], Valeur::from(fiche.adresse), "AdresseFournisseur"),
            (&["ville_fournisseur", "nom_ville", "ville"][..], Valeur::from(fiche.ville), "VilleFournisseur"),
            (&["pays_fournisseur", "nom_pays", "pays"][..], ou(fiche.pays, "Madagascar"), "PaysFournisseur"),
        ] {
            champs.push(colonne(&self.colonnes, noms).ok_or_else(|| Erreur::Demande(format!("Colonne {libelle} introuvable dans la table Tiers.")))?);
            valeurs.push(valeur);
        }
        base.executer(&format!("INSERT INTO [Tiers] ([{}]) VALUES ({})", champs.join("], ["), crate::access::marques(valeurs.len())), &valeurs)?;
        // Le tiers reste même si l'insertion de la ligne échoue ensuite.
        base.valider()?;
        self.connus.insert(cle_code, (valeur_code.clone(), nom.to_string()));
        Ok(Some(json!({"code": valeur_code.json(), "nom": nom, "created": true, "table": "Tiers"})))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn codes_compares_sans_zeros_de_tete() {
        assert_eq!(cle(&Valeur::from("00904")), cle(&Valeur::Reel(904.0)));
        assert_eq!(cle(&Valeur::from("0")), "0");
        assert_eq!(cle(&Valeur::from("SAL-MÉD")), "salmed");
    }

    #[test]
    fn colonnes_reconnues_malgre_la_casse() {
        let colonnes = vec!["Code".to_string(), "PaysFournisseur".into()];
        assert_eq!(colonne(&colonnes, &["pays_fournisseur"]).as_deref(), Some("PaysFournisseur"));
        assert_eq!(colonne(&colonnes, &["ville"]), None);
    }
}
