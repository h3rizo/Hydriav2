# Journal de débogage Hydria

Un bug par entrée, du plus récent au plus ancien : date, page concernée, symptôme, cause, correction, fichiers, état de déploiement.

## 2026-12-23 — Compta avant 2025 : cellules voisines effacées par l'agent DiameX

- **Page** : compta avant 2025, correction du libellé, du N° ouvrage ou du N° pdo d'une ligne (`/historique-edit` de l'agent sur le PC).
- **Symptôme** : corriger une cellule vide effaçait aussi les cellules suivantes de la ligne jusqu'à la prochaine remplie (ex. la colonne « Order », « Classe 6 »).
- **Cause** : dans `_replace_ooxml_cell`, `[^>]*` avalait le `/` de `<c r="P5" s="5"/>` ; la cellule vide était prise pour une cellule ouverte et la recherche allait jusqu'au `</c>` suivant.
- **Correction** : recherche non gourmande (`[^>]*?`), au remplacement et à la vérification. Trouvé en comparant l'agent au moteur Rust d'Hydria Compta, sur une copie.
- **Données** : aucune perte. L'agent garde une sauvegarde `.backup-…` à chaque correction et il n'y en a aucune dans `C:\Dropbox\Ancien compta vérouillé`.
- **Fichiers** : `backend/diamex_local_agent.py`, `apps/accounting/tests_agent_classeur.py`.
- **Déploiement** : PC seulement, au prochain démarrage de l'agent.

## 2026-12-23 — Outil de rangement des scans : envoi manquant non signalé

- **Page** : aucune (`backend/RANGER_SCANS_DIAMEX.bat` sur le PC).
- **Symptôme** : des scans liés dans Access par un import à la main (Rec 41 et 233, Vavatenina, décembre 2026) étaient annoncés « déjà faits » alors qu'ils manquaient sur le serveur.
- **Cause** : la simulation ne contrôlait que le dossier et Access.
- **Correction** : la simulation interroge aussi le serveur et affiche « A envoyer au serveur » ; une réponse autre que « oui » affiche clairement que rien n'a été fait.
- **Fichiers** : `backend/ranger_scans_diamex.py`, `apps/accounting/tests_ranger_scans.py`.
- **Déploiement** : PC seulement. Les deux scans ont été envoyés (265 sur 265).

## 2026-12-22 — Saisie comptable : erreur 500 au contrôle d'une ligne sans compte

- **Page** : compta.hydria.mg/comptabilite/saisie-workflow/ (`api/valider/`, contrôle automatique pendant la saisie).
- **Symptôme** : 79 erreurs 500 en trois jours, invisibles à l'écran : le panneau de contrôle ne se mettait pas à jour tant que le compte n'était pas choisi.
- **Cause** : le formulaire envoie `compte_id = ''` avant le choix du compte ; `filter(id='')` sur un UUID lève ValidationError. (Le « \xa0\xa0 » du journal d'erreurs vient des guillemets français du message Django : la valeur était vide.)
- **Correction** : `_objet_par_id()` renvoie None si l'identifiant est vide ou mal formé (base, journal, compte, ouvrage et point d'eau 621102) ; message « Compte cat obligatoire : le choisir dans la liste. ».
- **Fichiers** : `apps/accounting/views_saisie_workflow.py`, `tests_saisie_workflow_contraintes.py` (41 tests OK avec les modules voisins).
- **Déploiement** : VPS le 2026-12-22 (`.bak-20261222-231831`), rechargement `kill -HUP`.

## 2026-12-22 — Accueil compta : erreur 500

- **Page** : compta.hydria.mg/accueil/ (aussi /pointage-mensuel/ et /restes-a-livrer/, même gabarit).
- **Symptôme** : « Server Error (500) » pour tous les comptes ayant accès à la page.
- **Cause** : les liens « Rapprochement caisse et banque » et « Pointage des tiers » ajoutés à la barre du haut et au menu latéral (170a6c9) n'existaient que dans `apps/accounting/urls.py`. L'accueil compta utilise `hydria.urls_saisie` → `urls_saisie_workflow.py` : NoReverseMatch sur `accounting:rapprochement_caisse`.
- **Correction** : les deux routes ajoutées à `urls_saisie_workflow.py`, mêmes adresses `/comptabilite/...`. Nouveau test `tests_urls_compta.py` : tout lien des menus doit exister dans `hydria.urls_saisie` (à lancer après chaque ajout au menu compta).
- **Fichiers** : `apps/accounting/urls_saisie_workflow.py`, `apps/accounting/tests_urls_compta.py`.
- **Déploiement** : VPS le 2026-12-22 (`.bak-20261222-225445`), rechargement `kill -HUP`.

## 2026-12-22 — Agent et import DiameX (PC) : config_import.ini refusé

- **Page** : aucune (scripts `backend/import_diamex_portable.py` et `backend/diamex_local_agent.py` sur le PC).
- **Symptôme** : « File contains no section headers » au démarrage depuis `backend/`.
- **Cause** : `config_import.ini` enregistré en UTF-8 avec BOM, lu en `utf-8`.
- **Correction** : lecture en `utf-8-sig` (avec ou sans BOM). Trouvé en écrivant `ranger_scans_diamex.py` (voir `IMPORT_DIAMEX_LOCAL.md`).
- **Déploiement** : rien sur le VPS.

## 2026-12-20 — Salaires (paie.hydria.mg, contrats, comptabilité) : visibles par tous les comptes internes

- **Bug** : seul l'accueil de la paie vérifiait le poste. Grilles, fiches, paiements (IRSA, IRI, CNaPS, mutuelle), grilles salariales, exports Excel `grilles_salaire` / `salaires`, routes génériques `/api/create|update|delete/`, salaire de base des contrats et pages compta dédiées aux salaires étaient ouverts à tout compte interne ; en compta, les lignes de salaires n'étaient masquées que sur certaines pages (et pas les comptes IRSA 631…, ni les scans).
- **Règle (décision du 2026-12-20)** : « accès aux salaires » = postes de la paie (`has_paie_home_access`) + responsable opérationnel : `apps/employees/acces_paie.has_acces_salaires`.
- **Correction** : protection posée sur les routes (fin de `apps/employees/urls.py` et `apps/accounting/urls.py`), 403 (JSON pour les API) ; contrats : montant à `null` dans `/api/contrats/`, champ retiré des formulaires (valeur conservée) ; compta : `_can_view_sensitive_diamex_lines` = `has_acces_salaires`, comptes 631… ajoutés, scan d'une ligne de salaire en 404. Un employé n'ouvre plus sa propre fiche. Tests : `apps.employees.tests_acces_paie`.
- **Laissés ouverts** : frais médicaux et de scolarité, simulateur de salaire, exports DiameX temporaires (CSV/Access) et totaux par compte des tableaux de bord.
- **Anomalie signalée** : 4 postes ont 701001 « Recettes Forfaitaires » comme compte salaire.
- **Fichiers** : `apps/employees/acces_paie.py`, `apps/employees/urls.py`, `apps/employees/views.py`, `apps/accounting/views.py`, `apps/accounting/urls.py`, `templates/employees/employees_cascade.html`, `templates/organization/organization_list.html`.
- **Déploiement** : VPS le 2026-12-21 (`.bak-20261221-000229`, HUP) ; contrôle en production : grilles, export Excel, recoupement et transactions de salaires 200 / 403, montant du contrat masqué ; 7 tests OK sur le VPS.

## 2026-12-20 — Analyses d'eau (/inspections/analyses-eau/) : suppressions ouvertes à tous les comptes internes

