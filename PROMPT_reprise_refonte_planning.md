# Reprise de la refonte du planning (après la phase 7a, 2026-12-10)

Copie ce prompt dans une nouvelle session Claude Code ouverte dans `backend/`.

---

Reprends la refonte du planning Hydria à la **phase 7b : vérification exhaustive de l'absence de perte de données**, avant la suppression complète de la table `plannings`. Avant toute action, lis :
- `../PLAN_revise.md` : le plan validé et les décisions D1 à D15 ;
- `../INVENTAIRE_planning.md`, §5 à §15 : mesures du VPS, phases 1 à 7a et résultats des tests ;
- la mémoire `refonte-planning-tables-metier.md`.

## Règles (inchangées)
- Travailler phase par phase : présenter le résultat et **attendre ma validation** avant la phase suivante.
- Ne jamais toucher à la base de production sans sauvegarde vérifiée. Pas de DROP ni de DELETE de tables, sauf pour la suppression finale de `plannings` (voir l'objectif final), avec mon accord explicite.
- Tout se fait d'abord sur la copie locale **`hydria_refonte`**. En cas de doute, s'arrêter et me poser la question.
- Rien n'est commité ni déployé pour la refonte. Ne pas committer ni déployer sans que je le demande.

## Environnement
- Copie de travail : `PYTHONPATH=<scratchpad>/deploy python manage.py <cmd> --settings=settings_refonte`. Le fichier `settings_refonte.py` contient `from hydria.settings import *`, `DATABASES['default']['NAME'] = 'hydria_refonte'` et `TEST NAME = 'test_hydria_coupures'`. Si le scratchpad a été vidé, le recréer.
- Tests : `--settings=settings_test_coupures --testrunner django.test.runner.DiscoverRunner --noinput --keepdb`. Pour migrer directement la base de test : `settings_testdb_direct` (NAME='test_hydria_coupures').
- **Test décisif de l'aiguillage** : activer les 8 miroirs dans `test_hydria_coupures` (INSERT dans `activite_tables_miroir`), lancer les 9 suites (`planning`, `employees`, `billing`, `accounting`, `organization`, `messaging`, `inventory`, `inspections`, `core`, 1 698 tests, environ 13 min, sortie vers un fichier), puis retirer les miroirs. Référence : 40 échecs, tous antérieurs à la refonte (liste au §10 et au §15 de l'inventaire).
- Sauvegarde complète du VPS : `Documents/Formation appli web/sauvegardes_hydria/hydria_vps_20261210-160213.dump`.
- `makemigrations` ajoute des écarts anciens (`pointagegps.automatique`, des modifications dans infrastructure et inspections) : les retirer, ou écrire les migrations à la main.

## État à la fin de la phase 7a
- **Tables métier** :
  - `reparations` (adaptée) et 7 tables `activites_*` : suivi d'ouvrage, chantier, congé, recouvrement, entretien, réhabilitation, hors ouvrage ;
  - `activite_employe` (titulaire et participants), `activite_registre` (FK réelles), `occupation` (EXCLUDE entre absences, trigger absence contre travail, erreur 23P01).
- **Données** : 14 307 plannings migrés par `migrer_planning_activites --appliquer` (idempotente, rapport `CONTROLE_migration.md`, 276 décisions de conflit confirmées).
- **Miroir** (migrations `planning/0078`, `0080`, `0083`) : les tables métier sont recopiées dans `plannings` et `planning_employees`, avec le même UUID. Activation table par table : `planning_miroir --activer <table>`. **Les 8 miroirs sont actifs sur la copie.**
- **Aiguillage** (`apps/planning/services_activites.py`) : il est branché sur `Planning.save` et `delete`, `QuerySet.update`, `delete` et `bulk_create`, `PlanningEmploye` et les composants (m2m). Il n'agit que pour les tables dont le miroir est actif. Le SQL direct de `views_simple` est suivi de `resynchroniser()`.
- **Services** : `services_absences.py` (le férié remplace un repos ou un congé, sans récupération) et `services_recouvrement.py` (collecteur absent = activité sans titulaire, avec une note).
- **Liens remplis par la base** :
  - `planning/0079` : `activite_id` à partir de `planning_id`, sur 9 tables ;
  - `planning/0081` : `fiches_stock.bon_livraison_id` à partir du repère texte.
