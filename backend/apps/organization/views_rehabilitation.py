"""Suivi des demandes de réhabilitation confiées à Inter Aide."""
import calendar
import datetime as dt
import json
import unicodedata
from urllib.parse import urlencode

from django import forms
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.contrib.messages import get_messages
from django.db import transaction
from django.db.models import Q
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from apps.employees.permissions import employe_required, is_directeur_poste
from apps.geography.models import Region
from apps.organization.models import PointVigilance
from apps.organization.vigilance import points_ouverts_par_ouvrage, source_conversion_plainte
from apps.planning.models_reparations import Reparation
from apps.planning.repair_classification import classify_repair_family
from apps.planning.services_absences import TZ as TZ_MG
from apps.planning.services_lecture import MODELES, champ

from apps.billing.models import PointEau
from apps.employees.models import Employe
from apps.infrastructure.models import EquipementConstitutif

from .models import CommentaireReunionRehabilitation, DemandeRehabilitation, Ouvrage
from .services_rehabilitation import donnees_hydria

CLASSES_STATUT = {
    'a_planifier': 'badge-ghost', 'planifie': 'badge-info', 'diagnostic_fait': 'badge-accent',
    'attente_skj': 'badge-warning', 'en_cours': 'badge-primary', 'fait': 'badge-success',
    'annule': 'badge-error',
}


CLASSES_URGENCE = {1: 'badge-error', 2: 'badge-warning', 3: 'badge-success'}


def _cle_scope(valeur):
    texte = unicodedata.normalize('NFKD', str(valeur or '')).casefold()
    return ''.join(char for char in texte if not unicodedata.combining(char)).strip()


def _est_inter_aide(employe):
    base = getattr(employe, 'base', None)
    organisation = getattr(base, 'organisation', None)
    return _cle_scope(getattr(organisation, 'nom_organisation', '')) == 'inter aide'


def _portee_region_utilisateur(user, employe):
    """Retourne (restriction_active, region_id) selon la base de l'employé."""
    if is_directeur_poste(user):
        return False, None

    base = getattr(employe, 'base', None)
    nom_base = _cle_scope(getattr(base, 'nom_base', ''))
    if nom_base == 'tana':
        region_cible = 'analamanga'
    elif nom_base.startswith('fenerive') or nom_base in ('vavatenina sk', 'vavatenina ia'):
        region_cible = 'analanjirofo'
    else:
        return False, None

    for region_id, nom_region in Region.objects.values_list('pk', 'nom_region'):
        if _cle_scope(nom_region) == region_cible:
            return True, str(region_id)
    return True, None


def _ouvrage_dans_region(ouvrage_ids, region_id):
    if not region_id or not ouvrage_ids:
        return False
    ouvrages = {str(ouvrage_id) for ouvrage_id in ouvrage_ids if ouvrage_id}
    regional = set(map(str, PointEau.objects.filter(
        ouvrage_id__in=ouvrages,
        parcelle__village__fokontany__commune__district__region_id=region_id,
    ).values_list('ouvrage_id', flat=True).distinct()))
    hors_region = PointEau.objects.filter(ouvrage_id__in=ouvrages).exclude(
        parcelle__village__fokontany__commune__district__region_id=region_id,
    ).exists()
    return bool(ouvrages) and ouvrages.issubset(regional) and not hors_region


def _ouvrages_dans_scope_liste(ouvrage_ids, geographie_par_ouvrage, region_id):
    return bool(ouvrage_ids) and all(
        ouvrage_id in geographie_par_ouvrage
        and geographie_par_ouvrage[ouvrage_id]
        and all(geo_region_id == region_id
                for geo_region_id, _, _ in geographie_par_ouvrage[ouvrage_id])
        for ouvrage_id in ouvrage_ids
    )


def _ouvrages_demande(demande):
    ouvrages = {demande.ouvrage_id} if demande.ouvrage_id else set()
    ouvrages.update(point.ouvrage_id for point in demande.points_eau_concernes.all() if point.ouvrage_id)
    ouvrages.update(
        equipement.ouvrage_id for equipement in demande.equipements_concernes.all()
        if equipement.ouvrage_id
    )
    return ouvrages


def _demande_autorisee(demande, restriction_active, region_id):
    if not restriction_active:
        return True
    return _ouvrage_dans_region(_ouvrages_demande(demande), region_id)


