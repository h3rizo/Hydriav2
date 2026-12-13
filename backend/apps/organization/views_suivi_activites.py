"""Suivi des activités hors ouvrage (avec suite à donner) et points de vigilance transverses
(sans suite à donner).

Accès : les directeurs voient et modifient tout ; les autres employés voient seulement les
lignes qui les concernent (responsable ou employé suivi), en lecture seule.
"""
import calendar
import datetime as dt
import json
import tempfile
from collections import Counter
from urllib.parse import urlencode

from django import forms
from django.contrib import messages
from django.db.models import Q
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.employees.models import Employe
from apps.employees.permissions import employe_required, is_directeur_poste

from .models_suivi_activites import (
    ActivitePeriodique, ActiviteSuivie, CommentaireActiviteSuivie, PointVigilanceTransverse,
)
from .services_suivi_activites import (
    generer_occurrences, importer_classeur, propager_aux_occurrences_a_venir, rattacher_activite,
)
from .views_rehabilitation import JOURS_FR, MOIS_FR, _decaler_mois, _parse_mois

CLASSES_STATUT = {
    'a_faire': 'badge-ghost', 'en_cours': 'badge-primary', 'en_attente': 'badge-warning',
    'fait': 'badge-success', 'abandonne': 'badge-error',
}
CLASSES_VIGILANCE = {'ouvert': 'badge-warning', 'leve': 'badge-success'}
NB_MOIS_CALENDRIER = 6


def _voit_tout(request):
    return bool(request.user.is_superuser or is_directeur_poste(request.user))


def _refuser_si_lecture_seule(request):
    if not _voit_tout(request):
        return JsonResponse({'success': False, 'message': 'Modification réservée aux directeurs'}, status=403)
    return None


def _employes_actifs():
    return Employe.objects.filter(date_debauchage__actif=True).order_by('surnom', 'nom')


class _ChampEmploye(forms.ModelChoiceField):
    def label_from_instance(self, employe):
        return employe.surnom or employe.nom


def _champ_employe(label):
    return _ChampEmploye(queryset=_employes_actifs(), required=False, label=label)


class ActiviteSuivieForm(forms.ModelForm):
    employe_suivi = _champ_employe("Employé suivi")
    responsable = _champ_employe("Responsable")

    class Meta:
        model = ActiviteSuivie
        fields = ['mission', 'domaine', 'base', 'resultat_attendu', 'livrable', 'echeance', 'echeance_libelle',
                  'statut', 'date_realisation', 'avancement', 'suite_a_donner', 'difficultes', 'employe_suivi',
                  'employe_suivi_libelle', 'responsable', 'responsable_libelle']
        widgets = {
            'echeance': forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'),
            'date_realisation': forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'),
            **{n: forms.Textarea(attrs={'rows': 3}) for n in (
                'resultat_attendu', 'livrable', 'avancement', 'suite_a_donner', 'difficultes')},
        }


class ActivitePeriodiqueForm(forms.ModelForm):
    employe_suivi = _champ_employe("Employé suivi")
    responsable = _champ_employe("Responsable")

    class Meta:
        model = ActivitePeriodique
        fields = ['mission', 'domaine', 'base', 'periodicite', 'mois_echeance', 'jour_echeance',
                  'date_debut', 'date_fin', 'anticipation_jours', 'active', 'resultat_attendu', 'livrable',
                  'responsable', 'responsable_libelle', 'employe_suivi', 'employe_suivi_libelle']
        widgets = {
            'date_debut': forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'),
            'date_fin': forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'),
            'resultat_attendu': forms.Textarea(attrs={'rows': 3}),
            'livrable': forms.Textarea(attrs={'rows': 3}),
        }

    def clean(self):
        donnees = super().clean()
        periodicite = donnees.get('periodicite')
        rang = donnees.get('mois_echeance')
        if periodicite and rang is not None:
            n = ActivitePeriodique.MOIS_PAR_PERIODE[periodicite]
            if not 1 <= rang <= 2 * n:
                self.add_error('mois_echeance', f"Entre 1 et {2 * n} pour une périodicité {periodicite}.")
        jour = donnees.get('jour_echeance')
        if jour is not None and not 1 <= jour <= 31:
            self.add_error('jour_echeance', "Entre 1 et 31.")
        if donnees.get('date_fin') and donnees.get('date_debut') and donnees['date_fin'] < donnees['date_debut']:
            self.add_error('date_fin', "Antérieure à la date de début.")
        return donnees


