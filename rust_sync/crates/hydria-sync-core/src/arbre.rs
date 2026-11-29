//! Arborescence locale :
//!
//! ```text
//! Territoire/Region/District/Commune/Fokontany/Village/Ouvrage/{Categorie | Equipements/<nom>/{Categorie} | Points d'eau/<nom>/{Categorie}}
//! Territoire/Activites/<Type d'activite>/<Activite>/{Categorie}
//! Organisation/<Domaine>/<Categorie>
//! ```
//!
//! Les noms de dossiers sont attribues une fois pour toutes (`Etat::noms`) : un homonyme recoit le suffixe « (identifiant) »
//! et un dossier existant n'est jamais renomme. Portage fidele de `Arbre.kt`.

use std::collections::{BTreeMap, HashMap};

use serde_json::Value;

use crate::modeles::{Cible, Noeud};

pub const LONGUEUR_MAX: usize = 80;

/// Nom de dossier/fichier valable sous Windows (caracteres interdits, noms reserves, point final...).
pub fn assainir(nom: &str) -> String {
    let remplace: String = nom
        .trim()
        .chars()
        .map(|c| if matches!(c, '<' | '>' | ':' | '"' | '/' | '\\' | '|' | '?' | '*') || (c as u32) < 0x20 { '_' } else { c })
        .take(LONGUEUR_MAX)
        .collect();
    let mut resultat = remplace.trim_end_matches([' ', '.']).to_string();
    if resultat.is_empty() {
        resultat = "_".to_string();
    }
    if est_reserve(&resultat) {
        resultat = format!("_{resultat}");
    }
    resultat
}

fn est_reserve(nom: &str) -> bool {
    let base = nom.split('.').next().unwrap_or("").to_uppercase();
    matches!(base.as_str(), "CON" | "PRN" | "AUX" | "NUL")
        || ((base.starts_with("COM") || base.starts_with("LPT"))
            && base.len() == 4
            && base.as_bytes()[3].is_ascii_digit()
            && base.as_bytes()[3] != b'0')
}

pub fn libelle_domaine_brut(code: &str) -> Option<&'static str> {
    match code {
        "operationnel" => Some("Opérationnel"),
        "administratif" => Some("Administratif"),
        "financier" => Some("Financier"),
        "logistique" => Some("Logistique"),
        _ => None,
    }
}

pub fn egal_sans_casse(a: &str, b: &str) -> bool {
    a.to_lowercase() == b.to_lowercase()
}

#[derive(Debug, Clone)]
pub struct Element {
    pub genre: String,
    pub id: String,
    pub nom: String,
    pub parent: Option<usize>,
    pub enfants: Vec<usize>,
}

#[derive(Debug, Clone)]
pub struct CategorieInfo {
    pub code: String,
    pub libelle: String,
    pub types_entite: Vec<String>,
    pub extensions: Vec<String>,
}

#[derive(Debug, Clone)]
pub struct DomaineInfo {
    pub code: String,
    pub lecture: bool,
    pub ecriture: bool,
    pub categories: Vec<CategorieInfo>,
}

const RACINE: usize = 0;
const SANS_VILLAGE: usize = 1;
const ACTIVITES: usize = 2;

pub struct Arbre {
    elements: Vec<Element>,
    index: HashMap<String, usize>,
    /// Noms figes (identifiant -> nom de dossier) : repris de l'etat et rendus a la fin.
    pub noms: BTreeMap<String, String>,
    pub categories_entite: Vec<CategorieInfo>,
    pub domaines: Vec<DomaineInfo>,
}

fn texte(v: &Value, cle: &str) -> String {
    match v.get(cle) {
        Some(Value::String(s)) => s.clone(),
        Some(Value::Number(n)) => n.to_string(),
        _ => String::new(),
    }
}

fn liste<'a>(v: &'a Value, cle: &str) -> &'a [Value] {
    v.get(cle).and_then(Value::as_array).map(Vec::as_slice).unwrap_or(&[])
}

fn categorie(v: &Value) -> CategorieInfo {
    let chaines = |cle: &str| liste(v, cle).iter().filter_map(|x| x.as_str().map(str::to_string)).collect::<Vec<_>>();
    CategorieInfo { code: texte(v, "code"), libelle: texte(v, "libelle"), types_entite: chaines("entity_types"), extensions: chaines("extensions") }
}

impl Arbre {
    pub fn new(noms: BTreeMap<String, String>) -> Self {
        let mut a = Arbre { elements: Vec::new(), index: HashMap::new(), noms, categories_entite: Vec::new(), domaines: Vec::new() };
        a.elements.push(Element { genre: "groupe".into(), id: "_racine".into(), nom: "Territoire".into(), parent: None, enfants: vec![] });
        a.elements.push(Element { genre: "groupe".into(), id: "_sans_village".into(), nom: "Ouvrages sans village".into(), parent: Some(RACINE), enfants: vec![] });
        a.elements.push(Element { genre: "groupe".into(), id: "_activites".into(), nom: "Activités".into(), parent: Some(RACINE), enfants: vec![] });
        a.elements[RACINE].enfants = vec![SANS_VILLAGE, ACTIVITES];
        a
    }

