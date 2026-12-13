# Plan de suppression de `plannings` (après la phase 7b)

*2026-12-10. Décisions de l'utilisateur : priorité « normale »/vide → « moyenne » acceptée, statut vide → « planifiee » accepté (D17) ; **pas de vue `v_planning` : tout réécrire directement** (D18). **À valider avant de commencer.***

## Ampleur (mesurée dans le code)

- **Django** : environ 200 fichiers Python lisent ou écrivent `Planning`, `PlanningEmploye` ou la table `plannings` (hors migrations et tests). Le plus gros est dans `planning` (66 fichiers, ~1 300 occurrences), puis `core` (16), `inventory` (12), `accounting` (11), `employees` (11), `billing` (10), `inspections`, `feed`, `messaging`, `organization`, plus le middleware et le bot. 14 fichiers de tests.
- **Site Rust** (worktree `C:/tmp/wt-web-rust-p1`) : 29 fichiers, surtout `planning_calendrier.rs`, `geographie_trajets.rs`, `planning_consolide.rs`, `fiche_ouvrage.rs`, `liste_plannings.rs`.
- **Applis mobiles** (Terrain, Logistique, widgets) : elles passent par l'API Django (`/api/mobile/planning/...`). **Le contrat JSON reste identique** : seules les vues serveur changent, sans réinstaller les applis.

## Principes

1. **Lecture** : chaque page lit la table métier de son module (`Reparation`, `Conge`, `Recouvrement`…). Les pages transverses (calendrier, agenda, matriciel, paie, fiche ouvrage, widgets) passent par **un service de lecture Python** (`services_lecture.py`) qui interroge les 8 tables avec des agrégats SQL et renvoie des objets normalisés (pas de vue SQL).
2. **Écriture** : directement dans la table métier (services `services_absences`, `services_recouvrement`, et de nouveaux services par module). L'aiguillage de `Planning.save` cesse d'être utilisé module par module.
3. **Liens** : les champs Django `planning` deviennent `activite` (FK vers `ActiviteRegistre`, colonnes `activite_id` déjà remplies). Les anciennes colonnes `planning_id` ne sont supprimées qu'au lot final.
4. **Transition** : le miroir garde `plannings` à jour tant qu'un lecteur ancien existe (Django pas encore réécrit, Rust, VPS). On peut donc déployer lot par lot ; le miroir et l'aiguillage disparaissent au lot final.
5. Chaque lot : tests du module réécrits sur les tables métier + le test décisif des 9 suites ; présentation et validation avant le lot suivant.

## Lots

