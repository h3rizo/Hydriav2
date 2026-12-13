# Refonte du planning Hydria — plan pour Claude Code

## Contexte

- Application Hydria (version Django), base **PostgreSQL** sur le VPS.
- Aujourd'hui, une table `planning` sert de table de saisie pour toutes les activités des employés.
- Objectif : chaque type d'activité a **sa propre table**. Le planning devient une **vue en lecture seule** qui rassemble ces tables.
- Types d'activité :
  - réparation  ;
  - réhabilitation d'ouvrage (la table existe déjà);
  - entretien d'ouvrage ;
  - congé et absence ;
  - recouvrement de paiement forfaitaire ;
  - activité hors ouvrage.
- Contraintes métier :
  1. Un employé ne peut pas avoir deux activités qui se chevauchent, quelle que soit la table où elles sont saisies. Des chevauchements peuvent être possible dans les cas où dans la journée, l'employé fasse plusieurs activités. Mais par exemple s'il est en congé, il ne peut pas faire des activités
  2. Supprimer ou modifier une activité met automatiquement à jour l'occupation de l'employé.
  3. Les sous-tables actuelles du planning doivent rester rattachées et valides.

**Règle de travail :** procède phase par phase. À la fin de chaque phase, présente le résultat et attends ma validation avant de continuer. Ne touche jamais à la base de production sans sauvegarde vérifiée.

## Règles absolues contre la perte de données

1. **Ce plan est une hypothèse, pas une vérité.** Il a été écrit sans voir la base. Si l'inventaire révèle une table, une colonne, un lien ou un usage absent du plan, tu dois **adapter le plan** au lieu de l'ignorer.
2. **Aucune donnée n'est supprimée pendant la migration.** Pas de `DROP`, pas de `DELETE` sur les anciennes tables. Elles sont renommées en `_archive` et conservées tant que je n'ai pas validé leur suppression.
3. **Toute colonne existante doit avoir une destination.** Chaque colonne est soit migrée vers une nouvelle colonne nommée, soit déclarée volontairement abandonnée, avec ma validation écrite.
4. **Tout s'exécute d'abord sur une copie de la base**, jamais directement en production.
5. **En cas de doute, arrête-toi et pose-moi la question.** Ne fais pas de supposition.

---

## Phase 0 — Inventaire (lecture seule, aucun changement)

L'objectif est de trouver **tout** ce qui touche au planning, y compris ce que le plan n'a pas prévu.

**Étude de la base**, interroge PostgreSQL directement, pas seulement les modèles Django :

- toutes les tables du schéma, y compris celles sans modèle Django ;
- toutes les clés étrangères qui pointent vers `planning`, vers ses sous-tables ou vers `reparation`, **directement ou indirectement** (tables qui pointent vers une sous-table, etc.) ;
- les vues, triggers, fonctions et séquences existants qui mentionnent ces tables ;
- les colonnes qui contiennent des identifiants de planning **sans** clé étrangère déclarée. Cherche par nom (`planning_id`, `id_planning`, `activite_id`…) et par contenu.

**Étude du code**, cherche dans tout le projet :

- requêtes SQL brutes ;
- signaux Django, `GenericForeignKey`, commandes `manage.py` ;
- scripts d'import CSV et exports ;
- le module Mémoire et le bot si ils lisent le planning ;
- le code Rust.

**Étapes détaillées de l'inventaire :**

1. Trouve les modèles Django et les tables suivants :
   - `planning` ;
   - **toutes ses sous-tables** (toute table qui a une clé étrangère vers `planning`) ;
   - la table réparation et ses liens.
2. Pour chaque table, liste :
   - les colonnes ;
   - les clés étrangères ;
   - le nombre de lignes.
3. Identifie comment le type d'activité est codé dans `planning` (colonne, valeurs distinctes, nombre de lignes par valeur).
4. Pour chaque type, liste les colonnes réellement utilisées (non nulles) : elles indiquent les champs propres à chaque future table.
5. Vérifie si une activité peut concerner **plusieurs employés**. Si oui, il faudra une table de liaison activité–employé (voir la variante de la phase 2).
6. Repère tout le code qui lit ou écrit dans `planning` : vues, formulaires, Kanban, API, imports CSV, règles métier converties depuis le VBA.