class PointVigilanceTransverseForm(forms.ModelForm):
    employe = _champ_employe("Employé concerné")
    activite = forms.ModelChoiceField(queryset=ActiviteSuivie.objects.all(), required=False, label="Activité liée")

    class Meta:
        model = PointVigilanceTransverse
        fields = ['description', 'domaine', 'date_signalement', 'statut', 'date_levee',
                  'employe', 'employe_libelle', 'activite', 'remarque']
        widgets = {
            'date_signalement': forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'),
            'date_levee': forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'),
            'description': forms.Textarea(attrs={'rows': 3}),
            'remarque': forms.Textarea(attrs={'rows': 3}),
        }


def _filtre_portee(request, champs):
    """Q limitant un non-directeur aux lignes où il est cité (un des champs employé)."""
    if _voit_tout(request):
        return Q()
    condition = Q()
    for champ in champs:
        condition |= Q(**{champ: request.employe})
    return condition


# ---------------------------------------------------------------- calendrier (échéance)

def _tri_echeance(activite):
    return (activite.echeance is None, activite.echeance or dt.date.max, activite.titre, activite.base)


def _cle_mois(annee, mois):
    return f'{annee}-{mois:02d}'


def _colonnes_calendrier(lignes, debut):
    """Une colonne par mois à partir de ``debut``, plus « sans échéance », « antérieures » et
    « plus tard » (ces deux dernières ne reçoivent pas de carte)."""
    aujourdhui = dt.date.today()
    courant = (aujourdhui.year, aujourdhui.month)
    mois_list = [_decaler_mois(*debut, i) for i in range(NB_MOIS_CALENDRIER)]
    sans, avant, apres = [], [], []
    par_mois = {m: [] for m in mois_list}
    for a in lignes:
        if a.echeance is None:
            sans.append(a)
            continue
        cle = (a.echeance.year, a.echeance.month)
        if cle in par_mois:
            par_mois[cle].append(a)
        elif cle < debut:
            avant.append(a)
        else:
            apres.append(a)
    colonnes = [{'libelle': "Sans échéance précise", 'cartes': sans, 'depot': True, 'mois': ''}]
    if avant:
        colonnes.append({'libelle': 'Antérieures', 'cartes': avant, 'depot': False, 'mois': ''})
    for annee, mois in mois_list:
        colonnes.append({
            'libelle': f'{MOIS_FR[mois - 1].capitalize()} {annee}', 'cartes': par_mois[(annee, mois)],
            'depot': True, 'mois': _cle_mois(annee, mois), 'courant': (annee, mois) == courant})
    if apres:
        colonnes.append({'libelle': 'Plus tard', 'cartes': apres, 'depot': False, 'mois': ''})
    return colonnes


def _grille_mois(lignes, annee, mois):
    """Grille d'un mois (semaines du lundi au dimanche), cartes rangées par jour d'échéance."""
    par_jour, sans = {}, []
    for a in lignes:
        if a.echeance is None:
            sans.append(a)
        elif (a.echeance.year, a.echeance.month) == (annee, mois):
            par_jour.setdefault(a.echeance.day, []).append(a)
    aujourdhui = dt.date.today()
    semaines = []
    for semaine in calendar.Calendar(firstweekday=0).monthdayscalendar(annee, mois):
        cellules = []
        for position, jour in enumerate(semaine):
            if not jour:
                cellules.append({'jour': None})
                continue
            date = dt.date(annee, mois, jour)
            cellules.append({'jour': jour, 'date': date.isoformat(), 'cartes': par_jour.get(jour, []),
                             'aujourdhui': date == aujourdhui, 'weekend': position >= 5})
        semaines.append(cellules)
    return {
        'cle': _cle_mois(annee, mois), 'libelle': f'{MOIS_FR[mois - 1].capitalize()} {annee}',
        'semaines': semaines, 'jours': JOURS_FR, 'sans': sans,
        'precedent': _cle_mois(*_decaler_mois(annee, mois, -1)),
        'suivant': _cle_mois(*_decaler_mois(annee, mois, 1)),
        'courant': _cle_mois(aujourdhui.year, aujourdhui.month),
        'nb': sum(len(v) for v in par_jour.values()),
    }