| Lot | Contenu |
|---|---|
| 0. Socle | Modèles Django des liens `activite` (planningdetails, bons, paiements forfaitaires, pièces, pointages, indemnités, récupérations, actions correctives, relances) ; `services_lecture.py` (activités d'un employé / d'un ouvrage / d'une période, titulaire + participants, composants) avec ses tests ; règle de nommage des API inchangée |
| 1. Absences | Congés, repos, fériés, récupérations, matriciel, gardiens, solde de congés, paie et RH qui comptent les absences (`employees`, `views_conges*`, `views_recuperations`, `views_annulation_repos`) |
| 2. Recouvrement | Factures forfaitaires, tableau de bord forfaitaire, caissière, prévisions, frais de déplacement, compta qui lit les paiements par planning (`billing`, `accounting`) |
| 3. Réparations et livraisons | Page des réparations (+ API, import, ancienne version à supprimer), livraisons, bons, fiche de stock, `inventory`, analyse des pièces, coûts par type, relances de réparations (`messaging`) |
| 4. Travaux sur ouvrage | Suivi ouvrage, entretien, réhabilitation, chantier : visites, tournées (préparation, routière), pointage GPS, indemnités, inspections (actions correctives), photos, fiche ouvrage |
| 5. Transverses | Calendrier, agenda, liste, dashboard planning, page générique de saisie et API mobile `planning/enregistrer`, `core` (widgets, interventions d'ouvrage, recherche mobile, rapports ; migration `core/0020` à régler avec l'autre session), `feed`, middleware, fusion de fiches (journal), commandes `populate_*`/`nettoyer_*`/`merge_*`, bot Telegram |
| 6. Site Rust | Les 29 fichiers relisent les tables métier (même logique que `services_lecture`) ; rôle de lecture production mis à jour |
| 7. D13 | Fonctionnalité et grading depuis les coupures « panne technique », réparations, réhabilitations (obligatoire avant la production) |
| 8. Suppression | Plus aucune occurrence de `plannings` dans le code (contrôle par recherche) ; retrait de l'aiguillage, du miroir, des modèles `Planning`, `PlanningEmploye`, des composants m2m ; migrations qui retirent les colonnes `planning_id` ; sauvegarde vérifiée, puis **DROP de `plannings`, `planning_employees`, `plannings_composants_*` sur accord explicite** |

## Décisions en cours de route

- D20 (2026-12-11) : une seule version du calcul des coûts par type (`couts_types.py` garde la logique, `views_couts_types.py` l'appelle) — lot 5.
- D21 (2026-12-11) : `BonLivraison` et `RelanceReparations` pointeront vers la table `reparations` (lot 8).
- D30 (2026-12-13) : remplace D21 pour les bons : `BonLivraison` reste rattaché au registre (`activite_id` -> activite_registre, toutes tables), seuls 2 078/4 591 bons étant sur des réparations. Inspections : la première fiche (ordre alphabétique) est gardée. Migration planning/0086 (pointage GPS unique par activité) acceptée.
- D31 (2026-12-13) : lot 7 (D13) : réparation active = non terminée/annulée et commencée il y a moins de 90 jours (ou à venir) ; panne en cours = dernière coupure d'un point d'eau au motif panne technique (travaux, maintenance compris) sans remise depuis ; non fonctionnel = chantier actif ou tous les points d'eau coupés pour panne ou case manuelle ; grading B = réparation active, D = réhabilitation active (même fenêtre), « panne » = panne en cours ou mots-clés.
- D32 (2026-12-13) : grading « A » conservé pour une panne sans intervention prévue ; facture client : surnom du responsable ; GRANT SELECT du rôle hydria_rust_lecture accordé, à exécuter au déploiement du site Rust (avant le binaire).
- D22 (2026-12-13) : fusion de fiches -> les activités des fiches sources passent dans la table de la catégorie de la fiche cible (`deplacer_objet`), l'annulation les remet ; non déplacées : absences, activités à plusieurs missions, recouvrements avec paiements.
- D23 (2026-12-13) : paiements forfaitaires d'une réparation dédoublée -> ils suivent le recouvrement (`planning_id` = recouvrement ou vide), plus comptés sur la réparation (60 sur la copie ; étape ajoutée à `reclasser_recouvrements`).
- D24 (2026-12-13) : post quotidien « réparations » du fil = interventions terminées seulement.
- D25 (2026-12-13) : signalement de réparation -> activité sans titulaire si le déclarant ne peut pas l'être (client, absent ou déjà occupé).
- D26 (2026-12-13) : report d'une activité (mobile, widget, clôture) = journée entière, l'heure est perdue.
- D27 (2026-12-13) : bouton « tout supprimer » du planning conservé (vide les 8 tables métier).
- D29 (2026-12-13) : repos mal typés corrigés (copie) : c2bfc1c0 (« Repos sur terrain », type « Gestion financière », annulé car férié) et 5 « Repos sur terrain » de type « Entretien » -> type « Absent » (0204e792…), fiche « Repos sur terrain » ; à refaire en production après la migration des données.
- D28 (2026-12-13) : en cas d'écart avec le miroir (84 congés annulés), la table métier fait foi.

## Production (rappel, ordre)

Sauvegarde → migrations (prévenir avant chacune) → `migrer_planning_activites --appliquer` → contrôle (`CONTROLE_pertes_script.py` contre la sauvegarde) → miroirs → code, lot par lot → suppression finale sur accord.


## Lot 6 (site Rust) : fait le 2026-12-13, à valider
Worktree `C:/tmp/wt-rust-refonte` (branche `refonte/lot6-rust` depuis `web-rust/phase-3`), non commité, non déployé. 25 fichiers de `rust_web/crates/hydria-web/src` lisent `activite_registre`, `activite_employe` et les 8 tables métier (helpers `activites_r1.rs`, `activites_r2_ouvrages.rs`) ; `cargo test -p hydria-web --lib` : 237 OK. Contrôles ancien/nouveau sur `hydria_refonte` : écarts tous expliqués (D26 journée entière, D28 congés annulés, jours Madagascar au lieu d'UTC).
**Avant tout déploiement** : `GRANT SELECT` au rôle `hydria_rust_lecture` sur activite_registre, activite_employe, reparations, activites_{suivi_ouvrage,chantier,conge,recouvrement,entretien,rehabilitation,hors_ouvrage} et les 14 tables de composants (`*_composants_equipement` / `*_composants_point_eau`) ; puis mettre à jour `docs/PARITE.md` et l'oracle `tools/oracle_liste_plannings.py` (clé photo = nombre de photos, filtre « non validés »).

## Lot 7 (D13) : fait le 2026-12-13, à valider
Django : `organization/services_fonctionnalite.py` (fenêtre de 90 jours, `get_points_en_panne`, `get_ouvrages_panne_totale_ids`, source « panne »), `planning/grading.py` (indicateurs D31), `sync_ouvrage_grading_annuel` (même calcul, `--annee-source` ignoré), filtres « non fonctionnel » de la liste des ouvrages, tableau de bord structure (compteur « en panne »), titre de la demande de chantier ; tests `organization.tests_fonctionnalite_d13` (4 OK). Rust : `activites_d13.rs`, `dashboard_structure.rs` (+ gabarit), `reparations_classif.rs` ; 237 tests OK. Copie : réparation active 150 -> 123 ouvrages ; grading A 1 115 -> 1 160, B 152 -> 124, B panne 4 -> 1, D 33 -> 19 ; aucune panne en cours sur la copie (dump antérieur au reclassement des coupures). Rust lit en plus `coupures_eau` et `pointseaus` (déjà accordées).
Migration planning/0086 appliquée sur la copie le 2026-12-13.

## Lot 8 (suppression) : code fait le 2026-12-13, migrations appliquées sur la copie le 2026-12-13 (accord de l'utilisateur)
- Code : plus de modèle `Planning` / `PlanningEmploye`, plus d'aiguillage (services_activites nettoyé), plus de miroir (commande planning_miroir supprimée, copie dans le scratchpad), plus de champs planning sur planningdetails, planning_pieces, bons_livraison, indemnites, pointages_gps, reparations, paiements_forfaitaires, recuperations, actions_correctives, relances ; widgets core sur le registre (current_activite / activite, mêmes colonnes). Restent volontairement : `migrer_planning_activites` et `reclasser_recouvrements` (migration de production, SQL brut sur plannings), clés JSON / URL « planning ».
- Migrations : planning/0087 (retrait des déclencheurs du miroir), billing/0111, employees/0091, inspections/0019, messaging/0009, core/0021 (dépend de core/0020 constat_realisation, jamais appliquée ailleurs), planning/0088 (retrait des colonnes planning_id ; Planning/PlanningEmploye retirés de l'état Django SEULEMENT). Contrôle copie : aucune perte de lien (reparations.planning_id = id partout).
- Tables `plannings`, `planning_employees`, `plannings_composants_*`, `activite_tables_miroir` : conservées (archive figée) ; DROP final sur accord explicite après sauvegarde vérifiée.
- Production : `migrate planning 0086` (et dépendances), `migrer_planning_activites --appliquer`, contrôle des pertes, `reclasser_recouvrements --appliquer`, corrections D29, puis `migrate` (lot 8).
- Tests : 1 765 tests, 39 échecs/erreurs, aucun nouveau (tous déjà présents avant le lot 8).
- Copie après migration : 0 déclencheur vers plannings, plus aucune FK entrante (hors tables de l'archive), colonnes planning_id retirées du schéma public (encore présentes dans le schéma `orig`, copie de référence du contrôle des pertes) ; plannings conservée (14 319 lignes) ; 37 pages du planning/congés/récupérations/indemnités/livraisons/grading sans erreur (ni 404 ni 500). Hors refonte, non appliquées : accounting/0048, authentication/0001-0003.
- 2026-12-13 (accord explicite de l'utilisateur) : DROP sur la copie hydria_refonte de plannings (14 319), planning_employees (5 933), plannings_composants_equipement (887), plannings_composants_point_eau (512), activite_tables_miroir (8), par la nouvelle commande `supprimer_archive_plannings --confirmer` (contrôles : 0088 appliquée, aucune FK / vue / déclencheur restant). Sauvegarde vérifiée avant (nombre de lignes identique, pg_restore --list OK) : `sauvegardes_refonte/hydria_refonte_archive_plannings_20261213-231719.dump` (+ .sql), dossier ignoré par git. Après : check OK, 42 pages sans erreur. Production : même commande, après sauvegarde et accord.
