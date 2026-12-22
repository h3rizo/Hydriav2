from django.urls import path
from .views_pointage import pointage_mensuel

from .views_historique import historique_compta, modifier_ecriture_historique, reimporter_classeur_historique
from . import views_raccordement_historique

from .views_liaison_libelle import liaisons_libelle

from . import views_saisie_workflow
from . import views_restes_livrer
from . import views_analyse_couts_ouvrages
from . import views_regles_saisie
from . import views_export_access
from . import views_rapprochements


urlpatterns = [
    path('pointage-mensuel/', pointage_mensuel, name='pointage_mensuel'),
    # Sur compta.hydria.mg, '/' est pris par la redirection vers /accueil/ (urls_saisie) : le lien pointe vers la page
    # servie par l'URLconf principale (apps.accounting.urls), la meme que celle des autres pages du module.
    path('comptabilite/saisie-workflow/', views_saisie_workflow.saisie_comptable_workflow, name='saisie_comptable_workflow'),
    # Le menu latéral (compta_sidebar_menu.html) référence ces noms : sans eux, /accueil/ renvoie 500 pour les admins.
    path('comptabilite/historique-avant-2025/', historique_compta, name='historique_compta'),
    path('comptabilite/historique-avant-2025/<uuid:ecriture_id>/modifier/', modifier_ecriture_historique, name='historique_modifier'),
    path('comptabilite/historique-avant-2025/reimporter/', reimporter_classeur_historique, name='historique_reimporter'),
    path('comptabilite/historique-avant-2025/raccordement-comptes/', views_raccordement_historique.raccordement_comptes_historique, name='raccordement_comptes_historique'),
    path('comptabilite/historique-avant-2025/raccordement-comptes/api/enregistrer/', views_raccordement_historique.api_raccordement_enregistrer, name='api_raccordement_enregistrer'),
    # base.html (menu Saisie comptable) référence ce nom : sans lui, /accueil/ renvoie 500 (NoReverseMatch).
    path('comptabilite/liaisons-libelle/', liaisons_libelle, name='liaisons_libelle'),
    # Idem pour la barre du haut et le menu latéral (rapprochements). Tout lien ajouté à ces menus doit exister ici :
    # verifie par tests_urls_compta.py.
    path('comptabilite/rapprochement-caisse/', views_rapprochements.rapprochement_caisse, name='rapprochement_caisse'),
    path('comptabilite/pointage-tiers/', views_rapprochements.pointage_tiers_access, name='pointage_tiers_access'),
    path('pointage-tiers/', views_saisie_workflow.workflow_pointage_tiers, name='workflow_pointage_tiers'),
    path('pointage-tiers/api/valider/', views_saisie_workflow.api_workflow_pointage_tiers, name='api_workflow_pointage_tiers'),
    path('pointage-tiers/api/annuler/', views_saisie_workflow.api_workflow_depointage_tiers, name='api_workflow_depointage_tiers'),
    path('soldes-reels/', views_saisie_workflow.workflow_soldes_reels, name='workflow_soldes_reels'),
    path('soldes-reels/api/save/', views_saisie_workflow.api_workflow_soldes_reels_save, name='api_workflow_soldes_reels_save'),
    path('api/details-solde/', views_saisie_workflow.api_details_solde, name='api_details_solde'),
    path('api/valider/', views_saisie_workflow.api_saisie_comptable_validate, name='api_saisie_comptable_validate'),
    path('api/enregistrer/', views_saisie_workflow.api_saisie_comptable_save, name='api_saisie_comptable_save'),
    path('api/recents/', views_saisie_workflow.api_saisie_comptable_recent, name='api_saisie_comptable_recent'),
    path('api/temporaires/', views_saisie_workflow.api_saisie_temporaires_apercu, name='api_saisie_temporaires_apercu'),
    path('api/temporaires/detail/', views_saisie_workflow.api_saisie_temporaires_detail, name='api_saisie_temporaires_detail'),
    path('api/temporaires/<int:transaction_id>/modifier/', views_saisie_workflow.api_saisie_temporaire_modifier, name='api_saisie_temporaire_modifier'),
    # export vers Access depuis le panneau des transactions temporaires (agent DIAMEX local)
    path('temporaire/export-access/prepare/', views_export_access.export_to_access_prepare, name='export_to_access_prepare'),
    path('temporaire/export-access/finalize/', views_export_access.export_to_access_finalize, name='export_to_access_finalize'),
    path('api/en-attente/', views_saisie_workflow.api_saisie_comptable_pending, name='api_saisie_comptable_pending'),
    path('api/approuver/', views_saisie_workflow.api_saisie_comptable_approve, name='api_saisie_comptable_approve'),
    path('api/points-eau/', views_saisie_workflow.api_saisie_indemnites_points, name='api_saisie_indemnites_points'),
    path('api/indemnite-controle/', views_saisie_workflow.api_saisie_indemnites_controle, name='api_saisie_indemnites_controle'),
    path('api/abonne/', views_saisie_workflow.api_saisie_indemnites_abonne, name='api_saisie_indemnites_abonne'),
    # APIs de la saisie guidee fournisseur utilisee aussi sur le sous-domaine compta.
    path('regles-saisie/api/pour-compte/', views_regles_saisie.api_regle_pour_compte, name='api_regle_pour_compte_compta'),
    path('regles-saisie/api/composer/', views_regles_saisie.api_composer_compte, name='api_composer_compte_compta'),
    path('regles-saisie/api/autocomplete/', views_regles_saisie.api_ac, name='api_regles_autocomplete_compta'),
    path('regles-saisie/api/fournisseur/create/', views_regles_saisie.api_fournisseur_create, name='api_regles_fournisseur_create_compta'),
    path('regles-saisie/api/libelles/', views_regles_saisie.api_libelles, name='api_regles_libelles_compta'),
    path('regles-saisie/api/fin/', views_regles_saisie.api_fin_suggestion, name='api_regles_fin_compta'),
    path('regles-saisie/api/fournisseur/identite/', views_regles_saisie.api_fournisseur_identite, name='api_regles_fournisseur_identite_compta'),
    path('regles-saisie/api/fournisseur/adresses/', views_regles_saisie.api_fournisseur_adresses, name='api_regles_fournisseur_adresses_compta'),
    path('api/articles/designations/', views_saisie_workflow.api_saisie_articles_designations, name='api_saisie_articles_designations'),
    path('api/articles/destinations/', views_saisie_workflow.api_saisie_articles_destinations, name='api_saisie_articles_destinations'),
    path('restes-a-livrer/', views_restes_livrer.restes_a_livrer, name='restes_a_livrer'),
    path('restes-a-livrer/api/', views_restes_livrer.api_restes_a_livrer, name='api_restes_a_livrer'),
    path('restes-a-livrer/api/livraison/', views_restes_livrer.api_livraison_creer, name='api_livraison_creer'),
    path('restes-a-livrer/api/annuler/', views_restes_livrer.api_livraison_annuler, name='api_livraison_annuler'),
    path('analyse-couts-ouvrages/', views_analyse_couts_ouvrages.analyse_couts_ouvrages, name='analyse_couts_ouvrages'),
    path('analyse-couts-ouvrages/api/', views_analyse_couts_ouvrages.api_analyse_couts_ouvrages, name='api_analyse_couts_ouvrages'),
    path('analyse-couts-ouvrages/api/detail/', views_analyse_couts_ouvrages.api_analyse_couts_ouvrages_detail, name='api_analyse_couts_ouvrages_detail'),
    # analyse_couts_ouvrages.html renvoie vers la vue par commune : sans ces noms, la page renvoie 500 (NoReverseMatch).
    path('analyse-couts-communes/', views_analyse_couts_ouvrages.analyse_couts_communes, name='analyse_couts_communes'),
    path('analyse-couts-communes/api/', views_analyse_couts_ouvrages.api_analyse_couts_communes, name='api_analyse_couts_communes'),
    path('analyse-couts-communes/api/detail/', views_analyse_couts_ouvrages.api_analyse_couts_communes_detail, name='api_analyse_couts_communes_detail'),
]