    pub fn element(&self, id: &str) -> Option<usize> {
        self.index.get(id).copied()
    }

    pub fn get(&self, i: usize) -> &Element {
        &self.elements[i]
    }

    pub fn ouvrages(&self) -> Vec<usize> {
        let mut v: Vec<usize> = self.index.values().copied().filter(|&i| self.elements[i].genre == "ouvrage").collect();
        v.sort_by(|&a, &b| self.elements[a].id.cmp(&self.elements[b].id));
        v
    }

    // ------------------------------------------------------------------ chargement

    pub fn charger(&mut self, arborescence: &Value) {
        let territoire = arborescence.get("territoire").cloned().unwrap_or(Value::Null);
        for r in liste(&territoire, "regions") {
            let region = self.ajouter("region", r, RACINE);
            for d in liste(r, "districts") {
                let district = self.ajouter("district", d, region);
                for c in liste(d, "communes") {
                    let commune = self.ajouter("commune", c, district);
                    for f in liste(c, "fokontany") {
                        let fokontany = self.ajouter("fokontany", f, commune);
                        for v in liste(f, "villages") {
                            let village = self.ajouter("village", v, fokontany);
                            for o in liste(v, "ouvrages") {
                                self.ouvrage(o, village);
                            }
                            for p in liste(v, "points_eau") {
                                self.ajouter("point_eau", p, village);
                            }
                        }
                    }
                }
            }
        }
        for o in liste(&territoire, "ouvrages_sans_village") {
            self.ouvrage(o, SANS_VILLAGE);
        }
        for t in liste(&territoire, "activites") {
            let genre = self.ajouter("type_activite", t, ACTIVITES);
            for a in liste(t, "activites") {
                self.ajouter("activite", a, genre);
            }
        }
        self.categories_entite = liste(arborescence, "categories_entite").iter().map(categorie).collect();
        let branche = arborescence.get("organisation_branche").cloned().unwrap_or(Value::Null);
        self.domaines = liste(&branche, "domaines")
            .iter()
            .map(|d| {
                let acces = d.get("acces");
                let droit = |cle: &str| acces.and_then(|a| a.get(cle)).and_then(Value::as_bool).unwrap_or(true);
                DomaineInfo {
                    code: texte(d, "code"),
                    lecture: droit("lecture"),
                    ecriture: droit("ecriture"),
                    categories: liste(d, "categories").iter().map(categorie).collect(),
                }
            })
            .collect();
    }

    fn ouvrage(&mut self, o: &Value, parent: usize) {
        let element = self.ajouter("ouvrage", o, parent);
        for e in liste(o, "equipements") {
            self.ajouter("equipement", e, element);
        }
        for p in liste(o, "points_eau") {
            self.ajouter("point_eau", p, element);
        }
    }

    fn ajouter(&mut self, genre: &str, o: &Value, parent: usize) -> usize {
        self.creer(genre, &texte(o, "id"), &texte(o, "nom"), parent)
    }

    fn creer(&mut self, genre: &str, id: &str, nom: &str, parent: usize) -> usize {
        if let Some(&i) = self.index.get(id) {
            self.elements[i].nom = nom.to_string();
            return i;
        }
        let i = self.elements.len();
        self.elements.push(Element { genre: genre.into(), id: id.into(), nom: nom.into(), parent: Some(parent), enfants: vec![] });
        self.elements[parent].enfants.push(i);
        self.index.insert(id.to_string(), i);
        i
    }

    /// Enregistre les noeuds d'un chemin recu du serveur (element absent de l'arborescence chargee).
    pub fn assurer_chemin(&mut self, chemin: &[Noeud]) -> Option<usize> {
        let mut parent: Option<usize> = None;
        let mut courant = None;
        for n in chemin {
            let i = match self.index.get(&n.id) {
                Some(&i) => i,
                None => {
                    let p = parent.unwrap_or_else(|| Self::parent_racine(&n.genre));
                    self.creer(&n.genre, &n.id, &n.nom, p)
                }
            };
            self.elements[i].nom = n.nom.clone();
            parent = Some(i);
            courant = Some(i);
        }
        courant
    }

    fn parent_racine(genre: &str) -> usize {
        match genre {
            "region" => RACINE,
            "type_activite" => ACTIVITES,
            _ => SANS_VILLAGE,
        }
    }

    // ------------------------------------------------------------------ noms et chemins

