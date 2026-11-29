"""Page « Incoherences de liaison » : lignes DiameX (707401 / 748411) que la liaison automatique par libelle
n'a pas pu rattacher a UNE facture, avec le motif et ce qu'un operateur doit corriger.

Une fois la donnee corrigee (libelle, date de facture, point d'eau coupe...), le bouton « Reevaluer » relance la
liaison : si tout concorde, la facture recoit le N°DiameX / volet et l'incoherence se referme.
"""
from collections import Counter
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods

from . import liaison_libelle as service
from .libelles_recettes import proposer_libelles
from .models import LiaisonLibelleDiameX
from .pointage_workflow import lignes_autorisees, roles_utilisateur

MAX_REEVALUATION = 500

QUE_FAIRE = {
    'ouvrage_introuvable': "Corriger le nom de l'ouvrage dans le libelle (ou ajouter l'alias de l'ouvrage).",
    'ouvrage_ambigu': "Ecrire le nom exact de l'ouvrage dans le libelle, ou ajouter un alias a l'ouvrage (page des alias d'ouvrages).",
    'idxls_absent': "Ajouter l'IDXls du point d'eau entre parentheses a la fin du libelle.",
    'plusieurs_factures': "Saisir une ligne par facture, avec un seul IDXls entre parentheses.",
    'idxls_inconnu': "Verifier l'IDXls dans le libelle ou le rattachement du point d'eau a l'ouvrage.",
    'idxls_double': "Deux points d'eau portent cet IDXls dans l'ouvrage : corriger l'un des deux.",
    'date_absente': "Ajouter le mois de paiement dans le libelle (MM/AAAA ou JJ/MM/AAAA).",
    'aucune_facture': "Demander aux employes : point d'eau coupe (a enregistrer comme coupe) ou date de facture changee (a corriger dans Hydria).",
    'facture_ambigue': "Plusieurs factures conviennent : pointer cette ligne a la main sur la bonne facture.",
    'montant_different': "Demander aux employes l'explication de l'ecart (paiement partiel, erreur de saisie, facture recalculee).",
    'point_coupe': "Enregistrer le point d'eau comme coupe pour qu'Hydria ne le recouvre plus, ou corriger la remarque du releve.",
    'deja_pointe': "La facture est deja pointee sur une autre ecriture : verifier le doublon ou le montant saisi.",
}


def _peut_agir(user):
    return bool(user.is_superuser or roles_utilisateur(user))


def _perimetre(user):
    return LiaisonLibelleDiameX.objects.filter(
        statut='incoherence', ecriture__in=lignes_autorisees(user).values('pk'))


@login_required
@require_http_methods(['GET', 'POST'])
def liaisons_libelle(request):
    params = request.POST if request.method == 'POST' else request.GET
    motif = params.get('motif', '')
    qs = _perimetre(request.user)
    retour = request.path + ('?' + urlencode({'motif': motif}) if motif else '')

    if request.method == 'POST':
        if not _peut_agir(request.user):
            messages.error(request, "Lecture seule : votre poste ne permet pas de relancer la liaison.")
            return redirect(retour)
        cibles = qs.select_related('ecriture')
        if params.get('id'):
            cibles = cibles.filter(pk=params.get('id'))
        elif motif:
            cibles = cibles.filter(motif=motif)
        ecritures = [item.ecriture for item in cibles[:MAX_REEVALUATION]]
        bilan = service.traiter(ecritures, appliquer=True)
        messages.success(
            request, f"{len(ecritures)} ligne(s) reevaluee(s) : {bilan[service.LIEE]} liee(s), "
                     f"{bilan[service.INCOHERENCE]} encore en incoherence, {bilan['resolue']} resolue(s).")
        return redirect(retour)

    compteurs = Counter(qs.values_list('motif', flat=True))
    if motif:
        qs = qs.filter(motif=motif)
    page = Paginator(qs.select_related('ecriture').order_by('-ecriture__date_m', '-ecriture_id'), 25).get_page(
        params.get('page'))
    for item in page:
        item.motif_libelle = service.MOTIFS.get(item.motif, item.motif)
        item.que_faire = QUE_FAIRE.get(item.motif, '')
        try:
            item.aide = proposer_libelles(item.ecriture)
        except Exception:  # noqa: BLE001 - l'aide ne doit jamais faire tomber la page
            item.aide = None
    motifs = [{'code': code, 'libelle': service.MOTIFS.get(code, code), 'nombre': nombre}
              for code, nombre in sorted(compteurs.items(), key=lambda kv: -kv[1])]
    return render(request, 'accounting/liaisons_libelle.html', {
        'page': page, 'motif': motif, 'motifs': motifs, 'total': sum(compteurs.values()),
        'peut_agir': _peut_agir(request.user), 'date_debut': service.date_debut(),
        'seuil': service.seuil_points_eau(),
        'query': urlencode({'motif': motif}) if motif else '',
    })
