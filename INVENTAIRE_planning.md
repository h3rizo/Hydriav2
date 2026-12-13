# Inventaire du planning — phase 0

*Généré le 2026-12-10, lecture seule. Aucun fichier de code ni aucune base n'a été modifié.*

## Limite de cet inventaire

- **Le code** a été parcouru en entier : Django, le site Rust (worktree `C:/tmp/wt-web-rust-p1`), les applis Android, les widgets, les bots et le module Mémoire.
- **Le schéma** a été lu sur la base **locale** : 425 tables, PostgreSQL 17, extensions `plpgsql` et `postgis`.
- **Mesures de données** : faites sur la base du VPS en lecture seule le 2026-12-10 (§5). La matrice est complétée.

## 1. Tables

### 1.1 Cœur

| Table | Modèle | Rôle |
|---|---|---|
| `plannings` | `planning.Planning` (`apps/planning/models.py:164`) | **Une ligne par jour et par employé titulaire** (`date` = horodatage). Contient toutes les activités, distinguées par la fiche de poste. |
| `planning_employees` | `PlanningEmploye` (:360) | Participants secondaires (réparations, fériés partagés, congés). Unicité sur (planning, employé). CASCADE. |
| `planningdetails` | `PlanningDetail` (:656) | Lignes de matériel, avances, montants, numéros DiameX, factures, livraison/retour, point d'eau. CASCADE. |
| `plannings_composants_equipement`, `plannings_composants_point_eau` | M2M de Planning | Composants concernés par une réparation. |
| `reparations` | `Reparation` (`models_reparations.py:13`) | Workflow signalée→validée **qui n'est plus alimenté** : la vraie réparation est une ligne `plannings`. |
| `historique_reparations` | `HistoriqueReparation` | Historique du modèle `Reparation` (inutilisé). |
| `phases_activites` | `PhaseActivite` (`models_phases.py:13`) | Phases par fiche de poste ; `plannings.phase_id` pointe dessus. |
| `typesactivites`, `groupes_types_activites`, `activites`, `activitespostes`, `fiches_poste` | — | Référentiel des types et tâches. |

### 1.2 Toutes les clés étrangères vers `plannings`, `planningdetails` et `reparations` (graphe complet, base locale)

| Table source | Colonne | Cible | Règle en base |
|---|---|---|---|
| planning_employees | planning_id | plannings | CASCADE |
| planningdetails | planning_id | plannings | CASCADE |
| bons_livraison | planning_id | plannings | NO ACTION (CASCADE côté Django) |
| planning_pieces | planning_id | plannings | NO ACTION |
| indemnites | planning_id | plannings | SET NULL |
| pointages_gps | planning_id | plannings | NO ACTION |
| recuperations | planning_travail_id, planning_recup_id | plannings | NO ACTION |
| paiements_forfaitaires | planning_id | plannings | NO ACTION |
| actions_correctives | planning_genere_id | plannings | SET NULL |
| messaging_relances_reparations | reparation_id | **plannings** | NO ACTION (CASCADE côté Django) |
| core_intervention_widget_states | current_planning_id | plannings | NO ACTION |
| core_intervention_widget_reads | planning_id | plannings | NO ACTION |
| plannings_composants_* | planning_id | plannings | NO ACTION |
| plannings | reparation_parente_id | plannings | NO ACTION |
| reparations | planning_id | plannings | NO ACTION |
| planningdetail_deplacements | planning_detail_id | planningdetails | NO ACTION |
| diamex_temporaire | planning_detail_id | planningdetails | NO ACTION |
| historique_reparations | reparation_id | reparations | NO ACTION |

### 1.3 Liens sans clé étrangère

- **`fiches_stock.planning_detail_id`** : un texte (`apps/inventory/models.py:315`), sans contrainte.
- **`fiches_stock.notes`** : contient « BonLivraison ID: <uuid> ». C'est par ce repère texte (ou par `reference = numero_bon`) qu'une ligne de fiche de stock se rattache à un bon (`apps/inventory/views.py:800-805`).
- **Vues, triggers et fonctions SQL** : aucun ne mentionne ces tables.

## 2. Comment le type d'activité est codé

- **Pas de code stable** : le type est reconnu **par le texte** de `fiche_poste.tache` et du type d'activité.
  - Réparation, réhabilitation et entretien : `apps/planning/repair_classification.py:102`, par mots-clés. **« entretien », « maintenance » et « nettoyage » tombent dans la famille réparation.**
  - Absences (congé, repos, férié, récupération, repos médical) : `ABSENCE_PLANNING_TACHE_LABELS` (`models.py:11`) et des recherches `icontains`.
  - Recouvrement : les fiches « Recouvrement » et « Collecte des paiements forfaitaires », l'activité « Paiement forfaitaire ».
  - Hors ouvrage : **pas de type dédié**. Les activités suivies hors ouvrage (`organization/suivi_activites`) ne sont pas dans le planning.
- Valeurs distinctes et nombre de lignes par type : **à mesurer sur le VPS**. En local, une seule ligne (Autres / Maçonnerie).

## 3. Code qui écrit dans le planning

### 3.1 Pages citées dans la demande

