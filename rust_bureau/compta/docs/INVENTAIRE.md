# Inventaire de la compta (2026-12-23)

Sources : menu `compta_sidebar_menu.html`, `apps/accounting/urls.py`, appels à `127.0.0.1:8765` dans les gabarits.
Colonne « Access » : ce que la page demande au moteur local. « non » = la page n'a besoin que du serveur.

## Saisie
| Page | Adresse | Access |
|---|---|---|
| Saisie guidée | /comptabilite/saisie-workflow/ | export des temporaires, création de tiers |
| Restes à livrer | /comptabilite/saisie-workflow/restes-a-livrer/ | non |
| Pré-remplissage IA d'un justificatif | /comptabilite/justificatifs/scan/ | non |
| Règles de saisie | /comptabilite/regles-saisie/ | non |
| Codes DIAME | /comptabilite/config-diame/ | non |

## DiameX
| Page | Adresse | Access |
|---|---|---|
| Import DiameX, contrôle des Rec | /comptabilite/import/ | lecture, envoi des scans, modification |
| Écritures comptables, grand livre et impression | /comptabilite/entries/ | modification, ouverture des scans |
| Avances du personnel | /comptabilite/entries/avances-pers/ | modification |
| Transactions temporaires | /comptabilite/temporaire/ | export |
| Export paie et charges | /comptabilite/temporaire/salaires/ | export |
| Rapprochement temporaires / DiameX | bouton de la page Temporaires | non |
| Fournisseurs, doublons | /facturation/fournisseurs/ | modification |
| Liaisons par libellé | /comptabilite/liaisons-libelle/ | non |

## Rapprochements et soldes
| Page | Adresse | Access |
|---|---|---|
| Rapprochement caisse et banque | /comptabilite/rapprochement-caisse/ | soldes réels, modification |
| Pointage des tiers | /comptabilite/pointage-tiers/ | Match, modification |
| Pointage et validation mensuelle | /comptabilite/pointage-mensuel/ | non |
| Soldes réels, comparaison, diagnostic | /comptabilite/soldes-reels/, /comparaison-soldes/, /diagnostic/soldes/ | non |
| Vérification des transferts | /comptabilite/verification-transferts/ | non |
| Anciens circuits (tiers, soldes réels) | /comptabilite/workflow/pointage-tiers/, /soldes-reels-workflow/ | non |

## Vérifications et recoupements
| Page | Adresse | Access |
|---|---|---|
| Unifiée, fournisseurs, autres comptes, avec et sans ouvrage | /comptabilite/verification-*/ | modification, ouverture des scans |
| Vérification des scans | /comptabilite/verification-scans/ | modification, ouverture des scans |
| Recoupements : planning, salaires, relevés, forfaitaires, demandes et devis BP, cartes sociales, achats, indemnités, frais | /comptabilite/recoupement/*/ | non |
| Reconstitution des salaires | /comptabilite/reconstitution/salaires/ | non |
| Évaluation de la saisie | /comptabilite/evaluation-saisie/ | non |
| Alias d'ouvrages | /comptabilite/ (gestion des alias) | non |

## Fonds, déclarations, documents
| Page | Adresse | Access |
|---|---|---|
| Demandes de fonds (DDF), budgets, prévisions | /comptabilite/demandes-fonds/, /budgets/, /facturation/previsions/ | non |
| Déclaration communication, natures | /comptabilite/declaration-communication/, /natures-declaration/ | non |
| Contrôle et conversion en partie double | /comptabilite/controle-conversion/, /conversion-partie-double/ | non |
| IRI, impôt synthétique, taxes communales | /paiements-iri/, /comptabilite/etat-*/ | non |
| Documents : saisie, rapport, OCR | /comptabilite/documentation/*/ | non |

## Tableaux de bord
| Page | Adresse | Access |
|---|---|---|
| Tableau de bord, analyse des salaires | /comptabilite/dashboard/ | modification, ouverture des scans |
| Paiements volume, cartes sociales, forfaitaires, par période, fréquence | /comptabilite/dashboard-*/ | ouverture des scans |
| Recettes globales, dépenses et recettes, coûts par ouvrage et par commune | /comptabilite/dashboard-recettes-globales/, /analyse-*/ | non |

## Compta avant 2025
| Page | Adresse | Access |
|---|---|---|
| Écritures historiques, réimport | /comptabilite/historique-avant-2025/ | lecture et modification des classeurs Excel |
| Raccordement des comptes | /comptabilite/historique-avant-2025/raccordement-comptes/ | non |

## Outils locaux
| Outil | Avant | Dans l'appli |
|---|---|---|
| Rangement des scans par Rec | RANGER_SCANS_DIAMEX.bat | écran natif |
| Agent DiameX | LANCER_AGENT_DIAMEX.bat | moteur intégré |
| Import sans navigateur | LANCER_IMPORT.bat | page Import |

## Contrat du moteur (identique à l'agent 1.8)
| Route | Rôle |
|---|---|
| GET /health | version et capacités |
| POST /import, /import-stream, GET /import-status/{id} | lecture d'Access et envoi au serveur |
| POST /export-access | temporaires vers DATA, tiers créés au besoin |
| POST /update-entry-access | dix champs modifiables |
| POST /pointage-tiers, /depointage-tiers | Match |
| POST /solde-reel | SoldesReels |
| POST /open-file | ouverture d'un document |
| GET /historique-files, /historique-file, POST /historique-edit | classeurs d'avant 2025 |
