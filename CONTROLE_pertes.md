# Contrôle des pertes : plannings contre tables métier (phase 7b)

*2026-12-10, base `hydria_refonte`. Référence : les tables d'origine restaurées depuis la sauvegarde du VPS (`hydria_vps_20261210-160213.dump`) dans le schéma `orig` de la copie. La table `plannings` de la copie n'est plus une référence fiable, puisque le miroir la réécrit. Script : `CONTROLE_pertes_script.py` (racine), lancé par `manage.py shell -c "exec(open(...).read())"`.*

## Résumé

- **14 307 plannings sur 14 307** ont leur activité, dans une seule table métier ; aucune activité n'est sans planning d'origine.
- **Les 27 colonnes de `plannings` sont toutes contrôlées.** Il ne reste **aucun écart non justifié**.
- **Participants** : les 20 219 couples (planning, employé) attendus sont tous présents dans `activite_employe` ; aucun en trop, aucun rôle faux.
- **Composants** : 1 399 sur 1 399.
- **Tables liées** : 17 tables comparées ligne par ligne (JSON complet, hors colonnes ajoutées) ; **aucune ligne perdue ni modifiée** ; chaque `planning_id` non nul a son `activite_id`.
- **Comptabilité** : planningdetails 6 650 lignes, 344 833 520,62 Ar, 1 423 numéros DiameX, 35 numéros d'avance, empreinte md5 identique ; paiements forfaitaires 3 139 lignes, 328 337 500 Ar, 2 885 numéros DiameX, identiques.
- **Un écart corrigé** pendant ce contrôle : voir plus bas.
- **Deux pertes de nuance**, issues de correspondances validées en phase 6 : elles deviennent définitives à la suppression de `plannings`. **À confirmer** (voir « Décisions »).

## Répartition

| Table | Activités |
|---|---|
| activites_hors_ouvrage | 3 566 |
| activites_suivi_ouvrage | 3 548 |
| reparations | 2 852 |
| activites_recouvrement | 2 022 |
| activites_conge | 1 188 |
| activites_entretien | 888 |
| activites_chantier | 161 |
| activites_rehabilitation | 82 |

## Colonnes : écarts justifiés (toutes les autres valeurs sont identiques)