- **Bug** : `api/delete-all/` (toutes les analyses) et `api/<id>/delete/` ne vérifiaient aucun droit et avaient `csrf_exempt`.
- **Correction** : réservées aux superutilisateurs et comptes staff (403 JSON sinon), jeton CSRF exigé (la page l'envoyait déjà), bouton « Effacer tout » masqué aux autres comptes. Tests : `apps.inspections.tests_suppression_analyses`.
- **Fichiers** : `apps/inspections/views_analyse_eau.py`, `templates/inspections/analyses_eau_list.html`.
- **Déploiement** : VPS le 2026-12-20 (`.bak-20261220-215332`, HUP), commit 08177f4 ; refus 403 vérifié, 513 analyses intactes.

## 2026-12-20 — Analyse de consommation comparative et analyse des pièces de véhicules

- **Page** : /plannings/volumetrique/analyse-consommation-comparatif/ ; /stocks/vehicules/pieces/analyses/ (www et rust.hydria.mg).
- **Bugs** : (1) la page comparative chargeait les photos des points d'eau pour chaque relevé (1,9 à 2,7 Go) ; (2) quantités à partir de 1 000 affichées « 8,428,00 ».
- **Causes** : (1) `select_related` sans `defer` des photos ; (2) `floatformat:2|intcomma` : `intcomma` ne sait pas lire la virgule décimale française.
- **Corrections** : (1) `_sans_photos()` (343 Mo, réponses identiques sur 8 cas) ; (2) `floatformat:"2g"` (espace insécable), pris en charge aussi par le moteur de gabarits Rust.
- **Fichiers** : `apps/planning/views_analyse_consommation.py`, `templates/inventory/vehicules/pieces_analyses.html` ; Rust : `gabarit_django.rs`, `vehicules_pieces_analyses.html`.
- **Déploiement** : VPS le 2026-12-20 (Django `.bak-20261220-213427`, HUP ; site Rust `bin/hydria-web.bak-20261220-213506`). Commits 4fca8f6 (Django) et 25367f5 (Rust).
- **Reste** : d'autres gabarits utilisent encore `floatformat:N|intcomma` avec des décimales (même affichage fautif).

## 2026-12-20 — Widgets et analyse de consommation (/widget/api/analyse-consommation/, /plannings/volumetrique/analyse-consommation/) : mémoire du VPS saturée

- **Symptôme** : workers gunicorn tués (`WORKER TIMEOUT` après 120 s, 235 fois depuis le 2026-12-13), OpenBot tué par le noyau, charge du serveur à 35, 502 possibles sur tout le site.
- **Cause** : les widgets appellent régulièrement `analyse_consommation` ; `select_related` chargeait les photos (base64 en base, jusqu'à 11 Mo par point d'eau) pour chacun des 7 942 relevés de l'année : 1 896 Mo par appel.
- **Correction** : `_sans_photos()` diffère les colonnes `photo`/`photos` dans quatre requêtes (points d'eau, relevés, parcelles, cartes sociales) : 220 Mo, 26 s -> 4 s, réponses identiques (widget et page, 8 cas).
- **Fichier** : `apps/planning/views_analyse_consommation.py`.

## 2026-12-20 — Véhicules (logistique.hydria.mg/stocks/vehicules/…) : cinq défauts trouvés en réécrivant le module en Rust

- **Symptômes** : (1) carnets de bord scannés : la répartition mensuelle affichait au plus 1 scan par mois ; (2) fiche d'un véhicule : durée des affectations terminées affichée « jours », sans nombre ; (3) fiche d'une réparation (page et API de détail) ouverte à tous les comptes ; (4) analyse des pièces ouverte à tous les comptes, toutes bases ; (5) rapport mensuel de carburant : mois en anglais.
- **Causes** : (1) le tri de la liste s'ajoutait au `GROUP BY` ; (2) `widthratio` appliqué au texte de `timeuntil` ; (3) et (4) aucun périmètre ; (5) `strftime('%B')`.
- **Corrections** : (1) `order_by()` avant le regroupement ; (2) `duree_jours`, premier et dernier jour compris ; (3) véhicule limité à `_scoped_vehicules_qs`, 404 sinon ; (4) même règle que la page principale (véhicule, employé ou magasin des bases autorisées), listes de choix limitées aussi ; (5) `MONTH_CHOICES`.
- **Fichiers** : `apps/inventory/views_vehicles.py`, `templates/inventory/vehicules/details.html` ; site Rust : `vehicules_fiches.rs`, `vehicules_carburant.rs`, `vehicule_details.html`.
- **Déploiement** : VPS le 2026-12-20 (Django `.bak-20261220-185339`, gunicorn rechargé par HUP ; site Rust `bin/hydria-web.bak-20261220-185606`). Commits 9bb36a3 (Django) et c6d5e73 (Rust).

## 2026-12-15 — Suivi des congés (/suivi-conges/) : « Payer les congés non pris » toujours en erreur

- **Symptôme** : le bouton renvoyait toujours une erreur 500 (« Cannot resolve keyword 'employe' into field »), rien n'était payé.
- **Cause** : `api_payer_conges_non_pris` cherchait le dernier salaire par `Salaire.objects.filter(employe=...)` alors que `Salaire` n'a pas de champ `employe` (lien : `grille_salaire` -> `contrat` -> `employe`). Derrière, deuxième erreur : la ligne DiameX était créée avec des champs inexistants (`date_mouvement`, `type` au lieu de `date_m`, `type_transaction`), après l'enregistrement du solde (solde modifié sans ligne DiameX).
- **Correction** : filtre `grille_salaire__contrat__employe`, champs `date_m` / `type_transaction`, solde et ligne DiameX dans une même transaction. Vérifié sur la copie (transaction annulée) : 2,5 jours pour un net de 218 000 Ar -> 24 800 Ar (arrondi au supérieur à 100 Ar), solde du mois et ligne `en_attente` créés ; employé sans salaire -> 400.
- **Fichier** : `backend/apps/employees/views_conges.py`. **Déploiement** : à faire avec le lot C du site Rust (non commité).

## 2026-12-14 — Paie gardiens : heures de nuit différentes du canevas ENS

- **Page** : `paie.hydria.mg/employes-cascade/` (grille de salaire, calcul automatique) et fiches de paie gardiens.
- **Symptôme** : RAOUL, novembre 2026 : le canevas ENS compte 28 h de nuit (net 657 900 Ar), la page 49 h (net 668 200 Ar).
- **Cause** : un ajout non commité, déployé sur le VPS, majorait en plus de 30 % les heures 22h-05h effectuées au-delà de 240 h (21 h sur les rotations de 24 h de fin de mois).
- **Correction** : retour à la règle commitée : 7 h de nuit par rotation de nuit un jour ordinaire, aucune pour les rotations étendues. Avec les rotations réelles de RAOUL : 28 h de nuit, 48 h de dimanche, 58 h de remplacement, net 657 900 Ar comme l'Excel. Test `test_raoul_november_2026_rotations_match_ens_canevas`.
- **Incident** : une première correction (14 h par nuit ou rotation étendue, déployée le 2026-12-14 à 00 h 16) donnait 168 h ; annulée quelques minutes après par la sauvegarde `models.py.bak-20261214-001644`.
- **Déploiement** : VPS 2026-12-14 01 h 47 (`models.py.bak-20261214-014744`), RAOUL recalculé sur le serveur : net 657 900 Ar. Non commité.

## 2026-12-13 — Fonctionnalité et grading des ouvrages (refonte du planning, lot 7)
- Pages : liste des ouvrages (statut fonctionnel), tableau de bord structure, grading, demandes de chantier, site Rust (structure, grading).
- Bug : 520 réparations jamais clôturées (dont 182 planifiées depuis 3 à 12 mois) comptaient comme « actives » ; la panne était devinée par mots-clés.
- Correction : réparation/activité active = statut ouvert et début il y a moins de 90 jours ; panne en cours lue dans l'historique des coupures (motif panne technique) ; ouvrage non fonctionnel si tous ses points d'eau sont en panne.

## 2026-12-13 — Affichage des employés : surnom puis nom partout (jamais le prénom)

- **Pages** : listes, calendriers, filtres, sélecteurs et API JSON de listes (planning, congés, récupérations, évaluations, véhicules, stocks, transferts, chantiers, inspections, recoupements compta, saisie guidée, recherche) ; site Rust (plannings, congés, récupérations, fiches, stocks, compta).
- **Symptôme** : employé sans surnom affiché « Prénom Nom » (ou « Nom Prénom »), au lieu du nom ; libellés incohérents d'une page à l'autre.
- **Cause** : `Employe.nom_affichage` retombait sur `nom_complet` (prénom + nom) ; nombreux secours locaux `surnom or prenom`, `COALESCE(surnom, prenom || ' ' || nom)`, `nom_complet` en libellé.
- **Correction** : `nom_affichage` = surnom, sinon nom ; secours locaux remplacés par `nom_affichage` / `COALESCE(NULLIF(surnom, ''), nom)`. `nom_complet` conservé pour les documents officiels (contrats, avenants imprimés, fiches de paie, CNaPS/FMFP, IRSA, mutuelle, fiches indemnité, demandes véhicule PDF, ordres de travail, libellés DiameX) ; recherches sur le prénom et tris inchangés ; champ `detail`/PERS DiameX (surnom ou prénom) inchangé.
- **Déploiement** : non effectué.

## 2026-12-13 — Planning (API simple) : liste des employés toujours en erreur 500

- **Page** : API `employees_api_simple` (`views_simple.py`).
- **Cause** : `@api_view` appliqué trois fois (AssertionError DRF) et code de validation collé utilisant `planning_id` non défini.
- **Correction** : décorateurs en double et lignes collées retirés (79 employés renvoyés sur la copie).
- **Déploiement** : non effectué (refonte du planning, lot 5).

## 2026-12-13 — Planning (API data, mois disponibles) : activités du 1er du mois rangées le mois précédent

- **Page** : `planning_data_api_simple`, `available_months_api_simple`.
- **Cause** : `EXTRACT(YEAR/MONTH)` en UTC (2 lignes manquaient en janvier 2026).
- **Correction** : bornes du mois calculées en Python à minuit Madagascar.
- **Déploiement** : non effectué.

## 2026-12-13 — Fil d'actualité : posts faux ou en erreur

- **Page** : `/feed/` (`feed/signals.py`, `feed/views.py`).
- **Symptômes et causes** : post quotidien « réparations » toujours à 0 (filtre sur des champs inexistants, erreur avalée) ; posts paiement / coupure / remise en eau en erreur (`datetime - date`) ; étape 4 de `sync_feed` en 500 (`designation.nom_designation`, `detail.magasin` inexistants) ; date « Activité prévue » en UTC (la veille à 21 h).
- **Correction** : lectures sur le registre des activités, dates en heure de Madagascar, champs réels.
- **Déploiement** : non effectué.

## 2026-12-13 — Réhabilitations : réparations comptées deux fois

- **Page** : fiche ouvrage / compteurs de `views_rehabilitation.py`.
- **Cause** : lecture de `Reparation` et de son miroir dans `plannings` (1 844 au lieu de 1 621).
- **Correction** : lecture des seules tables métier, dédoublonnée par id.
- **Déploiement** : non effectué.

## 2026-12-13 — Tableau usagers : nombre de réparations à faire faux

- **Page** : `representants_reparations_dashboard` (`usagers/views.py`).
- **Cause** : `.order_by('-date')` faisait entrer la date dans le `GROUP BY` (1 au lieu de 13 pour un ouvrage) ; année et date de signalement en UTC.
- **Correction** : agrégat sur le registre, bornes d'année Madagascar.
- **Déploiement** : non effectué.

## 2026-12-13 — Bot Telegram : planning du jour / de la semaine

- **Fichier** : `hydria_analytics_bot.py`.
- **Cause** : colonne `plannings.activite_uuid_id` inexistante, jour `DATE()` en UTC, prénom affiché.
- **Correction** : requêtes sur `activite_registre`, bornes de jour Madagascar, surnom puis nom.
- **Déploiement** : non effectué.

## 2026-12-13 — Fusion de fiches de poste : tables métier jamais mises à jour

- **Page** : fusion de fiches (`services_fusion_activites.py`) et commande `merge_duplicate_plannings`.
- **Cause** : `.update()` sur `plannings` seulement (pas d'aiguillage) ; composants ajoutés jamais recopiés ; regroupement par jour UTC (3 groupes de doublons manqués) ; dates d'exemples un jour trop tôt.
- **Correction** : écritures et annulation dans les tables métier ; jour de Madagascar.
- **Déploiement** : non effectué.

## 2026-12-13 — Commande nettoyer_plannings_passes : arrêt en cours de route

- **Cause** : validation écrite seulement dans `plannings` ; `ValidationError` de `BonLivraison.clean` sur un bon incohérent arrêtait la commande à moitié.
- **Correction** : validation dans les tables métier ; bons incohérents signalés et ignorés (4 sur la copie).
- **Déploiement** : non effectué.

## 2026-12-13 — Inspections : formulaire d'inspection d'un planning toujours en erreur 500

- **Page** : API `inspection_form_api` (formulaire d'inspection ouvert depuis un planning).
- **Symptôme** : réponse 500 « Erreur lors de la récupération des données » pour tout planning avec ouvrage.
- **Cause** : la réponse lisait des attributs d'ouvrage inexistants (`nom`, `remarque`, `typeouvrage`, `anneerealisation`).
- **Correction** : `nom_ouvrage`, `observation`, `type_ouvrage`, `annee_realisation` ; employé affiché par surnom puis nom. Réécrit au passage sur les tables métier (refonte du planning, lot 4).
- **Fichiers** : `apps/inspections/views.py`, `apps/inspections/activites_inspection.py`.
- **Déploiement** : non effectué (copie `hydria_refonte`).

## 2026-12-13 — Inspections : contrôle GPS/photos des éléments d'un planning en erreur 500

- **Page** : API `check_planning_items_data`.
- **Symptôme** : 500 dès qu'un ouvrage avait un équipement ou un point d'eau.
- **Cause** : test sur `equip.photo` et `pe.photo`, champs inexistants (`photo_reference` / `photos` pour l'équipement, `photos` pour le point d'eau).
- **Correction** : tests sur les vrais champs. Reste à corriger, hors refonte : `check_item_data` et l'envoi de photo d'un élément (`item.photo`, même erreur).
- **Fichiers** : `apps/inspections/views.py`.
- **Déploiement** : non effectué.

## 2026-12-13 — Inspections : « Créer une tâche » depuis un résultat de contrôle inutilisable

- **Page** : action `creer_tache` des résultats de contrôle (API inspections).
- **Symptôme** : erreur systématique.
- **Cause** : `PlanningFromInspectionSerializer` visait des champs de `Planning` inexistants (`ouvrageid`, `employeid`, `activiteid`, `origine_resultat`).
- **Correction** : serializer supprimé ; la tâche est créée dans la table métier de la fiche liée à l'activité choisie, avec le repère `resultat:<id>` dans la remarque (lu par l'historique de l'ouvrage).
- **Fichiers** : `apps/inspections/views.py`, `apps/inspections/serializers.py`.
- **Déploiement** : non effectué.

## 2026-12-11 — Indemnités : impression de la facture d'indemnité hors zone toujours en erreur

- **Page** : impression de la facture d'indemnité hors zone (`views_indemnites.py`).
- **Symptôme** : l'impression plantait à chaque appel.
- **Correction** : réécrite sur les tables métier pendant le lot 4 de la refonte du planning (liste activité / participants).
- **Fichiers** : `apps/planning/views_indemnites.py`.
- **Déploiement** : non effectué (copie `hydria_refonte`).

## 2026-12-11 — Fiche ouvrage : page des réparations non terminées en erreur

- **Page** : réparations non terminées d'un ouvrage (fiche ouvrage, `core/views_ouvrage_interventions.py`).
- **Symptôme** : la page plantait.
- **Correction** : lecture des activités non terminées des tables métier rattachées à l'ouvrage ; identifiant inconnu -> 404 au lieu de 500.
- **Fichiers** : `apps/core/views_ouvrage_interventions.py`.
- **Déploiement** : non effectué.

## 2026-12-11 — Refonte lot 4 : mois, années et jours comptés en UTC ; prénom affiché

- **Pages** : statistiques de la fiche ouvrage, grading, indemnités, photos, avances RBF.
- **Symptôme** : une activité du 1er du mois à minuit (heure de Madagascar) était comptée dans le mois précédent ; certains noms affichaient le prénom.
- **Cause** : filtres SQL `date__year` / `date__month` (UTC) ; libellé `prenom nom`.
- **Correction** : bornes calculées en heure de Madagascar (`bornes_jour`), affichage surnom puis nom ; identifiant mal formé -> 404 JSON au lieu de 500.
- **Fichiers** : `apps/core/views_ouvrage_interventions.py`, `apps/planning/grading.py`, `apps/planning/views_indemnites.py`, `apps/organization/views_photos_planning.py`, `apps/core/rbf_avance.py`.
- **Déploiement** : non effectué.

## 2026-12-12 — Fiches de paie mensuelles : contrat actif avec date de fin future déclaré sans grille

- **Page** : `/fiches-paie-mensuelles/` (API `/api/salaires-mensuels/`).
- **Symptôme** : Sedera avait un contrat en cours et une grille de salaire, mais apparaissait « Sans grille ».
- **Cause** : la recherche de contrats retenait uniquement `fin_contrat IS NULL`. Un contrat à durée déterminée dont la fin est future est actif, mais était écarté.
- **Correction** : déterminer les contrats couvrant le mois sélectionné (`debut_contrat <= fin_mois` et `fin_contrat` vide ou `>= debut_mois`), puis choisir la grille la plus récente parmi ces contrats. Le chargement des grilles du modal utilise le même périmètre.
- **Fichiers** : `apps/employees/views.py`, tests `apps.employees.tests.FichesPaieMensuellesGrillesTests`.
- **Vérification** : 3 tests ciblés OK avec `--keepdb` ; `manage.py` signale aussi aucun problème système.
- **Déploiement** : non effectué.

## 2026-12-12 — Demande de fonds (DDF) : le reste du mois gonflait la demande du mois précédent

- **Page** : `/comptabilite/demandes-fonds/ddf/<id>/` (colonne « Mois dernier », dépenses prévues) et export Excel.
- **Symptôme** : le « reste du mois en cours » saisi dans la demande de janvier s'ajoutait aussi aux dépenses prévues de la demande de décembre.
- **Cause** : `PrevisionManuelleDiame` n'était distinguée que par son mois, commun aux deux usages.
- **Correction** : champ `usage` (reste / prevu), déduit du mois choisi à la saisie ; filtres du calcul, de la page et des formules Excel (colonne « Usage »). La migration répartit l'existant selon les dates de création des demandes.
- **Fichiers** : `models_ddf.py`, `ddf_calcul.py`, `views_ddf.py`, `ddf_export.py`, `tests_ddf.py`, migration `accounting/0048`.
- **Déploiement** : VPS 2026-12-12 (migration 0048 appliquée, .bak-20261212-173521), non commité.


## 2026-12-12 — Paiements forfaitaires : bilan annuel, points à dérogation classés incomplets

- **Pages** : `/dashboard/paiements-forfaitaires/` et `/comptabilite/dashboard-paiements-forfaitaire/` (section « Paiement annuel par point d'eau »).
- **Symptôme** : des points d'eau à dérogation de tarif, entièrement payés, apparaissaient « Incomplet ».
- **Cause** : le dû était calculé avec le tarif du point (tarif plein x pourcentage). Dérogation saisie à 66,67 % au lieu de 66,6667 % -> tarif 50 002 Ar pour des factures à 50 000 Ar (reste fictif de 8 Ar) ; tarif changé en cours d'année (factures à 50 000 puis 75 000) -> dû compté 4 x 75 000.
- **Correction** : chaque tranche due est comptée au prix unitaire de sa facture (ordre des dates de facture) ; le tarif du point ne sert que pour les tranches pas encore facturées. Points incomplets sur tout le périmètre 2026 : 28 -> 17.
- **Fichiers** : `apps/accounting/forfaitaire_bilan_annuel.py`, `tests_forfaitaire_bilan_annuel.py`, `templates/accounting/_bilan_annuel_forfaitaire.html`.
- **Déploiement** : VPS 2026-12-12 (.bak-20261212-062534), non commité.

## 2026-12-11 — Refonte planning lot 3 (réparations, livraisons, inventaire) : bugs corrigés en passant

- **Inventaire > stock (pièces en attente)** : 500 pour un utilisateur à périmètre (filtre `employe__` sur PlanningDetail) et `select_related('magasin_achat')` sur un champ inexistant. Correction : périmètre par `activite__employe__base`, colonne « magasin » = fournisseur, `quantity` au lieu de `quantite`.
- **Analyse des pièces par commune / district** : `pd.quantite` n'existe pas (AttributeError, 500). Correction : `pd.quantity`.
- **Livraisons, bons PDF, tickets, relances, évaluations, statistiques réparations, FicheStock à la livraison** : « aujourd'hui » et les jours lus en UTC (décalage avant 3 h). Correction : jour Madagascar.
- **Récap forfaitaire des livraisons** : tri mêlant `date` et `datetime` (TypeError). Correction : tri sur le jour.
- **Suivi des réparations** : le résumé par commune comptait aussi les missions suivantes ; statistiques/grading faisaient une requête par ouvrage (regroupées). Une modification échouée après l'enregistrement laissait une écriture à moitié faite (transaction désormais) ; absence de l'employé (23P01) = erreur JSON 409.

## 2026-12-11 — Caissière, frais de déplacement, prévisions, demandes de fonds : dates lues en UTC

- **Pages** : caissière (retours de tickets, détails en attente), retour des frais de déplacement (contrôle des trajets), prévisions budgétaires (avances, bons de livraison), demande de fonds (avances du planning), transactions temporaires.
- **Bug** : la date de l'activité était lue en UTC (`planning.date.strftime(...)`, `planning.date.month`) ; une activité à minuit heure de Madagascar (21 h UTC la veille) s'affichait la veille et, le 1er du mois, partait dans le mois précédent. Dans les prévisions, le filtre par base `planning__organisation__bases` n'existait pas (erreur dès qu'une base était choisie).
- **Correction** (refonte du planning, lot 2) : lecture par le registre des activités (`PlanningDetail.activite`, `BonLivraison.activite`) et sa propriété `jour` (date de Madagascar) ; filtre par base sur `activite__employe__base`.

## 2026-12-10 — RH : trois bugs corrigés en réécrivant les pages sur les tables métier (refonte du planning, lot 1)

- **Pages concernées** : récupérations (dates récupérables), suivi matriciel des congés (grille et détail d'une case).
- **Symptômes et causes** :
  - dates récupérables (`api/recuperations/<id>/dates-recuperables/`) : le jour d'un planning était lu en UTC (`planning.date.date()`). Minuit à Madagascar = 21 h UTC la veille : un dimanche travaillé était vu comme un samedi et n'était jamais proposé ;
  - détail d'une case du matriciel (`api/details-planning/...`) : lecture de `planning.remarques`, un attribut qui n'existe pas, donc une erreur 500 à chaque clic ; et une seconde activité le même jour donnait aussi une erreur (`get` sur plusieurs lignes) ;
  - grille du matriciel : la fin de période était le dernier jour à 0 h, donc une activité du dernier jour qui ne commençait pas à minuit était absente.
- **Correction** : lecture par `apps/planning/services_lecture.py` (jour à Madagascar, jours inclus en entier, première activité du jour, absence d'abord) ; champ `remarque`.
- **Fichiers** : `apps/employees/views_recuperations.py`, `apps/employees/views_conges_matriciel.py` ; tests `apps/employees/tests_refonte_lot1.py`.
- **État** : copie `hydria_refonte` seulement, non commité, non déployé.

## 2026-12-10 — Planning : quatre bugs relevés pendant la refonte (phase 7a)

- **Pages concernées** : suivi des réparations (suppression d'une réparation, une ou plusieurs), calendrier du planning (glisser-déposer d'un planning vers une autre date), annulation d'un repos ou d'un jour férié, frais médicaux avec repos médical, validation d'une récupération.
- **Symptômes et causes** :
  - suppression d'une réparation : le SQL visait la table `historiquereparations`, qui n'existe pas (la vraie s'appelle `historique_reparations`). Ça ne se voyait pas tant qu'aucune ligne de `reparations` n'était liée au planning ; après la migration de la refonte, chaque suppression aurait échoué ;
  - glisser-déposer dans le calendrier (`api/update-date/`) : `UPDATE plannings SET ... updatedat` sur une colonne qui n'existe pas (`updated_at`), donc une erreur 500 à chaque appel ;
  - annulation d'un repos (`api/<id>/annuler-repos-ferie/`) : le jour était lu en UTC (`planning.date.date()`). Minuit à Madagascar tombe à 21 h UTC la veille, donc le dimanche devenait samedi et aucune récupération n'était créée ;
  - repos médical (frais médicaux) : plannings écrits avec une date sans fuseau ; signal des récupérations : une activité passée là où une fiche de poste était attendue.
- **Correction** : nom de table corrigé, et les bons et pièces sont supprimés avant l'activité ; colonne `updated_at` ; jour calculé en heure de Madagascar ; écriture par `apps/planning/services_absences.py`. Fichiers : `apps/planning/views_reparations_apis.py`, `apps/planning/views_simple.py`, `apps/planning/views_annulation_repos.py`, `apps/employees/views_famille.py`, `apps/employees/signals_recuperations.py`. Tests : `tests_aiguillage_reparations`, `tests_annulation_repos_refonte`, `tests_absences_ecrivains`.
- **Déployé** : non. Ces corrections font partie de la refonte du planning, qui n'est appliquée que sur la copie locale `hydria_refonte`.

## 2026-12-10 — App Terrain RS, encaissement volumétrique : libellé DiameXTemporaire sans IDXls, financement vide

- **Page concernée** : écran Encaissement du workflow volumétrique de l'app Hydria Terrain RS (API `/facturation/api/mobile/volume/operation/`, action `collect`), ligne créée dans `/comptabilite/temporaire/`.
- **Symptôme** : la ligne créée avait le libellé `Paiement au volume <Ouvrage> 01/MM/AAAA`, sans les IDXls des points d'eau entre parenthèses, et le champ Financement restait vide. Les factures n'étaient pas triées par IDXls, ce qui compliquait le repérage.
- **Cause** : l'action `collect` mobile n'avait pas repris les règles de l'encaissement du site (`views_encaissement.py`) : suffixe `(IDXls;…)` et `fin='RL Activités'`.
- **Correction** : libellé `Paiement au volume <Ouvrage> 01/MM/AAAA (IDXls1;IDXls2…)` (au plus 5 IDXls, sinon `(N relevés)`), `fin='RL Activités'`. Fichier : `apps/billing/views_mobile_volume.py` ; tests `apps.billing.tests_mobile_volume` (18 OK). App : liste d'encaissement triée par IDXls croissant (`hydria-core/src/volume.rs`, `sort_by_idxls`).
- **Déployé** : oui, VPS 2026-12-10 (`views_mobile_volume.py.bak-20261210-144358`, 18 tests OK sur le VPS) ; tri dans l'APK Terrain RS 3.0.21 publiée le 2026-12-10.

## 2026-12-09 — Achats (logistique) : « Unexpected token '<' » sur Réceptionner et Modifier

- **Page concernée** : liste des achats sur `https://logistique.hydria.mg/achats/` (boutons Réceptionner, Modifier, et aussi Supprimer, Créer, Importer, comptes par magasin).
- **Symptôme** : « Erreur: Unexpected token '<', "<!doctype "... is not valid json ».
- **Cause** : le JS du gabarit appelait des chemins en dur `/stocks/achats/...`. Sur le sous-domaine logistique, l'inventaire est monté à la racine (`/achats/...`) : ces appels recevaient une page 404 HTML. Pas d'exception côté serveur.
- **Correction** : préfixe calculé par `{% url 'inventory:purchases' %}` (constante JS `ACHATS_URL`), valable sur les deux sites ; les 9 appels l'utilisent. Fichier : `templates/inventory/purchases_list.html`. Même correction ensuite pour les 10 autres gabarits d'inventaire (constante `STOCKS_ROOT` = `{% url 'inventory:dashboard' %}`, 63 appels : fiches de stock, transferts, commandes, demandes de devis, synthèse, grand livre des articles, véhicules, récap carburant) ; test `apps.inventory.tests_assistant_logistique`.
- **Déployé** : oui, VPS 2026-12-09 (`.bak-20261209-071816` pour les achats, `.bak-20261209-074235` pour les autres), rendu vérifié sur logistique (`/achats/`, `STOCKS_ROOT = /`).

## 2026-12-08 — Encaissement des factures : choix de l'agent de recouvrement pour le journal 00PERS

- **Page concernée** : encaissement des factures au volume (`/facturation/encaissement/`, API `encaissement/api/valider/`).
- **Symptôme** : au journal 00PERS, aucun champ ne permettait de choisir le compte de tiers. Le PERS prenait toujours le surnom de l'utilisateur connecté, sans que ce soit affiché. La page de l'encaissement forfaitaire, elle, proposait déjà ce choix.
- **Correction** : ajout d'un sélecteur « Compte de tiers (PERS) », visible seulement pour le journal 00PERS. Il liste les agents de recouvrement actifs (`date_debauchage__actif=True`) de l'organisation de l'utilisateur, au surnom, et présélectionne l'utilisateur s'il fait partie de la liste. Le choix est obligatoire, et le serveur le vérifie (erreur 400 si l'agent est absent, parti ou sur un autre poste). Fichiers : `apps/billing/views_encaissement.py` (`_tiers_recouvrement_accessibles`), `templates/billing/encaissement_factures.html` ; tests `apps.billing.tests_encaissement_libelle` (4 OK).
- **Déployé** : oui, VPS 2026-12-08 (`.bak-20261208-181615`).

## 2026-12-08 — Paiements au volume : écart faux dans le détail d'un ouvrage (libellé à plusieurs segments)

- **Page concernée** : tableau de bord des paiements au volume (`/comptabilite/dashboard-paiements-volume/`), fenêtre de détail des relevés d'un ouvrage pour un mois (API `recoupement/releves/api/details-3e/`).
- **Symptôme** : Vohilengo AEPG, juillet 2026 : le tableau affichait 2 662 000 Ar DiameX, la fenêtre de détail 4 108 000 Ar pour le même relevé à 2 670 900 Ar.
- **Cause** : une écriture DiameX déjà pointée sur un relevé du mois était comptée pour son montant entier, sans découper le libellé `Paiement au volume Vohilengo AEPG 01/08/2026 1446000;01/07/2026 11700` : 1 457 700 Ar au lieu de la part de juillet (11 700 Ar).
- **Correction** : le libellé est découpé (`diviser_paiement_volume_multi`) avant le test du pointage ; une écriture pointée ne compte que les segments de l'ouvrage et du mois (montant entier seulement si aucun segment ne correspond). Fichier : `apps/accounting/views.py` (`api_details_recoupement_3e`) ; test `apps.accounting.tests_api_details_recoupement`.
- **Déployé** : oui, VPS 2026-12-08 (`.bak-20261208-134034`).

## 2026-12-07 — Géographie : fiche commune en erreur 500, compteurs de villages et de points d'eau faux

- **Pages concernées** : fiche commune (`/geography/communes/<id>/`), listes et fiches des régions et districts (`/geography/regions/`, `/geography/regions/<id>/`, `/geography/districts/`), liste des parcelles (`/geography/parcelles/`).
- **Symptôme** : la fiche commune renvoyait une erreur 500 à chaque ouverture ; la colonne « Villages » des régions et districts affichait « + + + + » au lieu d'un nombre ; la colonne « Points d'eau » des parcelles valait toujours 0.
- **Cause** : `commune.villages` n'existe pas sur `geography.Commune` (les villages sont rattachés aux fokontany ; le nom `villages` est celui de l'ancien modèle `core.Commune`) ; dans les gabarits, l'erreur était silencieuse (compteurs vides). `parcelle.pointeaus` n'existe pas non plus (relation `pointeau_set`).
- **Correction** : compteurs par agrégats SQL (`Count('districts__communes__fokontanys__villages')`, `Count('communes__fokontanys__villages')`, `Count('pointeau')`) ; villages de la commune lus via ses fokontany, avec leur nombre de parcelles. Fichiers : `apps/geography/views.py`, `templates/geography/{region_list,region_detail,district_list,commune_detail,parcelle_list}.html`.
- **Vérification** : rendu réel des 9 pages de consultation sur la base jetable (toutes en 200) ; compteurs de villages par région identiques au SQL.
- **Déployé** : oui, VPS 2026-12-07 (`.bak-20261207-114611`).

## 2026-12-07 — Encaissements : nom de l'agent (PERS) au surnom, comme dans DiameX

- **Pages concernées** : encaissement Terrain (`collect`, `views_mobile_volume.py`), encaissement des factures à la caisse (`views_encaissement.py`), encaissement des cartes sociales (`views_cartes_sociales.py`).
- **Symptôme** : les lignes temporaires DiameX au journal 00PERS portaient le nom de famille de l'agent (RAKOTOVELOMANANA, VOLAHAINGO…) alors que DiameX tient le compte tiers 00PERS au surnom (HASINA, FRIDA, SANDRO…) : les encaissements ne se retrouvaient pas sous le bon agent, face à ses « Retour X » saisis par la caissière.
- **Correction** : PERS = `surnom`, ou `nom` si l'employé n'a pas de surnom (comme l'encaissement forfaitaire et la page des temporaires). Reprise le 2026-12-07 à la demande de l'utilisateur : les 22 lignes 707401 / 00PERS encore « en attente » passées au surnom (RAKOTOVELOMANANA → HASINA 14, RAZAFINTSALAMA → HERIZO 4, VOLAHAINGO → FRIDA 3, SANGA → ANNIE 1 ; ids 156, 157, 245, 271, 478, 491, 530, 608, 610-613, 621, 677, 685, 688-692, 777, 811). Lignes déjà exportées non modifiées.
- **Vérification** : `tests_mobile_volume`, `tests_encaissement_libelle` (17 tests OK).
- **Déployé** : oui, VPS 2026-12-07 (`.bak-20261207-053149`).

## 2026-12-04 — Suivi des plaintes : import des plaintes et points de vigilance

- **Page concernée** : suivi des plaintes et réhabilitations (`/organisations/rehabilitations/`).
- **Besoin** : importer les onglets « Plaintes » et « Points de vigilance » de `Plaintes.xlsx`, signaler les dates de plainte manquantes, convertir les plaintes sélectionnées en vigilances et regrouper le tableau par ouvrage.
- **Correction** : import idempotent des deux onglets ; plaintes sans date marquées « À régulariser » ; conversion atomique des plaintes sélectionnées avec suppression après création des vigilances ; regroupement par ouvrage par défaut ; statistique du nombre d’ouvrages concernés ajoutée.
- **Import local** : 16 plaintes mises à jour et 14 vigilances créées depuis `C:\Users\Dir Soakoja\Documents\Plaintes.xlsx`. Quatre libellés d’ouvrage restent non rattachés (« Ambodivohitra », « Fotsialanana », « Tanambazaha », « Ambodigavo ») et doivent être rapprochés manuellement.
- **Vérification** : simulation d’import, import réel local, `manage.py check` et 25 tests ciblés réussis.
- **Déployé** : non.

## 2026-12-03 — Suivi des plaintes : recherche d'ouvrage dans les formulaires modaux

- **Page concernée** : suivi des plaintes et réhabilitations (`/organisations/rehabilitations/`).
- **Besoin** : remplacer la longue liste d'ouvrages dans la création et la modification par une recherche avec suggestions.
- **Correction** : champ de recherche avec sélection obligatoire d'un résultat, données limitées par la portée régionale du formulaire. Le changement d'ouvrage recharge également les points d'eau et équipements associés ; les anciennes cibles sont effacées avant le chargement.
- **Vérification** : tests ciblés sur les modals, les cibles d'ouvrage et le cloisonnement régional ; vérification Django et JavaScript.
- **Déployé** : non.

## 2026-12-03 — Suivi des plaintes : erreur JavaScript après rejet du formulaire modal

- **Page concernée** : suivi des plaintes et réhabilitations (`/organisations/rehabilitations/`).
- **Symptôme** : une soumission invalide renvoie HTTP 400, puis l'injection du formulaire de validation rejoue ses scripts et peut provoquer une erreur `SyntaxError` dans le navigateur.
- **Correction** : les scripts du fragment ne sont rejoués qu'au chargement initial. Après un rejet de validation, le formulaire est remplacé sans exécuter de nouveau les scripts ; les erreurs de champs restent affichées et le formulaire peut être soumis à nouveau.
- **Vérification** : tests ciblés d'enregistrement modal valide et de retour des erreurs de validation.
- **Déployé** : non.

## 2026-12-03 — Suivi des plaintes : filtres géographiques limités aux ouvrages concernés

- **Page concernée** : suivi des plaintes et réhabilitations (`/organisations/rehabilitations/`).
- **Symptôme** : les filtres proposaient des régions, districts et communes sans ouvrage lié aux dossiers affichés.
- **Correction** : options géographiques calculées depuis les ouvrages des dossiers qui correspondent aux filtres actifs et aux permissions. Les communes provenant uniquement d'un libellé texte ne sont pas proposées, mais restent filtrables si leur nom est transmis manuellement.
- **Vérification** : 14 tests ciblés réussis, `manage.py check` et compilation Python sans erreur.
- **Déployé** : non.

## 2026-12-03 — Suivi des plaintes : dates de diagnostic et de traitement fusionnées à l'affichage

- **Page concernée** : suivi des plaintes et réhabilitations (`/organisations/rehabilitations/`), vues tableau, calendrier et grille calendrier.
- **Symptôme** : les dates de traitement et de diagnostic technique apparaissaient séparément, et le calendrier ne se basait pas toujours sur la même date que le tableau.
- **Correction** : affichage d'une seule « Date de traitement », prioritaire si elle est renseignée, sinon reprise de la date de diagnostic technique. Les trois vues calendrier utilisent cette date unifiée ; une modification depuis le calendrier renseigne la date de traitement.
- **Vérification** : 14 tests ciblés réussis et `manage.py check` sans erreur.
- **Déployé** : non.

## 2026-12-03 — Suivi des plaintes : filtre Inter Aide absent pour les bases régionales

- **Page concernée** : suivi des plaintes et réhabilitations (`/organisations/rehabilitations/`).
- **Symptôme** : les employés Inter Aide basés à Fénérive voyaient aussi les autres types d'intervention malgré le filtre par défaut attendu.
- **Cause** : le choix du type Inter Aide était dans une branche `elif`, mutuellement exclusive avec le cloisonnement régional.
- **Correction** : appliquer indépendamment le filtre régional et le type d'intervention par défaut, tout en conservant le type explicitement sélectionné par l'utilisateur. Fichier : `apps/organization/views_rehabilitation.py`.
- **Vérification** : le test du filtre Inter Aide et les 13 autres tests ciblés passent.
- **Déployé** : non.

## 2026-12-02 — Encaissement volumétrique : libellé daté du jour d'encaissement, pointage DiameX perturbé

- **Page concernée** : encaissement des factures au volume (`/facturation/encaissement/`, API `encaissement/api/valider/`) et encaissement mobile ; lignes de `/comptabilite/temporaire/`.
- **Symptôme** : le libellé de la ligne temporaire portait la date d'encaissement (`Paiement au volume Ouvrage 02/01/2027 (7)`), donc le mois lu par les extracteurs, le rapprochement et le pointage était celui de l'encaissement et non celui de la facture ; les colonnes Détail et Info étaient remplies.
- **Correction** : libellé en `Paiement au volume <Ouvrage> 01/MM/AAAA (<IDXls>)` avec MM/AAAA = mois de la facture (mobile : même forme, la date `MM/AAAA` seule n'était pas lue) ; `detail` et `info` laissés vides ; `date_rec` garde la date d'encaissement. Le pointage vers Access (`pointage_export`) lit désormais les IDXls dans le suffixe du libellé quand Détail est vide. Fichiers : `apps/billing/views_encaissement.py`, `apps/billing/views_mobile_volume.py`, `apps/accounting/pointage_export.py` ; tests `apps/billing/tests_encaissement_libelle.py`, `apps/accounting/tests_pointage_export.py`.
- **Déployé** : non (lignes déjà créées avec l'ancien format non modifiées).

## 2026-12-02 — Paiements volume : tuile « Recouvrement par commune » : « Unexpected token '<' ... is not valid JSON »

- **Page concernée** : `/comptabilite/dashboard-paiements-volume/` (API `/comptabilite/dashboard-paiements-volume/api/communes/`).
- **Symptôme** : la tuile affiche `SyntaxError: Unexpected token '<', "<html>..." is not valid JSON` : la réponse est la page d'erreur HTML de nginx, pas du JSON.
- **Cause** : `journalctl -u gunicorn` montre des `oom-kill` aujourd'hui (11:44, 11:59, 12:39 CET) ; la requête de l'API n'apparaît pas dans le journal d'accès (worker tué avant de répondre). `api_paiements_volume_communes_summary` charge tous les relevés avec `select_related` sur `point_eau` et toute la chaîne géographique **sans différer les photos** stockées en base (voir `photos-inline-en-base-oom`).
- **Correction** : `_sans_photos(releves_qs, prefix='point_eau__')` (`apps/accounting/views_dashboard_recettes.py`) appliqué à la requête. Fichier : `apps/accounting/views.py`.
- **Déployé** : voir état ci-dessous.

## 2026-12-01 — Paiements volume : 2e versement d'une facture payée en plusieurs fois resté « non pointé »

- **Page concernée** : `/comptabilite/dashboard-paiements-volume/` (et le même calcul dans `/plannings/volumetrique/` matriciel, détails, global, et la version imprimable).
- **Symptôme** : facture pointée sur deux écritures DiameX 707401 (bouton « Payé en plusieurs fois ») : le relevé apparaît payé, mais l'une des deux lignes DiameX reste comptée en « non pointé en relevé ».
- **Cause** : les tableaux ne regardaient que le couple `Releve.numeroDiameX/baseDiameX`, qui ne porte que l'écriture principale ; les écritures secondaires enregistrées dans `PointageReleveLigne` étaient ignorées.
- **Correction** : `ecritures_pointees_par_releve()` (une requête) ajoute toutes les écritures du relevé aux couples pointés du mois. Fichiers : `apps/billing/models_pointage_ligne.py`, `apps/accounting/views.py` (`dashboard_paiements_volume`), `apps/accounting/volume_recovery.py`, `apps/planning/views_volumetrique_global.py` ; tests `apps/accounting/tests_pointage_multi_recouvrement.py`.
- **Déployé** : VPS le 2026-12-01, sauvegardes `.bak-20261201-144417`, tests passés sur le VPS, gunicorn rechargé par `kill -HUP`.

## 2026-12-01 — Vérification avec ouvrage : 502 Bad Gateway (gunicorn tué faute de mémoire)

- **Page concernée** : `https://compta.hydria.mg/comptabilite/verification-avec-ouvrage/` (API `/comptabilite/verification-ouvrage/api/` et version imprimable).
- **Symptôme** : 502 Bad Gateway ; `journalctl -u gunicorn` : 4 `oom-kill` dans la matinée (worker à 1,9 Go, pic 3,0 Go), dont un à 14:05 (UTC+3).
- **Cause** : `api_verification_list` analyse toutes les lignes (5 493 pour les comptes avec ouvrage) à chaque appel, quel que soit le filtre, avec une requête `Compte` par ligne et, dans les extracteurs, plusieurs requêtes `Ouvrage`/`PointEau` par ligne (lignes complètes, photos comprises) : plus de 20 000 requêtes, 58 s et 350 Mo par appel ; quelques appels de ce type, ajoutés aux autres pages lourdes, suffisent à épuiser la mémoire du VPS (3,6 Go, swap plein).
- **Correction** : boucle d'analyse sous `resolution_memoire()` (ouvrages, alias et points d'eau chargés une fois, sans photos) et cache des comptes par code ; `numeroteleph` ajouté aux champs de l'index en mémoire (affiché par la page). Fichiers : `apps/accounting/views_verification_ouvrages.py`, `apps/accounting/resolution_memoire.py`.
- **Vérifié sur le VPS** (script à part, données réelles) : JSON identique à l'ancienne version (filtres « non conformes » et « tous ») ; 9,4 s au premier appel, 3,9 s ensuite (contre 58 s) ; 178 Mo au maximum (contre 350 Mo).
- **Déployé** : VPS le 2026-12-01, sauvegardes `.bak-20261201-141541`, gunicorn rechargé par `kill -HUP`.

## 2026-11-30 — Analyse par point d'eau : 502 Gateway Time-out (gunicorn tué faute de mémoire)

- **Page concernée** : `https://analyses.hydria.mg/plannings/volumetrique/analyse-par-point-eau/` (et, par ricochet, toute page servie par le worker tué au même moment, dont `/comptabilite/analyse-couts-communes/`).
- **Symptôme** : 502 / Gateway Time-out ; `gunicorn-error.log` : `SIGKILL! Perhaps out of memory?` (21:15 UTC+1), `dmesg` : worker gunicorn à 1,3-2,3 Go.
- **Cause** : `analyser_points_eau_globaux` parcourait les points d'eau avec `select_related` sur toute la chaîne géographique, puis les relevés avec `select_related('point_eau')` : les photos base64 de `PointEau`, `Ouvrage` et de la chaîne géo étaient chargées pour chaque point et chaque relevé. Mesuré sur le VPS : 2 176 Mo, 11 s.
- **Correction** : `defer` des photos (`_PHOTOS_GEO`, `photos`, `ouvrage__photo`, `point_eau__photos`) sur les requêtes de la vue. Rendu identique en local (même taille, même nombre de requêtes). Fichier : `apps/planning/views_analyse_par_point_eau.py`.
- **Vérifié sur le VPS** : 184 Mo, 3,8 s. L'analyse coûts par commune seule tient en ~300 Mo / 17 s (pas en cause).
- **Déployé** : VPS le 2026-11-30, sauvegarde `.bak-20261130-232517`, gunicorn rechargé par `kill -HUP`.

## 2026-11-30 — Tableau points d'eau : 502 Gateway Time-out (gunicorn tué faute de mémoire)

- **Page concernée** : `https://analyses.hydria.mg/plannings/volumetrique/tableau-points-eau/`.
- **Symptôme** : 502 / Gateway Time-out ; `journalctl -u gunicorn` : `oom-kill` à 19:25 et 20:55 (pic 3,0 Go).
- **Cause** : la vue chargeait tous les points d'eau avec `select_related` jusqu'à la région, donc les photos base64 de `PointEau` et de toute la chaîne géographique (même piège que les recettes globales), puis 2 à 3 requêtes de relevés par point d'eau (N+1).
- **Correction** : `.only()` sur les seuls champs affichés (idxls, abonné, ouvrage, type), relevés de l'année chargés en une requête `values_list` et date du dernier relevé antérieur par un `Max` groupé ; `calculer_stats_point_eau` remplacée par `calculer_stats_releves`. HTML identique à l'ancienne version (vérifié en local sur 2024 et 2025) ; 12 à 18 requêtes SQL. Fichier : `apps/planning/views_tableau_points_eau.py`.
- **Vérifié sur le VPS** : 200 en 2,7 s, 260 Mo au maximum.
- **Déployé** : VPS le 2026-11-30, sauvegarde `.bak-20261130-225920`, gunicorn rechargé par `kill -HUP`.

## 2026-11-30 — Recettes globales : prévu forfaitaire et volume différents des pages de détail

- **Page concernée** : `https://analyses.hydria.mg/comptabilite/dashboard-recettes-globales/` comparée à `/comptabilite/dashboard-paiements-forfaitaire/` et `/comptabilite/dashboard-paiements-volume/`.
- **Symptôme** : district de Vavatenina, 2026 : 69 125 000 Ar à collecter en forfaitaire dans la synthèse contre 54 350 000 Ar sur la page forfaitaire ; le prévu volume ne correspondait pas non plus.
- **Cause** : forfaitaire : la synthèse prenait comme prévu le montant théorique (tarif × trimestres − décotes, le T4 compté entier dès octobre), soit 69 125 000 Ar = le « total à collecter » annuel de la page, alors que la page compare les factures émises (tuile « Mois passés » = 54 350 000 Ar). Volume : exclusion des relevés pendant une période de coupure, alors que la page volume retire les factures non pointées des points actuellement coupés (44 139 000 contre 43 952 100 Ar).
- **Correction** : prévu forfaitaire de la synthèse = factures `PaiementForfaitaire` de la période (paramètre `prevu_factures=True`, le théorique passe en montant secondaire ; `views_rapports` inchangé). Périmètre aussi aligné : `_get_scoped_forfaitaire_ouvrage_ids` (modalités forfaitaire/mixte), `_forfait_points_queryset` + `_apply_forfaitaire_point_eau_geo_filters`, carte des modalités forfaitaires ; volume : `_is_releve_non_recouvrable` et `_get_responsable_scoped_ouvrage_ids` (paramètre `user`, passé aussi par `apps/core/views_rapports.py`). Test : `apps.accounting.tests_dashboard_recettes_periode`.
- **Vérifié sur le VPS** (Vavatenina 2026) : janvier-octobre 54 350 000 / 43 952 100 Ar ; janvier-novembre 61 450 000 / 48 390 000 Ar = mois passés + mois en cours des pages de détail.
- **Déployé** : VPS le 2026-11-30, sauvegardes `.bak-20261130-162507`, gunicorn rechargé par `kill -HUP`.

## 2026-11-30 — Organisations (cascade compte) : cases véhicule / analyse ouvrage / recoupement remises à Non

- **Page concernée** : `https://www.hydria.mg/organisations/`, modification d'un compte dans la cascade.
- **Symptôme** : après toute modification d'un compte depuis cette page, « À recouper Hydria/Diamex », « Compte véhicule » et « Compte à répartir sur un ouvrage » repassaient à Non.
- **Cause** : ces champs sont dans `CompteForm` mais pas dans le formulaire de la page ; absents du POST, Django les enregistrait à False. En plus, les `print()` avec emojis de la branche compte de `api_update` faisaient échouer la sauvegarde sous la console Windows (cp1252).
- **Correction** : `api_update` conserve ces trois cases (et `niveau_depense`) quand elles sont absentes du POST ; `print()` de débogage supprimés. Livré avec le nouveau champ `Compte.niveau_depense` (migration `organization/0044`, commande `peupler_niveau_depense`). Tests : `apps.organization.tests_compte_niveau_depense`.
- **Déployé** : VPS le 2026-11-30, sauvegardes `.bak-20261130-175541`, migration 0044 appliquée, 105 comptes pré-classés, gunicorn rechargé par `kill -HUP`.

## 2026-11-30 — Recettes globales : reste à collecter forfaitaire à 0 Ar

- **Page concernée** : `https://analyses.hydria.mg/comptabilite/dashboard-recettes-globales/` (nouvelle tuile « Reste à collecter jusqu'à fin d'année », ajoutée le même jour avec le filtre de période « Du mois / Au mois »).
- **Symptôme** : reste forfaitaire à 0 Ar pour décembre alors que des factures forfaitaires de décembre existent (environ 24 M Ar).
- **Cause** : le reste était calculé en trimestres de tarif commençant après la période ; le T4 commence en octobre, donc rien après novembre.
- **Correction** : reste forfaitaire = factures `PaiementForfaitaire` datées après la période jusqu'au 31/12, moins celles déjà pointées DiameX (même source que le widget Stats). Valeur validée par l'utilisateur : 23 875 000 Ar pour décembre 2026. Fichiers : `apps/accounting/views_dashboard_recettes.py`, `templates/accounting/dashboard_recettes_globales.html`.
- **Déployé** : VPS le 2026-11-30, sauvegardes `.bak-20261130-172509` (la version avec le filtre de période : `.bak-20261130-171317`), gunicorn rechargé par `kill -HUP`.

## 2026-11-30 — Recettes globales : 504 Gateway Time-out (worker gunicorn tué faute de mémoire)

- **Page concernée** : `https://analyses.hydria.mg/comptabilite/dashboard-recettes-globales/?epe_niveau=commune` (tous niveaux en fait).
- **Symptôme** : 504 ; journal système : « gunicorn.service: A process of this unit has been killed by the OOM killer », worker à 2,3 Go (pic de 2,8 Go pour le service).
- **Cause** : les photos sont stockées dans la base (`PointEau.photos` en moyenne 365 Ko quand elles existent, jusqu'à 22 Mo ; `photo`/`photos` de 300 à 550 Ko sur Parcelle, Village, Fokontany, Commune). Les requêtes de la page faisaient `select_related` sur la chaîne point → parcelle → … → région et chargeaient ces colonnes pour chaque point et chaque relevé (résumé volume : tous les relevés depuis décembre 2024).
- **Correction** : `_sans_photos()` (defer des colonnes photo du point et de la chaîne géographique) sur les 5 requêtes concernées, `.defer("photos")` sur les autres requêtes PointEau de la vue. Aucun calcul modifié. Mesuré sur le VPS : pic mémoire 321 Mo (au lieu de plus de 2,3 Go, processus tué), 18 s au niveau commune.
- **À surveiller ailleurs** : toute page qui fait `select_related` sur PointEau / la chaîne géographique sans `defer` des photos.
- **Suite (même jour)** : colonne unique « 1 public rapporte autant que … privés », les kiosques comptent comme des publics (`_categorie_ratio_public_prive`) ; colonne kiosques supprimée du tableau et de la loupe. Sauvegardes `.bak-20261130-155928`.
- **Déployé** : VPS le 2026-11-30 avec la loupe par ouvrage, sauvegardes `views_dashboard_recettes.py.bak-20261130-153844` et `dashboard_recettes_globales.html.bak-20261130-153844`, gunicorn rechargé par `kill -HUP`.

## 2026-11-30 — Recettes globales : « 1 public = privés / kiosques » calculé sur le nombre de points

- **Page concernée** : `https://analyses.hydria.mg/comptabilite/dashboard-recettes-globales/`, tableau « Équivalents point d’eau ».
- **Symptôme** : les colonnes « 1 public = privés » et « 1 public = kiosques » devaient dire combien de privés / de kiosques vaut un branchement public au regard des recettes ; elles affichaient en fait le nombre de branchements publics ÷ le nombre de privés (ou de kiosques) de la zone.
- **Cause** : sur le VPS, `publics_par_prive` / `publics_par_kiosque` = division des effectifs. Dans HEAD, un calcul par recettes moyennes (`public_vers_*`) existait déjà, mais le gabarit lisait encore les anciennes clés (colonnes vides « — » en local).
- **Correction** : calcul inverse de l’EPE recettes, par zone : médiane(recette annuelle estimée des branchements publics, kiosques exclus) ÷ médiane(recette des privés), et idem ÷ médiane(recette des kiosques). Seuls les points calculables entrent dans le calcul. Gabarit branché sur `public_vers_prive` / `public_vers_kiosque`, infobulles des colonnes réécrites, infobulle par cellule avec les deux médianes et leurs effectifs. Fichiers : `apps/accounting/views_dashboard_recettes.py`, `templates/accounting/dashboard_recettes_globales.html`.
- **Déployé** : VPS le 2026-11-30, sauvegardes `views_dashboard_recettes.py.bak-20261130-150005` et `dashboard_recettes_globales.html.bak-20261130-150005`, gunicorn rechargé par `kill -HUP`. Version envoyée = HEAD + cette correction (sans le refactor local `calculer_synthese_recettes` non commité). Rendu connecté non vérifié par Claude. En-têtes renommés « 1 public rapporte autant que … privés / kiosques » (sauvegarde `dashboard_recettes_globales.html.bak-20261130-152005`).

## 2026-11-30 — Logistique : 404 après redirection depuis le site principal

- **Page concernée** : toute page de stock ouverte depuis `www.hydria.mg/stocks/...` (ex. `/stocks/achats/`, `/stocks/vehicules/`).
- **Symptôme** : redirection vers `logistique.hydria.mg/stocks/achats/`, qui répond 404 (constaté en test avec un superutilisateur ; non vérifié connecté en production).
- **Cause** : le site principal monte l'inventaire sous `stocks/`, le sous-domaine logistique à la racine ; `SubdomainUrlRoutingMiddleware` gardait le chemin tel quel.
- **Correction** : `_logistics_target_path()` dans `hydria/middleware.py` retire le préfixe `/stocks` quand le chemin obtenu existe dans `hydria.urls_logistique` (sinon chemin inchangé, pour les anciens liens déjà au format du sous-domaine) ; query string conservée. Test `hydria/test_logistics_redirect.py`.
- **Déployé** : non.

## 2026-11-30 — Analyse des coûts par ouvrage (compta.hydria.mg) : Server Error 500

- **Page concernée** : `https://compta.hydria.mg/analyse-couts-ouvrages/` (URLconf du sous-domaine `hydria.urls_saisie` → `apps/accounting/urls_saisie_workflow.py`).
- **Symptôme** : 500 sur le sous-domaine compta ; la même page sous `/comptabilite/analyse-couts-ouvrages/` (domaine principal) fonctionne.
- **Cause** : `NoReverseMatch: 'analyse_couts_communes'`. Le gabarit `analyse_couts_ouvrages.html` renvoie vers `accounting:analyse_couts_communes`, qui n'existait que dans `apps/accounting/urls.py`, pas dans l'URLconf du sous-domaine.
- **Correction** : ajout des 3 routes `analyse_couts_communes`, `api_analyse_couts_communes`, `api_analyse_couts_communes_detail` dans `urls_saisie_workflow.py` ; `/analyse-couts-communes/` ajouté aux chemins autorisés du sous-domaine dans `hydria/middleware.py` (sinon 404 sur le lien « par commune »).
- **Déployé** : VPS le 2026-11-30, sauvegardes `urls_saisie_workflow.py.bak-20261130-143238` et `middleware.py.bak-20261130-143529`, gunicorn rechargé par `kill -HUP`. Vérifié avec un admin sur compta.hydria.mg : ouvrages 200, communes 200, API communes 200, accueil 200.

## 2026-11-30 — Transactions temporaires : export des recettes volume sans pointage des relevés

- **Page concernée** : `/comptabilite/temporaire/` (export vers Access par l'agent local, `export_to_access_finalize` → `apps/accounting/pointage_export.py`).
- **Symptôme** : après l'export d'une recette au volume (707401), le N° DiameX et la base n'étaient pas reportés sur les relevés correspondants ; il fallait pointer à la main.
- **Cause** : `VOLUME_DESCRIPTION_RE` exigeait des guillemets autour du nom de l'ouvrage (`Paiement au volume "X" JJ/MM/AAAA (…)`), mais l'encaissement (`apps/billing/views_encaissement.py`) ne les met plus : `Paiement au volume X JJ/MM/AAAA (20)`. La description n'était pas reconnue et aucun relevé n'était pointé, sans avertissement. Toutes les lignes exportées depuis le 2026-09-14 étaient concernées.
- **Correction** : guillemets facultatifs, format mobile `MM/AAAA` sans suffixe accepté ; sans liste `IDXLS:`, seuls les relevés pas encore pointés sont mis à jour (plus d'écrasement). Tests ajoutés dans `tests_pointage_export.py` (format sans guillemets, mobile, forfaitaire groupé au format actuel).
- **Forfaitaire** : le pointage des paiements forfaitaires fonctionne pour les lignes créées par l'encaissement actuel. Les 3 lignes 748411 en attente (n° 85 à 87) sont anciennes ; les n° 86 et 87 n'ont aucun lien vers leur paiement et ne pourront pas être pointées automatiquement.
- **Rattrapage** : au 2026-11-30, aucun relevé exporté restait à pointer sur le VPS (déjà pointés à la main).

## 2026-11-30 — Tableau de bord paiements volume : 502 Bad Gateway

- **Page concernée** : `/comptabilite/dashboard-paiements-volume/` (`apps/accounting/views.py`, `dashboard_paiements_volume`).
- **Symptôme** : 502 Bad Gateway ; les workers gunicorn montaient à 2,2 Go et étaient tués par le noyau (OOM, 5 fois dans la matinée du 2026-11-30).
- **Cause** : la requête des relevés (~15 000 depuis décembre 2024) fait un `select_related` jusqu'à la commune ; elle ramenait les photos base64 stockées en base : `PointEau.photos` (365 Ko en moyenne, jusqu'à 22 Mo) et `photo`/`photos` des parcelles, villages, fokontany et communes (300 à 550 Ko), recopiées pour chaque relevé. Ces photos sont plus lourdes depuis le lot « photos multiples » (16f1449).
- **Correction** : `.defer()` des champs `photo`/`photos` des modèles joints. Mémoire mesurée sur le VPS : 520 Mo au pic pour la page entière (200 OK, 16 s), au lieu de plus de 2 Go.
- **Déployé** : VPS le 2026-11-30, fichier serveur patché (et non écrasé, car il diffère de HEAD), sauvegarde `views.py.bak-20261130-083546`, gunicorn rechargé par `kill -HUP`.
- **À surveiller** : les autres vues qui font un `select_related` vers `point_eau`/village/commune sur beaucoup de lignes ont le même risque.

## 2026-11-29 — Hydria Sync (PC) : « Failed to launch JVM » au démarrage

- **Application concernée** : client PC Hydria Sync 1.1.0 (Kotlin, `android_app/HydriaAppAndroid/syncclient`).
- **Symptôme** : depuis le 2026-11-16, l'application ne démarre plus ; le lanceur affiche « Failed to launch JVM ».
- **Cause** : ce n'est pas Java. `<dossier Hydria>\.hydria-sync\state.json` (1,5 Mo) et son `.tmp` ont été coupés par un arrêt brutal pendant l'écriture (tailles multiples de 4 096 octets) ; `Etat.charger` levait une exception non rattrapée.
- **Correction** : état réparé à la main (coupé à la dernière entrée complète, originaux gardés en `state.json.tronque-20261116`) ; puis réécriture en Rust (`rust_sync/`, version 2.0.0) : écriture dans un `.tmp` vidé sur le disque, copie de secours `state.json.bak`, état illisible mis de côté et repris depuis le secours ou reconstruit, au lieu de planter.
- **État** : 2.0.0 installée sur le PC le 2026-11-30 à la place de la 1.1.0 (état repris : 2 030 fichiers, rien retéléchargé) et publiée sur la page de téléchargements (`hydria-sync-2.0.0.exe/.msi`, sauvegardes `index.html.bak-20261130-012302`).

## 2026-11-24 — Comptes clients et candidats : accès aux pages internes (grand livre, recherche, fiches)

- **Pages concernées** : toutes les pages internes sans décorateur de permission, en particulier `/comptabilite/entries/` (grand livre), `/api/search/` (recherche globale évoluée), `/recherche/details/<employe|fournisseur|village|commune|tiers|autorite|designation|representant>/<id>/`.
- **Symptôme** : un compte client (2 en production) ou un candidat au recrutement n'ayant pas fini son test (92 comptes) pouvait ouvrir ces pages ; le grand livre retombait même sur **toutes** les écritures pour un compte sans fiche employé.
- **Cause** : seule la connexion était exigée (`RequireLoginMiddleware`, mode `enforce` sur le VPS) ; `CompletedCandidateAccessMiddleware` ne limitait que les candidats ayant terminé ; `entries_list` n'a aucun décorateur et son périmètre vaut « tout » sans organisation ; `search_detail` ne gardait que les fiches rattachées à un ouvrage.
- **Correction** : nouveau `ExternalAccountAccessMiddleware` (liste blanche : client = son point d'eau / ouvrage, signalement, paiement MVola, dossier technique ; candidat = inscription, tableau de bord, profil, test, résultats ; redirection vers sa page d'accueil, 403 JSON pour les API et les POST) ; helpers `is_compte_externe` / `is_compte_interne` ; gardes dans `entries_list` (403 hors employé / staff), `search_api_evolved` (403) et `search_detail` (types non rattachés à un ouvrage refusés aux comptes externes). Tests `apps/system/tests_acces_externe.py` (11). Note : `apps/core/views.py::search_api` n'est plus routée (code mort).
- **Fichiers** : `apps/system/middleware.py`, `apps/employees/helpers.py`, `apps/accounting/views.py`, `apps/core/views.py`, `apps/core/views_search_evolved.py`, `hydria/settings.py` (ligne ajoutée dans `MIDDLEWARE`), `apps/system/tests_acces_externe.py`.
- **État** : déployé le 2026-11-24 (`.bak-20261124-062442`, `manage.py check` OK, gunicorn rechargé par `kill -HUP`). `settings.py`, `helpers.py` et `views_search_evolved.py` du VPS **patchés** (le travail local non déployé `type_abonne` exclu). Vérifié avec de vrais comptes : candidat et client redirigés / 403, employé inchangé. Non commité (fichiers déjà modifiés par d'autres sessions).

## 2026-11-19 — Audit du cloisonnement : recherche globale, fiches de détail, tableaux de bord

- **Pages concernées** : `/core/api/search/global/` (ancienne API, non appelée par l'interface), `/recherche/details/<type>/<id>/` (planning, équipement, modalité, carte sociale), `/core/dashboard/paiements-volume/`, `/depenses/`, `/infrastructures/`, `/carte/`.
- **Symptôme / cause** :
  - ancienne recherche globale : aucun `login_required` ni filtre de périmètre (ouvrages, points d'eau, équipements, villages, communes, employés) ;
  - fiches de détail `planning`, `equipement`, `modalite`, `carte_sociale` : objet chargé par identifiant sans contrôle (accès à l'ouvrage d'un voisin en changeant l'URL) ; seules `ouvrage` et `point_eau` étaient gardées ;
  - tableaux de bord paiements au volume et dépenses : `if ouvrages_ids:` faux pour un périmètre vide → repli sur **tous** les ouvrages et communes ; relevés et plannings non filtrés ; infrastructures et carte listaient tous les ouvrages.
- **Correction** : recherche globale connectée et filtrée comme la recherche évoluée ; garde `_acces_ouvrage_fiche_autorise` (périmètre responsable, client limité à son ouvrage) ; helper `_perimetre_ouvrages_dashboard` (organisation puis périmètre responsable, un périmètre vide reste vide). Tests `tests_cloisonnement_audit.py`.
- **Fichiers** : `apps/core/views.py`, `apps/core/views_search.py`, `apps/core/tests_cloisonnement_audit.py`.
- **Suite (même jour)** : `filter_queryset_by_permissions` ne renvoie plus « tout » pour un employé sans base (aucun résultat ; seul un directeur garde la vue globale) ; recherche web évoluée, recherche mobile et fiches mobiles passent par `ouvrages_visibles_recherche` (organisation puis périmètre responsable ; superuser, directeur, partenaire et visiteur non restreints). Tests `EmployeSansBaseTests`, `OuvragesVisiblesRechercheTests`.
- **Fichiers (suite)** : `apps/employees/permissions.py`, `apps/core/views_search_evolved.py`, `apps/core/views_mobile_search.py`.
- **Non traité (à décider)** : la recherche d'employés reste filtrée par organisation ; `REQUIRE_LOGIN_MODE` vaut `log` par défaut (valeur du VPS non vérifiée) ; fonctions `api_global_stats` / `api_week_plannings` / `api_unpaid_invoices` sans route.
- **État** : déployé le 2026-11-19 (`.bak-20261119-072730`, gunicorn rechargé par `kill -HUP`). `views.py` était déjà en ligne (déployé par une autre session avec mes garde-fous). Les fichiers `views_search.py`, `views_search_evolved.py`, `views_mobile_search.py`, `views_ouvrage_interventions.py`, `permissions.py` ont été envoyés avec **mes seules modifications** (le travail non déployé des autres sessions — `type_abonne`, `resolution_memoire` — a été exclu).

## 2026-11-19 — Dernières saisies / Recherche des ouvrages : tous les ouvrages visibles

- **Pages concernées** : `/core/interventions-recentes/` (Dernières saisies de réparations), `/core/recherche/ouvrages/`, liste mobile des interventions.
- **Symptôme** : un employé voyait aussi les ouvrages hors de son périmètre (lui + ses subordonnés).
- **Cause** : `_accessible_intervention_ouvrages` ajoutait à son périmètre tous les ouvrages ayant déjà une saisie de réparation par un employé de l'organisation, sans appliquer le périmètre « responsable ».
- **Correction** : cet historique est désormais intersecté avec `get_user_responsable_ouvrage_ids` (sauf bascule « Toutes les bases », limitée à l'organisation). Test `test_historique_ne_depasse_pas_le_perimetre_responsable`.
- **Fichiers** : `apps/core/views_ouvrage_interventions.py`, `apps/core/tests_ouvrage_search_workflow.py`.
- **État** : déployé le 2026-11-19 (voir l'entrée « Audit du cloisonnement » ci-dessus).

## 2026-11-09 — Production : position GPS d'un point d'eau écrasée par l'app Rust de test

- **Page concernée** : fiche du point d'eau « Ambalakondro Maromitety_2 » (`pointseaus` `c5c504ad-b316-4e61-8a42-cb69884d29f2`) ; API `navigation-terrain` mobile.
- **Symptôme** : le point a reçu la position de la tablette de test (-18.1407021, 49.4084082, ±20 m) au lieu de sa vraie position, le 2026-11-09 à 05:54 (heure serveur), sous le compte HERIZO.
- **Cause** : l'app Rust en développement (`HydriaTerrainRust/0.1.0`, branche `claude/great-turing-91f990`) pointait vers www.hydria.mg. Au lancement, elle a envoyé une opération de position restée dans sa file (2e envoi). L'écriture modifie directement le point, sans ligne dans `navigation_geo_position_audits` (table vide en production) : l'ancienne valeur a été retrouvée dans la copie `hydria_rust` du 2026-11-01.
- **Correction** : `update` lancé par l'utilisateur, qui remet `latitude`, `longitude`, `updated_by_id` et `updatedat` à vide, comme avant (vérifié le 2026-11-09 à 07:06). Ligne d'avant correction affichée dans le terminal de l'utilisateur.
- **Suite** : l'app Rust ne doit tester que sur le Django local ou le témoin ; sa file d'opérations doit être purgée avant tout nouveau lancement ; aucun point d'eau autre que celui-ci ne porte la position de la tablette (vérifié).

## 2026-11-08 — Évolution (pas un bug) : Mémoire Hydria, synchro « plus récents d'abord » toutes les 5 min

- **Page concernée** : https://www.hydria.mg/memoire/
- **Demande** : les pièces jointes s'arrêtaient en avril 2022 (le rattrapage avançait du plus ancien au plus récent) ; synchro automatique toutes les 5 minutes ; bouton vers la Gestion des fichiers.
- **Réalisation** :
  - `imap_sync` relève les X-GM-MSGID au-dessus d'un plancher (`all_mail_last_uid` = tout ce qui est en dessous est traité), écarte ceux déjà en base et traite le reste du plus récent au plus ancien ; test `PlusRecentsDabordTests` avec un faux serveur IMAP ;
  - cron utilisateur sur le VPS `*/5 * * * * … sync_knowledge_gmail --limit 120` (journal `logs/memoire_sync_cron.log`) ; le verrou par compte évite les chevauchements ;
  - bouton « Gestion des fichiers » (`filemanager:file_list`, redirigé vers logistique.hydria.mg) dans `workspace.html`.
- **État** : déployé le 2026-11-08 (`.bak-20261108-180012`) ; premier passage : PJ jusqu'au 2026-11-07, plancher UID 62410, l'historique se complète par lots de 120.

## 2026-11-08 — Mémoire Hydria : mails sans date affichés en tête de liste

- **Page concernée** : https://www.hydria.mg/memoire/
- **Bug** : le tri `-source_date` de PostgreSQL place les dates vides en premier (5 alertes « Entretien » sans en-tête Date en haut de la liste), et la recherche triait par pertinence.
- **Correction** : tri `Coalesce(source_date, created_at)` décroissant partout, recherche comprise (`RECENT_FIRST` dans `views.py`) ; la synchro lit l'INTERNALDATE de Gmail quand l'en-tête Date manque (`gmail.py`). Tests `TriTests`.
- **État** : déployé le 2026-11-08 (`.bak-20261108-174427`). Les 5 mails sans date (alertes de 2018-2019) ont reçu leur date de réception Gmail le 2026-11-08.

## 2026-11-08 — Mémoire Hydria : envoyés et brouillons absents, doublons possibles, pièces jointes ignorées

- **Page concernée** : https://www.hydria.mg/memoire/ (module `apps/knowledge`).
- **Symptômes** : 6 249 mails dans Hydria contre environ 2 700 dans Gmail ; pas de mails envoyés ni de brouillons ; pas de pièces jointes.
- **Causes** :
  - la synchro IMAP lisait seulement `INBOX` ;
  - aucune contrainte d'unicité en base : deux synchros simultanées (bouton + tâche planifiée) pouvaient insérer le même mail ;
  - les mails sans Message-ID étaient réimportés dès que le curseur repartait à zéro (« Déconnecter » efface le compte et son curseur) ;
  - les `.eml` importés à la main n'étaient jamais comparés à l'existant ;
  - la synchro OAuth plantait dès la première exécution (`params` non défini) ;
  - « Corbeille » posait `\Deleted` dans INBOX, ce qui revient à archiver dans Gmail et non à mettre à la corbeille.
  Gmail compte souvent par fil de discussion : une partie de l'écart n'est pas due à des doublons.
- **Correction** :
  - synchro du dossier « Tous les messages » (nom localisé trouvé par l'attribut `\All`) avec X-GM-MSGID comme clé unique (contrainte `knowledge_item_gmail_msgid_uniq`) ;
  - sens du mail (reçu / envoyé / brouillon) lu dans les libellés Gmail ;
  - verrou PostgreSQL par compte ;
  - pièces jointes stockées une seule fois par empreinte SHA-256, texte extrait (PDF, Word, Excel, txt) et rendu recherchable ;
  - commande `dedoublonner_memoire` (rapport, puis `--appliquer`) ;
  - une suppression dans Gmail ne supprime jamais rien dans Hydria (les brouillons abandonnés sont archivés).
- **Fichiers** : `apps/knowledge/{models,gmail,attachments,search,search_cache,views,urls,admin,tests}.py`, `migrations/0009_gmail_all_mail_attachments.py`, `management/commands/{dedoublonner_memoire,sync_knowledge_gmail}.py`, `templates/knowledge/{workspace,item_detail}.html`.
- **État** : 10 tests verts en local le 2026-11-08 ; non déployé (migration 0009 à appliquer, 0008 à vérifier sur le VPS).

## 2026-11-01 — Installation rust.hydria.mg : quatre blocages SELinux et un accès possible à la production

- **Page concernée** : https://rust.hydria.mg/ (installation de la phase 0, `rust_web/deploy/INSTALLATION_PHASE0.md`).
- **Symptômes et causes** :
  - `hydria-rust` en échec « resources » : `Failed to load environment files: Permission denied`. Le `.env` dans le home portait l'étiquette `user_home_t`, que systemd ne peut pas lire. Correction : `chcon -t etc_t` sur `.env` et `temoin.env`.
  - certbot 403 : `/var/www/certbot` étiqueté `var_t` (Nginx ne peut pas le servir), nuage Cloudflare orange (le défi HTTP redirigé vers HTTPS) et configuration finale copiée trop tôt. Correction : `restorecon -Rv /var/www`, nuage gris pendant l'émission, configuration HTTP seule pour la première émission.
  - témoin Django en boucle 203/EXEC : `Failed to locate executable …/venv/bin/gunicorn: Permission denied`. systemd ne peut pas exécuter un fichier `httpd_sys_script_exec_t`. Correction : `ExecStart=/bin/bash -c 'exec …gunicorn …'` (comme `start-gunicorn.sh` en production), `StartLimitBurst=3`, fichier converti en fins de ligne LF.
  - le rôle `hydria_rust` pouvait se connecter à la base de production `hydria` (droits PUBLIC par défaut de PostgreSQL 13). Correction : règles `reject` en tête de `pg_hba.conf` (`deploy/bloquer_acces_production.sh`).
- **Fichiers** : `rust_web/deploy/hydria-temoin.service`, `nginx-rust.hydria.mg.conf`, `bloquer_acces_production.sh`, `INSTALLATION_PHASE0.md`.
- **État** : tout est en place sur le VPS le 2026-11-01, et les 12 critères d'acceptation de la phase 0 sont validés. Le binaire Rust doit être ré-étiqueté `bin_t` après chaque envoi.

## 2026-11-01 — Évolution (pas un bug) : dashboard paiements volume, ouvrages sans facture non pointée masqués

- **Page concernée** : https://www.hydria.mg/comptabilite/dashboard-paiements-volume/ (tableau « Recouvrement mensuel par ouvrage », avec les autres boutons toggle ; première version posée par erreur dans le tableau annuel, retirée).
- **Demande** : masquer par défaut les ouvrages sans facture non pointée, avec un bouton pour les afficher.
- **Réalisation** : `a_non_pointe` calculé par ouvrage dans `apps/accounting/views.py` (non pointé relevé ou compta sur un mois, ou encaissé à pointer) ; interrupteur `toggle-mensuel-sans-np` (coché = masqués) + classe `np-masque` (lignes bureau et cartes mobiles) dans `templates/accounting/dashboard_paiements_volume.html`. Les districts sans ouvrage visible sont masqués aussi.
- **État** : version tableau mensuel envoyée sur le VPS le 2026-11-01 (sauvegardes `.bak-20261101-133716`) ; gunicorn à relancer par l utilisateur ; la version envoyée à 13:19 (sauvegardes `.bak-20261101-131900`) concernait le mauvais tableau et sera remplacée ; non testée dans le navigateur.

## 2026-11-01 — Facturation volumétrique : mois de facture faux sur les impressions

- **Page concernée** : https://www.hydria.mg/facturation/facturation/ (template `templates/billing/workflow_facturation.html`; impressions : tickets 80 mm et récapitulatif A4).
- **Symptôme** : l'impression affichait le mois en cours au lieu du mois de facture (mois suivant le relevé).
- **Cause** : le calcul serveur était correct (`api_calculer_factures` : mois de relevé = mois de facture − 1) ; les gabarits d'impression utilisaient `new Date()` (date du jour).
- **Correction** :
  - l'API renvoie `mois_facture` (`YYYY-MM`) pour chaque facture ;
  - ticket 80 mm : « Daty / Date » devient « Volana / Mois » ; récap A4 : « Date » devient « Mois de facture » (fonction `formatMoisFacture`).
- **Fichiers** : `backend/apps/billing/views_facturation.py`, `backend/static/js/print_all_tickets.js`.
- **Déploiement** : VPS le 2026-11-01 (sauvegardes `.bak-20261101-130645`). Le champ « Mois de facture » de la page garde le mois en cours par défaut (non modifié).
- **Non vérifié** : rendu réel des tickets après déploiement.

## 2026-11-01 — Incident déploiement : gunicorn arrêté (502)

- **Page concernée** : tout le site (https://www.hydria.mg/), testé sur https://www.hydria.mg/facturation/facturation/.
- **Symptôme** : 502 sur hydria.mg juste après le déploiement ci-dessus.
- **Cause** : `kill` du processus principal de gunicorn ; le service est en `Restart=on-failure`, un arrêt propre n'est donc pas relancé.
- **Correction** : redémarrage manuel par l'utilisateur (`sudo systemctl start gunicorn`).
- **Leçon** : ne pas tuer le MainPID ici ; demander `sudo systemctl restart gunicorn` ou utiliser `kill -HUP` (rechargement).

---

# Historique reconstitué (avant le 2026-11-01)

Reconstitué le 2026-11-01 depuis `CLAUDE.md`, les fiches `docs/FIX_*.md` et le git. Les dates sont celles écrites dans ces sources (à défaut, date du fichier). Détail technique : voir la fiche indiquée. Le champ « Page » est donné quand la source le mentionne.

## 2026

- **2026-11-08 — Compteurs de tête : 504 Gateway Time-out** — Page : `/organisations/compteurs/releves/` (aussi export CSV/Excel et historique). Avec 358 relevés de tête et 34 714 relevés de points d'eau, la page dépassait 300 s (WORKER TIMEOUT gunicorn à 13:07:31). Cause : `_serialize_releve` recalculait pour CHAQUE relevé `_categorie_compteur` et `_facteur_bande_compteur`, qui relançaient le calcul aval de toutes les périodes (requêtes + rechargement des relevés de tous les points) : O(R²) par compteur. Correctif : chargement des données aval une fois par compteur (`_ContexteAval`) et cache de calculs valable une requête en lecture seule (`_avec_cache_calculs`), résultats identiques (test d'équivalence). Mesure sur 4 compteurs / 40 relevés / 1 600 relevés de points : 100 s et 4 202 requêtes avant, 1,8 s et 68 requêtes après. Tests : `tests_perf_compteurs_releves`.
- **2026-11-08 — Compteurs de tête : légende des conclusions en m³ au lieu de litres** — Page : `/organisations/compteurs/releves/`. La légende affichait « ≤ 300,00 m³/j » et « ≤ 1,000,00 m³/j et < 100,00 m³/pt/j » (valeurs en litres étiquetées m³, séparateur doublé) et la carte « À investiguer » reprenait le seuil de l'écart structurel (100) au lieu de 200 L/pt/j. Corrigé dans le template, aligné sur `conclure_periode` ; assertions de non-régression dans `tests_seuils_compteurs_vue`.
- **2026-11-08 — Compteurs de tête : colonnes de rendement coupées** — Page : `/organisations/compteurs/releves/`. Les accordéons imbriqués (grille DaisyUI) se dilataient à la largeur du tableau (2 049 px) : le conteneur `overflow-x-auto` ne défilait jamais et « Rendement brut / calé » restaient hors écran. Corrigé par `.collapse > .collapse-content { min-width: 0; }`. Déployé le même jour.
- **2026-10-26 — Compta historique : doublons x3 à l'import** — Page : `compta.hydria.mg/comptabilite/historique-avant-2025/`. Même classeur importé sous 3 noms : 317 040 lignes, totaux x3, boutons « Modifier » sans effet. Corrigé par la commande `dedoublonner_compta_historique` (105 680 lignes conservées, copies sauvegardées). À surveiller : l'importeur devrait refuser un contenu identique sous un autre nom. Les 5 698 relevés comblés avant le nettoyage sont à revérifier.
- **2026-10-25/26 — Hydria Sync** : `/api/sync/auth/` bloqué par la connexion obligatoire (commit f3a3198) ; écriture de configuration fragile (commit d8c0d04).
- **2026-10-27 — Recrutement** : mot de passe Gmail rejeté, erreurs peu précises (commit d850eb4).
- **2026-10-15 — Grand livre des écritures : 504 Gateway Time-out** — Page : `https://compta.hydria.mg/comptabilite/entries/?view_mode=grand_livre`. Chargement et enrichissement de toutes les écritures une par une (~90 s, 56 Mo de HTML). Corrigé par agrégats SQL en 3 niveaux (4,2 s). Reste : `_rbf_indemnity_lines_by_ouvrage()` (>10 min) et l'export `format=json`.
- **2026-10-13 — Incident 500 au déploiement** : ajouts locaux d'une autre session présents dans `views_widget.py`, déployés par erreur (mémoire `deploy-check-local-only-additions`).
- **2026-10-10 — Tracé des routes** : filtrer les tronçons par leurs extrémités ratait les longues routes passant à côté ; corrigé par l'index spatial (STRtree). Piège local : base de dev en retard de migrations (`pointseaus.pourcentage_tarif` absent).
- **2026-09-28 — Page de connexion : « Interdit (403) » brut** (jeton CSRF périmé après connexion dans un autre onglet) — Page : `/accounts/login/`. Vue d'échec dédiée (`apps/core/views_csrf.py`).
- **2026-09-28 — VPS** : Node 16 lancé par systemd mais paquets installés avec Node 22 (segfault de vfot) ; disque saturé par un log Docker de 44 Go (supprimé).
- **2026-03-19 (fiche du 2026-02-10) — Révalorisations : tableau vide** — Page : `https://www.hydria.mg/employes/revalorisations/`. État Alpine.js désynchronisé de l'affichage des cases à cocher. Fiche : `FIX_REVALORISATIONS_TABLE_VIDE.md`.
- **2026-02-10 — Export plannings Excel : `UnboundLocalError`** — Page : `https://www.hydria.mg/plannings/export/plannings/`. Boucle `for planning in plannings_display` mal indentée (ligne 1994 de `apps/planning/views.py`).
- **2026-02-09 — Dashboard paiements volume : total « payé » du tableau ≠ modal « Détails »** — Page : `https://www.hydria.mg/comptabilite/dashboard-paiements-volume/`. Le tableau se fondait sur `numeroDiameX` (fragile) ; il utilise maintenant les transactions DiameX (compte 707401), y compris multi-segments.
- **2026-02-06 — API réparations : faux « 404 »** — Endpoint `POST /plannings/reparations/api/<uuid>/modifier/`. Pas un défaut de routage mais une validation métier (« Activité introuvable ») ; ordre des routes corrigé auparavant. Leçon : un 404 de 56 octets est du JSON métier, pas une page Django.

## 2026-01 et 2025-12

- **2026-01-09 — `NoReverseMatch telecharger_package_portable`** — Page : `/comptabilite/import/` (HTTP 500). Cause réelle : `start-gunicorn.sh` faisait `cd /home/soakoja/hydria` au lieu de `.../backend`. Leçon : vérifier le répertoire de travail de gunicorn avant de chercher des fichiers manquants.
- **2026-01-10 — Dashboard paiements forfaitaire** — Page : `https://www.hydria.mg/comptabilite/dashboard-paiements-forfaitaire/`. 404 : `urls.py` oublié au premier déploiement ; champ saisonnier lu avec `getattr` au lieu de `ouvrage.saisonnier`.
- **2026-01-08 — Import DiameX local : données invisibles** (`imported_by` NULL, requêtes non authentifiées). Corrigé en passant le surnom de l'employé dans le POST ; route `api/bases-diamex/` placée avant la route à paramètre UUID (404).
- **2025-12-29 — Suivi congés : `'NoneType' object has no attribute 'id'`** — Page : `/suivi-conges/`. 379 plannings sans employé (dont 38 de congés). Fiche : `FIX_SUIVI_CONGES_ERROR.md`.
- **2025-12-29 — Gardiens : tableau des rotations vide** — Page : `/employes/gardiens/`. Onglet en `display: none` (classe `block` ajoutée). Fiche : `FIX_GARDIENS_TABLE_VIDE.md`.
- **2025-12-29 — Calendrier congés matriciel** — Page : `/employes/suivi-conges-matriciel/`. `integer = uuid` sur `planning_employees` et `indemnites` (migrations 0045/0046) ; `get()` renvoyant plusieurs `SoldeConge` (clé `employe+annee+mois`, champs `solde_conges_fin`) ; URL d'API `/employes/api/details-planning/` erronée.
- **2025-12-29 — Extraction des descriptions DiameX (ouvrage non reconnu)** — Pages : `/comptabilite/verification-avec-ouvrage/`, recoupement, dashboard paiements volume. Quatre cas : Fft sans quantité, Nettoyage BF sans montant, Installation BP avec texte entre crochets, Indemnité PPMH `_U_`. Fiches `FIX_EXTRACTION_*.md`.
- **2025-12-29 — Recoupement relevés** — Page : `/comptabilite/recoupement/releves/`. Colonne « Compta OUT » inutile et écart toujours à 0 (variable `ecart_total` inexistante).
- **2025-12-28 — Recoupement 3e (relevés vs DiameX 707401)** : quatre corrections, dont les données de janvier 2025 manquantes. Fiche : `FIXES_SESSION_28DEC2025.md`.
- **2025-12-28 — API `api_delais_paiement_details`** : variables non initialisées (`NameError`, réponse HTML au lieu de JSON, « Unexpected token '<' »). Règle : initialiser les variables avant le bloc conditionnel.
- **2025-12-27 — Affichage employés** : `VariableDoesNotExist` sur `employe.prenom` / `employe` à `None` (remplacé par le surnom, 17 fichiers).
- **2025-12-27 — Encaissement groupé forfaitaire** — Page : `/billing/paiements-forfaitaires/encaissement-groupe/`. URLs codées en dur dans le JavaScript (`NoReverseMatch`, « Unexpected token '<' ») ; accès à `ouvrage.volet` inexistant (chaîne Ouvrage → ModaliteGestion → Employe → Base).
- **2025-12-24 — Analyses d'eau : erreur JavaScript « missing ) »** — Page : `/inspections/analyses-eau/`. Apostrophes non échappées. Fiche : `FIX_ANALYSE_EAU_APOSTROPHES.md`.
- **2025-12-23 — Import Excel des analyses d'eau : formats de date invalides** (timestamps dupliqués) — Page : `/inspections/analyses-eau/`. Fiche : `FIX_ANALYSE_EAU_DATE_IMPORT.md`.
- **2025-12-21 — Contrôle de conversion partie double : code_tiers NULL non détectés** — Page : `/comptabilite/controle-conversion/`. Fiche : `FIX_CONTROLE_CONVERSION_NULL_CODE_TIERS.md`.
- **2025-12-12 — Import DiameX : lignes supprimées dans Access toujours présentes en base** — Page : `/comptabilite/import/`. Fiche : `FIX_IMPORT_DIAMEX_SYNCHRONISATION.md`.
- **2025-12-12 — Analyse croisée des paiements : employés non détectés** (le surnom « Tilamb » bloquait la détection). Fiche : `FIX_DETECTION_EMPLOYES_SURNOMS.md`.
- **2025-12-11 — Prévisions budgétaires** : salaires et charges rattachés à tort à un district/commune ; filtre Type incomplet. Fiche : `FIX_PREVISIONS_GEOGRAPHY_FILTER.md`.
- **2025-12-11 — Vérification des paiements** : motifs d'indemnités (« du » optionnel), accents, trimestre avec année après, solde de tout compte. Fiches `FIX_VERIFICATION_PAIEMENTS_*.md`.
- **2025-12-10 — Import DiameX : `UnicodeEncodeError`** (81 emojis dans les `print`, console Windows cp1252) — Page : `/comptabilite/import/`. Fiche : `FIX_UNICODE_IMPORT_DIAMEX.md`.

## 2025-10 et 2025-11

- **2025-11-03 — Facturation volumétrique** : division par 1000 erronée sur `tranchesuperieur` (603 332,5 Ar au lieu de 585 850 Ar pour 120,67 m³) — Page : `/facturation/facturation/`.
- **2025-11-02 — Import des relevés** : fonction `api_import_releves` réduite à un `pass` (« Import réussi » sans rien créer) ; montant rendu nullable.
- **2025-10-26 — Fil d'actualité paiements forfaitaires** — Page : `/feed/`. Filtre sur un champ inexistant (`nom_designation` au lieu de `nom`), modalités « mixte » omises, année courante et `numeroDiameX` ignorés (montants ≠ tableau de bord).
- **2025-10-23 — Plannings : dates décalées d'un jour** (import avec `make_aware`, filtre SQL `AT TIME ZONE`, `new Date(string)` en JavaScript). Règles dans `TIMEZONE_GUIDE.md`.
- **2025-10-23 — Compteurs par modalité de paiement** non mis à jour avec les filtres géographiques (méthode validée dans `CLAUDE.md`).

## Limites

- Les sections de `CLAUDE.md` qui décrivent des modules livrés plutôt que des bugs ne sont pas reprises.
- Le git ne contient que 46 commits : il a peu servi. Les commits « Compteurs de tête » du 2026-10-28 sont des évolutions, pas des bugs.
- Cette liste est une reconstitution : je n'ai pas relu chaque fiche en entier, et certaines dates de `CLAUDE.md` (2026-01 à 2026-02) me paraissent postérieures aux fiches correspondantes.

## 2026-11-09 — Menu Documentation / page /memoire/
- **Problème** : lien « Mémoire » en double dans le menu Documentation ; le bouton « Nouvelle note » de /memoire/ ouvrait un formulaire de note propre à la Mémoire, qui faisait doublon avec /notes/.
- **Correction** : lien retiré du menu Documentation (bureau + mobile) dans `templates/base.html` ; le bouton redirige vers `notes:workspace#note-editor`, avec `knowledge:note_create` en secours si l'app notes est absente (`templates/knowledge/workspace.html`). Déployé sur le VPS (.bak-20261109-024410) puis gunicorn rechargé par kill -HUP : les templates sont en cache en prod, un simple envoi ne suffit pas.

## 2026-11-09 — Gestionnaire de fichiers (/fichiers/) sur logistique.hydria.mg
- **Bug** : Server Error 500 sur https://logistique.hydria.mg/fichiers/ : `NoReverseMatch: 'knowledge' is not a registered namespace` (`apps/filemanager/origins.py` construit les liens des pièces jointes de la Mémoire, absente de `hydria.urls_logistique`).
- **Correction** : `/fichiers/` retiré des chemins redirigés vers le sous-domaine logistique et, sur logistique.hydria.mg, redirection vers `MAIN_SITE_URL` (www.hydria.mg) dans `hydria/middleware.py`. Déployé (.bak-20261109-025752), gunicorn rechargé par kill -HUP ; www.hydria.mg/fichiers/ = 200.

## 2026-11-09 — Affectation (modal Fichiers + fiche Mémoire)
- **Bug** : dans le modal « Affecter » de /fichiers/, pas de cascade géographique (listes indépendantes, ouvrages/communes tronqués à 1000) et champs Workflow / Mots-clés absents par rapport à la fiche /memoire/<id>/#affectation, elle aussi sans cascade.
- **Correction** : formulaire commun `templates/knowledge/_assign_fields.html` + `_assign_script.html` (cascade Région > District > Commune > Ouvrage côté navigateur, remontée automatique commune→district→région et ouvrage→commune) alimenté par `apps/knowledge/assignment.py` (ouvrage→communes via PointEau). `file_assign` enregistre aussi workflow et mots-clés. Le district sert au filtrage, il n'est pas stocké. Tests `apps.filemanager` (+2). Déployé (.bak-20261109-032349), gunicorn rechargé.

## 2026-11-09 — Accueil compta (https://compta.hydria.mg/accueil/)
- **Bug** : Server Error 500 : `NoReverseMatch: Reverse for 'liaisons_libelle' not found` dans `templates/accounting/base.html` (menu « Saisie comptable », lien « Incohérences de liaison »). Le namespace `accounting` du sous-domaine compta pointe vers `apps.accounting.urls_saisie_workflow`, un sous-ensemble de routes qui ne déclarait pas cette route.
- **Correction** : route `comptabilite/liaisons-libelle/` (`liaisons_libelle`) ajoutée dans `urls_saisie_workflow.py`. Déployé (.bak-20261109-150157), gunicorn rechargé par kill -HUP ; reverse vérifié sur le VPS. Règle : toute route référencée par `base.html` ou le menu latéral doit aussi exister dans `urls_saisie_workflow.py`.

## 2026-11-09 — Modal d'édition de /comptabilite/entries/
- **Bug** : le modal « Modifier l'entrée » affichait « None » dans Info / PERS / Détail quand la valeur était vide (`escapejs` appliqué à `None`), ce qui était ensuite réenregistré dans DiameX ; DateM n'était pas modifiable.
- **Correction** : `default_if_none:''` sur les 4 champs du bouton ; champ DateM (`<input type="date">`) ajouté ; `update_entry` enregistre `date_m` (validation AAAA-MM-JJ, date pure sans fuseau) et l'envoie à Access (`DateM`) ; l'agent local `diamex_local_agent.py` accepte `DateM` (liste blanche). Déployé VPS 2026-11-09 (views.py + entries_list.html + diamex_local_agent.py ; .bak-20261109-151226 / agent .bak-20261109-151523).

## 2026-11-19 — Tarif forfaitaire : case Oui/Non, pourcentage selon le type d abonné
- **Changement** : `PointEau.est_forfaitaire` (oui/non) remplace la saisie du tarif. Pourcentage déduit du type d abonné (institutionnel 50 %, sinon 100 %) ; `pourcentage_tarif` et `tarifforfaitaire` (montant = tarif plein du type x %) restent des valeurs calculées, donc les pages de suivi et de facturation sont inchangées. Migration billing/0102.
- **Bug corrigé au passage** : `update_point_eau_api` (page consolidée) remettait `typeabonne` à `None` pour tout type autre que Kiosque, donc un institutionnel redevenait privé/public à chaque modification.
- **Dérogation** : `PointEau.pourcentage_derogatoire` (facultatif) prime sur la règle 100 % / 50 % ; la migration 0102 y a conservé les 25 pourcentages hors règle (66,67 % x23, 50 % x1, 150 % x1). Déployé VPS le 2026-11-19 (sauvegardes `.bak-20261119-091436`), 635 points à Oui, aucun montant modifié.

## 2026-11-23 — Import du CR mensuel SK 2026 vers le planning (`importer_cr_mensuel`)
- **Changement** : commande `importer_cr_mensuel` (onglet Activités -> Planning, le fichier fait foi ; onglet Plaintes -> `PointVigilance`, migration organization/0042) et page `/plannings/reparations/incoherences/` (activités « en cours » ou « planifiées » à date échue : Terminé / Replanifier / Annuler). « A planifier » devient le statut `planifie`.
- **Bug corrigé pendant l'écriture** : quand la cible n'était pas reconnue (BF1 / BF2 sans correspondance), deux lignes différentes étaient prises pour un doublon et fusionnées ; le texte de cible entre maintenant dans la clé et aucune suppression de conflit n'est faite sur une cible non résolue.
- **Déploiement VPS 2026-11-23** : urls.py, suivi_reparations.html, organization/models.py et admin.py patchés en place (.bak-20261123-204002) ; sauvegardes `~/backup_avant_import_cr_20261123-204615.sql` et `~/backup_fichesposte_avant_import_cr.sql` ; import appliqué (journaux `~/import_cr_appliquer*.log`). Reste : 16 plaintes sans ouvrage reconnu, ~305 cibles non reconnues (notées en remarque), 12 statuts vides.

## 2026-12-01 — rust.hydria.mg, calendrier des plannings : 404 sur « Modifier »

- **Page** : https://rust.hydria.mg/plannings/calendrier (bouton Modifier / Nouveau planning / Valider d'une carte), adresse /plannings/form/<id>/modifier/.
- **Bug** : le JavaScript repris du gabarit Django ouvre des pages relatives (/plannings/form/..., /plannings/validation/...) qui n'existent que sur www.hydria.mg ; la fenêtre d'impression appelait /plannings/api/employes/ (non portée).
- **Correction** (worktree web-rust/phase-3) : `rust_web/tools/convertir_gabarit_calendrier.py` réécrit ces liens vers www.hydria.mg et branche l'impression sur l'API des employés portée ; le site Rust redirige /plannings/form/* et /plannings/validation/* vers la même page sur www (`planning_calendrier::vers_www`).

## 2026-12-03 — Import des plaintes : rapprochement des participants par surnom
- **Bug** : les participants du classeur utilisent les surnoms en minuscules, tandis que la base peut les enregistrer en majuscules ; le rapprochement ne doit pas se rabattre sur le nom de famille.
- **Correction** : l’import indexe uniquement `Employe.surnom`, après normalisation insensible à la casse, aux accents et aux espaces. Un test couvre `agent test` dans Excel face à `AGENT TEST` en base.
- **Vérification** : contrôle Django et contrôle des migrations réussis ; test ciblé réussi ; import idempotent : 0 création, 35 mises à jour et 36 associations de participants. Les surnoms Fenohasina, Tongasoa et Sedera restent non rattachés, faute de correspondance dans la base.

## 2026-12-04 — Affichage mobile des réhabilitations et réparations
- **Pages** : `/organisations/rehabilitations/` et `/plannings/reparations/`.
- **Bug** : les actions de la page Réhabilitations se chevauchaient sur petit écran. Sur la page Réparations, `.drawer-content` gardait `min-width: auto`, forçant la grille de la coquille planning à 1094 px dans un viewport de 447 px.
- **Correction** : en-tête des réhabilitations organisé en grille responsive avec accès direct aux points de vigilance ; boutons de basculement placés juste au-dessus des vues. Sur le planning, `min-width: 0` appliqué au `.drawer-content` pour laisser la colonne rétrécir ; filtres et boutons de vue adaptés au mobile, tableaux conservant leur défilement horizontal local.
- **Vérification** : `manage.py check` réussi ; 23 tests ciblés de réhabilitation réussis. Test navigateur à 447 px : le `scrollWidth` est passé de 1094 à 432 px avec la correction CSS. Aucun déploiement VPS effectué.

## 2026-12-04 — Analyse dépenses/recettes : erreur 500 après retrait du niveau 0
- **Page** : `/comptabilite/analyse-depenses-recettes/`.
- **Cause** : les choix du modèle Compte ne contiennent plus le niveau 0, mais la cascade de couverture l'incluait encore ; l'accès à `libelles_niveaux[0]` déclenchait une `KeyError`.
- **Correction** : cascade limitée aux niveaux 1, 2 et 3 ; assertion de non-régression et libellé de niveau 1 liés aux choix du modèle.
- **Vérification** : `manage.py check` et les 14 tests de `apps.accounting.tests_analyse_depenses_recettes` réussis. Correctif local, non déployé.

## 2026-12-06 — Import DiameX partiel (agent) : toute la compta d'avant supprimée
- **Page** : agent DiameX local (`LANCER_AGENT_DIAMEX.bat`) -> `/comptabilite/api/import-from-access/` ; incident du 2026-12-04 (import de septembre, octobre et novembre).
- **Cause** : l'agent envoie les mois en une seule valeur `selected_months="2026-09,2026-10,2026-11"`. Le serveur lisait `request.POST.getlist('selected_months')` = `["2026-09,2026-10,2026-11"]` sans la découper ; la chaîne était rejetée (pas au format AAAA-MM), l'import passait en mode complet et le nettoyage du dernier lot supprimait toutes les écritures du fichier absentes de l'envoi, c'est-à-dire tout sauf les mois choisis. Avec un seul mois coché, pas de bug.
- **Correction** : `_split_selected_import_months` découpe chaque valeur sur les virgules (aussi pour l'import par bases) ; si des mois sont envoyés mais qu'aucun n'est lisible, l'import est refusé (400 JSON, rien modifié) au lieu de basculer en import complet.
- **Vérification** : `apps.accounting.tests_import_mois_partiel` (3 tests, dont la reproduction exacte de l'envoi de l'agent) réussis. Données : l'utilisateur a refait un import complet le 2026-12-04, contrôle VPS du 2026-12-06 : 20 744 écritures, tous les mois présents, 18 412 scans web rattachés ; aucune écriture en partie double ni lien carburant n'était concerné. Liaisons par libellé (IDXls) des lignes supprimées à recalculer. Déployé VPS le 2026-12-06 (views.py.bak-20261206-141850).

## 2026-12-06 — Pilote impression terrain, onglet Tournées
- **Bug** : l'action « Générer les tournées » renvoyait seulement le nombre créé, sans la liste ; la page aurait planté en redessinant le tableau (`tournees` absent). Repéré lors de la vérification sur le serveur, avant toute utilisation.
- **Correction** : la réponse de `generer` inclut `tournees` (`views_pilote.api_tournees`) ; test ajouté dans `tests_pilote`.

## 2026-12-21 — Paie : 4 défauts relevés en portant les pages sur rust.hydria.mg
- **Grilles salariales** (`/employes/grilles-salariales/`, `views_grilles_salariales.py`) : l'export Excel des modèles plantait (500) dès qu'un modèle avait une organisation (`template.organisation.nom`, le champ est `nom_organisation`) ; même erreur dans le message d'incompatibilité d'organisation de la cartographie. **Correction** : `nom_organisation` aux deux endroits.
- **Revalorisations** (`views_revalorisation.api_revalorisation_update_employe`) : la mise à jour des dates d'embauche / de débauchage depuis la page plantait toujours (`accessible_organisation_ids` jamais défini, NameError -> 500). **Correction** : variable calculée par `_get_request_accessible_organisation_ids` comme dans les autres vues.
- **Indemnités** (`planning/views_indemnites.py` : hors zone, liste des indemnités, retour des indemnités) : mois affichés en anglais (« December 2026 ») car `strftime('%B %Y')` sans locale. **Correction** : `_libelle_mois` (« Décembre 2026 ») ; site Rust aligné (`indemnites_hors_zone.rs`).
- **Frais médicaux / famille** (`views_famille.api_ajouter_membre_famille`) : message « doit Ãªtre » (texte mal encodé). **Correction** : « doit être ».
- **Vérification** : essai sur la copie `hydria_cpt_r` dans une transaction annulée : export des modèles 200 (xlsx), mise à jour d'employé 200, mois « Décembre 2026 / Novembre 2026 », message correct.