def _contexte_calendrier(request, lignes):
    aujourdhui = dt.date.today()
    debut = _parse_mois(request.GET.get('mois'), _decaler_mois(aujourdhui.year, aujourdhui.month, -1))
    contexte = {
        'debut': _cle_mois(*debut),
        'precedent': _cle_mois(*_decaler_mois(*debut, -NB_MOIS_CALENDRIER)),
        'suivant': _cle_mois(*_decaler_mois(*debut, NB_MOIS_CALENDRIER)),
    }
    zoom = request.GET.get('zoom')
    if zoom:
        contexte['zoom'] = _grille_mois(lignes, *_parse_mois(zoom, (aujourdhui.year, aujourdhui.month)))
    else:
        contexte['colonnes'] = _colonnes_calendrier(lignes, debut)
    return contexte


# ---------------------------------------------------------------- activités

@employe_required
def activites_list(request):
    generer_occurrences()
    portee = _filtre_portee(request, ('responsable', 'employe_suivi'))
    base = ActiviteSuivie.objects.filter(portee).select_related(
        'responsable', 'employe_suivi', 'activite_periodique')
    statut = request.GET.get('statut', '')
    domaine = request.GET.get('domaine', '')
    suivi = request.GET.get('suivi', '')
    recherche = (request.GET.get('q') or '').strip()
    retard = request.GET.get('retard') == '1'
    base_filtre = request.GET.get('base', '')
    periodicite = request.GET.get('periodicite', '')
    if periodicite not in ActivitePeriodique.MOIS_PAR_PERIODE and periodicite not in ('ponctuelle', 'periodique'):
        periodicite = ''
    vue = request.GET.get('vue', '')
    vue = vue if vue in ('kanban', 'calendrier') else 'tableau'

    compteurs = Counter(base.values_list('statut', flat=True))
    domaines = sorted({d for d in base.values_list('domaine', flat=True) if d})
    suivis = sorted({(a.employe_suivi_affiche) for a in base if a.employe_suivi_affiche})

    bases = sorted({b for b in base.values_list('base', flat=True) if b})

    lignes = base
    # En kanban, le statut est donné par la colonne : le filtre de statut ne s'applique pas.
    if statut in CLASSES_STATUT and vue != 'kanban':
        lignes = lignes.filter(statut=statut)
    if domaine:
        lignes = lignes.filter(domaine=domaine)
    if base_filtre:
        lignes = lignes.filter(base=base_filtre)
    if periodicite == 'ponctuelle':
        lignes = lignes.filter(activite_periodique__isnull=True)
    elif periodicite == 'periodique':
        lignes = lignes.filter(activite_periodique__isnull=False)
    elif periodicite:
        lignes = lignes.filter(activite_periodique__periodicite=periodicite)
    if recherche:
        lignes = lignes.filter(
            Q(mission__icontains=recherche) | Q(domaine__icontains=recherche)
            | Q(resultat_attendu__icontains=recherche) | Q(suite_a_donner__icontains=recherche)
            | Q(responsable_libelle__icontains=recherche) | Q(difficultes__icontains=recherche))
    lignes = list(lignes)
    if suivi:
        lignes = [a for a in lignes if a.employe_suivi_affiche == suivi]
    if retard:
        lignes = [a for a in lignes if a.est_en_retard]
    # Échéance la plus proche d'abord ; sans date à la fin.
    lignes.sort(key=_tri_echeance)

    # Filtres conservés dans les liens (changement de vue, navigation dans le calendrier).
    filtres = {k: v for k, v in (('domaine', domaine), ('base', base_filtre), ('periodicite', periodicite),
                                 ('suivi', suivi),
                                 ('q', recherche), ('retard', '1' if retard else '')) if v}
    filtres_statut = dict(filtres, statut=statut) if statut in CLASSES_STATUT else filtres

    statuts = dict(ActiviteSuivie.STATUT_CHOICES)
    return render(request, 'organization/suivi_activites_list.html', {
        'title': "Suivi des activités hors ouvrage",
        'lignes': lignes,
        'total': sum(compteurs.values()),
        'compteurs': [(code, statuts[code], compteurs.get(code, 0), CLASSES_STATUT[code]) for code in statuts],
        'statuts': ActiviteSuivie.STATUT_CHOICES,
        'classes_statut': CLASSES_STATUT,
        'domaines': domaines, 'suivis': suivis,
        'filtre_statut': statut, 'filtre_domaine': domaine, 'filtre_suivi': suivi,
        'recherche': recherche, 'retard': retard,
        'en_retard_total': sum(1 for a in base if a.est_en_retard),
        'peut_modifier': _voit_tout(request),
        'vue': vue, 'bases': bases, 'filtre_base': base_filtre,
        'periodicites': ActivitePeriodique.PERIODICITE_CHOICES, 'filtre_periodicite': periodicite,
        'nb_periodiques': ActivitePeriodique.objects.filter(active=True).count(),
        'filtres_qs': urlencode(filtres_statut), 'filtres_sans_statut_qs': urlencode(filtres),
        'colonnes_kanban': [
            {'code': code, 'libelle': libelle, 'classe': CLASSES_STATUT[code],
             'cartes': [a for a in lignes if a.statut == code]}
            for code, libelle in ActiviteSuivie.STATUT_CHOICES] if vue == 'kanban' else [],
        'calendrier': _contexte_calendrier(request, lignes) if vue == 'calendrier' else {},
    })


