//! Scenarios du moteur (repris de SyncEngineTest.kt) + ajouts de la version Rust.

mod commun;

use std::fs;

use commun::{Bac, DOSSIER_OUVRAGE, FICHE};
use hydria_sync_core::stockage::{Etat, DOSSIER_ETAT};

const COPIE_CONFLIT: &str = "Territoire/Analanjirofo/Soanierana/Ampasina/Fkt 1/Village 1/Ouvrage A/Dossier technique/Fiche A (conflit serveur v2).xlsx";

// ------------------------------------------------------------------ serveur -> PC

#[tokio::test]
async fn premiere_synchronisation_place_les_fichiers_dans_l_arborescence() {
    let b = Bac::new("premiere");
    b.serveur.fiche_ouvrage("AAA");
    b.serveur.nouveau("proc.pdf", b"PDF", "procedure", None, None, Some("operationnel"));
    let r = b.sync().await;
    assert_eq!(r.telecharges, 2);
    assert_eq!(b.lire(FICHE), "AAA");
    assert_eq!(b.lire("Organisation/Opérationnel/Procédure/proc.pdf"), "PDF");
    assert!(r.propre(), "{:?}", r.erreurs);
    assert_eq!(r.suivis, 2);
}

#[tokio::test]
async fn les_dossiers_de_depot_sont_prepares_et_le_domaine_ferme_n_est_pas_cree() {
    let b = Bac::new("dossiers");
    b.sync().await;
    assert!(b.existe(&format!("{DOSSIER_OUVRAGE}/Dossier technique")));
    assert!(b.existe("Organisation/Opérationnel/Procédure"));
    assert!(!b.existe("Organisation/Financier"), "domaine sans droit de lecture");
    assert!(b.existe("À supprimer sur Hydria"));
}

#[tokio::test]
async fn une_deuxieme_synchronisation_ne_retelecharge_rien() {
    let b = Bac::new("deuxieme");
    b.serveur.fiche_ouvrage("AAA");
    b.sync().await;
    let avant = b.serveur.telechargements();
    let r = b.sync().await;
    assert_eq!(r.telecharges, 0);
    assert_eq!(b.serveur.telechargements(), avant);
}

#[tokio::test]
async fn un_sha_incorrect_est_refuse_puis_le_telechargement_est_repris() {
    let b = Bac::new("sha");
    let f = b.serveur.nouveau_avec_sha("Fiche A.xlsx", b"AAA", "dossier_technique", Some("ouvrage"), Some("o1"), None, Some(&"0".repeat(64)));
    let r = b.sync().await;
    assert_eq!(r.erreurs.len(), 1, "{:?}", r.erreurs);
    assert!(!b.existe(FICHE), "un fichier corrompu n'est jamais place");
    assert!(Etat::lire(&b.racine).en_attente.contains_key(&f.id));

    b.serveur.i().fichiers.get_mut(&f.id).unwrap().sha256 = hydria_sync_core::moteur::sha256_octets(b"AAA");
    let reprise = b.sync().await;
    assert_eq!(b.lire(FICHE), "AAA");
    assert!(reprise.propre(), "{:?}", reprise.erreurs);
    assert!(Etat::lire(&b.racine).en_attente.is_empty());
}

#[tokio::test]
async fn un_fichier_modifie_sur_le_serveur_est_mis_a_jour_localement() {
    let b = Bac::new("maj");
    let f = b.serveur.fiche_ouvrage("v1");
    b.sync().await;
    b.serveur.modifier(&f.id, Some(b"v2 plus long"), None);
    let r = b.sync().await;
    assert_eq!(r.telecharges, 1);
    assert_eq!(b.lire(FICHE), "v2 plus long");
}

#[tokio::test]
async fn un_fichier_supprime_sur_le_serveur_part_dans_la_corbeille_locale() {
    let b = Bac::new("corbeille");
    let f = b.serveur.fiche_ouvrage("AAA");
    b.sync().await;
    b.serveur.supprimer(&f.id);
    let r = b.sync().await;
    assert_eq!(r.corbeille, 1);
    assert!(!b.existe(FICHE));
    let n = walkdir::WalkDir::new(b.racine.join(DOSSIER_ETAT).join("corbeille")).into_iter().filter_map(Result::ok).filter(|e| e.file_type().is_file()).count();
    assert_eq!(n, 1);
}