**Livrables :**

1. **`INVENTAIRE_planning.md`**, qui contient :
   - toutes les tables et tous les usages trouvés ;
   - une section **« Absent du plan initial »** qui liste tout ce que ce plan n'avait pas prévu.
2. **`MATRICE_colonnes.csv`**, avec une ligne par colonne existante (planning, sous-tables, réparation) et les champs suivants :
   - table et colonne d'origine ;
   - nombre de valeurs non nulles ;
   - table et colonne de destination, ou `ABANDON` avec la raison.

   Aucune case vide n'est permise.
3. **`PLAN_revise.md`** : ce plan adapté selon l'inventaire (tables en plus, colonnes en plus, liens à préserver). **Les phases suivantes suivent le plan révisé, une fois que je l'ai validé.**

---

## Phase 1 — Sauvegarde et détection des conflits existants

1. Fais un `pg_dump` complet, puis vérifie qu'il se restaure dans une base de test.
2. Lance une requête qui liste les chevauchements **déjà présents** dans `planning` : même employé, périodes qui se recoupent.
3. Produis un fichier CSV des conflits, pour que je les corrige à la main **avant** d'activer la contrainte.

---

## Phase 2 — Table centrale `occupation`

Cette table recense qui est occupé, quand, et par quelle activité. C'est elle qui porte la contrainte anti-chevauchement.

```sql
CREATE EXTENSION IF NOT EXISTS btree_gist;

CREATE TABLE occupation (
    id            BIGSERIAL PRIMARY KEY,
    employe_id    INTEGER NOT NULL REFERENCES <table_employe>(id),
    date_debut    DATE    NOT NULL,
    date_fin      DATE    NOT NULL,
    type_activite TEXT    NOT NULL,  -- 'reparation', 'conge', 'recouvrement', ...
    source_table  TEXT    NOT NULL,
    source_id     BIGINT  NOT NULL,
    CHECK (date_fin >= date_debut),
    UNIQUE (source_table, source_id, employe_id),
    EXCLUDE USING gist (
        employe_id WITH =,
        daterange(date_debut, date_fin, '[]') WITH &&
    )
);
```

- Si une activité peut concerner plusieurs employés, la synchronisation se fait depuis la table de liaison activité–employé, et non depuis la table d'activité.
- S'il faut gérer des demi-journées, remplace `DATE` par `TIMESTAMP` et utilise `tsrange`.

---

## Phase 3 — Tables métier

1. Crée les modèles Django `Conge`, `Recouvrement`, `Entretien`, `Rehabilitation` et `HorsOuvrage`.
2. Adapte `Reparation` pour qu'elle suive la même structure.
3. Colonnes communes obligatoires, avec les mêmes noms partout : `employe_id`, `date_debut`, `date_fin`.
4. Colonnes spécifiques : celles issues de l'inventaire de la phase 0.
5. Tables liées à un ouvrage : clé étrangère vers l'ouvrage.
6. Tables sans ouvrage : congé et hors ouvrage.
7. Crée les tables via les migrations Django. Le SQL spécifique (extension, contrainte, triggers, vue) passe par `migrations.RunSQL`.

---

## Phase 4 — Triggers de synchronisation

Écris **une seule fonction générique** qui sert à toutes les tables métier.

- **AFTER INSERT** : insère la ligne `occupation` correspondante.
- **AFTER UPDATE** : fait un **UPDATE** de la ligne `occupation` existante (employé, dates).
  - Il ne faut **pas** faire delete puis insert : l'`id` de l'occupation doit rester stable, car les sous-tables y sont rattachées.
- **AFTER DELETE** : supprime la ligne `occupation`. Les sous-tables suivent par `ON DELETE CASCADE` (voir la phase 5).

Le trigger utilise `TG_TABLE_NAME` pour remplir `source_table`, et `TG_OP` pour choisir l'opération.

En cas de chevauchement, l'erreur PostgreSQL `exclusion_violation` (code `23P01`) annule toute la transaction. Côté Django, intercepte cette erreur et affiche un message clair, par exemple « Cet employé est déjà occupé du … au … (réparation n° …) ».

---