@employe_required
def activite_detail(request, activite_id=None):
    activite = get_object_or_404(ActiviteSuivie, pk=activite_id) if activite_id else None
    peut_modifier = _voit_tout(request)
    if activite and not peut_modifier and request.employe.pk not in (
            activite.responsable_id, activite.employe_suivi_id):
        raise Http404
    if not activite and not peut_modifier:
        raise Http404
    if request.method == 'POST':
        if not peut_modifier:
            raise Http404
        form = ActiviteSuivieForm(request.POST, instance=activite)
        if form.is_valid():
            activite = form.save(commit=False)
            if 'statut' in form.changed_data:
                _dater_realisation(activite)
            activite.save()
            messages.success(request, "Activité enregistrée.")
            return redirect('organization:activite_detail', activite_id=activite.pk)
    else:
        form = ActiviteSuivieForm(instance=activite)
    return render(request, 'organization/suivi_activite_detail.html', {
        'title': activite.titre if activite else "Nouvelle activité",
        'activite': activite, 'form': form, 'peut_modifier': peut_modifier,
        'commentaires': activite.commentaires.select_related('auteur') if activite else [],
        'points_vigilance': activite.points_vigilance.all() if activite else [],
        'autres_occurrences': (activite.activite_periodique.occurrences.exclude(pk=activite.pk)
                               .order_by('-periode_debut')[:12]
                               if activite and activite.activite_periodique_id else []),
        'classes_statut': CLASSES_STATUT,
        'aujourdhui': dt.date.today().isoformat(),
    })


def _dater_realisation(activite):
    """Passage à « Fait » : date du jour si aucune ; sortie de « Fait » : date effacée."""
    if activite.statut != 'fait':
        activite.date_realisation = None
    elif not activite.date_realisation:
        activite.date_realisation = timezone.localdate()