    fn groupe(&self, i: usize) -> &'static str {
        match self.elements[i].genre.as_str() {
            "equipement" => "eq",
            "point_eau" => "pt",
            _ => "std",
        }
    }

    /// Nom du dossier d'un element (attribue une fois, puis fige).
    pub fn nom_dossier(&mut self, i: usize) -> String {
        let e = &self.elements[i];
        if e.genre == "groupe" {
            return e.nom.clone();
        }
        if let Some(n) = self.noms.get(&e.id) {
            return n.clone();
        }
        let base = assainir(&e.nom);
        let groupe = self.groupe(i);
        let pris: Vec<String> = match e.parent {
            Some(p) => self.elements[p]
                .enfants
                .iter()
                .filter(|&&j| j != i && self.groupe(j) == groupe)
                .filter_map(|&j| self.noms.get(&self.elements[j].id).map(|n| n.to_lowercase()))
                .collect(),
            None => vec![],
        };
        let id = self.elements[i].id.clone();
        let choisi = if pris.contains(&base.to_lowercase()) {
            let court: String = id.chars().take(8).collect();
            assainir(&format!("{base} ({court})"))
        } else {
            base
        };
        self.noms.insert(id, choisi.clone());
        choisi
    }

    /// Segments du dossier d'un element, de « Territoire » jusqu'a lui.
    pub fn segments(&mut self, i: usize) -> Vec<String> {
        let mut chaine = Vec::new();
        let mut courant = Some(i);
        let mut garde = 0;
        while let Some(c) = courant {
            if garde >= 32 {
                break;
            }
            garde += 1;
            chaine.push(c);
            courant = self.elements[c].parent;
        }
        chaine.reverse();
        let mut resultat = Vec::new();
        for c in chaine {
            match self.elements[c].genre.as_str() {
                "equipement" => {
                    resultat.push("Équipements".to_string());
                    resultat.push(self.nom_dossier(c));
                }
                "point_eau" => {
                    resultat.push("Points d'eau".to_string());
                    resultat.push(self.nom_dossier(c));
                }
                _ => resultat.push(self.nom_dossier(c)),
            }
        }
        resultat
    }

    pub fn libelle_categorie_entite(&self, code: &str) -> String {
        assainir(self.categories_entite.iter().find(|c| c.code == code).map(|c| c.libelle.as_str()).unwrap_or(code))
    }

    pub fn libelle_domaine(&self, code: &str) -> String {
        libelle_domaine_brut(code).map(str::to_string).unwrap_or_else(|| assainir(code))
    }

    pub fn libelle_categorie_organisation(&self, domaine: &str, code: &str) -> String {
        let libelle = self
            .domaines
            .iter()
            .find(|d| d.code == domaine)
            .and_then(|d| d.categories.iter().find(|c| c.code == code))
            .map(|c| c.libelle.as_str())
            .unwrap_or(code);
        assainir(libelle)
    }

    // ------------------------------------------------------------------ resolution d'un dossier local

    fn enfant_par_nom(&mut self, parent: usize, nom: &str, groupe: &str) -> Option<usize> {
        let mut candidats: Vec<usize> = self.elements[parent].enfants.iter().copied().filter(|&j| self.groupe(j) == groupe).collect();
        candidats.sort_by(|&a, &b| self.elements[a].id.cmp(&self.elements[b].id));
        for &c in &candidats {
            self.nom_dossier(c); // attribue les noms dans un ordre stable
        }
        candidats.into_iter().find(|&c| egal_sans_casse(&self.nom_dossier(c), nom))
    }

    /// Destination d'un fichier d'apres les segments de son DOSSIER (sans le nom du fichier), ou `None`.
    pub fn resoudre(&mut self, segments: &[String]) -> Option<Cible> {
        if segments.len() < 3 {
            return None;
        }
        if egal_sans_casse(&segments[0], "Organisation") {
            if segments.len() != 3 {
                return None;
            }
            let domaine = self.domaines.iter().find(|d| egal_sans_casse(&self.libelle_domaine(&d.code), &segments[1]))?.clone();
            let categorie = domaine
                .categories
                .iter()
                .find(|c| egal_sans_casse(&self.libelle_categorie_organisation(&domaine.code, &c.code), &segments[2]))?;
            return Some(Cible::Organisation { domaine: domaine.code.clone(), categorie: categorie.code.clone() });
        }
        if !egal_sans_casse(&segments[0], "Territoire") {
            return None;
        }
        let mut courant = RACINE;
        let mut groupe = "std";
        for segment in &segments[1..segments.len() - 1] {
            let genre = self.elements[courant].genre.clone();
            if egal_sans_casse(segment, "Équipements") && genre == "ouvrage" {
                groupe = "eq";
            } else if egal_sans_casse(segment, "Points d'eau") && (genre == "ouvrage" || genre == "village") {
                groupe = "pt";
            } else {
                courant = self.enfant_par_nom(courant, segment, groupe)?;
                groupe = "std";
            }
        }
        let element = &self.elements[courant];
        if element.genre == "groupe" {
            return None;
        }
        let libelle = segments.last()?;
        let genre = element.genre.clone();
        let id = element.id.clone();
        let categorie = self.categories_entite.iter().find(|c| {
            egal_sans_casse(&self.libelle_categorie_entite(&c.code), libelle) && (c.types_entite.is_empty() || c.types_entite.contains(&genre))
        })?;
        Some(Cible::Entite { entity_type: genre, entity_id: id, categorie: categorie.code.clone() })
    }
}