class DemandeRehabilitationForm(forms.ModelForm):
    # Cases à bascule : « non renseigné » (None) s'affiche éteint ; l'enregistrement le fixe à Oui/Non.
    commune_informee = forms.BooleanField(required=False, label="Commune informée")
    demande_visee_commune = forms.BooleanField(required=False, label="Demande visée par la commune")

    class Meta:
        model = DemandeRehabilitation
        fields = [
            'ouvrage', 'ouvrage_libelle', 'type_intervention', 'date_plainte', 'description_plainte',
            'date_traitement', 'points_eau_concernes', 'equipements_concernes', 'participants',
            'niveau_urgence',
            'statut', 'statut_precision', 'date_diagnostic', 'periode_diagnostic',
            'contexte_usagers', 'collaboration_souhaitee', 'duree_estimee_skj', 'justification',
            'commune_informee', 'commune_informee_precision', 'demande_visee_commune', 'pre_diagnostic',
            'duree_estimee_ia', 'diagnostic', 'intervention_sociale', 'suites_a_donner',
        ]
        widgets = {
            'date_diagnostic': forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'),
            'date_plainte': forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'),
            'date_traitement': forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'),
            'points_eau_concernes': forms.SelectMultiple(attrs={'size': 5}),
            'equipements_concernes': forms.SelectMultiple(attrs={'size': 5}),
            'participants': forms.SelectMultiple(attrs={'size': 5}),
            **{nom: forms.Textarea(attrs={'rows': 3}) for nom in (
                'description_plainte', 'contexte_usagers', 'collaboration_souhaitee', 'justification', 'pre_diagnostic',
                'duree_estimee_ia', 'diagnostic', 'intervention_sociale')},
            'suites_a_donner': forms.Textarea(attrs={'rows': 5}),
        }

    def __init__(self, *args, **kwargs):
        self.region_autorisee = kwargs.pop('region_autorisee', None)
        self.restriction_region = kwargs.pop('restriction_region', False)
        super().__init__(*args, **kwargs)
        ouvrages = Ouvrage.objects.only('id', 'nom_ouvrage').order_by('nom_ouvrage')
        if self.restriction_region:
            ouvrages = ouvrages.filter(
                pointeau__parcelle__village__fokontany__commune__district__region_id=self.region_autorisee
            ).distinct() if self.region_autorisee else Ouvrage.objects.none()
        self.fields['ouvrage'].queryset = ouvrages
        self.fields['ouvrage'].required = False
        self.fields['ouvrage_libelle'].label = "Nom de l'ouvrage (non rattaché)"
        ouvrage_id = self.data.get('ouvrage') or getattr(self.instance, 'ouvrage_id', None)
        if ouvrage_id:
            self.fields['points_eau_concernes'].queryset = (
                PointEau.objects.filter(ouvrage_id=ouvrage_id)
                .select_related('type_point_eau')
                .order_by('idxls', 'nomabonne')
            )
            self.fields['equipements_concernes'].queryset = (
                EquipementConstitutif.objects.filter(ouvrage_id=ouvrage_id)
                .select_related('type_equipement')
                .order_by('nom')
            )
        else:
            self.fields['points_eau_concernes'].queryset = PointEau.objects.none()
            self.fields['equipements_concernes'].queryset = EquipementConstitutif.objects.none()
        self.fields['participants'].queryset = Employe.objects.select_related('base').order_by('surnom', 'nom')
        self.fields['participants'].label_from_instance = lambda employe: employe.surnom or employe.nom
        for nom, champ in self.fields.items():
            if isinstance(champ.widget, forms.CheckboxInput):
                champ.widget.attrs['class'] = 'toggle toggle-success'
            elif isinstance(champ.widget, forms.SelectMultiple):
                champ.widget.attrs['class'] = 'select select-bordered w-full min-h-32'
            elif isinstance(champ.widget, forms.Select):
                champ.widget.attrs['class'] = 'select select-bordered w-full'
            elif isinstance(champ.widget, forms.Textarea):
                champ.widget.attrs['class'] = 'textarea textarea-bordered w-full'
            else:
                champ.widget.attrs['class'] = 'input input-bordered w-full'

    def clean(self):
        data = super().clean()
        if not data.get('ouvrage') and not (data.get('ouvrage_libelle') or '').strip():
            raise forms.ValidationError("Choisissez un ouvrage ou saisissez son nom.")
        ouvrage = data.get('ouvrage')
        if ouvrage:
            if any(point.ouvrage_id != ouvrage.pk for point in data.get('points_eau_concernes', [])):
                self.add_error('points_eau_concernes', "Les points d'eau doivent appartenir à l'ouvrage choisi.")
            if any(equipement.ouvrage_id != ouvrage.pk for equipement in data.get('equipements_concernes', [])):
                self.add_error('equipements_concernes', "Les équipements doivent appartenir à l'ouvrage choisi.")
        return data

    def save(self, commit=True):
        demande = super().save(commit=False)
        # Commune / district : lus dans la géographie de l'ouvrage rattaché (plus de saisie à la main).
        if demande.ouvrage_id:
            geo = (PointEau.objects.filter(ouvrage_id=demande.ouvrage_id)
                   .values_list('parcelle__village__fokontany__commune__nom_commune',
                                'parcelle__village__fokontany__commune__district__nom_district')
                   .first())
            if geo and geo[0]:
                demande.commune_libelle, demande.district_libelle = geo[0], geo[1] or ''
        if commit:
            demande.save()
            self.save_m2m()
        return demande


def _pastilles(form, champ, classes):
    """Choix d'un champ à choix fermé sous forme de pastilles colorées (boutons radio)."""
    actuel = form[champ].value()
    actuel = '' if actuel is None else str(actuel)
    return [{'valeur': v, 'libelle': lib, 'classe': classes.get(v, ''), 'coche': str(v) == actuel}
            for v, lib in form.fields[champ].choices if v != '']


MOIS_FR = ['janvier', 'février', 'mars', 'avril', 'mai', 'juin', 'juillet', 'août',
           'septembre', 'octobre', 'novembre', 'décembre']
NB_MOIS_CALENDRIER = 6
STATUTS_CLOS = ('fait', 'annule')


def _parse_mois(valeur, defaut):
    """``YYYY-MM`` -> (année, mois) ; ``defaut`` si invalide."""
    try:
        annee, mois = (int(x) for x in (valeur or '').split('-'))
        if 1 <= mois <= 12 and 2000 <= annee <= 2100:
            return annee, mois
    except ValueError:
        pass
    return defaut


def _decaler_mois(annee, mois, delta):
    n = annee * 12 + (mois - 1) + delta
    return n // 12, n % 12 + 1


JOURS_FR = ['Lun', 'Mar', 'Mer', 'Jeu', 'Ven', 'Sam', 'Dim']


def _grille_mois(lignes, annee, mois):
    """Vue grille d'un mois (semaines du lundi au dimanche) : cartes rangées par jour d'échéance.
    ``sans`` = demandes sans date précise, déposables pour effacer l'échéance."""
    par_jour = {}
    sans = []
    for l in lignes:
        date = l['d'].date_traitement_affichee
        if date is None:
            sans.append(l)
        elif (date.year, date.month) == (annee, mois):
            par_jour.setdefault(date.day, []).append(l)
    for liste in (sans, *par_jour.values()):
        liste.sort(key=lambda l: (l['d'].niveau_urgence, l['d'].nom_affiche))
    aujourdhui = dt.date.today()
    semaines = []
    for semaine in calendar.Calendar(firstweekday=0).monthdayscalendar(annee, mois):
        cellules = []
        for i, jour in enumerate(semaine):
            if not jour:
                cellules.append({'jour': None})
                continue
            date = dt.date(annee, mois, jour)
            cellules.append({
                'jour': jour, 'date': date.isoformat(), 'cartes': par_jour.get(jour, []),
                'aujourdhui': date == aujourdhui, 'weekend': i >= 5})
        semaines.append(cellules)
    precedent, suivant = _decaler_mois(annee, mois, -1), _decaler_mois(annee, mois, 1)
    return {
        'cle': f'{annee}-{mois:02d}', 'libelle': f'{MOIS_FR[mois - 1].capitalize()} {annee}',
        'semaines': semaines, 'jours': JOURS_FR, 'sans': sans,
        'precedent': f'{precedent[0]}-{precedent[1]:02d}', 'suivant': f'{suivant[0]}-{suivant[1]:02d}',
        'courant': f'{aujourdhui.year}-{aujourdhui.month:02d}',
        'nb': sum(len(v) for v in par_jour.values()),
    }