@employe_required
@require_POST
def activite_action(request, activite_id):
    refus = _refuser_si_lecture_seule(request)
    if refus:
        return refus
    activite = get_object_or_404(ActiviteSuivie, pk=activite_id)
    try:
        data = json.loads(request.body or '{}')
    except json.JSONDecodeError:
        return JsonResponse({'success': False, 'message': 'JSON invalide'}, status=400)
    action = data.get('action')
    if action == 'statut':
        statut = data.get('statut')
        if statut not in CLASSES_STATUT:
            return JsonResponse({'success': False, 'message': 'Statut inconnu'}, status=400)
        if statut != activite.statut:
            activite.statut = statut
            _dater_realisation(activite)
    elif action == 'echeance':
        valeur = data.get('date')
        try:
            activite.echeance = dt.date.fromisoformat(valeur) if valeur else None
        except (TypeError, ValueError):
            return JsonResponse({'success': False, 'message': 'Date invalide'}, status=400)
    elif action == 'suite':
        activite.suite_a_donner = str(data.get('suite') or '').strip()[:5000]
    else:
        return JsonResponse({'success': False, 'message': 'Action inconnue'}, status=400)
    activite.save()
    return JsonResponse({'success': True, 'statut': activite.statut,
                         'libelle': activite.get_statut_display(), 'classe': CLASSES_STATUT[activite.statut]})


@employe_required
@require_POST
def activite_supprimer(request, activite_id):
    refus = _refuser_si_lecture_seule(request)
    if refus:
        return refus
    get_object_or_404(ActiviteSuivie, pk=activite_id).delete()
    messages.success(request, "Activité supprimée.")
    return redirect('organization:activites_list')


@employe_required
@require_POST
def activite_commentaire_ajouter(request, activite_id):
    refus = _refuser_si_lecture_seule(request)
    if refus:
        return refus
    activite = get_object_or_404(ActiviteSuivie, pk=activite_id)
    texte = (request.POST.get('texte') or '').strip()
    if texte:
        try:
            date = dt.date.fromisoformat(request.POST.get('date') or '')
        except ValueError:
            date = timezone.localdate()
        CommentaireActiviteSuivie.objects.create(
            activite=activite, date_commentaire=date, texte=texte[:5000], auteur=request.employe)
    return redirect('organization:activite_detail', activite_id=activite.pk)


@employe_required
@require_POST
def activite_commentaire_supprimer(request, commentaire_id):
    refus = _refuser_si_lecture_seule(request)
    if refus:
        return refus
    commentaire = get_object_or_404(CommentaireActiviteSuivie, pk=commentaire_id)
    activite_id = commentaire.activite_id
    commentaire.delete()
    return redirect('organization:activite_detail', activite_id=activite_id)


@employe_required
@require_POST
def activites_importer(request):
    """Import d'un classeur « Récap Mission » téléversé (directeurs)."""
    if not _voit_tout(request):
        raise Http404
    fichier = request.FILES.get('fichier')
    if not fichier or not fichier.name.lower().endswith('.xlsx'):
        messages.error(request, "Choisissez un classeur .xlsx.")
        return redirect('organization:activites_list')
    with tempfile.TemporaryDirectory() as dossier:
        chemin = f'{dossier}/{fichier.name.replace("/", "_").replace(chr(92), "_")}'
        with open(chemin, 'wb') as sortie:
            for morceau in fichier.chunks():
                sortie.write(morceau)
        try:
            res = importer_classeur(
                chemin, employe_suivi_nom=(request.POST.get('employe_suivi') or '').strip(),
                mettre_a_jour=request.POST.get('maj') == '1')
        except Exception as exc:  # classeur illisible : message clair plutôt qu'une 500
            messages.error(request, f"Import impossible : {exc}")
            return redirect('organization:activites_list')
    texte = (f"Import : {res['crees']} créée(s), {res['mises_a_jour']} mise(s) à jour, "
             f"{res['ignorees']} déjà importée(s).")
    if res['noms_non_rattaches']:
        texte += " Responsables non rattachés : " + ', '.join(res['noms_non_rattaches']) + '.'
    messages.success(request, texte)
    return redirect('organization:activites_list')


# ---------------------------------------------------------------- activités périodiques

def _peut_voir_periodique(request, periodique):
    return _voit_tout(request) or request.employe.pk in (periodique.responsable_id, periodique.employe_suivi_id)


