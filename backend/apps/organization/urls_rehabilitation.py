"""Routes du suivi des plaintes et réhabilitations.

Montées sous organisations/rehabilitations/ sur le site principal (anciennes
adresses, redirigées) et sous rehabilitations/ sur ouvrages.hydria.mg, avec le
même namespace « organization » pour que les gabarits marchent sur les deux.
"""
from django.urls import path

from . import views_rehabilitation as vues

rehabilitation_patterns = [
    path('', vues.rehabilitation_list, name='rehabilitation_list'),
    path('nouvelle/', vues.rehabilitation_detail, name='rehabilitation_create'),
    path('api/ouvrages/<uuid:ouvrage_id>/cibles/', vues.rehabilitation_ouvrage_cibles, name='rehabilitation_ouvrage_cibles'),
    path('api/convertir-vigilances/', vues.rehabilitation_convertir_en_vigilances, name='rehabilitation_convertir_vigilances'),
    path('points-vigilance/<uuid:point_id>/action/', vues.rehabilitation_point_vigilance_action, name='rehabilitation_point_vigilance_action'),
    path('reparations/<uuid:reparation_id>/action/', vues.rehabilitation_reparation_action, name='rehabilitation_reparation_action'),
    path('commentaires/<uuid:commentaire_id>/supprimer/', vues.rehabilitation_commentaire_supprimer, name='rehabilitation_commentaire_supprimer'),
    # Pages d'autres modules : le sous-domaine ouvrages n'a pas leurs routes,
    # ces liens redirigent vers le site principal.
    path('liens/fiche-ouvrage/<uuid:ouvrage_id>/', vues.rehabilitation_lien_fiche_ouvrage, name='rehabilitation_lien_fiche_ouvrage'),
    path('liens/reparations/', vues.rehabilitation_lien_reparations, name='rehabilitation_lien_reparations'),
    path('liens/points-vigilance/', vues.rehabilitation_lien_points_vigilance, name='rehabilitation_lien_points_vigilance'),
    path('<uuid:demande_id>/commentaires/', vues.rehabilitation_commentaire_ajouter, name='rehabilitation_commentaire_ajouter'),
    path('<uuid:demande_id>/echeance/', vues.rehabilitation_changer_echeance, name='rehabilitation_changer_echeance'),
    path('<uuid:demande_id>/statut/', vues.rehabilitation_changer_statut, name='rehabilitation_changer_statut'),
    path('<uuid:demande_id>/', vues.rehabilitation_detail, name='rehabilitation_detail'),
]