def _colonnes_calendrier(lignes, debut):
    """Une colonne par mois (fenêtre de NB_MOIS_CALENDRIER mois à partir de ``debut``),
    plus « sans échéance », « antérieures » et « plus tard » (ces deux-là non déposables)."""
    mois_list = [_decaler_mois(*debut, i) for i in range(NB_MOIS_CALENDRIER)]
    fin = _decaler_mois(*debut, NB_MOIS_CALENDRIER)
    sans, avant, apres = [], [], []
    par_mois = {m: [] for m in mois_list}
    for l in lignes:
        date = l['d'].date_traitement_affichee
        if date is None:
            sans.append(l)
            continue
        cle = (date.year, date.month)
        if cle in par_mois:
            par_mois[cle].append(l)
        elif cle < debut:
            avant.append(l)
        else:
            apres.append(l)
    for liste in (sans, avant, apres, *par_mois.values()):
        liste.sort(key=lambda l: (l['d'].date_traitement_affichee or dt.date.max, l['d'].niveau_urgence))
    aujourdhui = dt.date.today()
    courant = (aujourdhui.year, aujourdhui.month)
    colonnes = [{'cle': 'sans', 'libelle': "Sans échéance précise", 'cartes': sans, 'depot': True,
                 'mois': '', 'icone': 'fa-calendar-xmark'}]
    if avant:
        colonnes.append({'cle': 'avant', 'libelle': 'Antérieures', 'cartes': avant, 'depot': False, 'mois': '',
                         'passe': True})
    for annee, mois in mois_list:
        colonnes.append({
            'cle': f'{annee}-{mois:02d}', 'libelle': f'{MOIS_FR[mois - 1].capitalize()} {annee}',
            'cartes': par_mois[(annee, mois)], 'depot': True, 'mois': f'{annee}-{mois:02d}',
            'courant': (annee, mois) == courant, 'passe': (annee, mois) < courant})
    if apres:
        colonnes.append({'cle': 'apres', 'libelle': 'Plus tard', 'cartes': apres, 'depot': False, 'mois': ''})
    # Colonnes masquées : vides, ou passées sans aucune demande encore ouverte (hors Fait / Annulé).
    for col in colonnes:
        ouvertes = [l for l in col['cartes'] if l['d'].statut not in STATUTS_CLOS]
        col['masquee'] = not col.get('courant') and (
            not col['cartes'] or (col.get('passe') and not ouvertes))
    return colonnes


def _compteurs_suivi_ouvrage(ouvrage_ids):
    """Compte les vigilances et réparations ouvertes pour les ouvrages affichés."""
    ouvrage_ids = set(ouvrage_ids)
    compteurs = {
        ouvrage_id: {'vigilances': 0, 'reparations': 0}
        for ouvrage_id in ouvrage_ids
    }
    if not ouvrage_ids:
        return compteurs

    vigilances = points_ouverts_par_ouvrage(ouvrage_ids)
    for ouvrage_id, points in vigilances.items():
        compteurs[ouvrage_id]['vigilances'] = len(points)

    deja_comptees = set()
    reparations = (
        Reparation.objects
        .filter(ouvrage_id__in=ouvrage_ids)
        .exclude(statut__in=('terminee', 'validee', 'annulee'))
        .values_list('id', 'ouvrage_id')
    )
    for reparation_id, ouvrage_id in reparations:
        compteurs[ouvrage_id]['reparations'] += 1
        deja_comptees.add(reparation_id)

    # Activités non validées de toutes les tables métier, de famille réparation / réhabilitation / panne.
    # Une réparation déjà comptée ci-dessus (même id) ne compte pas deux fois.
    for activite in _activites_reparation_ouvertes(ouvrage_ids):
        if activite['id'] in deja_comptees:
            continue
        compteurs[activite['ouvrage_id']]['reparations'] += 1
    return compteurs


def _activites_reparation_ouvertes(ouvrage_ids):
    """Activités non validées (est_validee faux ou vide) des ouvrages, toutes tables métier, dont la
    famille (type d'activité, fiche, remarque : repair_classification) est réparation, réhabilitation
    ou panne. Lecture par values() : ni photos, ni objets."""
    ouvrage_ids = list(ouvrage_ids)
    lignes = []
    if not ouvrage_ids:
        return lignes
    for table, modele in MODELES.items():
        c_debut, c_emp = champ(table, 'date_debut'), champ(table, 'employe')
        rows = (
            modele.objects
            .filter(ouvrage_id__in=ouvrage_ids)
            .filter(Q(est_validee__isnull=True) | Q(est_validee=False))
            .values('id', 'ouvrage_id', 'remarque', c_debut, 'fiche_poste_id', 'fiche_poste__tache',
                    'fiche_poste__type_activites__nomtype', 'type_activite__nomtype', f'{c_emp}_id',
                    f'{c_emp}__surnom', f'{c_emp}__nom_employe', f'{c_emp}__nom')
        )
        for row in rows:
            famille = classify_repair_family(
                type_name=row['fiche_poste__type_activites__nomtype'] or row['type_activite__nomtype'] or '',
                fiche_label=(row['fiche_poste__tache'] or '') if row['fiche_poste_id'] else '',
                remarque=row['remarque'] or '',
            )
            if famille not in ('reparation', 'rehabilitation', 'panne'):
                continue
            debut = row[c_debut]
            assigne = ''
            if row[f'{c_emp}_id']:
                assigne = row[f'{c_emp}__surnom'] or row[f'{c_emp}__nom_employe'] or row[f'{c_emp}__nom'] or ''
            lignes.append({
                'id': row['id'],
                'table': table,
                'ouvrage_id': row['ouvrage_id'],
                'famille': famille,
                'tache': row['fiche_poste__tache'] if row['fiche_poste_id'] else None,
                'remarque': row['remarque'] or '',
                'date_debut': debut,
                'jour': debut.astimezone(TZ_MG).date() if debut else None,
                'assigne': assigne,
            })
    lignes.sort(key=lambda l: (l['date_debut'] is None, l['date_debut']), reverse=True)
    return lignes


CHAMPS_DATES = ['date_plainte', 'date_traitement', 'date_diagnostic', 'periode_diagnostic', 'duree_estimee_skj']
CHAMPS_TEXTE = [
    'contexte_usagers', 'collaboration_souhaitee', 'justification', 'pre_diagnostic',
    'duree_estimee_ia', 'diagnostic', 'intervention_sociale',
]


