# Contrôle de la migration du planning (phase 6)

*2026-12-10 17:57, base `hydria_refonte`, migration VALIDÉE, durée 631 s.*

## Copie

- Plannings copiés : **14 307** sur 14 307 ; plannings non copiés après migration : **0**.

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

- Composants : 1 399 lignes d'origine, 1 398 copiées.
- Cibles recopiées dans la remarque (tables sans cible) : 6.
- Remarques d'origine non retrouvées au début de la remarque copiée : **0**.

## Employés et occupation

- Couples (planning, employé) d'origine : 20 219 ; titulaires copiés 14 286, participants 5 933.

| Rôle | Présent | Lignes |
|---|---|---|
| participant | non | 170 |
| participant | oui | 5 763 |
| titulaire | non | 21 |
| titulaire | oui | 14 265 |

- Titulaires du planning absents de la liaison : **0**.
- Occupations : absence 5 465, travail 14 476 ; après reconstruction complète : 19 941.
- Chevauchements interdits restants : **0**.
- Occupations dont le jour diffère du jour du planning : **0**.
- Décisions de conflit : 276 (fichier des décisions), dont 85 activités annulées (seul employé) ; le reste en « absent » sur l'activité.

## Tables liées

| Table | Lien planning | Lien activité | Écarts |
|---|---|---|---|
| planningdetails | 6 650 | 6 650 | **0** |
| bons_livraison | 4 591 | 4 591 | **0** |
| paiements_forfaitaires | 3 114 | 3 114 | **0** |
| pointages_gps | 11 | 11 | **0** |
| indemnites | 0 | 0 | **0** |
| messaging_relances_reparations | 1 209 | 1 209 | **0** |
| recuperations (travail) | 6 | 6 | **0** |
| actions_correctives | 0 | 0 | **0** |

## Comptabilité et stock

| Détails (planningdetails) | Lignes | Montant | Numéros DiameX |
|---|---|---|---|
| par planning | 6 650 | 344 833 520 Ar | 1 423 |
| par activité | 6 650 | 344 833 520 Ar | 1 423 |

- Fiches de stock avec le repère « BonLivraison ID: » : 3 407 ; reliées par `bon_livraison_id` : 3 363 ; repère vers un bon introuvable : **44**.
- Stock calculé par magasin et désignation (empreinte md5) : `ff85b19297b084bfcf28b7add98b9513` (quantités non modifiées par la migration).

## Réparations par statut

| Statut | Réparations |
|---|---|
| validee | 1 710 |
| terminee | 621 |
| en_cours | 308 |
| planifiee | 212 |
| annulee | 1 |

Attention : le calcul de fonctionnalité des ouvrages (`services_fonctionnalite`) considère comme active toute réparation hors terminee/validee/annulee. À réécrire (D13) avant de migrer en production.

## Détail technique

```json
{
 "plannings_a_copier": 14307,
 "decisions": 276,
 "activites_annulees": 85,
 "cibles_recopiees_en_remarque": 6,
 "inserees": {
  "activites_suivi_ouvrage": 3548,
  "activites_recouvrement": 2022,
  "activites_hors_ouvrage": 3566,
  "activites_chantier": 161,
  "activites_entretien": 888,
  "activites_rehabilitation": 82,
  "activites_conge": 1188,
  "reparations": 2852
 },
 "composants": 1398,
 "titulaires": 14286,
 "participants": 5933,
 "liens": {
  "planningdetails.activite_id": 6650,
  "bons_livraison.activite_id": 4591,
  "paiements_forfaitaires.activite_id": 3114,
  "planning_pieces.activite_id": 0,
  "indemnites.activite_id": 0,
  "pointages_gps.activite_id": 11,
  "recuperations.activite_travail_id": 6,
  "recuperations.activite_recup_id": 0,
  "actions_correctives.activite_generee_id": 0,
  "messaging_relances_reparations.activite_id": 1209,
  "fiches_stock.bon_livraison_id": 3363
 }
}
```