#[tokio::test]
async fn un_renommage_cote_serveur_renomme_le_fichier_local() {
    let b = Bac::new("renommage");
    let f = b.serveur.fiche_ouvrage("AAA");
    b.sync().await;
    b.serveur.modifier(&f.id, None, Some("Fiche B.xlsx"));
    b.sync().await;
    assert!(!b.existe(FICHE));
    assert_eq!(b.lire(&format!("{DOSSIER_OUVRAGE}/Dossier technique/Fiche B.xlsx")), "AAA");
}

// ------------------------------------------------------------------ PC -> serveur

#[tokio::test]
async fn un_fichier_modifie_localement_envoie_une_nouvelle_version_avec_if_match() {
    let b = Bac::new("ifmatch");
    let f = b.serveur.fiche_ouvrage("v1");
    b.sync().await;
    b.ecrire(FICHE, "contenu modifie ici");
    let r = b.sync().await;
    assert_eq!(r.mis_a_jour, 1);
    assert_eq!(b.serveur.i().if_match, vec!["1"]);
    assert_eq!(b.serveur.i().contenus[&f.id], b"contenu modifie ici");
    assert_eq!(Etat::lire(&b.racine).fichiers[&f.id].version, 2);
    assert_eq!(b.sync().await.mis_a_jour, 0, "rien a renvoyer a la synchronisation suivante");
}

#[tokio::test]
async fn un_nouveau_fichier_est_depose_dans_la_bonne_categorie() {
    let b = Bac::new("depot");
    b.sync().await;
    b.ecrire(&format!("{DOSSIER_OUVRAGE}/Dossier technique/Nouveau plan.pdf"), "PLAN");
    b.ecrire("Organisation/Opérationnel/Procédure/consigne.txt", "CONSIGNE");
    let r = b.sync().await;
    assert_eq!(r.envoyes, 2, "{:?}", r.erreurs);
    let plan = b.serveur.par_nom("Nouveau plan.pdf");
    assert_eq!(plan.entity_type.as_deref(), Some("ouvrage"));
    assert_eq!(plan.entity_id.as_deref(), Some("o1"));
    assert_eq!(plan.categorie, "dossier_technique");
    let consigne = b.serveur.par_nom("consigne.txt");
    assert_eq!(consigne.domaine.as_deref(), Some("operationnel"));
    assert_eq!(consigne.categorie, "procedure");
    assert_eq!(b.sync().await.envoyes, 0, "pas de renvoi");
}

#[tokio::test]
async fn un_fichier_hors_des_categories_n_est_pas_envoye() {
    let b = Bac::new("hors");
    b.sync().await;
    b.ecrire("brouillon.txt", "x");
    b.ecrire("Organisation/Opérationnel/vrac.txt", "x");
    let r = b.sync().await;
    assert_eq!(r.envoyes, 0);
    assert_eq!(r.ignores.len(), 2, "{:?}", r.ignores);
    assert_eq!(b.serveur.compter("POST /api/sync/upload"), 0);
}

#[tokio::test]
async fn les_fichiers_temporaires_ne_sont_jamais_envoyes() {
    let b = Bac::new("temporaires");
    b.sync().await;
    b.ecrire(&format!("{DOSSIER_OUVRAGE}/Dossier technique/~$Fiche.xlsx"), "verrou office");
    b.ecrire(&format!("{DOSSIER_OUVRAGE}/Dossier technique/brouillon.tmp"), "x");
    assert_eq!(b.sync().await.envoyes, 0);
}

#[tokio::test]
async fn un_fichier_refuse_n_est_pas_renvoye_tant_qu_il_ne_change_pas() {
    let b = Bac::new("refuse");
    b.sync().await;
    let rel = format!("{DOSSIER_OUVRAGE}/Dossier technique/refuse.pdf");
    b.ecrire(&rel, "v1");
    b.serveur.i().refuser_depots = true;
    assert_eq!(b.sync().await.erreurs.len(), 1);
    let essais = b.serveur.compter("POST /api/sync/upload");
    b.sync().await;
    assert_eq!(b.serveur.compter("POST /api/sync/upload"), essais, "pas de nouvel essai avec le meme contenu");
    b.serveur.i().refuser_depots = false;
    b.ecrire(&rel, "v2 modifie");
    assert_eq!(b.sync().await.envoyes, 1, "un contenu modifie est de nouveau propose");
}