@employe_required
def rehabilitation_list(request):
    filtre_statut = request.GET.get('statut', '')
    filtre_urgence = request.GET.get('urgence', '')
    filtre_region = request.GET.get('region', '')
    filtre_district = request.GET.get('district', '')
    filtre_commune = request.GET.get('commune', '')
    filtre_type = request.GET.get('type_intervention', '')
    recherche = (request.GET.get('q') or '').strip().lower()
    restriction_region, region_autorisee = _portee_region_utilisateur(request.user, request.employe)
    if restriction_region:
        filtre_region = region_autorisee or ''
    if _est_inter_aide(request.employe) and not filtre_type:
        filtre_type = 'rehabilitation_inter_aide'
    types_intervention = dict(DemandeRehabilitation.TYPE_INTERVENTION_CHOICES)
    if filtre_type not in types_intervention:
        filtre_type = ''

    vue = request.GET.get('vue')
    vue = vue if vue in ('kanban', 'calendrier') else 'tableau'
    toutes = list(
        DemandeRehabilitation.objects.select_related('ouvrage').prefetch_related(
            'commentaires_reunion', 'points_eau_concernes__type_point_eau',
            'points_eau_concernes__ouvrage', 'equipements_concernes__ouvrage', 'participants',
        )
    )
    ouvrages_par_demande = {}
    for demande in toutes:
        ouvrage_ids_demande = {demande.ouvrage_id} if demande.ouvrage_id else set()
        ouvrage_ids_demande.update(
            point.ouvrage_id for point in demande.points_eau_concernes.all() if point.ouvrage_id
        )
        ouvrage_ids_demande.update(
            equipement.ouvrage_id
            for equipement in demande.equipements_concernes.all()
            if equipement.ouvrage_id
        )
        ouvrages_par_demande[demande.pk] = ouvrage_ids_demande
    ouvrage_ids = {
        ouvrage_id
        for demande_ouvrage_ids in ouvrages_par_demande.values()
        for ouvrage_id in demande_ouvrage_ids
    }
    geographie_par_ouvrage = {}
    regions_par_id = {}
    districts_par_id = {}
    communes_par_id = {}
    if ouvrage_ids:
        geographies = (
            PointEau.objects.filter(ouvrage_id__in=ouvrage_ids)
            .values_list(
                'ouvrage_id',
                'parcelle__village__fokontany__commune__district__region_id',
                'parcelle__village__fokontany__commune__district__region__nom_region',
                'parcelle__village__fokontany__commune__district_id',
                'parcelle__village__fokontany__commune__district__nom_district',
                'parcelle__village__fokontany__commune_id',
                'parcelle__village__fokontany__commune__nom_commune',
            )
            .distinct()
        )
        for ouvrage_id, region_id, region_nom, district_id, district_nom, commune_id, commune_nom in geographies:
            if not region_id or not district_id or not commune_id:
                continue
            region_id, district_id = str(region_id), str(district_id)
            commune_id = str(commune_id)
            geographie = (region_id, district_id, commune_id)
            geographie_par_ouvrage.setdefault(ouvrage_id, set()).add(geographie)
            regions_par_id[region_id] = region_nom
            districts_par_id[(region_id, district_id)] = district_nom
            communes_par_id[commune_id] = commune_nom

    demandes_pour_filtres = [
        d for d in toutes
        if (not filtre_urgence or str(d.niveau_urgence) == filtre_urgence)
        and (not restriction_region or _ouvrages_dans_scope_liste(
            ouvrages_par_demande[d.pk], geographie_par_ouvrage, region_autorisee,
        ))
        and (not filtre_type or d.type_intervention == filtre_type)
        and (not recherche or recherche in (
            f"{d.nom_affiche} {d.commune_libelle} {d.suites_a_donner} "
            f"{d.description_plainte} {d.get_type_intervention_display()} "
            f"{d.cibles_source} {d.participants_source}"
        ).lower())
    ]
    if vue != 'kanban' and filtre_statut:
        demandes_pour_filtres = [
            d for d in demandes_pour_filtres if d.statut == filtre_statut
        ]
    if vue == 'calendrier':
        aujourdhui = dt.date.today()
        mois_courant = (aujourdhui.year, aujourdhui.month)
        demandes_pour_filtres = [
            d for d in demandes_pour_filtres
            if not (d.statut in STATUTS_CLOS and d.date_traitement_affichee
                    and (d.date_traitement_affichee.year, d.date_traitement_affichee.month) < mois_courant)
        ]

    geographies_disponibles = {
        geographie
        for demande in demandes_pour_filtres
        for ouvrage_id in ouvrages_par_demande[demande.pk]
        for geographie in geographie_par_ouvrage.get(ouvrage_id, ())
    }
    regions = sorted(
        (
            {'id': region_id, 'nom': regions_par_id[region_id]}
            for region_id in {geo_region_id for geo_region_id, _, _ in geographies_disponibles}
        ),
        key=lambda region: region['nom'].casefold(),
    )
    districts = sorted(
        (
            {'id': district_id, 'nom': districts_par_id[(region_id, district_id)]}
            for region_id, district_id in {
                (geo_region_id, geo_district_id)
                for geo_region_id, geo_district_id, _ in geographies_disponibles
            }
            if not filtre_region or region_id == filtre_region
        ),
        key=lambda district: district['nom'].casefold(),
    )
    communes = sorted(
        (
            {'id': commune_id, 'nom': communes_par_id[commune_id]}
            for geo_region_id, geo_district_id, commune_id in geographies_disponibles
            if (not filtre_region or geo_region_id == filtre_region)
            and (not filtre_district or geo_district_id == filtre_district)
        ),
        key=lambda commune: commune['nom'].casefold(),
    )

    # Les compteurs suivent les filtres géographiques, l'urgence et la recherche.
    base = [
        d for d in demandes_pour_filtres
        if (not filtre_region or any(
            geo_region_id == filtre_region
            for ouvrage_id in ouvrages_par_demande[d.pk]
            for geo_region_id, _, _ in geographie_par_ouvrage.get(ouvrage_id, ())
        ))
        and (not filtre_district or any(
            geo_district_id == filtre_district
            and (not filtre_region or geo_region_id == filtre_region)
            for ouvrage_id in ouvrages_par_demande[d.pk]
            for geo_region_id, geo_district_id, _ in geographie_par_ouvrage.get(ouvrage_id, ())
        ))
        and (not filtre_commune or (
            any(
                geo_commune_id == filtre_commune
                and (not filtre_region or geo_region_id == filtre_region)
                and (not filtre_district or geo_district_id == filtre_district)
                for ouvrage_id in ouvrages_par_demande[d.pk]
                for geo_region_id, geo_district_id, geo_commune_id
                in geographie_par_ouvrage.get(ouvrage_id, ())
            )
            if filtre_commune in communes_par_id else d.commune_libelle == filtre_commune
        ))
    ]
    if vue == 'calendrier':
        # Le calendrier ignore (et ne compte pas) les demandes closes (Fait / Annulé) datées d'un mois passé.
        aujourdhui = dt.date.today()
        mois_courant = (aujourdhui.year, aujourdhui.month)
        base = [d for d in base
                if not (d.statut in STATUTS_CLOS and d.date_traitement_affichee
                        and (d.date_traitement_affichee.year, d.date_traitement_affichee.month) < mois_courant)]
    ouvrages_concernes = set()
    ouvrages_non_rattaches = set()
    for demande in base:
        ids_ouvrages = ouvrages_par_demande[demande.pk]
        ouvrages_concernes.update(ids_ouvrages)
        if not ids_ouvrages and demande.ouvrage_libelle.strip():
            ouvrages_non_rattaches.add(_cle_scope(demande.ouvrage_libelle))
    nb_ouvrages_concernes = len(ouvrages_concernes) + len(ouvrages_non_rattaches)
    compteurs = {code: 0 for code, _ in DemandeRehabilitation.STATUT_CHOICES}
    urgences_par_statut = {code: {} for code, _ in DemandeRehabilitation.STATUT_CHOICES}
    urgences_total = {}
    for d in base:
        compteurs[d.statut] += 1
        u = urgences_par_statut[d.statut]
        u[d.niveau_urgence] = u.get(d.niveau_urgence, 0) + 1
        urgences_total[d.niveau_urgence] = urgences_total.get(d.niveau_urgence, 0) + 1

    def sous_compteurs(effectifs):
        return [(niv, effectifs[niv], CLASSES_URGENCE.get(niv, '')) for niv in sorted(effectifs)]
    # En kanban, toutes les colonnes sont visibles : le filtre de statut ne s'applique qu'au tableau
    # et au calendrier.
    demandes = base if vue == 'kanban' else [d for d in base if not filtre_statut or d.statut == filtre_statut]
    hydria = donnees_hydria([d.ouvrage_id for d in demandes])
    compteurs_ouvrage = _compteurs_suivi_ouvrage(d.ouvrage_id for d in demandes if d.ouvrage_id)
    lignes = [{
        'd': d,
        'h': hydria.get(d.ouvrage_id, {}),
        'classe': CLASSES_STATUT.get(d.statut, ''),
        'commentaires': list(d.commentaires_reunion.all()),
        'nb_points_vigilance': compteurs_ouvrage.get(d.ouvrage_id, {}).get('vigilances', 0),
        'nb_reparations_ouvertes': compteurs_ouvrage.get(d.ouvrage_id, {}).get('reparations', 0),
    } for d in demandes]
    groupe = request.GET.get('groupe')
    groupe = groupe if groupe in ('ouvrage', 'statut', 'urgence', 'aucun') else 'ouvrage'
    if vue == 'tableau' and groupe != 'aucun':
        if groupe == 'ouvrage':
            def cle(demande):
                nom = demande.nom_affiche
                identifiant = str(demande.ouvrage_id) if demande.ouvrage_id else nom.casefold()
                return (identifiant, nom.casefold(), nom, 'badge-primary')
        elif groupe == 'statut':
            ordre = {code: i for i, (code, _) in enumerate(DemandeRehabilitation.STATUT_CHOICES)}
            def cle(demande):
                return (
                    demande.statut, ordre[demande.statut], demande.get_statut_display(),
                    CLASSES_STATUT.get(demande.statut, ''),
                )
        else:
            def cle(demande):
                return (
                    demande.niveau_urgence, demande.niveau_urgence,
                    f'Urgence {demande.niveau_urgence}',
                    CLASSES_URGENCE.get(demande.niveau_urgence, ''),
                )
        for l in lignes:
            l['groupe_cle'], _, l['groupe_libelle'], l['groupe_classe'] = cle(l['d'])
        lignes.sort(key=lambda l: cle(l['d'])[1])
        effectifs = {}
        for l in lignes:
            effectifs[l['groupe_cle']] = effectifs.get(l['groupe_cle'], 0) + 1
        for l in lignes:
            l['nb_groupe'] = effectifs[l['groupe_cle']]
    for ligne in lignes:
        ligne['convertible'] = bool(
            ligne['d'].description_plainte
            and ligne['d'].type_intervention != 'rehabilitation_inter_aide'
        )
    nb_dates_plainte_manquantes = sum(not ligne['d'].date_plainte for ligne in lignes)
    colonnes = []
    if vue == 'kanban':
        for code, libelle in DemandeRehabilitation.STATUT_CHOICES:
            cartes = [l for l in lignes if l['d'].statut == code]
            colonnes.append({'code': code, 'libelle': libelle, 'classe': CLASSES_STATUT[code], 'cartes': cartes})
    calendrier = {}
    if vue == 'calendrier':
        aujourdhui = dt.date.today()
        debut = _parse_mois(request.GET.get('mois'), _decaler_mois(aujourdhui.year, aujourdhui.month, -1))
        colonnes = _colonnes_calendrier(lignes, debut)
        precedent = _decaler_mois(*debut, -NB_MOIS_CALENDRIER)
        suivant = _decaler_mois(*debut, NB_MOIS_CALENDRIER)
        calendrier = {
            'debut': f'{debut[0]}-{debut[1]:02d}',
            'precedent': f'{precedent[0]}-{precedent[1]:02d}',
            'suivant': f'{suivant[0]}-{suivant[1]:02d}',
            'sans_echeance': sum(1 for l in lignes if l['d'].date_traitement_affichee is None),
            # Filtres à conserver dans les liens de zoom / navigation.
            'qs': urlencode({k: v for k, v in (
                ('statut', filtre_statut), ('urgence', filtre_urgence), ('region', filtre_region),
                ('district', filtre_district), ('commune', filtre_commune),
                ('type_intervention', filtre_type), ('q', request.GET.get('q', '')))
                if v}),
        }
        zoom = request.GET.get('zoom')
        if zoom:
            annee_z, mois_z = _parse_mois(zoom, (aujourdhui.year, aujourdhui.month))
            calendrier['zoom'] = _grille_mois(lignes, annee_z, mois_z)
    return render(request, 'organization/rehabilitation_list.html', {
        'vue': vue, 'colonnes': colonnes, 'calendrier': calendrier,
        'title': 'Suivi des plaintes et réhabilitation',
        'lignes': lignes,
        'nb_dates_plainte_manquantes': nb_dates_plainte_manquantes,
        'nb_ouvrages_concernes': nb_ouvrages_concernes,
        'compteurs': [(code, lib, compteurs[code], CLASSES_STATUT[code], sous_compteurs(urgences_par_statut[code]))
                      for code, lib in DemandeRehabilitation.STATUT_CHOICES],
        'sous_total': sous_compteurs(urgences_total),
        'urgences': DemandeRehabilitation.URGENCE_CHOICES,
        'regions': regions,
        'districts': districts,
        'communes': communes,
        'types_intervention': DemandeRehabilitation.TYPE_INTERVENTION_CHOICES,
        'restriction_region': restriction_region,
        'statuts': DemandeRehabilitation.STATUT_CHOICES,
        'autres_filtres': urlencode({k: v for k, v in (
            ('urgence', filtre_urgence), ('region', filtre_region), ('district', filtre_district),
            ('commune', filtre_commune), ('type_intervention', filtre_type), ('q', request.GET.get('q', '')),
            ('groupe', request.GET.get('groupe', ''))) if v}),
        'groupe': groupe,
        'filtre_statut': filtre_statut, 'filtre_urgence': filtre_urgence,
        'filtre_region': filtre_region, 'filtre_district': filtre_district,
        'filtre_commune': filtre_commune, 'filtre_type': filtre_type,
        'recherche': request.GET.get('q', ''),
        'total': len(base),
    })


