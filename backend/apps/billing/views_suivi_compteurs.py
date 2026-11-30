"""Workflows terrain pour l'etalonnage et les passages de releve manques."""
from decimal import Decimal

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods
from django.views.decorators.http import require_POST

from apps.employees.models import Employe, EmployeOuvrages
from apps.organization.models import Ouvrage
from .models import CompteurAbonne, EtalonnageCompteur, ModePaiementReleve, PointEau, Releve, RendezVousManque
from .views_releves import _get_allowed_ouvrage_ids, RELEVES_MODALITES_AUTORISEES
from apps.core.views_mobile_auth import mobile_auth_required


class EtalonnageForm(forms.Form):
    point_eau_id = forms.UUIDField()
    compteur_id = forms.UUIDField(required=False)
    date_etalonnage = forms.DateField(input_formats=['%Y-%m-%d'])
    index_mesure = forms.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal('0'))
    volume_etalon = forms.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal('0'))
    commentaire = forms.CharField(required=False, max_length=2000)


class PassageManqueForm(forms.Form):
    point_eau_id = forms.UUIDField()
    agent_id = forms.UUIDField()
    date_passage = forms.DateField(input_formats=['%Y-%m-%d'])
    motif = forms.ChoiceField(choices=RendezVousManque.MOTIF_CHOICES)
    explication = forms.CharField(required=False, max_length=2000)


class EtalonnageMobileForm(forms.Form):
    point_eau_id = forms.UUIDField()
    compteur_id = forms.UUIDField(required=False)
    date_etalonnage = forms.DateField(input_formats=['%Y-%m-%d'])
    index_mesure = forms.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal('0'))
    volume_etalon = forms.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal('0'))
    commentaire = forms.CharField(required=False, max_length=2000)
    local_uuid = forms.UUIDField()


class PassageManqueMobileForm(forms.Form):
    point_eau_id = forms.UUIDField()
    date_passage = forms.DateField(input_formats=['%Y-%m-%d'])
    motif = forms.ChoiceField(choices=RendezVousManque.MOTIF_CHOICES)
    explication = forms.CharField(required=False, max_length=2000)
    local_uuid = forms.UUIDField()


class ModePaiementMobileForm(forms.Form):
    releve_id = forms.UUIDField()
    mode = forms.ChoiceField(choices=ModePaiementReleve.MODE_CHOICES)
    passages_rates = forms.IntegerField(required=False, min_value=0, max_value=30)
    date_paiement = forms.DateField(input_formats=['%Y-%m-%d'])
    date_distribution = forms.DateField(required=False, input_formats=['%Y-%m-%d'])
    local_uuid = forms.UUIDField()


def _points_accessibles(user, ouvrage_id=None):
    allowed_ouvrage_ids = _get_allowed_ouvrage_ids(user, modalites_paiement=RELEVES_MODALITES_AUTORISEES)
    points = PointEau.objects.select_related('ouvrage').filter(ouvrage_id__in=allowed_ouvrage_ids)
    return points.filter(ouvrage_id=ouvrage_id) if ouvrage_id else points


def _agents_accessibles(user, ouvrage_id=None):
    agents = Employe.objects.filter(date_debauchage__actif=True).select_related('base').order_by('nom', 'prenom')
    if user.is_superuser:
        return agents
    ouvrages = Ouvrage.objects.filter(id__in=_get_allowed_ouvrage_ids(
        user, modalites_paiement=RELEVES_MODALITES_AUTORISEES
    ))
    if ouvrage_id:
        ouvrages = ouvrages.filter(id=ouvrage_id)
    ouvrages = ouvrages.values_list('id', flat=True)
    agent_ids = EmployeOuvrages.objects.filter(
        ouvrage_id__in=ouvrages,
        date_debut__lte=timezone.localdate(),
    ).filter(Q(date_fin__isnull=True) | Q(date_fin__gte=timezone.localdate())).values_list('employe_id', flat=True)
    return agents.filter(id__in=agent_ids).distinct()


@login_required
@require_GET
def api_recherche_abonnes_workflow(request):
    q = request.GET.get('q', '').strip()
    ouvrage_id = request.GET.get('ouvrage_id', '').strip()
    if len(q) < 2 or not ouvrage_id:
        return JsonResponse({'results': []})
    points = _points_accessibles(request.user, ouvrage_id).filter(
        Q(nomabonne__icontains=q) | Q(code_point_eau__icontains=q) | Q(idxls__icontains=q)
    ).order_by('nomabonne')[:15]
    return JsonResponse({'results': [
        {'id': str(point.id), 'label': f"{point.nomabonne} · {point.code_point_eau or point.idxls or point.id}"}
        for point in points
    ]})


@login_required
@require_GET
def api_compteurs_workflow(request, point_eau_id):
    point = get_object_or_404(_points_accessibles(request.user), pk=point_eau_id)
    compteurs = CompteurAbonne.objects.filter(point_eau=point).order_by('-date_installation', '-created_at')
    return JsonResponse({'results': [
        {'id': str(compteur.id), 'label': f"{compteur.numero} · {compteur.get_statut_display()}"}
        for compteur in compteurs
    ]})


