# Facturation annuelle / trimestrielle à l'avance (branchements privés stables)

Développé le 2026-11-11. **Non déployé.** Migration `billing/0099_facturation_periodique` (dépend de `0098`, qui était
encore non suivie par git au moment du développement : vérifier le graphe du VPS avant déploiement).

## Principe
- Un branchement privé à faible consommation **stable** peut être facturé une fois par an (janvier) ou chaque trimestre,
  **à l'avance**, sur une prévision de consommation.
- Au **relevé de clôture** (décembre pour l'annuel ; mars, juin, septembre, décembre pour le trimestriel, réglable via
  `mois_cloture`) : facture émise le mois suivant = **ajustement** (réel de la période écoulée − avance déjà facturée)
  **+ avance** de la période à venir.
- Aux relevés intermédiaires : relevé enregistré, **aucune facture** (montant 0, non numéroté, non imprimé).
- Si l'avoir dépasse la nouvelle avance, la facture reste à 0 et le surplus est conservé dans
  `Releve.montant_periode_suivante` (somme déjà acquise pour la période) : il n'est jamais perdu.

## Pièces
| Élément | Fichier |
|---|---|
| Modèle `ContratFacturationPeriodique` (proposé / actif / terminé) | `apps/billing/models_facturation_periodique.py` |
| Champs du relevé : `periodicite_facturation`, `montant_ajustement`, `montant_periode_suivante`, `volume_prevu_periode`, `nb_mois_periode_suivante` | `apps/billing/models.py` (`Releve`) |
| Règles : stabilité, candidats, calcul, calendrier | `apps/billing/facturation_periodique.py` |
| Calcul de facture : `calculer_montant_releve` aiguille vers le mensuel (`_calculer_montant_mensuel_releve`) ou le périodique | `apps/billing/views_facturation.py` |
| Page + API des contrats | `apps/billing/views_facturation_periodique.py`, `/billing/facturation-periodique/` |
| Identification des candidats | page Analyse de consommation, section « Facturation annuelle / trimestrielle » |
| Facture imprimée A4 (lignes Fanitsiana / Aloa mialoha) | `static/js/print_factures_a4.js` |
| Tableau contrôle des écarts versements : filtre `type_facture`, périodicité dans le détail | `apps/accounting/views.py`, `dashboard_paiements_volume*.html` |
| Tests | `apps/billing/tests_facturation_periodique.py` |

## Critères d'identification (modifiables dans la page)
Moyenne mensuelle ≤ 6 m³ ; variation (écart-type ÷ moyenne) ≤ 35 % ; au moins 9 mois de données dans l'année analysée ;
hors institutionnels et branchements coupés. Annuelle suggérée si variation ≤ 21 % sur 11 mois ou plus, sinon trimestrielle.

## Calcul
Chaque mois est valorisé comme une facture mensuelle (abonnement + tranches, arrondi 100 Ar), puis multiplié par le nombre
de mois : le coût d'une période = N × facture mensuelle du volume moyen. La prévision de la période suivante = moyenne
réelle si une période complète s'est écoulée, sinon la prévision saisie sur le contrat.

## Limites connues
- Les applications **Terrain / Desktop** (impression mobile d'un relevé) appellent le même calcul : un relevé intermédiaire
  y donne un montant 0 ; le libellé n'y explique pas encore pourquoi.
- Le Tableau « factures pointées » du menu (`dashboard_payments_flat`) concerne les paiements forfaitaires : non modifié.
- Les statistiques « moyenne mensuelle des montants » du tableau des écarts incluent les grosses factures de janvier :
  utiliser le filtre « Type de facture » pour les séparer.
- Libellés malgaches de la facture (Fanitsiana, Aloa mialoha, taona, telovolana) à faire valider.

## Option semestrielle (2026-11-17)
- Troisième périodicité `semestrielle` (6 mois) en plus de l'annuelle et de la trimestrielle : relevés de clôture en juin et décembre, factures en juillet et janvier. Migration `billing/0100` (choix seulement, aucun SQL).
- Analyse de consommation : bouton « Tout en semestriel », colonnes S1 / S2 (estimation d'avance par semestre), option dans la fiche imprimable de l'abonné (malgache : `isaky ny enim-bolana`, à faire valider).
- Page des contrats : une proposition (`?statut=propose`) peut changer de périodicité selon le souhait de l'usager (API `modifier_periodicite`). Un contrat actif doit d'abord être terminé.