@employe_required
@require_POST
def rehabilitation_convertir_en_vigilances(request):
    """Convertit atomiquement les plaintes sélectionnées en points de vigilance."""
    try:
        payload = json.loads(request.body or '{}')
    except json.JSONDecodeError:
        return JsonResponse({'success': False, 'error': 'JSON invalide.'}, status=400)

    demande_ids = payload.get('demande_ids')
    if not isinstance(demande_ids, list) or not demande_ids:
        return JsonResponse({'success': False, 'error': 'Sélectionnez au moins une plainte.'}, status=400)
    if len(demande_ids) > 100 or any(not isinstance(value, str) for value in demande_ids):
        return JsonResponse({'success': False, 'error': 'Sélection invalide (100 plaintes maximum).'}, status=400)
    demande_ids = list(dict.fromkeys(demande_ids))

    demandes = list(
        DemandeRehabilitation.objects.filter(pk__in=demande_ids)
        .select_related('ouvrage')
        .prefetch_related('points_eau_concernes', 'equipements_concernes', 'participants')
    )
    if len(demandes) != len(demande_ids):
        return JsonResponse({'success': False, 'error': 'Une plainte sélectionnée est introuvable.'}, status=404)

    restriction_region, region_autorisee = _portee_region_utilisateur(request.user, request.employe)
    if any(not _demande_autorisee(demande, restriction_region, region_autorisee) for demande in demandes):
        return JsonResponse({'success': False, 'error': 'Une plainte sélectionnée est introuvable.'}, status=404)
    if any(
        not demande.description_plainte
        or demande.type_intervention == 'rehabilitation_inter_aide'
        for demande in demandes
    ):
        return JsonResponse({
            'success': False,
            'error': 'Seules les plaintes peuvent être converties en points de vigilance.',
        }, status=400)

    with transaction.atomic():
        points_crees = 0
        for demande in demandes:
            ouvrages_ids = _ouvrages_demande(demande)
            ouvrage_id = next(iter(ouvrages_ids)) if len(ouvrages_ids) == 1 else None
            cibles = ' ; '.join(filter(None, (
                demande.cibles_source.strip(),
                demande.cibles_non_rattachees.strip(),
            )))
            participants_values = [
                employe.surnom or employe.nom
                for employe in demande.participants.all()
                if employe
            ]
            participants_values.extend((
                demande.participants_non_rattaches.strip(),
                demande.participants_source.strip(),
            ))
            participants_uniques = []
            seen_participants = set()
            for valeur in participants_values:
                valeur = valeur.strip()
                cle = valeur.casefold()
                if valeur and cle not in seen_participants:
                    participants_uniques.append(valeur)
                    seen_participants.add(cle)
            participants = ', '.join(participants_uniques)
            remarques = [
                valeur for valeur in (
                    demande.import_remarques.strip(),
                    f"Source : {demande.source_import}, ligne {demande.source_ligne}"
                    if demande.source_import else '',
                    f'Cibles source : {cibles}' if cibles else '',
                    f'Participants source : {participants}' if participants else '',
                ) if valeur
            ]
            source = source_conversion_plainte(
                demande.source_import or str(demande.pk),
                demande.source_ligne if demande.source_ligne is not None else '',
            )
            _, cree = PointVigilance.objects.get_or_create(
                source=source,
                defaults={
                    'ouvrage_id': ouvrage_id,
                    'ouvrage_libelle': demande.ouvrage_libelle or (
                        demande.ouvrage.nom_ouvrage if demande.ouvrage_id else ''
                    ),
                    'cible_libelle': cibles[:255],
                    'description': demande.description_plainte,
                    'date_signalement': demande.date_plainte,
                    'suite_a_donner': demande.suites_a_donner,
                    'date_traitement': demande.date_traitement or demande.date_diagnostic,
                    'participants': participants[:255],
                    'remarque': '\n'.join(remarques),
                    'statut': 'ouvert',
                },
            )
            points_crees += int(cree)

        DemandeRehabilitation.objects.filter(pk__in=demande_ids).delete()

    return JsonResponse({
        'success': True,
        'plaintes_converties': len(demandes),
        'points_vigilance_crees': points_crees,
    })