@mobile_auth_required
@require_POST
def api_etalonnage_compteur_terrain(request):
    form = EtalonnageMobileForm(request.POST)
    if not form.is_valid():
        return JsonResponse({'success': False, 'error': 'Données d’étalonnage invalides.', 'details': form.errors.get_json_data()}, status=400)
    point = _points_accessibles(request.user).filter(pk=form.cleaned_data['point_eau_id']).first()
    compteur_id = form.cleaned_data['compteur_id']
    compteur = CompteurAbonne.objects.filter(pk=compteur_id, point_eau=point).first() if point and compteur_id else None
    if not point or (compteur_id and not compteur):
        return JsonResponse({'success': False, 'error': 'Abonné ou compteur non autorisé.'}, status=404)
    existing = EtalonnageCompteur.objects.filter(local_uuid=form.cleaned_data['local_uuid']).first()
    if existing:
        return JsonResponse({'success': True, 'id': str(existing.id), 'duplicate': True})
    entry = EtalonnageCompteur(
        point_eau=point, compteur=compteur,
        date_etalonnage=form.cleaned_data['date_etalonnage'],
        index_mesure=form.cleaned_data['index_mesure'],
        volume_etalon=form.cleaned_data['volume_etalon'],
        commentaire=form.cleaned_data['commentaire'],
        local_uuid=form.cleaned_data['local_uuid'], created_by=request.user,
    )
    entry.full_clean()
    entry.save()
    return JsonResponse({'success': True, 'id': str(entry.id), 'ecart': str(entry.ecart)})


@mobile_auth_required
@require_POST
def api_mode_paiement_terrain(request):
    """Enregistre comment l'abonné a réglé la facture d'un relevé (MVola, bureau, chez l'abonné + passages ratés).

    Idempotent par ``local_uuid`` ; un nouvel envoi pour le même relevé corrige l'enregistrement existant."""
    form = ModePaiementMobileForm(request.POST)
    if not form.is_valid():
        return JsonResponse({'success': False, 'error': 'Données du mode de paiement invalides.',
                             'details': form.errors.get_json_data()}, status=400)
    data = form.cleaned_data
    existing = ModePaiementReleve.objects.filter(local_uuid=data['local_uuid']).first()
    if existing:
        return JsonResponse({'success': True, 'id': str(existing.id), 'duplicate': True})
    releve = Releve.objects.select_related('point_eau').filter(
        pk=data['releve_id'], point_eau__in=_points_accessibles(request.user)).first()
    agent = getattr(request.user, 'employe', None)
    if not releve or not agent:
        return JsonResponse({'success': False, 'error': 'Facture ou agent non autorisé.'}, status=404)
    if releve.montant is None:
        return JsonResponse({'success': False, 'error': "Cette facture n'est pas encore calculée."}, status=400)
    if data['date_paiement'] > timezone.localdate():
        return JsonResponse({'success': False, 'error': 'La date de paiement ne peut pas être dans le futur.'}, status=400)
    # Les passages ratés n'ont de sens que pour un paiement chez l'abonné (l'agent est passé à son domicile).
    passages = (data['passages_rates'] or 0) if data['mode'] == 'abonne' else 0
    distribution = data.get('date_distribution')
    if distribution and distribution > timezone.localdate():
        return JsonResponse({'success': False, 'error': 'La date de distribution ne peut pas être dans le futur.'}, status=400)
    if distribution and distribution > data['date_paiement']:
        return JsonResponse({'success': False, 'error': 'La distribution de la facture ne peut pas être après le paiement.'}, status=400)
    entry, created = ModePaiementReleve.objects.update_or_create(
        releve=releve, defaults={
            'mode': data['mode'], 'passages_rates': passages, 'date_paiement': data['date_paiement'],
            'date_distribution': distribution,
            'agent': agent, 'created_by': request.user, 'local_uuid': data['local_uuid'],
        })
    return JsonResponse({'success': True, 'id': str(entry.id), 'libelle': entry.libelle, 'created': created})


@mobile_auth_required
@require_POST
def api_passage_manque_terrain(request):
    form = PassageManqueMobileForm(request.POST)
    if not form.is_valid():
        return JsonResponse({'success': False, 'error': 'Données du passage manqué invalides.', 'details': form.errors.get_json_data()}, status=400)
    point = _points_accessibles(request.user).filter(pk=form.cleaned_data['point_eau_id']).first()
    agent = getattr(request.user, 'employe', None)
    if not point or not agent:
        return JsonResponse({'success': False, 'error': 'Abonné ou agent non autorisé.'}, status=404)
    existing = RendezVousManque.objects.filter(local_uuid=form.cleaned_data['local_uuid']).first()
    if existing:
        return JsonResponse({'success': True, 'id': str(existing.id), 'duplicate': True})
    entry = RendezVousManque.objects.create(
        point_eau=point, agent=agent, date_passage=form.cleaned_data['date_passage'],
        motif=form.cleaned_data['motif'], explication=form.cleaned_data['explication'],
        local_uuid=form.cleaned_data['local_uuid'], created_by=request.user,
    )
    return JsonResponse({'success': True, 'id': str(entry.id)})


