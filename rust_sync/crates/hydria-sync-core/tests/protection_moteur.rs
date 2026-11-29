//! Protection de l'arborescence (dossiers verrouilles + retablissement) et dossier « A supprimer sur Hydria ».
//! Dans le profil de l'utilisateur : les droits NTFS y sont ceux d'un vrai dossier Hydria.

mod commun;

use std::fs;

use commun::{Bac, DOSSIER_OUVRAGE, FICHE};
use hydria_sync_core::moteur::A_SUPPRIMER;
use hydria_sync_core::stockage::Etat;

#[tokio::test]
async fn un_fichier_deplace_est_remis_a_sa_place_sans_rien_envoyer() {
    let b = Bac::protege("deplace");
    b.serveur.fiche_ouvrage("AAA");
    b.sync().await;
    fs::rename(b.chemin(FICHE), b.chemin(&format!("{DOSSIER_OUVRAGE}/Fiche A.xlsx"))).unwrap();
    let r = b.sync().await;
    assert_eq!(r.retablis, 1, "{:?} {:?}", r.erreurs, r.ignores);
    assert_eq!(b.lire(FICHE), "AAA");
    assert!(!b.existe(&format!("{DOSSIER_OUVRAGE}/Fiche A.xlsx")));
    assert_eq!(b.serveur.compter("POST /api/sync/upload") + b.serveur.compter("PATCH"), 0);
}

#[tokio::test]
async fn un_fichier_supprime_est_retelecharge() {
    let b = Bac::protege("supprime");
    b.serveur.fiche_ouvrage("AAA");
    b.sync().await;
    fs::remove_file(b.chemin(FICHE)).unwrap();
    let r = b.sync().await;
    assert_eq!(r.retablis, 1);
    assert_eq!(b.lire(FICHE), "AAA");
}

#[cfg(windows)]
#[tokio::test]
async fn les_dossiers_de_l_arborescence_sont_verrouilles() {
    let b = Bac::protege("verrou");
    b.serveur.fiche_ouvrage("AAA");
    b.sync().await;
    assert!(Etat::lire(&b.racine).protection);
    let ouvrage = b.chemin(DOSSIER_OUVRAGE);
    assert!(hydria_sync_core::protection::est_verrouille(&ouvrage));
    assert!(fs::rename(&ouvrage, ouvrage.with_file_name("Renomme")).is_err(), "un dossier geré ne peut pas etre renomme");
    assert!(!hydria_sync_core::protection::est_verrouille(&b.chemin(A_SUPPRIMER)), "le dossier de depot reste libre");
}

#[tokio::test]
async fn desactiver_la_protection_rend_les_dossiers() {
    let b = Bac::protege("desactiver");
    b.sync().await;
    let mut cfg = b.config.clone();
    cfg.proteger_arborescence = false;
    b.sync_avec(&cfg).await;
    assert!(!Etat::lire(&b.racine).protection);
    assert!(!hydria_sync_core::protection::est_verrouille(&b.chemin(DOSSIER_OUVRAGE)));
}

// ------------------------------------------------------------------ « A supprimer sur Hydria »

fn deposer(b: &Bac, nom: &str, contenu: &str) {
    fs::write(b.chemin(&format!("{A_SUPPRIMER}/{nom}")), contenu).unwrap();
}

#[tokio::test]
async fn un_fichier_depose_est_supprime_sur_le_serveur_et_range_dans_la_corbeille() {
    let b = Bac::new("a-supprimer");
    let f = b.serveur.fiche_ouvrage("AAA");
    b.sync().await;
    fs::rename(b.chemin(FICHE), b.chemin(&format!("{A_SUPPRIMER}/Fiche A.xlsx"))).unwrap();
    let r = b.sync().await;
    assert_eq!(r.supprimes, 1, "{:?}", r.erreurs);
    assert!(b.serveur.i().fichiers[&f.id].deleted_at.is_some());
    assert!(!b.existe(&format!("{A_SUPPRIMER}/Fiche A.xlsx")));
    assert!(!Etat::lire(&b.racine).fichiers.contains_key(&f.id));
}

#[tokio::test]
async fn un_fichier_inconnu_reste_dans_le_dossier_et_n_est_jamais_envoye() {
    let b = Bac::new("inconnu");
    b.sync().await;
    deposer(&b, "perso.txt", "a moi");
    let r = b.sync().await;
    assert_eq!(r.supprimes, 0);
    assert_eq!(r.ignores.len(), 1);
    assert!(b.existe(&format!("{A_SUPPRIMER}/perso.txt")));
    assert_eq!(b.serveur.compter("POST /api/sync/upload"), 0);
}

#[tokio::test]
async fn plusieurs_jumeaux_sans_indice_ne_sont_pas_supprimes() {
    let b = Bac::new("jumeaux");
    b.serveur.fiche_ouvrage("AAA");
    b.serveur.nouveau("Copie.xlsx", b"AAA", "dossier_technique", Some("ouvrage"), Some("o1"), None);
    b.sync().await;
    deposer(&b, "x.xlsx", "AAA");
    let r = b.sync().await;
    assert_eq!(r.supprimes, 0);
    assert_eq!(b.serveur.compter("DELETE"), 0);
}

#[tokio::test]
async fn le_jumeau_dont_la_place_est_vide_est_celui_qui_est_supprime() {
    let b = Bac::new("jumeau-vide");
    let f = b.serveur.fiche_ouvrage("AAA");
    b.serveur.nouveau("Copie.xlsx", b"AAA", "dossier_technique", Some("ouvrage"), Some("o1"), None);
    b.sync().await;
    fs::rename(b.chemin(FICHE), b.chemin(&format!("{A_SUPPRIMER}/Fiche A.xlsx"))).unwrap();
    let r = b.sync().await;
    assert_eq!(r.supprimes, 1);
    assert!(b.serveur.i().fichiers[&f.id].deleted_at.is_some());
}

#[tokio::test]
async fn un_refus_du_serveur_remet_le_fichier_a_sa_place() {
    let b = Bac::new("refus-suppr");
    b.serveur.fiche_ouvrage("AAA");
    b.sync().await;
    b.serveur.i().refuser_suppressions = true;
    fs::rename(b.chemin(FICHE), b.chemin(&format!("{A_SUPPRIMER}/Fiche A.xlsx"))).unwrap();
    let r = b.sync().await;
    assert_eq!(r.erreurs.len(), 1, "{:?}", r.erreurs);
    assert_eq!(b.lire(FICHE), "AAA");
}