// ------------------------------------------------------------------ suppressions locales

#[tokio::test]
async fn une_suppression_locale_n_est_pas_propagee_par_defaut() {
    let b = Bac::new("suppr-locale");
    let f = b.serveur.fiche_ouvrage("AAA");
    b.sync().await;
    fs::remove_file(b.chemin(FICHE)).unwrap();
    let r = b.sync().await;
    assert_eq!(r.ignores.len(), 1);
    assert!(b.serveur.i().fichiers[&f.id].deleted_at.is_none());
    assert_eq!(b.serveur.compter("DELETE"), 0);
    assert!(!b.existe(FICHE), "pas retelecharge tant que le serveur ne change pas");
    assert_eq!(b.sync().await.telecharges, 0);
}

#[tokio::test]
async fn une_suppression_locale_n_est_propagee_que_si_l_option_est_activee() {
    let b = Bac::new("propager");
    let f = b.serveur.fiche_ouvrage("AAA");
    let mut cfg = b.config.clone();
    cfg.propager_suppressions = true;
    b.sync_avec(&cfg).await;
    fs::remove_file(b.chemin(FICHE)).unwrap();
    b.sync_avec(&cfg).await;
    assert!(b.serveur.i().fichiers[&f.id].deleted_at.is_some());
    assert_eq!(b.serveur.i().if_match, vec!["1"]);
}

#[tokio::test]
async fn un_fichier_supprime_localement_puis_modifie_sur_le_serveur_est_restaure() {
    let b = Bac::new("restaure");
    let f = b.serveur.fiche_ouvrage("v1");
    b.sync().await;
    fs::remove_file(b.chemin(FICHE)).unwrap();
    b.sync().await;
    b.serveur.modifier(&f.id, Some(b"v2"), None);
    b.sync().await;
    assert_eq!(b.lire(FICHE), "v2");
}

// ------------------------------------------------------------------ conflits

async fn provoquer_conflit(b: &Bac) -> String {
    let f = b.serveur.fiche_ouvrage("v1");
    b.sync().await;
    b.ecrire(FICHE, "ma version locale");
    b.serveur.modifier(&f.id, Some(b"version du serveur"), None);
    f.id
}

#[tokio::test]
async fn un_conflit_conserve_la_version_locale_et_enregistre_celle_du_serveur_a_cote() {
    let b = Bac::new("conflit");
    provoquer_conflit(&b).await;
    let r = b.sync().await;
    assert_eq!(r.conflits.len(), 1);
    assert_eq!(b.lire(FICHE), "ma version locale", "le local n'est jamais ecrase");
    assert_eq!(b.lire(COPIE_CONFLIT), "version du serveur");
    assert_eq!(b.serveur.compter("PATCH"), 0, "rien n'est envoye tant que le conflit n'est pas resolu");
    assert_eq!(b.sync().await.conflits.len(), 1);
    assert_eq!(b.lire(FICHE), "ma version locale");
}

#[tokio::test]
async fn resoudre_un_conflit_en_supprimant_la_copie_envoie_ma_version() {
    let b = Bac::new("garder");
    let id = provoquer_conflit(&b).await;
    b.sync().await;
    fs::remove_file(b.chemin(COPIE_CONFLIT)).unwrap();
    let r = b.sync().await;
    assert!(r.conflits.is_empty(), "{:?}", r.conflits);
    assert_eq!(b.serveur.i().if_match, vec!["2"], "If-Match sur la version courante du serveur");
    assert_eq!(b.serveur.i().contenus[&id], b"ma version locale");
    assert_eq!(b.serveur.i().fichiers[&id].version, 3);
}

