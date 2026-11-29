//! Arborescence locale (repris de ArbreTest.kt).

use std::collections::BTreeMap;

use hydria_sync_core::arbre::{assainir, Arbre};
use hydria_sync_core::modeles::{Cible, Noeud};

fn arbre(json: &str) -> Arbre {
    let mut a = Arbre::new(BTreeMap::new());
    a.charger(&serde_json::from_str(json).unwrap());
    a
}

const DEUX_VILLAGES: &str = r#"{"territoire":{"regions":[{"id":"r1","nom":"R","districts":[{"id":"d1","nom":"D","communes":[{"id":"c1","nom":"C","fokontany":[{"id":"f1","nom":"F","villages":[
  {"id":"v2","nom":"Ambato","ouvrages":[{"id":"o2","nom":"Puits","equipements":[{"id":"e1","nom":"Pompe : A/B"}]}]},
  {"id":"v1","nom":"Ambato","ouvrages":[{"id":"o1","nom":"Puits"}]}]}]}]}]}]},
  "categories_entite":[{"code":"dossier_technique","libelle":"Dossier technique","entity_types":["ouvrage","equipement"]},
                       {"code":"photos_equipement","libelle":"Photos d'équipement","entity_types":["equipement"]}],
  "organisation_branche":{"domaines":[{"code":"operationnel","categories":[{"code":"procedure","libelle":"Procédure"}]}]}}"#;

#[test]
fn les_noms_interdits_sous_windows_sont_assainis() {
    assert_eq!(assainir("Pompe : A/B"), "Pompe _ A_B");
    assert_eq!(assainir("CON"), "_CON");
    assert_eq!(assainir("com1.txt"), "_com1.txt");
    assert_eq!(assainir("fin. "), "fin");
    assert_eq!(assainir("   "), "_");
    assert_eq!(assainir(&"x".repeat(100)).chars().count(), 80);
}

#[test]
fn deux_villages_homonymes_obtiennent_des_dossiers_distincts_et_stables() {
    let mut a = arbre(DEUX_VILLAGES);
    let o1 = a.element("o1").unwrap();
    let o2 = a.element("o2").unwrap();
    let s2 = a.segments(o2);
    let s1 = a.segments(o1);
    assert_eq!(s2, ["Territoire", "R", "D", "C", "F", "Ambato", "Puits"]);
    assert_eq!(s1, ["Territoire", "R", "D", "C", "F", "Ambato (v1)", "Puits"]);
    // stables : un nouvel arbre avec les memes noms figes donne les memes dossiers, quel que soit l'ordre
    let mut b = Arbre::new(a.noms.clone());
    b.charger(&serde_json::from_str(DEUX_VILLAGES).unwrap());
    let o1b = b.element("o1").unwrap();
    assert_eq!(b.segments(o1b), s1);
}

#[test]
fn le_chemin_d_un_equipement_suit_la_hierarchie() {
    let mut a = arbre(DEUX_VILLAGES);
    let e1 = a.element("e1").unwrap();
    assert_eq!(a.segments(e1), ["Territoire", "R", "D", "C", "F", "Ambato", "Puits", "Équipements", "Pompe _ A_B"]);
}

#[test]
fn un_dossier_cree_par_l_utilisateur_est_resolu_vers_sa_cible() {
    let mut a = arbre(DEUX_VILLAGES);
    let e1 = a.element("e1").unwrap();
    let mut segs = a.segments(e1);
    segs.push("photos d'équipement".into()); // casse differente
    assert_eq!(a.resoudre(&segs), Some(Cible::Entite { entity_type: "equipement".into(), entity_id: "e1".into(), categorie: "photos_equipement".into() }));
    let org: Vec<String> = ["Organisation", "Opérationnel", "Procédure"].iter().map(|s| s.to_string()).collect();
    assert_eq!(a.resoudre(&org), Some(Cible::Organisation { domaine: "operationnel".into(), categorie: "procedure".into() }));
}

#[test]
fn les_emplacements_invalides_ne_sont_pas_resolus() {
    let mut a = arbre(DEUX_VILLAGES);
    let cas: [&[&str]; 4] = [
        &["Territoire", "R"],
        &["Territoire", "R", "D", "C", "F", "Ambato", "Puits", "Photos d'équipement"], // categorie reservee aux equipements
        &["Organisation", "Opérationnel"],
        &["Autre", "R", "Dossier technique"],
    ];
    for c in cas {
        let segs: Vec<String> = c.iter().map(|s| s.to_string()).collect();
        assert_eq!(a.resoudre(&segs), None, "{c:?}");
    }
}

#[test]
fn un_chemin_recu_du_serveur_ajoute_les_noeuds_manquants() {
    let mut a = arbre(DEUX_VILLAGES);
    let chemin = vec![
        Noeud { genre: "region".into(), id: "r9".into(), nom: "Nouvelle".into() },
        Noeud { genre: "district".into(), id: "d9".into(), nom: "Dist".into() },
        Noeud { genre: "ouvrage".into(), id: "o9".into(), nom: "Forage".into() },
    ];
    let o9 = a.assurer_chemin(&chemin).unwrap();
    assert_eq!(a.segments(o9), ["Territoire", "Nouvelle", "Dist", "Forage"]);
}