## Phase 5 — Rattacher les sous-tables

1. Pour chaque sous-table de `planning`, ajoute une clé étrangère `occupation_id` vers `occupation(id)` avec `ON DELETE CASCADE`.
2. Pendant la migration, garde l'ancienne clé étrangère vers `planning` en parallèle.
3. Supprime l'ancienne clé seulement en phase 7.

---

## Phase 6 — Migration des données

Script idempotent, exécuté d'abord sur la base de test.

1. Pour chaque ligne de `planning`, selon son type :
   - insère la ligne dans la bonne table métier (le trigger crée l'occupation) ;
   - conserve une table de correspondance temporaire `planning_id → (source_table, source_id)`.
2. Mets à jour `occupation_id` dans les sous-tables grâce à cette correspondance.
3. Contrôles automatiques, qui produisent un rapport `CONTROLE_migration.md` :
   - même nombre de lignes avant et après, par type ;
   - aucune sous-table orpheline ;
   - mêmes totaux de jours par employé et par mois ;
   - pour chaque colonne de la matrice, même nombre de valeurs non nulles et mêmes sommes (montants) avant et après ;
   - pour un échantillon de 20 lignes tirées au hasard, comparaison champ par champ entre l'ancienne et la nouvelle structure.
4. Si un seul contrôle échoue, on ne passe pas en production : retour en arrière et correction.

---

## Phase 7 — Le planning devient une vue

1. Crée la vue `v_planning` : `occupation` + `LEFT JOIN` sur chaque table métier, avec les colonnes communes et un libellé lisible.
2. Crée le modèle Django `Planning` avec `managed = False`, branché sur la vue.
3. Fais lire la vue au Kanban et aux écrans de planning.
4. La saisie se fait via les formulaires de chaque table métier. Le Kanban peut proposer « + Congé », « + Réparation », etc.
5. Passe l'ancienne table `planning` en lecture seule (renommée `planning_archive`).
6. Supprime-la seulement après validation en usage réel.

---

## Phase 8 — Tests

1. Insérer un congé sur une période déjà occupée par une réparation → refusé.
2. Même test dans l'autre sens.
3. Supprimer une réparation → les jours se libèrent, et un congé peut être saisi sur ces jours.
4. Modifier les dates d'une activité :
   - l'`occupation_id` reste le même ;
   - les sous-tables restent intactes ;
   - un nouveau chevauchement est refusé.
5. Supprimer une activité → ses lignes de sous-tables disparaissent.
6. La vue `v_planning` affiche exactement les activités attendues.

---

## Phase 9 — Passage de relais à la réécriture Rust

Hydria est aussi en cours de réécriture en Rust (Tauri + Leptos). Une fois la refonte Django validée, il faut documenter l'état réel pour que la version Rust s'aligne dessus.

**Principe :** les règles critiques sont déjà dans PostgreSQL (contrainte d'exclusion, triggers, cascades, vue). La version Rust en hérite automatiquement si elle utilise la même base. Le code Rust n'a pas à les réimplémenter, seulement à :

- écrire dans les tables métier ;
- lire `v_planning` ;
- traduire l'erreur `23P01` en message clair.

### 1. Relire l'existant après la refonte

À faire à partir de la base et du code Django réels, pas de ce plan.

Générer `SPEC_planning_pour_Rust.md` avec :

- **le schéma final** :
  - tables, colonnes, types et clés étrangères ;
  - SQL exact de la contrainte, des triggers et de la vue ;
- **les règles métier et leur emplacement** :
  - ce qui est en base ;
  - ce qui reste dans le code Django (validations de formulaires, règles issues du VBA, droits d'accès) ;
- **les erreurs possibles et les messages à afficher** ;
- **les endpoints ou requêtes** qu'utilisent le Kanban et les écrans de planning.

### 2. Comparer avec la réécriture Rust

1. Chercher dans le code Rust tout ce qui touche à `planning` (requêtes SQL, structures, écrans).
2. Lister les écarts : code qui écrit encore dans l'ancienne table `planning`, structures à créer, règles Django absentes côté Rust.

### 3. Livrable

Une liste de tâches pour la version Rust, triée par priorité, sans modifier le code Rust tant qu'elle n'est pas validée.