def _modal(request):
    """Requête venant du modal de la liste (la fiche est alors rendue sans habillage de page)."""
    return request.headers.get('X-Modal') == '1' or request.GET.get('modal') == '1'


def _reparations_ouvrage_non_terminees(ouvrage_id):
    """Résumé unique des réparations/réhabilitations encore ouvertes pour une fiche ouvrage."""
    if not ouvrage_id:
        return []

    rows = []
    reparations = (
        Reparation.objects
        .filter(ouvrage_id=ouvrage_id)
        .exclude(statut__in=('terminee', 'validee', 'annulee'))
        .select_related('assigne_a')
        .order_by('-date_signalement')
    )
    for reparation in reparations:
        assigne = reparation.assigne_a
        rows.append({
            'id': str(reparation.id),
            'source': 'reparation',
            'titre': reparation.titre or reparation.description[:120] or 'Réparation',
            'description': reparation.description or '',
            'statut': reparation.get_statut_display(),
            'priorite': reparation.get_priorite_display(),
            'date_prevue': reparation.date_prevue,
            'assigne': assigne.surnom or assigne.nom_employe or assigne.nom or '' if assigne else '',
        })

    # Activités des tables métier (source « planning » : contrat inchangé, id = id de l'activité) ;
    # une réparation déjà listée ci-dessus n'apparaît pas une seconde fois.
    deja_listees = {row['id'] for row in rows}
    today = timezone.localdate()
    for activite in _activites_reparation_ouvertes([ouvrage_id]):
        if str(activite['id']) in deja_listees:
            continue
        family = activite['famille']
        date_prevue = activite['jour']
        rows.append({
            'id': str(activite['id']),
            'source': 'planning',
            'titre': activite['tache'] if activite['tache'] is not None else (
                'Réhabilitation' if family == 'rehabilitation' else 'Réparation'),
            'description': activite['remarque'],
            'statut': 'En retard' if date_prevue and date_prevue < today else (
                'Planifiée' if date_prevue and date_prevue >= today else 'En cours'),
            'priorite': '',
            'date_prevue': date_prevue,
            'assigne': activite['assigne'],
        })

    rows.sort(key=lambda row: (
        row['date_prevue'] or dt.date.min,
    ), reverse=True)
    return rows