@employe_required
def periodiques_list(request):
    generer_occurrences()
    aujourdhui = dt.date.today()
    periodiques = list(ActivitePeriodique.objects.filter(
        _filtre_portee(request, ('responsable', 'employe_suivi'))).select_related('responsable', 'employe_suivi'))
    # Dernière occurrence et retards par activité : une seule requête.
    occurrences = {}
    for occ in (ActiviteSuivie.objects.filter(activite_periodique__in=periodiques)
                .only('id', 'activite_periodique_id', 'periode_debut', 'echeance', 'statut')
                .order_by('periode_debut')):
        occurrences.setdefault(occ.activite_periodique_id, []).append(occ)
    for p in periodiques:
        liste = occurrences.get(p.pk, [])
        p.nb_occurrences = len(liste)
        p.derniere = liste[-1] if liste else None
        p.derniere_classe = CLASSES_STATUT.get(p.derniere.statut, 'badge-ghost') if p.derniere else ''
        p.nb_retard = sum(1 for o in liste if o.est_en_retard)
        p.nb_faites = sum(1 for o in liste if o.statut == 'fait')
        prochaine = p.debut_periode(aujourdhui)
        p.prochaine_echeance = p.echeance_pour(prochaine) if p.active else None
    return render(request, 'organization/activites_periodiques_list.html', {
        'title': "Activités périodiques",
        'periodiques': periodiques,
        'classes_statut': CLASSES_STATUT,
        'peut_modifier': _voit_tout(request),
    })


@employe_required
def periodique_detail(request, periodique_id=None):
    periodique = get_object_or_404(ActivitePeriodique, pk=periodique_id) if periodique_id else None
    peut_modifier = _voit_tout(request)
    if periodique and not _peut_voir_periodique(request, periodique):
        raise Http404
    if not periodique and not peut_modifier:
        raise Http404
    # « Rendre périodique » depuis une activité : formulaire pré-rempli, activité rattachée à l'enregistrement.
    depuis = None
    if not periodique and request.GET.get('depuis'):
        depuis = get_object_or_404(ActiviteSuivie, pk=request.GET['depuis'], activite_periodique__isnull=True)
    if request.method == 'POST':
        if not peut_modifier:
            raise Http404
        form = ActivitePeriodiqueForm(request.POST, instance=periodique)
        if form.is_valid():
            creation = periodique is None
            periodique = form.save()
            texte = "Activité périodique enregistrée."
            if depuis:
                if rattacher_activite(depuis, periodique):
                    texte += f" L'activité existante devient l'occurrence {depuis.periode_libelle}."
                else:
                    messages.warning(request, "La période de l'activité d'origine a déjà son occurrence : non rattachée.")
            if not creation and request.POST.get('propager') == '1':
                nb = propager_aux_occurrences_a_venir(periodique)
                texte += f" {nb} occurrence(s) à venir mise(s) à jour."
            nb = generer_occurrences([periodique])
            if nb:
                texte += f" {nb} occurrence(s) créée(s)."
            messages.success(request, texte)
            return redirect('organization:periodique_detail', periodique_id=periodique.pk)
    else:
        initial = {}
        if depuis:
            initial = {champ: getattr(depuis, champ) for champ in ActivitePeriodique.CHAMPS_COPIES}
            initial['mission'] = depuis.titre
            initial['date_debut'] = depuis.echeance or dt.date.today()
        elif not periodique:
            initial = {'date_debut': dt.date.today()}
        form = ActivitePeriodiqueForm(instance=periodique, initial=initial)
    occurrences = (list(periodique.occurrences.select_related('responsable').order_by('-periode_debut'))
                   if periodique else [])
    for occ in occurrences:
        occ.classe = CLASSES_STATUT.get(occ.statut, 'badge-ghost')
    return render(request, 'organization/activite_periodique_form.html', {
        'title': periodique.mission if periodique else "Nouvelle activité périodique",
        'periodique': periodique, 'form': form, 'peut_modifier': peut_modifier,
        'occurrences': occurrences, 'depuis': depuis, 'classes_statut': CLASSES_STATUT,
    })


