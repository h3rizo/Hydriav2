# Plan révisé — refonte du planning

*Version 2, 2026-12-10 (décisions D9-D11 ajoutées), issue de `INVENTAIRE_planning.md`. **À valider avant toute suite.** Les règles absolues du plan initial s'appliquent toujours : pas de DROP, pas de DELETE, tout d'abord sur une copie de la base, archives `_archive`.*

## Décisions à prendre avant la phase 1

| # | Question | Ma recommandation |
|---|---|---|
| D1 | **Règle de chevauchement** : quelles activités sont exclusives ? | Classer chaque activité en **absence** (congé, permission, repos, férié, récupération, repos médical) ou **travail** (réparation, entretien, réhabilitation, recouvrement, hors ouvrage). Deux absences ne peuvent pas se chevaucher ; une absence et un travail non plus ; deux travaux le même jour, si. |
| D2 | **Granularité** : jour, demi-journée, créneau ? | Une **période horodatée** (`tstzrange`) : journée entière = 00 h-24 h (heure de Madagascar), demi-journée = matin ou après-midi, gardiens = 24 h à cheval sur deux jours. |
| D3 | **Regrouper les jours consécutifs** d'une même activité en une seule ligne ? | **Non** pour la migration (une ligne par jour, comme aujourd'hui, pour garder un contrôle simple) ; les nouvelles saisies pourront couvrir une période. |
| D4 | **Identifiants** : nouvel id ou id du planning ? | Garder **le même UUID** que la ligne `plannings` comme id de l'activité. Les liens externes se re-pointent sans risque de mauvais appariement. |
| D5 | **Entretien** : séparé de la réparation ? | Oui, table à part, mais la classification par mots-clés doit être remplacée par une **colonne de catégorie** sur `fiches_poste` (saisie une fois pour toutes, par toi). on pourra mettre des régles comme la périodicité des entretiens dépendant de chaque ouvrage et de chaque équipement|
| D6 | Le modèle `Reparation` actuel (vide) | L'**adapter** pour qu'il devienne la table réparation (le plan initial le prévoyait), et archiver `historique_reparations` s'il est vide en production. |
| D7 | La ligne `PlanningDetail` « Paiement forfaitaire », doublon de `PaiementForfaitaire` | La conserver en archive et **ne plus en créer** ; ne pas la migrer. |
| D9 | Fanarahamaso, contre-visites, relève au volume | **Décidé (2026-12-10)** : nouvelle catégorie **Suivi ouvrage** → table métier `SuiviOuvrage` |
| D10 | Chantier et construction | **Décidé** : nouvelle catégorie **Chantier** → table métier `ChantierActivite`, à rattacher au module `chantiers` existant (`chantiers_workflows`…) |
| D11 | Repos et jour férié le même jour | **Décidé** : le **férié est prioritaire** sur le repos : un repos tombé un jour férié est **remplacé par le férié**, **sans récupération** (la personne n'a pas travaillé ; correction du 2026-12-10). Les fériés du planning doivent être **conformes à la table `jours_feries`**. Voir `FERIES_comparaison.csv` : la table elle-même est fausse pour 2025 (lundi de Pâques et lundi de Pentecôte à de mauvaises dates, Ascension et Aïd absents). Elle doit être corrigée avant de servir de référence. **Précision du 2026-12-10** : à la fin de la migration, il n'y a plus de table `plannings`. Les fériés sont générés à partir de `jours_feries`, qui devient la seule source. On corrige donc la table (fériés 2025), pas l'ancien planning. |
| D12 | Travail saisi un jour de repos (historique) | **Décidé (2026-12-10)** : on retire le repos, **sans récupération** (historique). |
| D13 | Calcul de fonctionnalité des ouvrages et grading annuel (lisent aujourd'hui `Reparation`) | **Décidé (2026-12-10)** : à recalculer à partir de l'historique des coupures (motif panne technique), des réparations et des réhabilitations. À faire en phase 7a, en même temps que les autres lecteurs. |
| D14 | Activités hors ouvrage (bureau, logistique, saisie, réunions, trajets : 3 566 plannings) | Table `activites_hors_ouvrage` (modèle `HorsOuvrage`), créée en phase 3. **Décidé (2026-12-10)** : reliée au module « Suivi des activités hors ouvrage » par `activite_suivie` → `activites_suivies` (migration `planning/0077`). Le rattachement des activités existantes se fera à la saisie : aucune correspondance automatique n'est possible. |
| D15 | Congé et jour férié le même jour ; décisions de conflit | **Décidé (2026-12-10)** : priorité au férié, le congé est retiré. Les 84 décisions par défaut de `DECISIONS_conflits.csv` sont confirmées. |
| D16 | État final de `plannings` | **Décidé (2026-12-10)** : à la fin de la refonte, plus de table `plannings`, pas même `plannings_archive`. D'abord vérifier, table par table et colonne par colonne, qu'aucune donnée n'est perdue ; ensuite réécrire lecteurs et écrivains (Django, Rust, bot), remplacer les FK `planning_id` par `activite_id`, puis supprimer `plannings` après une sauvegarde vérifiée et sur accord explicite. Le miroir et l'aiguillage ne sont qu'une étape de transition. |
| D17 | Pertes de nuance des réparations (phase 7b) | **Décidé (2026-12-10)** : priorité « normale » ou vide → « moyenne » et statut vide → « planifiee » acceptés. |
| D18 | Vue de lecture temporaire `v_planning` | **Décidé (2026-12-10)** : non, tous les lecteurs sont réécrits directement sur les tables métier (plan : `PLAN_suppression_plannings.md`). |
| D19 | « Repos sur terrain » un dimanche ou un férié | **Décidé (2026-12-10)** : pas de majoration de paie (c'est une absence, même rattachée à un ouvrage). |
| D8 | Accès en lecture à la base du VPS pour mesurer les données | Nécessaire pour terminer la phase 0 : lignes par type, colonnes remplies, multi-employés, chevauchements. |

## Contrainte anti-chevauchement (remplace la phase 2 du plan initial)

La table `occupation` reste la pièce centrale, avec une ligne **par employé** (titulaire et participants) :

```sql
CREATE TABLE occupation (
    id            UUID PRIMARY KEY,
    employe_id    UUID NOT NULL REFERENCES employes(id),
    periode       TSTZRANGE NOT NULL,
    nature        TEXT NOT NULL CHECK (nature IN ('absence', 'travail')),
    type_activite TEXT NOT NULL,   -- 'reparation', 'conge', 'recouvrement', ...
    source_table  TEXT NOT NULL,
    source_id     UUID NOT NULL,
    UNIQUE (source_table, source_id, employe_id),
    -- deux absences ne se chevauchent pas
    EXCLUDE USING gist (employe_id WITH =, periode WITH &&) WHERE (nature = 'absence')
);
```

- **Absence contre travail** : une contrainte `EXCLUDE` ne sait pas exprimer « conflit si l'une des deux est une absence ». Un **trigger `BEFORE INSERT/UPDATE`** fera ce contrôle, sous un verrou par employé (`pg_advisory_xact_lock`) pour éviter deux saisies simultanées. Il lèvera l'erreur `23P01` avec un message clair.
- **Travail contre travail** : autorisé.
- **Les identifiants sont des UUID**, comme partout dans Hydria (le plan initial prévoyait BIGSERIAL et INTEGER).

## Phases

| Phase | Contenu | Changement par rapport au plan initial |
|---|---|---|
| 0 bis | Mesures en lecture seule sur une **copie** de la base du VPS : lignes par type, colonnes non nulles (pour compléter la matrice), multi-employés, catégorie proposée pour chaque fiche de poste | Nouveau : la base locale est vide |
| 1 | `pg_dump` + restauration vérifiée ; CSV des conflits **selon la règle D1** (absence contre absence, absence contre travail), titulaire **et** participants | Règle de conflit adaptée |
| 2 | `occupation` + contrainte + trigger ; colonne de catégorie sur `fiches_poste` | Plage horodatée, deux niveaux de contrôle |
| 3 (note) | La table `Rehabilitation` se rattache à `DemandeRehabilitation` (page `ouvrages.hydria.mg/rehabilitations/`) ; la page des réparations (`/plannings/reparations/`) et ses bons de livraison passent sur la table `Reparation` + `bons_livraison.activite_id` | Précisé par l'utilisateur |
| 3 | Tables métier `SuiviOuvrage` (Fanarahamaso, contre-visites, relève au volume), `ChantierActivite`, `Conge` (absences, rattachées à `DemandeConge` / `Recuperation`), `Recouvrement` (rattachée à `PaiementForfaitaire`), `Entretien`, `Rehabilitation` (rattachée à `DemandeRehabilitation`), `HorsOuvrage`, `Reparation` adaptée (`reparation_parente`, `phase`, `cible_*`, composants) ; table de liaison `activite_employe` | Liens vers les tables de demandes existantes |
| 4 | Fonction de synchronisation générique **depuis `activite_employe`** | Source = liaison, pas l'activité |
| 5 | `occupation_id` (ou `activite_id`) ajouté à toutes les tables de la §1.2 de l'inventaire, en plus de `planning_id` ; `fiches_stock.bon_livraison_id` (vraie FK, remplace le repère dans les notes) | 12 tables de plus que prévu |
| 6 | Migration idempotente sur la copie, rapport `CONTROLE_migration.md` (contrôles du plan initial + DiameX : mêmes `numeroDiameX` et montants des `planningdetails`, même stock calculé par magasin avant et après) | Contrôles stock et DiameX ajoutés |
| 7a | **Réécriture des écrivains, page par page**, chacun avec ses tests : factures forfaitaires (web + mobile), tableau de bord forfaitaire (déplacement, pointage), recettes et avances, réparations (y compris le SQL brut de suppression), missions, livraisons, fiche de stock (signaux), congés et récupérations, gardiens, commandes `populate_*`, inspections, widgets, interventions d'ouvrage, API mobiles Terrain | Nouveau : le plan initial ne listait pas ces ~40 points d'écriture |
| 7b | Vue `v_planning` **avec les noms de colonnes de `plannings`** (`date`, `employe_uuid_id`, `ouvrage_uuid_id`, `fiche_poste_id`…) pour que les lecteurs (Rust, bot, paie, compta, widgets) continuent de fonctionner sans modification ; modèle `Planning` en `managed = False` ; `plannings` renommée `plannings_archive` | Compatibilité des lecteurs |
| 8 | Tests du plan initial + demi-journée, gardien 24 h, férié partagé, réparation multi-missions, facture forfaitaire, livraison vers fiche de stock | Cas réels ajoutés |
| 9 | Passage de relais Rust (inchangé) : le site Rust ne fait que lire, la vue compatible suffit dans un premier temps | Moins de travail côté Rust |

## Ordre de bascule conseillé

Un module à la fois, derrière la vue compatible : 1) absences (congés, repos, fériés conformes à `jours_feries`, récupérations), 2) recouvrement forfaitaire, 3) réparations et livraisons, 4) suivi ouvrage, 5) entretien, réhabilitation, chantier, hors ouvrage. Chaque module est déployé et validé en usage réel avant le suivant.

## À corriger d'abord (bugs existants, indépendants de la refonte)

Les 4 bugs de la §4 de l'inventaire.