@employe_required
def rehabilitation_detail(request, demande_id=None):
    """Fiche d'une demande (création si ``demande_id`` est None) : édition + commentaires de réunion."""
    demande = get_object_or_404(DemandeRehabilitation, pk=demande_id) if demande_id else None
    restriction_region, region_autorisee = _portee_region_utilisateur(request.user, request.employe)
    if demande and not _demande_autorisee(demande, restriction_region, region_autorisee):
        raise Http404
    modal = _modal(request)
    statut_http = 200
    if request.method == 'POST':
        form = DemandeRehabilitationForm(
            request.POST, instance=demande,
            region_autorisee=region_autorisee, restriction_region=restriction_region,
        )
        if form.is_valid():
            ouvrage = form.cleaned_data.get('ouvrage')
            if restriction_region and not _ouvrage_dans_region(
                {ouvrage.pk} if ouvrage else set(), region_autorisee
            ):
                form.add_error('ouvrage', "L'ouvrage doit appartenir à votre région.")
            else:
                demande = form.save()
                if modal:
                    return JsonResponse({'success': True, 'id': str(demande.pk)})
                messages.success(request, "Demande enregistrée.")
                return redirect('organization:rehabilitation_detail', demande_id=demande.pk)
        statut_http = 400 if modal else 200
    else:
        form = DemandeRehabilitationForm(
            instance=demande,
            region_autorisee=region_autorisee, restriction_region=restriction_region,
        )
    if modal:
        list(get_messages(request))  # purge les messages en attente : le modal ne les affiche pas
    if demande:
        demande = (
            DemandeRehabilitation.objects.select_related('ouvrage').prefetch_related(
                'points_eau_concernes__type_point_eau', 'equipements_concernes', 'participants'
            ).get(pk=demande.pk)
        )
    hydria = donnees_hydria([demande.ouvrage_id]).get(demande.ouvrage_id, {}) if demande and demande.ouvrage_id else {}
    points_vigilance = (
        PointVigilance.objects
        .filter(ouvrage_id=demande.ouvrage_id, statut='ouvert')
        .order_by('-date_signalement', '-created_at')
        if demande and demande.ouvrage_id else PointVigilance.objects.none()
    )
    reparations = _reparations_ouvrage_non_terminees(demande.ouvrage_id) if demande and demande.ouvrage_id else []
    contexte = {
        'title': demande.nom_affiche if demande else 'Nouvelle plainte ou intervention',
        'demande': demande, 'form': form, 'h': hydria, 'modal': modal,
        'ouvrages_autocomplete_data': [
            {'id': str(ouvrage['id']), 'label': ouvrage['nom_ouvrage']}
            for ouvrage in form.fields['ouvrage'].queryset.values('id', 'nom_ouvrage')
        ],
        'url_enregistrer': request.path,
        'points_vigilance': points_vigilance,
        'reparations_ouvrage': reparations,
        'classe_statut': CLASSES_STATUT.get(demande.statut, '') if demande else '',
        'classe_texte_urgence': {1: 'text-error', 2: 'text-warning', 3: 'text-success'}.get(
            demande.niveau_urgence, '') if demande else '',
        'pastilles_urgence': _pastilles(form, 'niveau_urgence', CLASSES_URGENCE),
        'pastilles_statut': _pastilles(form, 'statut', CLASSES_STATUT),
        'champs_dates': [form[n] for n in CHAMPS_DATES],
        'champs_texte': [form[n] for n in CHAMPS_TEXTE],
        'commentaires': demande.commentaires_reunion.all() if demande else [],
        'aujourdhui': dt.date.today().isoformat(),
    }
    gabarit = 'organization/rehabilitation_modal.html' if modal else 'organization/rehabilitation_detail.html'
    return render(request, gabarit, contexte, status=statut_http)


@employe_required
@require_GET
def rehabilitation_ouvrage_cibles(request, ouvrage_id):
    employe = getattr(request.user, 'employe', None)
    restriction_active, region_id = _portee_region_utilisateur(request.user, employe)
    ouvrages = Ouvrage.objects.filter(pk=ouvrage_id)
    if restriction_active:
        if not _ouvrage_dans_region([ouvrage_id], region_id):
            return JsonResponse({'success': False, 'error': "Ouvrage non autorisé."}, status=404)
        ouvrages = ouvrages.filter(
            pointeau__parcelle__village__fokontany__commune__district__region_id=region_id
        ).distinct()
    ouvrage = get_object_or_404(ouvrages, pk=ouvrage_id)
    points = PointEau.objects.filter(ouvrage=ouvrage).select_related(
        'type_point_eau'
    ).order_by('idxls', 'nomabonne')
    equipements = EquipementConstitutif.objects.filter(ouvrage=ouvrage).select_related(
        'type_equipement'
    ).order_by('nom')
    return JsonResponse({
        'success': True,
        'points_eau': [{'id': str(point.pk), 'label': str(point)} for point in points],
        'equipements': [{'id': str(equipement.pk), 'label': str(equipement)} for equipement in equipements],
    })


@employe_required
@require_POST
def rehabilitation_point_vigilance_action(request, point_id):
    """Résout, rouvre ou met à jour un point de vigilance depuis la fiche de réhabilitation."""
    point = get_object_or_404(PointVigilance, pk=point_id)
    restriction_region, region_autorisee = _portee_region_utilisateur(request.user, request.employe)
    if restriction_region and not _ouvrage_dans_region({point.ouvrage_id}, region_autorisee):
        return JsonResponse({'success': False, 'message': 'Point de vigilance introuvable'}, status=404)
    try:
        data = json.loads(request.body or '{}')
    except json.JSONDecodeError:
        return JsonResponse({'success': False, 'message': 'JSON invalide'}, status=400)

    action = data.get('action')
    if action == 'resoudre':
        point.statut = 'resolu'
        point.date_traitement = point.date_traitement or timezone.localdate()
    elif action == 'rouvrir':
        point.statut = 'ouvert'
        point.date_traitement = None
    elif action == 'suite':
        point.suite_a_donner = str(data.get('suite') or '').strip()
    elif action == 'remarque':
        point.remarque = str(data.get('remarque') or '').strip()[:5000]
    else:
        return JsonResponse({'success': False, 'message': 'Action inconnue'}, status=400)
    point.save()
    return JsonResponse({
        'success': True,
        'statut': point.statut,
        'date_traitement': point.date_traitement.isoformat() if point.date_traitement else None,
    })


@employe_required
@require_POST
def rehabilitation_reparation_action(request, reparation_id):
    """Marque une ligne de réparation/planning comme terminée ou non terminée."""
    try:
        data = json.loads(request.body or '{}')
    except json.JSONDecodeError:
        return JsonResponse({'success': False, 'message': 'JSON invalide'}, status=400)

    action = data.get('action')
    source = data.get('source')
    if action not in ('terminer', 'rouvrir'):
        return JsonResponse({'success': False, 'message': 'Action inconnue'}, status=400)

    if source == 'planning':
        # Activité d'une table métier (même id que l'ancienne ligne plannings).
        from django.db import IntegrityError
        from apps.planning.services_missions import affecter, enregistrer, objet_metier

        reparation = objet_metier(reparation_id)
        if reparation is None:
            return JsonResponse({'success': False, 'message': 'Réparation introuvable'}, status=404)
        restriction_region, region_autorisee = _portee_region_utilisateur(request.user, request.employe)
        if restriction_region and not _ouvrage_dans_region({reparation.ouvrage_id}, region_autorisee):
            return JsonResponse({'success': False, 'message': 'Réparation introuvable'}, status=404)
        terminer = action == 'terminer'
        try:
            with transaction.atomic():
                enregistrer(reparation, affecter(
                    reparation,
                    est_validee=terminer,
                    statut='termine' if terminer else 'en_cours',
                    suite_a_donner='Termine' if terminer else 'A suivre',
                ))
        except IntegrityError as exc:
            cause = getattr(exc, '__cause__', None)
            if (getattr(cause, 'sqlstate', None) or getattr(cause, 'pgcode', None)) == '23P01':
                return JsonResponse({
                    'success': False,
                    'message': "Enregistrement refusé : un employé de cette activité est absent (congé, repos, "
                               "férié...) ou déjà occupé ce jour-là.",
                }, status=409)
            return JsonResponse({'success': False, 'message': f'Enregistrement refusé : {exc}'}, status=400)
    else:
        reparation = Reparation.objects.filter(pk=reparation_id).first()
        if reparation is None:
            return JsonResponse({'success': False, 'message': 'Réparation introuvable'}, status=404)
        restriction_region, region_autorisee = _portee_region_utilisateur(request.user, request.employe)
        if restriction_region and not _ouvrage_dans_region({reparation.ouvrage_id}, region_autorisee):
            return JsonResponse({'success': False, 'message': 'Réparation introuvable'}, status=404)
        reparation.statut = 'terminee' if action == 'terminer' else 'en_cours'
        reparation.date_fin_travaux = timezone.now() if action == 'terminer' else None
        reparation.save(update_fields=['statut', 'date_fin_travaux', 'updated_at'])

    return JsonResponse({'success': True, 'action': action})