| Page | Ce qu'elle fait sur le planning | Impact si le planning devient une vue |
|---|---|---|
| **Création des factures forfaitaires** (`billing/views_paiement_forfaitaire.py` : `_get_or_create_forfaitaire_planning` l.290-341, `api_paiement_create` l.1852 ; mobile `views_mobile_forfaitaire.py:169-202`) | Crée ou retrouve un Planning (fiche « Collecte… »), le valide, crée un `PlanningDetail` « Paiement forfaitaire » qui fait doublon, puis le `PaiementForfaitaire(planning=…)`. La modification de date ou d'employé réécrit le planning (l.1565-1635). | **Casse.** Le recouvreur et la date doivent passer dans la table recouvrement. |
| **Tableau de bord des paiements forfaitaires** (`accounting/views_dashboard_forfaitaire.py`) | Filtre employé par `planning__employe` (l.1845-1890). `_find_or_create_matching_forfaitaire_planning` (l.303-345) **crée** des plannings lors d'un déplacement dans le calendrier (l.2227) et du pointage (l.3586). | **Casse** (déplacement, pointage). |
| Suivi des paiements forfaitaires (`billing/views_suivi_forfaitaire.py`), encaissement groupé | Aucun accès au planning. | Non impactés. |
| Recettes et avances forfaitaires (`planning/views_livraisons.py:1814-2691`) | Filtre `planning__estvalide`, `planning__date`, `planning__employe__base` ; `api_changer_employe_recette_forfaitaire` **écrit** `planning.employe` ; `traiter_avances` écrit `PlanningDetail` puis DiameX. | Casse (changement d'employé) ; filtres à refaire. |
| **Suivi des réparations** (`planning/views_reparations.py`, `views_reparations_apis.py`, `services_missions.py`, `core/views.py:5418`) | Tout le cycle de vie se fait sur des lignes `plannings` : création, modification (l.668-1001), missions et phases (`creer_mission_suivante` l.111), clôture, livraison (création de FicheStock l.1672). **Suppression par SQL brut** (`DELETE FROM planningdetails / reparations / bons_livraison / planning_pieces / plannings`, l.181-245 et 1080-1091). | **Casse entièrement.** |
| **Planning** (formulaire `views_simple.py`, liste, calendrier, consolidé, Kanban `views_reparations.py:934`, `api/create|update|delete|validate`, `views.py:6882`) | Saisie principale. | Devient lecture seule + formulaires par table métier. |
| **Livraisons** (`planning/views_livraisons.py` : `gestion_livraisons` l.2368, `traiter_livraisons` l.2710, PDF l.3173) | `BonLivraison.planning` obligatoire. Les anciens `PlanningDetail` sont convertis en bons (l.224-265). Le périmètre passe par `_filter_plannings_by_scope(Planning…)`. | **Casse** (création des bons). |
| **Fiche de stock** (`inventory/views.py` ; signaux `inventory/signals.py:37` et :85) | Un signal crée une FicheStock à chaque `PlanningDetail` livré et à chaque `BonLivraison`. La base du magasin vient de `planning.employe.base`. Choix d'un planning dans la fiche de stock (`api_fiche_stock_plannings_for_ouvrage` l.4821, `api_fiche_stock_bon_livraison_save` l.4848). Calcul du stock et grand livre des articles via `planning__employe__base` et `planning__ouvrage`. | **Casse** (création des bons depuis la fiche, signaux). Les calculs doivent lire l'employé, l'ouvrage et la date autrement. |

### 3.2 Autres écrivains (hors app planning)

- **Congés** : `employees/views_conges.py` (:841-967, :1243, :1670), `views_conges_matriciel.py` (:325-547). Signal `signals_conges.py:16` : il crée un planning par jour validé et **saute sans rien dire un jour déjà occupé**.
- **Récupérations** : `signals_recuperations.py:14`. Gardiens : `views_gardiens.py` (suppression puis recréation des rotations 24 h). Frais médicaux : `views_famille.py:606`.
- **Commandes** : `populate_repos_weekly`, `populate_jours_feries` (un férié partagé + participants), `populate_recouvrement`, `populate_contre_visites`, `importer_cr_mensuel`, `merge_duplicate_plannings`, `nettoyer_plannings_passes`, `fix_paiements_forfaitaires_incoherents`.
- **Inspections** : `ActionCorrective.creer_planning_automatique` (`inspections/models.py:974`) et `nouvelle_planification_view` (`inspections/views.py:1593`).
- **Core** : interventions d'ouvrage (`views_ouvrage_interventions.py:3364-3807`), widget (`views_widget.py:3271`, :3913), recherche mobile (reporter/supprimer, `views_mobile_search.py:360`, :410). Organization : photos (`views_photos_planning.py:169`). Messaging : `repair_sync.py:359`.
- **API mobiles** (Terrain) : `api/mobile/reparation/enregistrer`, `planning/enregistrer`, `terrain/sync-item`, pointage `declarer`. Terrain : `views_terrain.py` écrit `PlanningDetail` et `BonLivraison`.

### 3.3 Lecteurs

- **Paie** : dimanches et fériés travaillés, majorations (`employees/views.py:95-129`, `employees/models.py:2068`).
- **Comptabilité** : recoupements, temporaire, demandes de fonds, analyse des coûts par ouvrage. Feed, messaging (relances), usagers, grading annuel, réhabilitation, continuité de service.
- **Bot Telegram d'analyse** : SQL brut sur `plannings` (`hydria_analytics_bot.py:86`, :128).
- **Chatbot** : du SQL sur une table `plannings_planning` qui n'existe pas (code mort).
- **Widgets Android** : planning et interventions.
- **Site Rust** : il lit beaucoup `plannings`, `planningdetails`, `bons_livraison` et `fiches_stock` (calendrier, liste, consolidé, fiches ouvrage/point d'eau/village, grand livre, fiches de stock…), **sans jamais y écrire**.
- **Mémoire, serious game, sync** : aucun accès aux tables.

## 4. Absent du plan initial

1. **Granularité journalière** : `plannings` contient une ligne par jour, pas une période. Une « activité » de plusieurs jours n'existe pas aujourd'hui. Il faut décider si l'on regroupe les jours consécutifs.
2. **Plusieurs activités par jour et demi-journées** : `conge_demi` et « Permission (demi-journée) » existent ; `prevu_matinee`, `prevu_apres_midi` et `prevu_nuitee` (créneaux de pointage) aussi ; les gardiens font des rotations de 24 h. La contrainte `EXCLUDE` simple du plan (toute activité contre toute activité) **interdirait des cas légitimes** : ta règle autorise plusieurs activités de travail le même jour, et n'en interdit que pendant une absence.
3. **Plusieurs employés par activité** : oui, via `planning_employees`. L'occupation doit être calculée à partir de la liaison activité–employé.
4. **Le modèle `Reparation` est inutilisé** : la vraie réparation est une ligne `plannings`, avec `reparation_parente` (missions), `phase`, `cible_*` et les composants.
5. **Entretien et réparation sont confondus** dans la classification par mots-clés.
6. **Réhabilitation** (précision de l'utilisateur, 2026-12-10) : elle est suivie sur la page « Suivi des plaintes et réhabilitation » (`DemandeRehabilitation`, table `demandes_rehabilitation`, `apps/organization/views_rehabilitation.py`). Cette page a été déplacée le même jour sur `ouvrages.hydria.mg/rehabilitations/`. Elle ne fait que **lire** le planning : les réparations non terminées de l'ouvrage, et l'action « terminer » sur une réparation (`rehabilitation_reparation_action`). Les interventions de réhabilitation sur le terrain restent des lignes `plannings`.
6 bis. **Réparations** (précision de l'utilisateur) : la page `planning.hydria.mg/plannings/reparations/` (`views_reparations.py`, `views_reparations_apis.py`) **écrit directement** dans `plannings` et dans la sous-table `bons_livraison`. Elle crée donc aussi des fiches de stock, par le signal.
7. **`planningdetails` n'est pas une simple sous-table** : elle porte de la comptabilité (avances, `numeroDiameX`, factures, `diamex_temporaire`, déplacements). Elle doit être conservée et re-rattachée.
8. **Douze tables hors app planning pointent vers `plannings`** : paiements forfaitaires, récupérations (deux colonnes), pointages GPS, actions correctives, relances de réparation, widgets, indemnités, pièces jointes…
9. **Livraisons et fiches de stock** : `bons_livraison.planning` est obligatoire ; la fiche de stock est liée par des **repères texte** et par deux signaux.
10. **SQL brut** : suppressions dans les API réparations, bot Telegram.
11. **Le site Rust lit `plannings` en direct** : la vue `v_planning` devra garder des noms de colonnes compatibles, sinon le code Rust devra être adapté avant la bascule.
12. **`btree_gist` n'est pas installée** (seulement postgis). À vérifier sur le VPS : extension « trusted » ou non selon la version de PostgreSQL du serveur.
13. **Le VPS tourne sous Django 4.2** : `RunSQL` et les contraintes doivent rester compatibles avec cette version.
14. **Quatre bugs existants** relevés pendant l'inventaire :
    - `employees/signals_recuperations.py:68` passe `activite=Activite` au setter, qui attend une FichePoste ;
    - `inspections/models.py:1006-1015` passe `activite=` ainsi que `createdat`/`updatedat`, des champs qui n'existent pas ;
    - `planning/views_planning_auto.py:32` appelle une commande inexistante, `populate_repos_jours_feries` ;
    - `feed/signals.py:489` teste `activite.type_activite`, ce qui est toujours faux.

## 5. Mesures sur la base du VPS (phase 0 bis, 2026-12-10, lecture seule)

**Serveur :** PostgreSQL **13.23**. Extensions installées : `plpgsql`, `vector`. `btree_gist` 1.5 est disponible mais **pas installée**. Le rôle `hydria` n'est pas superutilisateur. Comme `btree_gist` est une extension « trusted » sous PostgreSQL 13, le propriétaire de la base peut la créer ; c'est à vérifier en phase 2.

### 5.1 Volumes

| Table | Lignes |
|---|---|
| plannings | 14 307 |
| planningdetails | 6 650 |
| planning_employees | 7 080 (1 316 plannings ont des participants) |
| bons_livraison | 4 591 |
| fiches_stock | 10 130 |
| paiements_forfaitaires | 3 139 (dont 3 114 rattachés à un planning) |
| messaging_relances_reparations | 1 209 (FK vers plannings, **CASCADE** côté Django) |
| plannings_composants_equipement / point_eau | 887 / 512 |
| diamex_temporaire (liées à un planningdetail) | 106 / 841 |
| reparations, historique_reparations, phases_activites, planning_pieces, indemnites | **0** (tables vides en production) |
| `plannings.reparation_parente_id`, `plannings.phase_id` | **0** (missions et phases jamais utilisées en production) |

`planningdetails` en chiffres : 344 833 521 Ar de montants, 1 423 lignes avec un `numeroDiameX`.

### 5.2 Granularité

14 192 plannings sur 14 307 sont à 00:00 (heure de Madagascar) et 113 à 08:00 : **une ligne = un jour entier**. Aucune demi-journée n'est saisie dans `plannings`. Les créneaux `prevu_*` sont toujours renseignés (booléens).

### 5.3 Répartition par catégorie (après les décisions D9-D10)

Ma proposition se fonde sur le type d'activité de la fiche de poste, fiche par fiche : voir `CATEGORIES_fiches_poste.csv` (232 fiches, dont 150 utilisées). **Elle est à valider.** La colonne « confiance faible » compte les plannings dont la catégorie est incertaine.

| Catégorie | Fiches | Plannings | dont confiance faible | Sans ouvrage | planningdetails | Bons de livraison | Paiements forfaitaires |
|---|---|---|---|---|---|---|---|
| suivi_ouvrage | 12 | 3 547 | 0 | 18 | 3 318 | 1 238 | 459 |
| hors_ouvrage | 125 | 3 512 | 132 | 51 | 1 183 | 813 | 134 |
| reparation | 20 | 2 851 | 0 | 1 | 1 239 | 2 078 | 60 |
| recouvrement | 12 | 2 007 | 20 | 4 | 353 | 3 | 2 458 |
| absence | 8 | 1 187 | 64 | 1 107 | 80 | 38 | 2 |
| entretien | 17 | 880 | 85 | 1 | 187 | 213 | 0 |
| chantier | 13 | 157 | 0 | 0 | 137 | 103 | 0 |
| rehabilitation | 7 | 80 | 0 | 0 | 116 | 105 | 0 |
| a_classer | 18 | 16 | 16 | 6 | 0 | 0 | 0 |
| sans fiche de poste | – | 70 | – | – | – | – | – |

### 5.4 Constats nouveaux (à ajouter à « Absent du plan initial »)

15. **Plus du quart des plannings (3 756) n'entrent dans aucune des 6 catégories du plan** : travail de bureau, saisie compta, logistique, livraisons, réunions, encadrement. Ils iraient dans « hors ouvrage », ce qui en fait une catégorie majeure et pas marginale.
16. **Relève et recouvrement au volume** (726 plannings, type « Recouvrement volumetrique ») : **catégorie absente du plan**.
17. **« Fanarahamaso » (suivi, 2 577 plannings) est rangé sous le type « Entretien »** sans être de l'entretien. Il faut décider où il va.
18. **Chantier / construction neuve** (type « Chantier », « Construction ») : réhabilitation ou catégorie à part ?
19. **Des paiements forfaitaires sont rattachés à des plannings d'autres catégories** : 452 sur des plannings « entretien », 141 sur « hors ouvrage », 60 sur « réparation ». La table recouvrement devra les reprendre sans perdre ce lien.
20. **Fiche de stock** : 959 lignes ont un `planning_detail_id` texte, dont **954 pointent vers un planningdetail qui n'existe plus**. 3 407 lignes portent le repère « BonLivraison ID: » dans les notes.
21. **Chevauchements existants** (par employé et par jour, titulaire et participants) :
    - **68 jours absence + absence** (surtout repos + jour férié le même jour, et des congés en double) ;
    - **206 jours absence + travail** (surtout repos + collecte des paiements forfaitaires, repos + Fanarahamaso) ;
    - 2 305 jours avec plusieurs travaux (autorisé par la règle D1).

    Détail ligne par ligne : `CONFLITS_planning_apercu.csv` (274 lignes). La version de référence sera produite en phase 1, sur la copie restaurée.
22. **Le repos hebdomadaire et le jour férié se superposent** (68 cas) : il faut une règle, par exemple « le férié remplace le repos », sinon la contrainte bloquera la génération automatique.

### 5.5 Jours fériés : planning et table `jours_feries` (décision D11)

Le comparatif est dans `FERIES_comparaison.csv`.
- **20 dates concordent.** 1 férié de la table est désactivé (Saint Sylvestre 2026-06-25), à raison.
- **12 dates sont au planning mais absentes de la table.** Plusieurs sont de **vrais fériés 2025 manquants ou mal datés dans la table** :
  - lundi de Pâques le 21/04/2025 (la table indique le 31/03) ;
  - Ascension le 29/05/2025 ;
  - Aïd le 06/06/2025 ;
  - lundi de Pentecôte le 09/06/2025 (la table indique le 19/05).

  D'autres semblent être des erreurs de saisie au planning : 02/01, dimanches de Pâques et de Pentecôte, 15/06 et 22/06/2025.
- **3 fériés de la table ne sont pas au planning** : Aïd-el-Adha du 27/05/2026, deuils nationaux du 24/07 et du 25/09/2026.
- **Couverture inégale** : le 01/05/2026, seuls 15 employés ont le férié au planning, contre une centaine les autres années.
- **Fériés tombés sur un repos** : 52 lignes de `CONFLITS_planning_apercu.csv` sont marquées « Remplacer le repos par le férié (sans récupération) ».

## 6. Phase 1 : sauvegarde et copie de travail (2026-12-10)

- **Dump complet du VPS** : `Documents/Formation appli web/sauvegardes_hydria/hydria_vps_20261210-160213.dump`
  - format custom, 2,9 Go ;
  - `pg_dump` 13.23 a terminé avec le code 0, en 25 minutes ;
  - `pg_restore -l` lit toute la table des matières : 4 095 entrées, 435 tables de données.
- **Copie de travail locale** : base `hydria_refonte` (PostgreSQL 17, 1,4 Go)
  - restaurée sans le contenu de `activity_logs`, `messaging_messages` et `page_visits` ;
  - **les comptages des 26 tables du périmètre sont identiques à ceux du VPS** ;
  - seule erreur : la table `notes_note` n'est pas créée, car pgvector n'est pas installé en local ; elle est hors périmètre.
- **Fichier des conflits de référence** : `CONFLITS_planning.csv`, calculé sur la copie (titulaires et participants), 274 jours :
  - 52 : remplacer le repos par le férié, sans récupération (D11) ;
  - 114 : travail un jour de repos, retirer le repos (récupération à décider) ;
  - 92 : autre absence et travail le même jour, à vérifier avec le responsable ;
  - 10 : absence en double, en garder une ;
  - 6 : deux absences différentes, choisir laquelle garder.

## 7. Phase 2 : table occupation et catégories (2026-12-10, copie `hydria_refonte` uniquement)

- **Migrations** (code local, non commité, non déployé), toutes deux purement additives :
  - `employees/0089_ficheposte_categorie_activite` : colonne `fiches_poste.categorie_activite`, vide par défaut, qui signifie « à classer » ;
  - `planning/0073_occupation` : extension `btree_gist`, table `occupation`, unicité (source, employé), contrôle de la nature, contrainte `EXCLUDE` entre absences, et trigger `occupation_controle_chevauchement` (absence contre travail, verrou par employé, erreur 23P01).
- **Graphe** : les migrations `planning` et `employees` de la copie (donc du VPS) et du code local étaient identiques avant l'ajout. `makemigrations --dry-run` ne signale qu'un écart déjà existant (`pointagegps.automatique`), sans lien avec la refonte.
- **Catégories remplies sur la copie** à partir de `CATEGORIES_fiches_poste.csv` : 214 fiches classées, 18 laissées vides (« à classer »). **Ce n'est pas encore fait sur le VPS.**
- **Simulation de chargement de tout l'historique** (transaction annulée à la fin) :
  - 19 874 occupations acceptées et 345 refusées ;
  - les refus tombent sur **exactement les 274 jours** de `CONFLITS_planning.csv` : aucun refus en dehors de la liste, aucun conflit de la liste sans refus.
- **Tests** : `apps.planning.tests_occupation`, 11 tests qui passent :
  - deux absences, absence puis travail, travail puis absence : refusés ;
  - deux travaux le même jour : autorisés ;
  - jours consécutifs et demi-journées : autorisés ;
  - déplacer un travail sur un jour d'absence : refusé ;
  - unicité de la source, nature invalide refusée.
- **VPS** : l'extension `btree_gist` 1.5 est « trusted » et le rôle `hydria` a le droit CREATE sur la base. La migration pourra donc créer l'extension sans superutilisateur.

## 8. Phase 3 : tables métier (2026-12-10, copie `hydria_refonte` uniquement)

- **Migration `planning/0074_activites_metier`** (code local, non commité, non déployé). Ses dépendances existent toutes sur le VPS. L'écart ancien `pointagegps.automatique` est volontairement laissé hors de la migration.
  - **7 tables** (modèles dans `apps/planning/models_activites.py`) :
    - `activites_suivi_ouvrage` (`SuiviOuvrage`) ;
    - `activites_chantier` (`ChantierActivite`, lien vers `chantiers.ChantierWorkflow`) ;
    - `activites_conge` (`Conge` : type d'absence, liens vers la demande de congé, la récupération et le jour férié) ;
    - `activites_recouvrement` (`Recouvrement`) ;
    - `activites_entretien` (`EntretienOuvrage` : nom choisi pour ne pas se confondre avec `recrutement.Entretien` ; débit mesuré) ;
    - `activites_rehabilitation` (`Rehabilitation`, lien vers `DemandeRehabilitation`) ;
    - `activites_hors_ouvrage` (`HorsOuvrage`).
  - **Socle commun** : il reprend toutes les colonnes de `plannings`. La période est [début, fin) et doit être valide (contrôle en base). Le chantier, l'entretien et la réhabilitation ont aussi la cible et les composants.
  - **Liaison `activite_employe`** : titulaire et participants, un seul titulaire par activité. Elle reprend `planning_employees` et alimentera `occupation` en phase 4.
  - **`reparations` adaptée (D6)** : elle gagne les colonnes de `plannings`, les composants, la réparation parente et la phase. L'ouvrage, le titre, la description et la date de signalement deviennent facultatifs. Le statut gagne « reportee ». La suppression d'un ouvrage ayant des réparations est désormais bloquée (PROTECT au lieu de CASCADE).
- **Tests** : `apps.planning.tests_activites` (7), `tests_occupation` (11) et `apps.organization.tests_rehabilitation` (27) passent tous les 45.

### Points à trancher avant la phase 6 (migration des données)

1. **Correspondance des statuts vers `Reparation`** :
   - planifie → planifiee ;
   - en_cours → en_cours ;
   - termine → terminee ;
   - annule → annulee ;
   - vide → planifiee.
   « validee » ne sert que si `estvalide` est vrai et que la réparation est terminée.
2. **Priorité** : basse → basse, normale → moyenne, haute → haute, critique → urgente, vide → moyenne (valeur par défaut du modèle).
3. **Cibles hors des tables techniques** : 1 planning hors ouvrage et 4 plannings de recouvrement ont une cible ou des composants, et ces tables n'ont pas ces colonnes. Proposition : recopier la cible dans la remarque.
4. **Fait (2026-12-10)** : les 18 fiches non classées ont reçu leur catégorie (validées par l'utilisateur ; il n'en reste aucune). Les 70 plannings sans fiche sont classés dans `CLASSEMENT_plannings_sans_fiche.csv` : 38 hors ouvrage, 15 recouvrement, 8 entretien, 4 chantier, 2 réhabilitation, 1 réparation, 1 suivi ouvrage, 1 absence. Le classement se fait par mots de la remarque pour les types Gestion financière, Entretien et sans type, et par type pour les autres. L'absence (« repos sur terrain », 14/05/2026, jour de l'Ascension) double un férié : elle est ajoutée à `CONFLITS_planning.csv` (275 jours).
   Les points 1 à 3 ont été validés par l'utilisateur le 2026-12-10.
5. **`bilan`** est rempli de chaînes vides sur 9 565 lignes : il est repris tel quel, sans perte.

## 9. Phase 4 : synchronisation vers occupation (2026-12-10, copie `hydria_refonte` uniquement)

- **Migration `planning/0075_occupation_synchronisation`** (non commitée, non déployée) : des fonctions et des triggers PostgreSQL, sans aucune donnée modifiée. Elle s'applique, s'annule et se réapplique sans erreur sur la copie.
  - **Activité → liaison** : sur les 8 tables d'activités, le titulaire (`employe_id`, ou `assigne_a_id` pour les réparations) est inscrit, remplacé ou retiré automatiquement dans `activite_employe`. Supprimer une activité supprime ses employés.
  - **Liaison → occupation** : chaque ligne de `activite_employe` crée, met à jour ou supprime son occupation. La nature (absence ou travail) et le type viennent de la table d'origine ; pour les absences, le type est le type d'absence.
  - **Pas d'occupation** quand l'activité n'a pas de date, est annulée ou reportée, ou quand l'employé est marqué absent (`is_present` faux). Une réparation sans date de fin occupe une journée.
  - **Refus en cas de conflit** : le contrôle de la phase 2 refuse toute l'écriture (création de l'activité, ajout d'un participant, changement de dates), avec l'erreur 23P01.
  - **`occupation_resynchroniser()`** reconstruit toute la table : contrôle, ou reprise après le chargement en masse de la phase 6.
- **Défaut corrigé dans le contrôle de la phase 2** : avec `INSERT … ON CONFLICT`, PostgreSQL exécute le contrôle avant de détecter le doublon. La ligne existante de la même activité comptait donc comme un conflit. La correction est dans la 0075, puisque la 0073 est déjà appliquée sur la copie ; le retour arrière remet la version 0073.
- **Tests** : `tests_occupation_sync` (12), `tests_activites` (7) et `tests_occupation` (11), soit 30 tests qui passent.

## 10. Phase 5 : registre des activités et liens (2026-12-10, copie `hydria_refonte` uniquement)

- **Registre `activite_registre`** : une ligne par activité (identifiant et table d'origine), tenue à jour par trigger sur les 8 tables. Un même UUID dans deux tables d'activités est refusé. Les tables liées y pointent par une **vraie clé étrangère** : un lien vers une activité inexistante est refusé, ce qui évite les orphelins (954 aujourd'hui dans `fiches_stock`).
- **Colonnes ajoutées** (toutes facultatives, à côté des anciens liens `planning_id`, qui restent). La règle de suppression est appliquée en base :

  | Table | Colonne | Si l'activité est supprimée |
  |---|---|---|
  | planningdetails | activite_id | refusé (RESTRICT) |
  | bons_livraison | activite_id | refusé (RESTRICT) |
  | paiements_forfaitaires | activite_id | refusé (RESTRICT) |
  | planning_pieces | activite_id | supprimé (CASCADE) |
  | messaging_relances_reparations | activite_id | supprimé (CASCADE, comme aujourd'hui) |
  | indemnites | activite_id | lien vidé (SET NULL) |
  | pointages_gps | activite_id | lien vidé (SET NULL) |
  | recuperations | activite_travail_id, activite_recup_id | lien vidé (SET NULL) |
  | actions_correctives | activite_generee_id | lien vidé (SET NULL) |
  | fiches_stock | bon_livraison_id → bons_livraison | lien vidé (SET NULL) |

  Avant, `planningdetails` et `bons_livraison` étaient supprimés en cascade avec le planning. Ils sont désormais protégés : on ne peut pas supprimer une activité qui a des détails comptables ou des bons de livraison.
- **Non traité ici** : `core_intervention_widget_states` et `core_intervention_widget_reads` (18 et 6 lignes). `core` a une migration locale qui n'est pas sur le VPS (`0020_constat_realisation`, autre session) ; ces deux tables seront traitées en phase 7a, avec les widgets.
- **Migrations** (non commitées, non déployées) : `planning/0076`, `employees/0090`, `billing/0109`, `inspections/0018`, `messaging/0008`, `inventory/1020`. Toutes dépendent de migrations présentes sur le VPS. Elles sont écrites à la main pour exclure les écarts anciens que `makemigrations` ajoute.
- **Tests** :
  - les 62 tests de la refonte et des réhabilitations passent, dont `tests_activites_liens` (5) ;
  - les suites complètes de `messaging`, `inventory`, `inspections`, `employees`, `billing` et `planning` (836 tests) donnent **18 échecs**, qui n'utilisent pas les nouvelles colonnes : formulaires de poste (champs d'indemnité obligatoires), redirections de connexion (302), tests de la fiche de stock entièrement simulés (`SimpleTestCase` avec mocks), dates. Ils ne sont pas comparés à une exécution sans mes changements.
  - apps.employees.tests.OrganigrammeEmployesDataTests.test_build_organigramme_data_creates_tree_and_assigns_ouvrages
  - apps.employees.tests.OrganigrammeEmployesDataTests.test_build_organigramme_data_ignores_relations_outside_scope
  - apps.employees.tests_post_classification.PosteFormClassificationTests.test_form_update_can_clear_classification_back_to_non_classe
  - apps.employees.tests_post_classification.PosteFormClassificationTests.test_form_valid_with_classification
  - apps.employees.tests_post_classification.PosteFormClassificationTests.test_form_valid_with_empty_classification
  - apps.employees.tests_post_classification.PosteViewsClassificationTests.test_poste_create_post_persists_classification
  - apps.billing.tests.ConsolidatedPointsEauEnhancementsTests.test_ouvrage_list_filters_non_fonctionnels
  - apps.billing.tests.RelevesCompteursTeteCrudTests.test_create_prorates_downstream_volume_on_head_meter_period
  - apps.billing.tests.RelevesCompteursTeteCrudTests.test_create_requires_explanation_when_gap_exists
  - apps.billing.tests_bp_comptabilite.RapprochementBPTests.test_trois_groupes_et_ignorance_avant_2025
  - apps.billing.tests_bp_comptabilite.RapprochementBPTests.test_tuiles_widget_installes_non_payes_et_payes_non_installes
  - apps.planning.tests.RepairFutureManagementScopeTests.test_future_fixed_term_management_is_available_to_repair_history
  - apps.inventory.tests.ApiAdjustStockTests.test_adjust_stock_creates_fiche_stock_entry
  - apps.inventory.tests.ApiAdjustStockTests.test_adjust_stock_set_uses_delta_in_fiche_stock
  - apps.employees.tests.OrganigrammeEmployesDataTests.test_scope_organigramme_queryset_filters_for_superuser_with_attached_organisation
  - apps.employees.tests.OrganigrammeEmployesDataTests.test_scope_organigramme_queryset_keeps_all_for_superuser_without_attached_organisation
  - apps.planning.tests.MobileTerrainCompletenessTests.test_mobile_photo_validation
  - apps.planning.tests_completion_annee_precedente.CompletionTests.test_les_mois_a_venir_de_l_annee_en_cours_ne_sont_pas_completes

## 11. Phase 6 : migration des données (2026-12-10, copie `hydria_refonte`, VALIDÉE sur la copie)

- **Commande** : `python manage.py migrer_planning_activites --classement CLASSEMENT_plannings_sans_fiche.csv --decisions DECISIONS_conflits.csv --rapport CONTROLE_migration.md [--appliquer]`. Elle dure environ 10 minutes. Sans `--appliquer`, c'est une simulation (transaction annulée). Elle est idempotente : relancée après la migration, elle ne recopie aucun planning (vérifié).
- **Résultats** (détail dans `CONTROLE_migration.md`) :
  - 14 307 plannings copiés sur 14 307 ;
  - aucune perte de remarque, de titulaire ou de date ;
  - aucun chevauchement interdit restant ;
  - tous les liens recopiés (détails, bons de livraison, paiements forfaitaires, relances, pointages, récupérations) ;
  - comptabilité identique avant et après : 6 650 détails, 344 833 520 Ar, 1 423 numéros DiameX ;
  - stock par magasin inchangé ;
  - composants : 1 398 sur 1 399, la ligne restante étant recopiée dans la remarque du planning hors ouvrage qui avait une cible.
- **Fiche de stock** : 3 363 lignes reliées à leur bon par `bon_livraison_id`. **44 repères « BonLivraison ID: » pointent vers un bon qui n'existe plus.**
- **Décisions de conflit** (`DECISIONS_conflits.csv`, 276, toutes confirmées par l'utilisateur, D15) : 126 repos retirés un jour travaillé (D12), 81 absences retirées un jour travaillé (travail gardé), 53 repos remplacés par le férié (D11), 13 absences en double, 2 congés retirés un jour férié, 1 cas de deux absences différentes (congé gardé). Rien n'est supprimé : 85 activités sont annulées (seul employé, statut d'origine noté dans la remarque), et pour les autres l'employé est marqué absent de l'activité.
- **D14** : `activites_hors_ouvrage.activite_suivie` → `activites_suivies` (migration `planning/0077`). Le rattachement des activités existantes se fera à la saisie.
- **À traiter avant la production** : 308 réparations « en cours » et 212 « planifiées » (anciens plannings jamais clôturés) seraient vues comme actives par le calcul de fonctionnalité. Ce calcul doit être réécrit avant (D13).
- **Tests** : 62 tests de la refonte et des réhabilitations, tous réussis.

## 12. Phase 7a, module Absences (2026-12-10, copie `hydria_refonte`)

- **Miroir pendant la bascule** (migration `planning/0078`) :
  - un trigger recopie chaque écriture des tables d'activités dans `plannings` (même UUID) et dans `planning_employees` (participants), pour que les pages qui lisent encore `plannings` (calendrier, paie, matriciel, site Rust…) marchent sans modification jusqu'à la phase 7b ;
  - il est activé table par table, uniquement après la migration des données : `python manage.py planning_miroir --activer activites_conge` (activé sur la copie) ;
  - `planning_employees` n'a pas de contrainte unique (planning, employé) : le miroir supprime puis insère.
- **Service `apps/planning/services_absences.py`** : `inscrire_absences`, `retirer_absences`, `absences`.
  - une absence par employé et par jour, de 0 h à 24 h heure de Madagascar ;
  - un jour déjà occupé est laissé tel quel, comme avant ;
  - un jour férié remplace un repos, un congé ou une permission : l'absence remplacée est annulée, avec une note, sans récupération (D11, D15).
- **Écrivains réécrits** : signal des congés validés, signal des récupérations, `populate_repos_weekly`, `populate_jours_feries` (un férié par employé, relié à `jours_feries`), vues des congés (férié et repos depuis la fenêtre, inscription d'une demande, annulation), calendrier matriciel (création, modification, suppression), congés des gardiens, repos médical (frais médicaux), annulation d'un repos ou d'un férié.
- **Bugs corrigés au passage** :
  - le signal des récupérations passait une activité au lieu d'une fiche de poste (§4, point 14) ;
  - le repos médical était écrit avec une date sans fuseau ;
  - l'annulation d'un repos calculait le jour en UTC : le dimanche devenait samedi, donc aucune récupération n'était créée ;
  - une récupération est maintenant reliée à l'activité de travail du registre.
- **Contrôle du miroir sur les 1 188 absences migrées** : les seuls écarts avec `plannings` sont les changements voulus de la migration (85 absences annulées par les décisions de conflit, 170 participants marqués absents, 2 heures ramenées à minuit).
- **Tests** :
  - 21 nouveaux : `tests_services_absences` (9), `tests_absences_ecrivains` (6), `tests_annulation_repos_refonte` (3), plus 3 tests du miroir ;
  - suites complètes `employees` et `planning` : 400 tests, 11 échecs, tous déjà dans la liste du §10 ; aucun nouvel échec.
- **Reste pendant la bascule** : les pages génériques du planning (création manuelle, API mobile) peuvent encore écrire une absence directement dans `plannings` sans passer par `activites_conge`. Elles seront réécrites avec leurs modules.

## 13. Phase 7a, module Recouvrement forfaitaire (2026-12-10, copie `hydria_refonte`)

- **Liens remplis par la base** (migration `planning/0079`) : quand une page écrit `planning_id` et que cet UUID est une activité du registre, la base remplit le lien `activite_id`. Tables concernées : `planningdetails`, `paiements_forfaitaires`, `bons_livraison`, `planning_pieces`, `pointages_gps`, `indemnites`, `recuperations` (travail et récupération), `actions_correctives`. Ça couvre aussi les pages pas encore réécrites (Terrain, imports) et les `bulk_create`. Aucune ligne existante n'est modifiée.
- **Service `apps/planning/services_recouvrement.py`** :
  - il trouve ou crée l'activité de collecte du jour (ouvrage et fiche « Collecte des paiements forfaitaires ») et renvoie la ligne `plannings` miroir, pour que les paiements et les détails comptables restent rattachés comme avant ;
  - il exige le miroir actif ; sans lui, il refuse avec un message qui donne la commande à lancer ;
  - **un collecteur absent ce jour-là** (congé, repos, férié) ne peut pas être titulaire d'un travail (D1) : l'activité est créée sans titulaire, avec une note qui le nomme. Le paiement n'est pas bloqué.
- **Écrivains réécrits** :
  - factures forfaitaires : création par l'API, modification et validation de l'activité liée ;
  - tableau de bord forfaitaire : déplacement de factures et pointage DiameX, qui recréent l'activité du bon ouvrage ;
  - commandes `fix_paiements_forfaitaires_incoherents` et `populate_recouvrement`.
- **Miroir activé sur la copie** pour `activites_recouvrement`. Les 2 022 recouvrements migrés ne diffèrent de `plannings` que par les changements voulus : 4 cibles recopiées dans la remarque, 1 heure ramenée à minuit.
- **Tests** :
  - 6 nouveaux (`tests_services_recouvrement`) ; le test existant de création d'un paiement par l'API active maintenant le miroir et vérifie l'activité ;
  - suites `billing` et `accounting` : 782 tests, 18 échecs. Un seul venait de ce changement (le test de l'API, corrigé). Les 17 autres ne touchent ni au planning ni aux paiements reliés à un planning : pointage DiameX et indemnités RBF, demande de fonds, rapprochement BP, compteurs de tête.
- **Relevé au passage, non corrigé** : `views_paiement_forfaitaire.py` définit deux fois `api_paiement_create` (la première est du code mort) et utilise une variable non définie, `derniers_evenements_coupure`, dans `api_points_eau_par_numero_base_diamex` (même problème dans HEAD).

## 14. Phase 7a, module Réparations et aiguillage général (2026-12-10, copie `hydria_refonte`)

- **Constat** : une quarantaine d'endroits écrivent des objets `Planning` : page des réparations, page générique du planning, API mobile, missions, import Excel, réhabilitations, fiche ouvrage. Une réécriture site par site serait longue, et chaque site oublié écrirait à côté des tables métier.
- **Aiguillage** (`apps/planning/services_activites.py`, branché sur le modèle `Planning`) : quand le miroir de la table d'une activité est actif, les écritures sur `Planning` partent vers la table métier, qui est ensuite recopiée dans `plannings` par le miroir. Sont aiguillés :
  - `save()` et `delete()` ;
  - `objects.filter(...).update()`, `.delete()` et `bulk_create` ;
  - les participants `PlanningEmploye` (`activite_employe`) ;
  - les composants (signal `m2m_changed`).

  La table est celle du registre pour une activité existante, sinon la catégorie de la fiche de poste. Une fiche qui change de catégorie déplace l'activité, sauf si elle a des détails, des bons ou des paiements liés : c'est alors refusé. **Tant que le miroir d'une table est inactif, rien ne change.** On bascule donc toujours module par module, avec `planning_miroir --activer`.
- **Miroir des réparations** (migration `planning/0080`) : il applique les correspondances inverses de la migration (statut, priorité, titulaire `assigne_a`, cibles, mission parente, phase). Il garde la valeur d'origine quand la correspondance l'avait perdue (« planifiée » pour planifié ou vide, « moyenne » pour normale ou vide).
- **SQL direct** :
  - les suppressions de réparations passent par la table métier, et les bons et pièces sont supprimés avant l'activité, sinon le lien RESTRICT bloque ;
  - les 4 `UPDATE plannings` de `views_simple.py` (valider, dévalider, modifier, déplacer une date) sont suivis de `resynchroniser()`.
- **Bugs corrigés au passage** :
  - la suppression d'une réparation visait la table `historiquereparations`, qui n'existe pas (la vraie s'appelle `historique_reparations`). Après migration, chaque suppression aurait échoué ;
  - le déplacement d'un planning par glisser-déposer écrivait la colonne `updatedat`, qui n'existe pas : l'API échouait toujours.
- **Contrôle sur les 2 852 réparations migrées** : les seuls écarts avec `plannings` sont 60 heures ramenées à minuit (D4).
- **Tests** :
  - 7 nouveaux (`tests_aiguillage_reparations`) ;
  - suites `planning`, `organization`, `messaging`, `inventory`, `inspections` : 585 tests, 11 échecs. 5 sont dans la liste du §10. Les 6 autres sont dans `organization`, qui n'avait jamais été lancée ; ils ne touchent pas au planning (niveaux de dépense, démonstration des compteurs, historique des relevés).
- **Changement de comportement** : une réparation ne peut plus être affectée à un employé absent ce jour-là (règle D1, refus 23P01 renvoyé par la page). Avant, c'était accepté.

## 15. Phase 7a, fin : livraisons, cibles et missions, les 8 miroirs actifs (2026-12-10, copie `hydria_refonte`)

- **Fiche de stock** (migration `planning/0081`) : `bon_livraison_id` est rempli par la base à partir du repère « BonLivraison ID: » écrit par les 3 pages (livraisons, réparations, livraison terrain). Les pages de livraison ne créent pas de planning ; les bons et détails reçoivent leur lien `activite_id` par `planning/0079`.
- **Cible, composants, mission et phase sur toutes les activités de travail** (migrations `planning/0082` et `0083`) :
  - suivi d'ouvrage, recouvrement et hors ouvrage gagnent la cible et les composants ; les 6 activités de travail autres que les réparations gagnent `activite_parente` (vers le registre) et `phase` ;
  - le miroir recopie la mission et la phase ;
  - les cibles et composants notés dans la remarque à la phase 6 sont repris depuis `plannings` ;
  - une mission va dans la table de sa première mission.

  Sans ça, l'aiguillage aurait perdu la cible ou la mission d'une activité hors réparation (vu dans les tests de tournée, de missions et de fusion).
- **Fiche sans catégorie** (créée après la migration) : réparation si la page des réparations la classe comme telle, sinon hors ouvrage. Les 232 fiches existantes ont toutes une catégorie.
- **Contrôle des 5 dernières tables** (suivi 3 548, chantier 161, entretien 888, réhabilitation 82, hors ouvrage 3 566) : seuls écarts avec `plannings`, 52 heures ramenées à minuit. **Les 8 miroirs sont actifs sur la copie.**
- **Test décisif** : les 9 suites (`planning`, `employees`, `billing`, `accounting`, `organization`, `messaging`, `inventory`, `inspections`, `core`, soit 1 698 tests) relancées avec les 8 miroirs actifs dans la base de test, donc chaque test existant qui écrit un planning passe par l'aiguillage :
  - premier passage : 30 échecs propres à l'aiguillage (cibles et missions perdues, date en texte), tous corrigés ;
  - second passage : 40 échecs, aucun nouveau. Ce sont les échecs déjà relevés, plus 4 tests de `core` qui échouent aussi sans miroir (plafond des indemnités, recherche mobile, accès à un ouvrage) et ne touchent pas au planning.
- **Base de test** remise sans miroir actif (état par défaut).

## 16. Phase 7b : vérification de l'absence de perte (2026-12-10, copie `hydria_refonte`)

- **Référence** : 22 tables restaurées depuis la sauvegarde du VPS dans le schéma `orig` de la copie (la table `plannings` de la copie est réécrite par le miroir).
- **Résultat** (`CONTROLE_pertes.md`) : 14 307 plannings sur 14 307, les 27 colonnes contrôlées, aucun écart non justifié ; participants 20 219 sur 20 219 ; composants 1 399 sur 1 399 ; 17 tables liées identiques ligne par ligne ; comptabilité identique (montants, numéros DiameX, empreinte md5).
- **Corrigé** : `activite_employe.updated_at` des 1 147 titulaires qui avaient une ligne `planning_employees` (copie et commande `migrer_planning_activites`).
- **À confirmer** : priorité « normale » (57) et vide (2 793) des réparations, toutes deux devenues « moyenne » ; statut vide (8) devenu « planifiee ».
- **À traiter avant la suppression** : widgets `core` (22 liens, pas de colonne `activite_id`), journal des fusions de fiches (annulation qui écrit dans `plannings`).

## 17. Suppression de plannings, lot 0 : socle (2026-12-10, copie `hydria_refonte`)

- Les FK Django `activite` (détails, bons, paiements forfaitaires, pièces, pointages, indemnités, récupérations, actions correctives, relances) existaient déjà depuis la phase 5 : rien à ajouter.
- **`apps/planning/services_lecture.py`** : `requete(table, ...)` (QuerySet filtré pour les agrégats), `activites(...)` (8 tables, forme commune `LigneActivite`, triée), `employes_des_activites`, `activite(id)`, `champ(table, nom)` (noms des colonnes des réparations). Filtres : période (date incluse en heure de Madagascar, ou datetime), employé (titulaire, participants, présents seulement), ouvrage, fiche, activités annulées. Les photos des ouvrages ne sont jamais chargées.
- **Tests** : `tests_services_lecture` (8, dont un jour qui change en UTC), tous réussis.
- **Contrôle sur les données réelles** (comparé au schéma `orig`) : activités de chacun des 111 employés identiques (titulaire et participants) ; janvier 2025 identique jour par jour (581) ; année 2025 complète (7 290 activités avec leurs employés) lue en 2,2 s.

## 18. Suppression de plannings, lot 1 : absences (2026-12-10, copie `hydria_refonte`)

- **Lecteurs réécrits sur les tables métier** (`services_lecture`) :
  - paie : majorations dimanches / fériés (`Contrat._compute_planning_majoration_counts`) et détail de la fiche de paie (`_get_fiche_paie_planning_details`), même règle pour les deux : activités de travail sur un ouvrage, titulaire ou participant présent, non annulées ;
  - congés : suivi annuel des congés (`api_suivi_conges`, libellé de la fiche gardé pour distinguer congé, demi-journée, permission), fériés / repos de l'employé (`api_jours_feries_planning_employe`) ;
  - matriciel : grille et détail d'une case ;
  - récupérations : années proposées, dates récupérables, création d'une récupération (lien `activite_travail` seul ; `planning_travail` n'est plus écrit) ;
  - présence sur site (pointage) : activités de travail du jour.
- **Supprimé** : `Employe.get_accessible_plannings` et deux fonctions de `views_conges` (jamais appelées), la commande `migrate_conges_from_planning` (reprise unique des anciens congés, obsolète), imports inutilisés de `Planning` (gardiens, famille).
- **Écrivains** : déjà réécrits en phase 7a (`services_absences`) ; plus aucune écriture de `Planning` dans `employees`.
- **Reste dans `employees`** : `views_evaluations_resultats.py` (classement des réparations), traité au lot 3 ; les champs `Recuperation.planning_travail` / `planning_recup` (retirés au lot 8).
- **Bugs corrigés** : voir `JOURNAL_DEBUG.md` (dates récupérables lues en UTC, détail du matriciel en erreur 500, dernier jour du matriciel).
- **Comparaison avec l'ancienne lecture sur les données réelles** (schéma `orig`) :
  - paie, 3 473 couples employé x mois (janvier 2025 à novembre 2026) : 42 avec un écart, soit 60 jours, **tous des absences rattachées à un ouvrage** (« Repos sur terrain » surtout) que l'ancienne règle comptait comme dimanche ou férié travaillé ; plus 1 jour retrouvé (1er janvier lu en UTC avant) ;
  - suivi des congés 2025 : 190 → 187 jours, soit 4 congés annulés par les décisions de conflit (D15) en moins et 1 congé du 1er janvier (lu en 2024 avant) en plus.
- **Tests** : `tests_refonte_lot1` (6) ; suites `employees` et `planning` : 427 tests, 11 échecs, tous déjà connus (§10, §15).


## 19. Lot 2 (recouvrement) — partie données (2026-12-10)

Décision : un paiement forfaitaire est relié à une activité de recouvrement.
- `planning/0084_deplacement_activite` : une activité peut changer de table avec le même UUID (registre mis à jour sous `SET LOCAL hydria.deplacement_activite='on'`, miroir et registre non supprimés pour l'ancienne ligne).
- `billing/0110_paiementforfaitaire_recouvrement` : FK `PaiementForfaitaire.recouvrement` -> `activites_recouvrement` (RESTRICT, différée) ; champ `activite` retiré ; trigger `paiements_forfaitaires_recouvrement_auto` (planning_id -> recouvrement_id quand c'est un recouvrement).
- Commande `reclasser_recouvrements` (simulation par défaut, `--appliquer` ; appelée aussi à l'étape 7 de `migrer_planning_activites`) : sur la copie, 228 activités déplacées (172 suivi, 55 hors ouvrage, 1 absence « Repos sur terrain ») ; 20 réparations dédoublées (8 recouvrements existants réutilisés, 12 créés) ; 655 paiements reliés.
- Contrôle : 3 114/3 114 paiements avec planning reliés à un recouvrement (3 054 au même UUID, 60 via le double d'une réparation) ; 25 sans activité, inchangés ; montants (328 337 500 Ar) et n° DiameX (2 885) identiques ; détails (6 650, même md5) et bons tous rattachés ; occupation sans conflit ; participants complets.
- Tests : `tests_reclasser_recouvrements` (2) ; suites planning+billing+accounting : 1 102 tests ; les échecs restants sont connus ou viennent du travail non commité d'autres sessions (compta : indemnités/RBF/DDF, `resolution_memoire.py`).
- Reste : réécriture des lecteurs et écrivains du lot 2 (pages forfaitaires, caissière, prévisions, frais de déplacement, recoupements compta) ; elle attend la décision A/B pour planningdetails et bons_livraison.

- Décision A (2026-12-10) : `planning/0085_registre_colonnes_communes` ajoute date_debut, date_fin, employe, ouvrage, fiche_poste, type_activite, statut (normalisé), est_validee dans `activite_registre`, recopiés par le trigger `activite_registre_sync` (INSERT/UPDATE/DELETE, déplacement compris), avec index. Remplis et vérifiés sur la copie (14 319 lignes). Suite planning : 321 tests, seuls les 3 échecs connus.

- Lecteurs et écrivains du lot 2 réécrits (2026-12-11) :
  - `services_recouvrement` : `recouvrement_du_jour` (renvoie l'activité Recouvrement), `rattacher_paiement`, `liens_detail`, `jour_activite` ; `planning_recouvrement` reste pour les anciens appelants ; `valider` accepte les deux.
  - Paiements forfaitaires (`views_paiement_forfaitaire`, `views_mobile_forfaitaire`, `views_dashboard_forfaitaire`, `fix_paiements_forfaitaires_incoherents`, `PaiementForfaitaire.save`) : lien `recouvrement` ; `planning_id` est encore écrit (même UUID) jusqu'au lot 8. Le contrat JSON est inchangé (`planning_id` vaut l'id du recouvrement).
  - Détails et bons (caissière, frais de déplacement + `frais_trajets`, prévisions, demandes de fonds, temporaires, recoupement planning, `helpers_recoupement`, analyse des coûts) : lien `activite` (registre). Les jours de travail des prévisions et de l'analyse des coûts excluent les absences (D19) ; les prévisions excluent aussi les activités annulées.
  - `ActiviteRegistre.jour` (date de Madagascar).
  - Tests adaptés : `tests_frais_trajets` (activités hors ouvrage), `PaiementsForfaitairesPlanningValidationTests` (Recouvrement). Suites planning+billing+accounting : 1 103 tests, aucun nouvel échec (`test_changement_de_categorie` corrigé).
  - Contrôle sur la copie : paiements par ouvrage, détails d'un ouvrage forfaitaire, caissière, frais, recoupement planning, analyse des coûts → 200 ; calendrier forfaitaire → 500 au rendu (namespace `knowledge` absent de la config locale, sans rapport) ; prévisions 2026 OK (1 153 avances, 1 737 bons, 2 567 jours terrain).
  - Restent sur `planning` (lots 3 et 5) : `views_livraisons` (recettes forfaitaires, bons), `core/views*`, `core/views_widget`, `views_forfaitaire`, inventaire, feed, `views_analyse_pieces`, `merge_duplicate_plannings`.


## 20. Lot 3 (réparations, livraisons, inventaire) — 2026-12-11, copie hydria_refonte

Réécrits pour lire le registre et les tables métier (plus de lecture de `plannings`) :
- `views_reparations.py`, `views_reparations_apis.py`, `_print`, `_import`, `services_missions.py`, `reparation_composants.py`, `doublons_reparations.py`, `repair_workflow_grading.py` ; nouveau `services_reparations.py` (correspondance des champs, statuts, priorités) ; `views_reparations_old.py` supprimé (aucune référence).
- `views_livraisons.py` + gabarits livraisons/avances ; inventaire (vues, stock_summary, commandes, signaux, véhicules) ; messaging (relances réparations sélectionnées via le registre, toutes tables) ; `views_couts_types.py`, `views_analyse_pieces.py`, `evaluations_resultats`.
- **Changement de fiche vers une autre catégorie** depuis le suivi des réparations : `services_activites.deplacer_objet` déplace l'activité dans sa nouvelle table (même UUID, détails/bons/participants/composants conservés ; refus si recouvrement avec paiements). Tests `tests_deplacer_activite`.
- Tests : `activer_tous_miroirs()` (tests_services_absences) dans les tests qui créent encore des `Planning` (doublons, missions, messaging, évaluations).
- Suites planning/billing/accounting/inventory/messaging/employees : 1326 tests, 30 échecs, tous antérieurs.
- Smoke copie : suivi réparations, kanban, API liste, impression, livraisons, analyse pièces, évaluations, stock en attente = 200. Pièces par commune/district : 500 local dû au namespace `knowledge` (config locale).

Restent pour les lots suivants : `services_missions.creer_mission_suivante` accepte encore un Planning (appelants `views_preparation_tournee`, `core/views_ouvrage_interventions`, `planning/views.py`) ; `_supprimer_reparation` nettoie encore `reparations.planning_id` (lot 8) ; FK `BonLivraison.planning` et `RelanceReparations.reparation` NOT NULL vers plannings (lot 8) ; logique coûts types dupliquée (`views_couts_types` / `couts_types.py`).

## 21. Lot 4 (travaux sur ouvrage) — 2026-12-11 au 2026-12-13, copie hydria_refonte

Réécrits sur les tables métier et le registre (plus de lecture ni d'écriture de `Planning`) :
- Pointage GPS (`services_pointage.py`, `mobile_api_pointage.py`, `rappel_pointage`, `tasks.py` délégué au service), indemnités (`views_indemnites.py`), photos (`organization/views_photos_planning.py`), grading (`grading.py`, `views_grading_annuel`, `sync_ouvrage_grading_annuel`), avances RBF (`core/rbf_avance.py`), points négatifs. Contrôle en lecture : 0 écart sur 400 ouvrages (grading), 0 sur 1 157 (points négatifs).
- Tournées (préparation, routière), visites, terrain, contre-visites (`populate_contre_visites`) ; précharge des 2 880 réparations : 9,3 s -> 2,6 s.
- Fiche ouvrage (`core/views_ouvrage_interventions.py`) : interventions lues table par table (UNION ALL paginée), statistiques par agrégats, suppression avec les lignes liées.
- Inspections : nouveau `apps/inspections/activites_inspection.py` ; les 11 accès `Planning` de `views.py` réécrits ; `ActionCorrective.creer_planning_automatique` crée l'activité et remplit `activite_generee` (+ `planning_genere` tant que le miroir existe) ; `PlanningFromInspectionSerializer` (champs inexistants) supprimé.
- `views_incoherences.py` : 594 activités échues, identiques à l'ancien calcul ; terminer / annuler / replanifier via `affecter` (409 JSON si la table occupation refuse).
- `importer_cr_mensuel.py` : recherche, création, conflits et clôture dans les tables de travail (`creer_activite`, `_supprimer_intervention`).
- Tests : `activer_tous_miroirs()` ajouté dans `tests_tournee_routiere` et `tests_phases_activites`.
- 9 suites : 1 761 tests, 64 échecs au premier passage ; 14 venaient des deux fichiers de tests ci-dessus (corrigés, 46 tests OK ensuite) ; les 50 autres sont antérieurs (liste du §20 ; `organization` : niveaux de dépense, kanban des comptes, démo compteurs, historique relevés ; `core` : plafond des indemnités RBF, recherche mobile, accès ouvrage en gestion future).
- Smoke copie : incohérences (page + 3 actions + id invalide 404), API inspections (formulaire, points d'eau, contrôle GPS/photos, historique, calendrier employé), sélection d'équipement, création d'activité dans chaque table (minuit Madagascar, miroir présent).
- Bugs corrigés : voir `backend/docs/JOURNAL_DEBUG.md` (2026-12-11 et 2026-12-13).

Proposé, non appliqué :
- `planning/0086` (brouillon dans le scratchpad) : unicité « un pointage validé par activité et par type » sur `activite_id` au lieu de `planning_id`.
- Actions correctives : `inspections/0018` a déjà ajouté `activite_generee` ; aucune autre migration avant le lot 8 (retrait de `planning_genere`). Sur la copie : 1 action corrective, sans planning lié.

Restent : `core/views_widget.py` (avances RBF, lot 5) ; `check_item_data` et l'envoi de photo d'un élément d'inspection utilisent encore `item.photo` (bug ancien, hors refonte) ; une `Activite` du catalogue liée à plusieurs fiches de poste : la création depuis les inspections prend la première fiche (ordre alphabétique).

## 22. Lot 5 (transverses) — 2026-12-13, copie hydria_refonte

Réécrits sur le registre et les tables métier (plus aucun `Planning.objects`, `PlanningEmploye`, `Planning(` dans ces fichiers) :
- `planning/views.py` : liste, vue consolidée, clôture mensuelle, validation, PDF, fiche de temps, création, suppression, fusion de doublons, mises à jour groupées / rapides, exports et imports Excel (5 + 5) ; code mort non routé supprimé (anciennes API data/details/validate, PlanningCreate/Update/DeleteAPI, ViewSets « Hierarchical ») ; `urls_hierarchical.py` supprimé (déjà cassé, non inclus).
- `views_simple.py` (plus de SQL direct ni de `resynchroniser()`), `views_crud.py`, `serializers.py` (grading), `views_modal_bienvenue.py`, `forms.py` (`PlanningEmployeForm` inutilisé supprimé).
- `core` : `views.py`, `views_widget.py` (widgets d'intervention : colonnes `current_planning_id` / `planning_id` = id d'activité, FK inchangées jusqu'au lot 8 ; avances RBF), `views_rapports.py`, `views_mobile_search.py`, `mobile_api_v1.py`, `views_search_evolved.py`, `widget_realisations.py`, `views_villages_desserte.py`, `views_impression.py`.
- `feed` (signal `post_save` sur les 7 tables de travail au lieu de `Planning`), `hydria/views.py`, `usagers/views.py`, `organization/views_rehabilitation.py`, `hydria_analytics_bot.py` ; `hydria/middleware.py` ne contenait que des chemins d'URL.
- `services_fusion_activites.py`, commandes `merge_duplicate_plannings`, `nettoyer_plannings_passes`, `populate_repos_weekly` (aide, jour Madagascar) ; D20 appliquée : `couts_types.py` seule version du calcul, `views_couts_types.py` l'appelle ; `couts_types_checklist.py`, `couts_types_historique.py`.
- Contrôles ancien / nouveau en lecture (agents) : mêmes ids et totaux (liste nov. 2025 582 ids, stats 14 319, rapports 2026 6 967 / 1 947, recherches, calendrier, check-list 287 combinaisons, merge strict 255 / 384, nettoyer 910 / 1 276...). Écarts expliqués : jours UTC corrigés, doublons réparation + miroir retirés (réhabilitations 1 844 -> 1 621), congés « annulé » non reportés dans le miroir (84).
- Tests réécrits : `tests_fusion_activites` (tables métier, 16 OK), `tests.PlanningMonthlyClotureWorkflowTests` (mocks des nouveaux helpers), `core.tests_ouvrage_search_workflow` (historique = liste), `organization.tests_rehabilitation` (miroirs actifs).
- 11 suites (+ feed, usagers) : 1 767 tests, 59 échecs dont 7 nouveaux, tous corrigés ensuite (45 tests relancés OK sauf 1 déjà connu). Les autres échecs sont ceux du §21.
- Bugs corrigés : `JOURNAL_DEBUG.md` 2026-12-13 ; en plus, dans `planning/views.py` : fiche de temps, export consolidé et vue consolidée en 500, `fast_update` 500 au lieu de 404, `_parse_date` appelé avant sa définition (import des paiements) ; dans `core` : `api_week_plannings` cassée, tableau de bord à 0 (`Employe.is_active` inexistant), dates UTC.

Non vérifié : imports Excel de `planning/views.py` (relus et compilés seulement). Bug ancien laissé : `views_rapports._build_dashboard_ouvrage_detail_rows` (`build_payment_modality_scope` non importé, `_active_coupes_point_ids` inexistant).
Restent liés à `Planning` jusqu'au lot 8 : `liens_activite` (colonnes `planning_id`), `services_recouvrement`, serializers `PlanningSerializer` / `PlanningCreateSerializer` et `PlanningForm` (non routés), FK des widgets core, anciens posts du fil (type de contenu `planning.planning`).