| Colonne | Table | Justification | Lignes |
|---|---|---|---|
| date | activites_rehabilitation | D4 : heure ramenée à minuit (même jour à Madagascar) | 1 |
| date | activites_conge | D4 : heure ramenée à minuit (même jour à Madagascar) | 2 |
| date | reparations | D4 : heure ramenée à minuit (même jour à Madagascar) | 60 |
| date | activites_recouvrement | D4 : heure ramenée à minuit (même jour à Madagascar) | 1 |
| date | activites_entretien | D4 : heure ramenée à minuit (même jour à Madagascar) | 21 |
| date | activites_suivi_ouvrage | D4 : heure ramenée à minuit (même jour à Madagascar) | 8 |
| date | activites_hors_ouvrage | D4 : heure ramenée à minuit (même jour à Madagascar) | 12 |
| date | activites_chantier | D4 : heure ramenée à minuit (même jour à Madagascar) | 10 |
| remarque | activites_conge | Note [Refonte 2026-12] ajoutée après la remarque d'origine (conflit ou cible) | 85 |
| remarque | activites_recouvrement | Note [Refonte 2026-12] ajoutée après la remarque d'origine (conflit ou cible) | 4 |
| remarque | activites_hors_ouvrage | Note [Refonte 2026-12] ajoutée après la remarque d'origine (conflit ou cible) | 2 |
| statut | activites_conge | Décision de conflit : activité annulée, statut d'origine noté dans la remarque | 85 |
| statut | reparations | Réparation : statut vide converti en « planifiee » (correspondance validée, le vide n'est plus distinguable) | 8 |
| priorite_suivi | reparations | Réparation : priorité « normale » ou vide convertie en « moyenne » (correspondance validée) | 2 850 |

Colonnes identiques sur les 14 307 lignes : `estvalide`, `debitmesure`, `bilan`, `suiteadonner`, `datesignalementactivite`, `verification`, `commentaire_verification`, `photo`, `prevu_matinee`, `prevu_apres_midi`, `prevu_nuitee`, `created_at`, `updated_at`, `employe_uuid_id` (→ `employe_id` / `assigne_a_id`), `type_activite_uuid_id`, `ouvrage_uuid_id`, `fiche_poste_id`, `cible_equipement_id`, `cible_point_eau_id`, `reparation_parente_id`, `phase_id`. Le `statut` et la `priorite_suivi` des réparations sont vérifiés par la correspondance validée (en_cours, terminé + validé → validee, terminé → terminee, annulé ; basse, haute, critique → urgente).

- Période : `date_fin` = lendemain 0 h (heure de Madagascar) pour toutes les activités (0 exception).
- Remarques : la remarque d'origine est toujours retrouvée au début de la remarque copiée ; seules 91 remarques ont reçu une note `[Refonte 2026-12]` (85 annulations pour conflit, 6 cibles).

## Participants (`planning_employees` → `activite_employe`)

| Rôle | Attendus | Absents de la liaison | Présence différente | Notes différentes |
|---|---|---|---|---|
| titulaire | 14 286 | 0 | 21, toutes justifiées (décision de conflit notée) | 21, toutes justifiées |
| participant | 5 933 | 0 | 170, toutes justifiées | 170, toutes justifiées |

- 21 plannings n'avaient pas de titulaire à l'origine : ils n'en ont pas non plus dans les tables métier.
- `created_at` et `updated_at` des lignes `planning_employees` : identiques après correction (voir ci-dessous).

## Composants, cibles, missions, phases

- Composants : 887 d'équipement et 512 de point d'eau à l'origine, tous retrouvés sur la même activité ; aucun en trop.
- Cibles : identiques (la cible des 6 activités sans colonne de cible à la phase 6 a été reprise par `planning/0082` ; la remarque garde la note).
- Missions (`reparation_parente_id`) et phases : vides en production, vides dans les tables métier.

## Tables liées

| Table | Lignes origine / copie | Lignes modifiées | Lien planning non nul | `activite_id` faux | Hors registre |
|---|---|---|---|---|---|
| planningdetails | 6 650 / 6 650 | 0 | planning_id : 6 650 | 0 | 0 |
| bons_livraison | 4 591 / 4 591 | 0 | planning_id : 4 591 | 0 | 0 |
| paiements_forfaitaires | 3 139 / 3 139 | 0 | planning_id : 3 114 | 0 | 0 |
| planning_pieces | 0 / 0 | 0 | planning_id : 0 | 0 | 0 |
| pointages_gps | 16 / 16 | 0 | planning_id : 11 | 0 | 0 |
| indemnites | 0 / 0 | 0 | planning_id : 0 | 0 | 0 |
| recuperations | 7 / 7 | 0 | planning_travail_id : 6 ; planning_recup_id : 0 | 0 ; 0 | 0 ; 0 |
| actions_correctives | 1 / 1 | 0 | planning_genere_id : 0 | 0 | 0 |
| messaging_relances_reparations | 1 209 / 1 209 | 0 | reparation_id : 1 209 | 0 | 0 |
| fiches_stock | 10 130 / 10 130 | 0 | – | – | – |
| core_intervention_widget_states | 18 / 18 | 0 | current_planning_id : 16 | pas de colonne | 0 |
| core_intervention_widget_reads | 6 / 6 | 0 | planning_id : 6 | pas de colonne | 0 |
| planningdetail_deplacements | 87 / 87 | 0 | – | – | – |
| historique_reparations | 0 / 0 | 0 | – | – | – |
| phases_activites | 0 / 0 | 0 | – | – | – |
| planning_fusion_fiche_poste_log | 14 / 14 | 0 | – | – | – |
| explications_paiements_forfaitaires | 20 / 20 | 0 | – | – | – |

- Comparaison faite sur la ligne entière (`to_jsonb`), moins les colonnes ajoutées par la refonte (`activite_id`, `bon_livraison_id`…).
- **Fiche de stock** : 3 407 repères « BonLivraison ID: », 3 363 reliés par `bon_livraison_id` (tous cohérents avec le repère), **44 vers un bon supprimé** (point en suspens, déjà connu). Les 959 `planning_detail_id` texte sont conservés tels quels ; 954 pointaient déjà vers un détail inexistant à l'origine.
- **Widgets d'intervention** (`core`) : 16 + 6 liens vers des plannings, tous présents dans le registre (même UUID). Pas encore de colonne `activite_id` (migration `core/0020` absente du VPS) : à traiter avec la suppression de `plannings`.
- **Journal des fusions de fiches** (`planning_fusion_fiche_poste_log.donnees`, JSON) : 402 UUID cités, dont 276 sont des activités (même UUID, D4). L'annulation d'une fusion écrit dans `plannings` : à réécrire avant la suppression.
- Récupérations : aucune n'a de `planning_recup_id` à l'origine (rien à relier à `activites_conge.recuperation_id`).

## Écart trouvé et corrigé

- **`activite_employe.updated_at` des titulaires** : pour les 1 147 titulaires qui avaient aussi une ligne dans `planning_employees`, la migration mettait la date du jour au lieu de `planning_employees.updated_at`.
  - Copie corrigée (1 147 lignes, depuis `orig.planning_employees`).
  - Commande `migrer_planning_activites` corrigée (`coalesce(pe.updated_at, now())`) pour la production.

## Décisions à confirmer avant la suppression de `plannings`

1. **Priorité des réparations** : 57 réparations avaient « normale » et 2 793 n'avaient rien. Les deux sont devenues « moyenne ». Après la suppression de `plannings`, on ne saura plus lesquelles avaient « normale ». Recommandation : **accepter** (« normale » était la valeur par défaut du formulaire, sans information propre).
2. **Statut vide des réparations** : 8 réparations sans statut sont devenues « planifiee ». Recommandation : **accepter**.

## Méthode

- Restauration de 22 tables depuis la sauvegarde dans une base temporaire `hydria_orig7b`, renommage du schéma en `orig`, chargement dans `hydria_refonte`. Le schéma `orig` peut être supprimé après validation.
- Vue `v_act` : les 8 tables métier ramenées aux noms de colonnes communs (réparations : `date_debut_travaux`, `priorite`, `photos`, `assigne_a_id`, `equipement_id`, `point_eau_id`, `reparation_parente_id`).
- Pour chaque colonne : identique, sinon justifiée par une règle explicite (D4, note `[Refonte 2026-12]`, décision de conflit, correspondance validée), sinon écart non justifié avec exemples. Le script liste les colonnes de `plannings` qu'il ne contrôle pas : aucune.