@login_required
@require_http_methods(['GET', 'POST'])
def etalonnages_compteurs(request):
    all_points = _points_accessibles(request.user)
    ouvrages = Ouvrage.objects.filter(id__in=all_points.values_list('ouvrage_id', flat=True).distinct()).order_by('nom_ouvrage')
    ouvrage_id = request.POST.get('ouvrage_id', '') if request.method == 'POST' else request.GET.get('ouvrage_id', '')
    selected_ouvrage = ouvrages.filter(pk=ouvrage_id).first() if ouvrage_id else None
    points = all_points.filter(ouvrage=selected_ouvrage) if selected_ouvrage else all_points.none()
    if request.method == 'POST':
        form = EtalonnageForm(request.POST)
        if form.is_valid():
            point = points.filter(pk=form.cleaned_data['point_eau_id']).first()
            compteur = CompteurAbonne.objects.filter(
                pk=form.cleaned_data['compteur_id'], point_eau=point
            ).first() if point and form.cleaned_data['compteur_id'] else None
            if not point or (form.cleaned_data['compteur_id'] and not compteur):
                messages.error(request, "Abonne ou compteur non accessible. Veuillez refaire la selection.")
            else:
                entry = EtalonnageCompteur(
                    point_eau=point,
                    compteur=compteur,
                    date_etalonnage=form.cleaned_data['date_etalonnage'],
                    index_mesure=form.cleaned_data['index_mesure'],
                    volume_etalon=form.cleaned_data['volume_etalon'],
                    commentaire=form.cleaned_data['commentaire'],
                    created_by=request.user,
                )
                entry.full_clean()
                entry.save()
                compteur_label = f"compteur {compteur.numero}" if compteur else "point d'eau sans compteur enregistré"
                messages.success(request, f"Etalonnage du {compteur_label} enregistré. Ecart : {entry.ecart} m³.")
                return redirect(f"{reverse('billing:etalonnages_compteurs')}?ouvrage_id={selected_ouvrage.id}")
        else:
            messages.error(request, "Verifiez les champs du formulaire et recommencez.")

    rows = EtalonnageCompteur.objects.filter(point_eau__in=points).select_related(
        'point_eau', 'compteur', 'created_by'
    )
    paginator = Paginator(rows, 50)
    historique = paginator.get_page(request.GET.get('page'))
    return render(request, 'billing/etalonnages_compteurs.html', {
        'title': 'Étalonnage des compteurs', 'historique': historique,
        'today': timezone.localdate(), 'ouvrages': ouvrages, 'selected_ouvrage': selected_ouvrage,
    })


@login_required
@require_http_methods(['GET', 'POST'])
def rendez_vous_manques(request):
    all_points = _points_accessibles(request.user)
    ouvrages = Ouvrage.objects.filter(id__in=all_points.values_list('ouvrage_id', flat=True).distinct()).order_by('nom_ouvrage')
    ouvrage_id = request.POST.get('ouvrage_id', '') if request.method == 'POST' else request.GET.get('ouvrage_id', '')
    selected_ouvrage = ouvrages.filter(pk=ouvrage_id).first() if ouvrage_id else None
    points = all_points.filter(ouvrage=selected_ouvrage) if selected_ouvrage else all_points.none()
    agents = _agents_accessibles(request.user, selected_ouvrage.id if selected_ouvrage else None)
    if request.method == 'POST':
        form = PassageManqueForm(request.POST)
        if form.is_valid():
            point = points.filter(pk=form.cleaned_data['point_eau_id']).first()
            agent = agents.filter(pk=form.cleaned_data['agent_id']).first()
            if not point or not agent:
                messages.error(request, "Abonne ou agent non accessible. Veuillez refaire la selection.")
            else:
                RendezVousManque.objects.create(
                    point_eau=point,
                    agent=agent,
                    date_passage=form.cleaned_data['date_passage'],
                    motif=form.cleaned_data['motif'],
                    explication=form.cleaned_data['explication'],
                    created_by=request.user,
                )
                messages.success(request, f"Passage manque enregistre pour {point.nomabonne}.")
                return redirect(f"{reverse('billing:rendez_vous_manques')}?ouvrage_id={selected_ouvrage.id}")
        else:
            messages.error(request, "Verifiez les champs du formulaire et recommencez.")

    rows = RendezVousManque.objects.filter(point_eau__in=points).select_related(
        'point_eau', 'agent', 'created_by'
    )
    paginator = Paginator(rows, 50)
    historique = paginator.get_page(request.GET.get('page'))
    return render(request, 'billing/rendez_vous_manques.html', {
        'title': 'Passages de relevé manqués', 'historique': historique,
        'agents': agents, 'today': timezone.localdate(),
        'motifs': RendezVousManque.MOTIF_CHOICES,
        'ouvrages': ouvrages, 'selected_ouvrage': selected_ouvrage,
    })