#[tokio::test]
async fn resoudre_un_conflit_en_adoptant_la_copie_aligne_sans_rien_envoyer() {
    let b = Bac::new("adopter-copie");
    let id = provoquer_conflit(&b).await;
    b.sync().await;
    fs::rename(b.chemin(COPIE_CONFLIT), b.chemin(FICHE)).unwrap();
    let r = b.sync().await;
    assert!(r.conflits.is_empty(), "{:?}", r.conflits);
    assert_eq!(b.serveur.compter("PATCH"), 0);
    assert_eq!(b.lire(FICHE), "version du serveur");
    let s = &Etat::lire(&b.racine).fichiers[&id];
    assert!(!s.conflit);
    assert_eq!(s.version, 2);
}

#[tokio::test]
async fn une_copie_de_conflit_n_est_jamais_envoyee_comme_nouveau_fichier() {
    let b = Bac::new("copie-jamais");
    provoquer_conflit(&b).await;
    b.sync().await;
    b.sync().await;
    assert_eq!(b.serveur.compter("POST /api/sync/upload"), 0);
}

// ------------------------------------------------------------------ ajouts de la version Rust

#[tokio::test]
async fn un_fichier_deja_present_et_identique_est_adopte_sans_telechargement() {
    let b = Bac::new("adoption");
    b.serveur.fiche_ouvrage("AAA");
    b.ecrire(FICHE, "AAA");
    let r = b.sync().await;
    assert_eq!(r.adoptes, 1);
    assert_eq!(r.telecharges, 0);
    assert_eq!(b.serveur.telechargements(), 0);
    assert!(!b.existe(&format!("{DOSSIER_OUVRAGE}/Dossier technique/Fiche A (00000001).xlsx")), "pas de doublon");
}

#[tokio::test]
async fn un_etat_perdu_est_reconstruit_sans_doublon_ni_envoi() {
    let b = Bac::new("reconstruction");
    let f = b.serveur.fiche_ouvrage("AAA");
    b.serveur.nouveau("proc.pdf", b"PDF", "procedure", None, None, Some("operationnel"));
    b.sync().await;
    let nouveau = format!("{DOSSIER_OUVRAGE}/Dossier technique/plan local.pdf");
    b.ecrire(&nouveau, "PLAN");
    // arret brutal : etat coupe en deux et aucune copie de secours
    let principal = Etat::fichier(&b.racine);
    let texte = fs::read(&principal).unwrap();
    fs::write(&principal, &texte[..texte.len() / 2]).unwrap();
    let _ = fs::remove_file(hydria_sync_core::stockage::avec_suffixe(&principal, ".bak"));

    let r = b.sync().await;
    assert!(r.alerte_etat.is_some());
    assert_eq!(r.adoptes, 2, "les fichiers presents sont reconnus");
    assert_eq!(r.telecharges, 0, "rien n'est retelecharge");
    assert_eq!(r.envoyes, 0, "rien n'est envoye pendant la reconstruction");
    assert!(Etat::lire(&b.racine).fichiers.contains_key(&f.id));

    let suite = b.sync().await;
    assert_eq!(suite.envoyes, 1, "le fichier local est envoye a la synchronisation suivante");
    assert!(suite.alerte_etat.is_none());
}

#[tokio::test]
async fn un_etat_tronque_est_repris_de_la_copie_de_secours() {
    let b = Bac::new("secours");
    b.serveur.fiche_ouvrage("AAA");
    b.sync().await;
    b.sync().await; // la copie de secours existe
    let principal = Etat::fichier(&b.racine);
    let texte = fs::read(&principal).unwrap();
    fs::write(&principal, &texte[..texte.len() - 10]).unwrap();
    let r = b.sync().await;
    assert!(r.alerte_etat.as_ref().unwrap().contains("copie de secours"));
    assert_eq!(r.telecharges + r.adoptes, 0, "rien a refaire");
    assert!(r.propre(), "{:?}", r.erreurs);
}

#[tokio::test]
async fn l_etat_ecrit_reste_lisible_par_la_version_kotlin() {
    let b = Bac::new("format");
    b.serveur.fiche_ouvrage("AAA");
    b.sync().await;
    let texte = fs::read_to_string(Etat::fichier(&b.racine)).unwrap();
    for cle in ["\"curseur\"", "\"fichiers\"", "\"relPath\"", "\"noms\"", "\"enAttente\"", "\"protection\""] {
        assert!(texte.contains(cle), "{cle} absent");
    }
}