@employe_required
@require_POST
def rehabilitation_commentaire_ajouter(request, demande_id):
    demande = get_object_or_404(DemandeRehabilitation, pk=demande_id)
    restriction_region, region_autorisee = _portee_region_utilisateur(request.user, request.employe)
    if not _demande_autorisee(demande, restriction_region, region_autorisee):
        raise Http404
    texte = (request.POST.get('texte') or '').strip()
    try:
        annee, mois, jour = (int(x) for x in (request.POST.get('date_reunion') or '').split('-'))
        date_reunion = dt.date(annee, mois, jour)
    except ValueError:
        if _modal(request):
            return JsonResponse({'success': False, 'message': 'Date de réunion invalide.'}, status=400)
        messages.error(request, "Date de réunion invalide.")
        return redirect('organization:rehabilitation_detail', demande_id=demande.pk)
    if texte:
        CommentaireReunionRehabilitation.objects.create(demande=demande, date_reunion=date_reunion, texte=texte)
        if not _modal(request):
            messages.success(request, "Commentaire ajouté.")
    if _modal(request):
        return JsonResponse({'success': True})
    return redirect('organization:rehabilitation_detail', demande_id=demande.pk)


@employe_required
@require_POST
def rehabilitation_commentaire_supprimer(request, commentaire_id):
    commentaire = get_object_or_404(CommentaireReunionRehabilitation, pk=commentaire_id)
    restriction_region, region_autorisee = _portee_region_utilisateur(request.user, request.employe)
    if not _demande_autorisee(commentaire.demande, restriction_region, region_autorisee):
        if _modal(request):
            return JsonResponse({'success': False, 'message': 'Commentaire introuvable'}, status=404)
        raise Http404
    demande_id = commentaire.demande_id
    commentaire.delete()
    if _modal(request):
        return JsonResponse({'success': True})
    messages.success(request, "Commentaire supprimé.")
    return redirect('organization:rehabilitation_detail', demande_id=demande_id)


@employe_required
@require_POST
def rehabilitation_changer_statut(request, demande_id):
    """Change le statut d'une demande (glisser-déposer du kanban). Corps JSON : {statut: code}."""
    demande = DemandeRehabilitation.objects.filter(pk=demande_id).first()
    if demande is None:
        return JsonResponse({'success': False, 'message': 'Demande introuvable'}, status=404)
    restriction_region, region_autorisee = _portee_region_utilisateur(request.user, request.employe)
    if not _demande_autorisee(demande, restriction_region, region_autorisee):
        return JsonResponse({'success': False, 'message': 'Demande introuvable'}, status=404)
    try:
        statut = json.loads(request.body or '{}').get('statut')
    except json.JSONDecodeError:
        return JsonResponse({'success': False, 'message': 'JSON invalide'}, status=400)
    if statut not in dict(DemandeRehabilitation.STATUT_CHOICES):
        return JsonResponse({'success': False, 'message': 'Statut inconnu'}, status=400)
    if demande.statut != statut:
        demande.statut = statut
        demande.save(update_fields=['statut', 'updated_at'])
    return JsonResponse({'success': True, 'statut': statut, 'libelle': demande.get_statut_display()})


@employe_required
@require_POST
def rehabilitation_changer_echeance(request, demande_id):
    """Change la date de traitement utilisée dans le calendrier."""
    demande = DemandeRehabilitation.objects.filter(pk=demande_id).first()
    if demande is None:
        return JsonResponse({'success': False, 'message': 'Demande introuvable'}, status=404)
    restriction_region, region_autorisee = _portee_region_utilisateur(request.user, request.employe)
    if not _demande_autorisee(demande, restriction_region, region_autorisee):
        return JsonResponse({'success': False, 'message': 'Demande introuvable'}, status=404)
    try:
        valeur = json.loads(request.body or '{}').get('date')
    except json.JSONDecodeError:
        return JsonResponse({'success': False, 'message': 'JSON invalide'}, status=400)
    nouvelle = None
    if valeur:
        try:
            annee, mois, jour = (int(x) for x in str(valeur).split('-'))
            nouvelle = dt.date(annee, mois, jour)
        except ValueError:
            return JsonResponse({'success': False, 'message': 'Date invalide'}, status=400)
    if nouvelle:
        if demande.date_traitement != nouvelle:
            demande.date_traitement = nouvelle
            demande.save(update_fields=['date_traitement', 'updated_at'])
    elif demande.date_traitement or demande.date_diagnostic:
        demande.date_traitement = None
        demande.date_diagnostic = None
        demande.save(update_fields=['date_traitement', 'date_diagnostic', 'updated_at'])
    return JsonResponse({'success': True, 'date': nouvelle.isoformat() if nouvelle else None,
                         'libelle': nouvelle.strftime('%d/%m/%Y') if nouvelle else ''})


def _url_site_principal(request, nom, *args):
    """Adresse d'une page du site principal, absolue depuis ouvrages.hydria.mg."""
    chemin = reverse(nom, args=args, urlconf='hydria.urls')
    if getattr(request, 'is_ouvrages_subdomain', False):
        base = (getattr(settings, 'MAIN_SITE_URL', '') or 'https://www.hydria.mg').rstrip('/')
        chemin = f'{base}{chemin}'
    query = request.META.get('QUERY_STRING', '')
    return f'{chemin}?{query}' if query else chemin


@login_required
@require_GET
def rehabilitation_lien_fiche_ouvrage(request, ouvrage_id):
    return redirect(_url_site_principal(request, 'organization:ouvrage_detail', ouvrage_id))


@login_required
@require_GET
def rehabilitation_lien_reparations(request):
    return redirect(_url_site_principal(request, 'planning:suivi_reparations'))


@login_required
@require_GET
def rehabilitation_lien_points_vigilance(request):
    return redirect(_url_site_principal(request, 'planning:points_vigilance'))