@employe_required
@require_POST
def periodique_supprimer(request, periodique_id):
    """Supprime l'activité périodique et ses occurrences futures pas commencées ; l'historique
    (occurrences commencées ou passées) reste, en activités ponctuelles."""
    if not _voit_tout(request):
        raise Http404
    periodique = get_object_or_404(ActivitePeriodique, pk=periodique_id)
    debut_courant = periodique.debut_periode(dt.date.today())
    periodique.occurrences.filter(statut='a_faire', periode_debut__gt=debut_courant).delete()
    periodique.delete()
    messages.success(request, "Activité périodique supprimée ; l'historique des occurrences est conservé.")
    return redirect('organization:periodiques_list')


# ---------------------------------------------------------------- vigilance

@employe_required
def vigilance_list(request):
    base = PointVigilanceTransverse.objects.filter(
        _filtre_portee(request, ('employe',))).select_related('employe', 'activite')
    statut = request.GET.get('statut', 'ouvert')
    domaine = request.GET.get('domaine', '')
    recherche = (request.GET.get('q') or '').strip()
    compteurs = Counter(base.values_list('statut', flat=True))
    domaines = sorted({d for d in base.values_list('domaine', flat=True) if d})
    lignes = base
    if statut in CLASSES_VIGILANCE:
        lignes = lignes.filter(statut=statut)
    else:
        statut = ''
    if domaine:
        lignes = lignes.filter(domaine=domaine)
    if recherche:
        lignes = lignes.filter(Q(description__icontains=recherche) | Q(remarque__icontains=recherche)
                               | Q(employe_libelle__icontains=recherche))
    return render(request, 'organization/vigilance_transverse_list.html', {
        'title': "Points de vigilance (hors ouvrage)",
        'lignes': lignes, 'domaines': domaines, 'recherche': recherche,
        'filtre_statut': statut, 'filtre_domaine': domaine,
        'nb_ouverts': compteurs.get('ouvert', 0), 'nb_leves': compteurs.get('leve', 0),
        'classes': CLASSES_VIGILANCE, 'peut_modifier': _voit_tout(request),
    })


@employe_required
def vigilance_detail(request, point_id=None):
    point = get_object_or_404(PointVigilanceTransverse, pk=point_id) if point_id else None
    if not _voit_tout(request):
        raise Http404
    if request.method == 'POST':
        form = PointVigilanceTransverseForm(request.POST, instance=point)
        if form.is_valid():
            point = form.save(commit=False)
            if point.statut == 'leve' and not point.date_levee:
                point.date_levee = timezone.localdate()
            if point.statut == 'ouvert':
                point.date_levee = None
            point.save()
            messages.success(request, "Point de vigilance enregistré.")
            return redirect('organization:vigilance_list')
    else:
        form = PointVigilanceTransverseForm(
            instance=point, initial={} if point else {'date_signalement': dt.date.today()})
    return render(request, 'organization/vigilance_transverse_form.html', {
        'title': "Point de vigilance" if point else "Nouveau point de vigilance",
        'point': point, 'form': form,
    })


@employe_required
@require_POST
def vigilance_action(request, point_id):
    refus = _refuser_si_lecture_seule(request)
    if refus:
        return refus
    point = get_object_or_404(PointVigilanceTransverse, pk=point_id)
    try:
        data = json.loads(request.body or '{}')
    except json.JSONDecodeError:
        return JsonResponse({'success': False, 'message': 'JSON invalide'}, status=400)
    action = data.get('action')
    if action == 'lever':
        point.statut = 'leve'
        point.date_levee = point.date_levee or timezone.localdate()
    elif action == 'rouvrir':
        point.statut = 'ouvert'
        point.date_levee = None
    elif action == 'supprimer':
        point.delete()
        return JsonResponse({'success': True, 'supprime': True})
    else:
        return JsonResponse({'success': False, 'message': 'Action inconnue'}, status=400)
    point.save()
    return JsonResponse({'success': True, 'statut': point.statut})