- **Migrations de la refonte** (aucune sur le VPS) :
  - employees `0089`, `0090` ; billing `0109` ; inspections `0018` ; messaging `0008` ; inventory `1020` ;
  - planning `0073` à `0083`.

## Objectif final (décision du 2026-12-10, D16)
**À la fin de la refonte, il n'y a plus de table `plannings`, pas même `plannings_archive`.** Ça se fait en deux temps :
1. d'abord **prouver qu'aucune donnée n'est perdue** entre `plannings` et les tables métier ;
2. ensuite **supprimer complètement `plannings`** : plus aucun code (Django, site Rust, bot, widgets) ne lit ni n'écrit cette table ; les FK `planning_id` sont remplacées par `activite_id` vers `activite_registre`.

La règle « renommer en `_archive` » ne s'applique pas à `plannings`. Sa suppression finale se fera après une sauvegarde vérifiée, et uniquement sur mon accord explicite donné à ce moment-là.

## Étape suivante : phase 7b, vérification exhaustive de l'absence de perte (à présenter avant d'agir)
1. **Contrôle colonne par colonne** des 14 307 plannings : pour chaque colonne de `plannings`, retrouver la valeur dans la table métier (correspondances de la migration, inverses du miroir `0080` pour les réparations), ou la justifier (note `[Refonte 2026-12]` dans la remarque, heure ramenée à minuit (D4), décision de conflit). Rapport `CONTROLE_pertes.md` : écarts par table et par colonne, avec des exemples.
2. **Participants** : `planning_employees` contre `activite_employe` (présence, notes). **Composants** : `plannings_composants_*` contre `*_composants_*`. **Cibles, missions, phases.**
3. **Tables liées** : tout `planning_id` non nul (planningdetails, bons_livraison, paiements_forfaitaires, planning_pieces, pointages_gps, indemnites, recuperations, actions_correctives, relances, widgets core, fiches_stock par repère) doit avoir son `activite_id`. Montants et numéros DiameX identiques.
4. **Me présenter le résultat.** Pour chaque écart non justifié : le corriger, ou me demander.

## Puis : suppression de `plannings` (plan à me proposer, module par module)
- Remplacer les FK `planning_id` par `activite_id` dans le code et les modèles (Django 4.2 sur le VPS).
- Réécrire les **lecteurs** pour qu'ils lisent les tables métier :
  - pages Django (calendrier, matriciel, paie, compta, analyses, widgets) ;
  - site Rust (SQL direct sur `plannings`, `planningdetails`, `bons_livraison`, `fiches_stock`) ;
  - bot Telegram (`hydria_analytics_bot.py`).
- Réécrire les **écrivains** qui passent encore par l'aiguillage `Planning.save`, pour qu'ils écrivent directement dans les tables métier. L'aiguillage et le miroir ne sont qu'une étape de transition : ils disparaissent avec `plannings`.
- **Question à me poser avant de commencer** : une vue de lecture temporaire (`v_planning`) est-elle acceptable pendant la réécriture des lecteurs, ou faut-il tout réécrire directement ?
- Ensuite : D13 (calcul de fonctionnalité et grading à partir des coupures « panne technique », des réparations et des réhabilitations, **obligatoire avant la production**, à cause des 520 réparations jamais clôturées) ; tables `core` des widgets d'intervention (migration locale `core/0020` absente du VPS) ; correction de `jours_feries` pour 2025 ; phase 8 (tests) ; phase 9 (Rust).

## Points en suspens à me rappeler
- 44 fiches de stock pointent vers un bon de livraison supprimé.
- Le formulaire `FichePoste` devrait rendre `categorie_activite` obligatoire (à me proposer).
- Bugs relevés, non corrigés : dans `views_paiement_forfaitaire.py`, `api_paiement_create` est défini deux fois et `derniers_evenements_coupure` n'est pas défini ; `views_simple.py` utilise `planning_id` sans le définir (lignes 1337 et 1347).
- Le déploiement en production demandera, dans l'ordre :
  1. une sauvegarde ;
  2. les migrations ;
  3. `migrer_planning_activites --appliquer` ;
  4. le contrôle ;
  5. l'activation des miroirs module par module ;
  6. le déploiement du code.

  Me prévenir avant chaque migration SQL.
