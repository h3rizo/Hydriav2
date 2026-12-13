"""
Import du compte rendu mensuel SK (classeur Excel) vers le planning.

Onglet « Activités »  -> tables d'activités (une ligne par intervention, ouvrage par ouvrage).
Onglet « Plaintes »   -> PointVigilance (organization) ; une plainte déjà traitée à une date
                         précise donne aussi une activité terminée.

Règles (le fichier est la source de vérité) :
  - une ligne du fichier « en conflit » avec une ligne NON TERMINÉE de la base (même ouvrage,
    même activité, même cible, mêmes composants, quelles que soient date et employé) remplace
    cette ligne : la ligne de la base est supprimée (ou, si elle porte des lignes de matériel,
    simplement terminée pour ne pas perdre ces lignes) ;
  - à la fin, pour chaque ouvrage du fichier, toute autre activité non terminée de la base
    (types réparation / entretien / clôture / maçonnerie...) passe à « terminé » : les seules
    activités non terminées sont celles du fichier ;
  - ré-exécutable : une ligne identique (date, employé, ouvrage, activité, cible, composants)
    est mise à jour, pas dupliquée.

Sans --appliquer : simulation complète (transaction annulée) avec le rapport des anomalies.

    python manage.py importer_cr_mensuel "C:/.../CR_mensuel_SK_2026.xlsx"
    python manage.py importer_cr_mensuel "C:/.../CR_mensuel_SK_2026.xlsx" --appliquer
"""
import collections
import datetime
import re

import openpyxl
import pytz
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.billing.models import PointEau
from apps.employees.models import Employe
from apps.employees.models_evaluation import FichePoste
from apps.infrastructure.models import EquipementConstitutif
from apps.inspections.models import ComposantTypeEquipement, ComposantTypePointEau
from apps.organization.models import Ouvrage, PointVigilance
from apps.planning.models import PlanningDetail, TypeActivite
from apps.planning import services_reparations as srep
from apps.planning.services_activites import table_pour_fiche
from apps.planning.services_lecture import MODELES, TABLES_TRAVAIL, champ
from apps.planning.services_missions import (
    MissionError, affecter, creer_activite, enregistrer, est_validee, jour as jour_activite, statut_commun,
    valeur_id,
)
from apps.planning.reparation_composants import normaliser_nom_composant as norm

TZ = pytz.timezone('Indian/Antananarivo')
SOURCE = 'CR mensuel SK 2026'
ANNEE_MIN, ANNEE_MAX = 2026, 2027

# Activités d'entretien (le reste est rangé en « Réparation »).
MOTS_ENTRETIEN = ('nettoyage', 'decapage', 'anti rouille', 'curage', 'fanarahamaso', 'graissage',
                  'entretien', 'debouchage', 'suppression des bulles')
MOTS_AUTRES = {'ag fokonolona': 'Gestion', 'collecter': 'Gestion', 'livraison': 'Gestion',
               'changement rbf': 'Gestion', 'changement smr': 'Gestion',
               'reception': 'Gestion', 'diagnostic': 'Réparation'}
TYPES_ACTIVITE_NETTOYABLES = ('reparation', 'rehabilitation', 'maconnerie', 'entretien',
                              'cloture', 'protection', 'pmh')

STATUTS = {'termine': 'termine', 'en cours': 'en_cours', 'a planifier': 'planifie',
           'planifie': 'planifie', 'annule': 'annule'}
RE_POINT_EAU = re.compile(r'^(bf|bp|bi|kiosque)\s*(\d+)(?:\s*[-_/(]?\s*(\S+))?$', re.I)
RE_DATE_TEXTE = re.compile(r'^(\d{1,2})/(\d{1,2})/+(\d{4})$')
TYPE_PE_MOTS = {'bf': ('borne',), 'bp': ('particulier',), 'bi': ('institution',), 'kiosque': ('kiosque',)}


def parser_date(valeur):
    """datetime/str -> date, ou None (anomalie). Format texte : JJ/MM/AAAA."""
    if isinstance(valeur, datetime.datetime):
        d = valeur.date()
    elif isinstance(valeur, datetime.date):
        d = valeur
    elif isinstance(valeur, str):
        m = RE_DATE_TEXTE.match(valeur.strip())
        if not m:
            return None
        try:
            d = datetime.date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        except ValueError:
            return None
    else:
        return None
    return d if ANNEE_MIN <= d.year <= ANNEE_MAX else None


def vers_datetime(d):
    return TZ.localize(datetime.datetime(d.year, d.month, d.day))


def txt(v):
    return (str(v).strip() if v is not None else '')


class Contexte:
    """Index en mémoire + rapport."""

    def __init__(self):
        self.employes = {}
        for e in Employe.objects.all():
            if e.surnom:
                self.employes.setdefault(norm(e.surnom), e)
        self.ouvrages = collections.defaultdict(list)
        for o in Ouvrage.objects.all():
            self.ouvrages[norm(o.nom_ouvrage)].append(o)
        self.ouvrages_alnum = collections.defaultdict(list)
        for k, v in self.ouvrages.items():
            self.ouvrages_alnum[re.sub(r'[^0-9a-z]', '', k)].extend(v)
        self.fiches = {}
        for f in FichePoste.objects.select_related('type_activites'):
            self.fiches.setdefault(norm(f.tache), f)
        self.types = {norm(t.nomtype): t for t in TypeActivite.objects.all()}
        self._eq_cache, self._pe_cache = {}, {}
        self.rapport = collections.defaultdict(list)
        self.creations = collections.Counter()

    def noter(self, cle, message):
        self.rapport[cle].append(message)

    # --- recherche ---
    def employe(self, nom):
        return self.employes.get(norm(nom))

    def ouvrage(self, nom):
        cle = norm(nom)
        if cle in self.ouvrages:
            return self.ouvrages[cle][0], False
        sans_ponctuation = self.ouvrages_alnum.get(re.sub(r'[^0-9a-z]', '', cle))
        if sans_ponctuation and len(sans_ponctuation) == 1:
            return sans_ponctuation[0], False
        candidats = [o for k, v in self.ouvrages.items() if k.startswith(cle + ' ') or cle.startswith(k + ' ')
                     for o in v]
        if len(candidats) == 1:
            return candidats[0], True
        return None, False

    def equipements(self, ouvrage):
        if ouvrage.pk not in self._eq_cache:
            self._eq_cache[ouvrage.pk] = list(
                EquipementConstitutif.objects.only('id', 'nom', 'type_equipement', 'ouvrage')
                .filter(ouvrage=ouvrage).select_related('type_equipement'))
        return self._eq_cache[ouvrage.pk]

    def points_eau(self, ouvrage):
        if ouvrage.pk not in self._pe_cache:
            self._pe_cache[ouvrage.pk] = list(
                PointEau.objects.only('id', 'idxls', 'nomabonne', 'type_point_eau', 'ouvrage')
                .filter(ouvrage=ouvrage).select_related('type_point_eau'))
        return self._pe_cache[ouvrage.pk]

    def fiche(self, activite):
        cle = norm(activite)
        if cle in self.fiches:
            return self.fiches[cle]
        nom_type = 'Réparation'
        if any(m in cle for m in MOTS_ENTRETIEN):
            nom_type = 'Entretien'
        else:
            for mot, t in MOTS_AUTRES.items():
                if mot in cle:
                    nom_type = t
                    break
        return CreationFiche(activite, nom_type)


class CreationFiche:
    """Fiche à créer (différée jusqu'à l'écriture réelle)."""

    def __init__(self, tache, nom_type):
        self.tache, self.nom_type, self.pk = tache, nom_type, None


def resoudre_cible(ctx, ouvrage, libelle):
    """-> ('pe', PointEau) | ('eq', Equipement) | (None, None) | ('?', message d'anomalie)."""
    lib = txt(libelle)
    if not lib or norm(lib) in ('ensemble de l ouvrage', 'ensemble de l’ouvrage', 'ensemble de l\'ouvrage'):
        return None, None
    m = RE_POINT_EAU.match(lib)
    if m:
        prefixe, numero, idxls = m.group(1).lower(), m.group(2), m.group(3)
        points = ctx.points_eau(ouvrage)
        cands = [p for p in points if (p.idxls or '').strip() in (idxls or numero, numero)]
        mots = TYPE_PE_MOTS[prefixe]
        typed = [p for p in cands if p.type_point_eau and any(w in norm(p.type_point_eau.nom_type) for w in mots)]
        cands = typed or cands
        if len(cands) == 1:
            return 'pe', cands[0]
        return '?', f"point d'eau « {lib} » : {len(cands)} correspondance(s)"
    cle = norm(lib)
    equipements = ctx.equipements(ouvrage)
    exacts = [e for e in equipements if norm(e.nom) == cle]
    if len(exacts) == 1:
        return 'eq', exacts[0]
    base = re.sub(r'\s*\d+\s*$', '', cle)
    par_type = [e for e in equipements if base and (norm(e.nom).startswith(base) or
                (e.type_equipement and norm(e.type_equipement.nom_type) == base))]
    if base == cle and len(par_type) == 1:
        return 'eq', par_type[0]
    return '?', f"équipement « {lib} » : {len(exacts) or len(par_type)} correspondance(s)"


def resoudre_composant(composant, cible, creer, ctx):
    """-> instance ComposantType* (créée si besoin quand creer=True) ou None."""
    nom = txt(composant)
    if not nom or cible[0] not in ('pe', 'eq'):
        return None
    if cible[0] == 'eq':
        type_cible = cible[1].type_equipement
        if type_cible is None:
            return None
        modele, champ = ComposantTypeEquipement, 'type_equipement'
    else:
        type_cible = cible[1].type_point_eau
        if type_cible is None:
            return None
        modele, champ = ComposantTypePointEau, 'type_point_eau'
    for c in modele.objects.filter(**{champ: type_cible}):
        if norm(c.nom_composant) == norm(nom):
            return c
    if not creer:
        ctx.creations['composant (à créer) : ' + type_cible.nom_type + ' / ' + nom] += 1
        return None
    ctx.creations['composant créé'] += 1
    return modele.objects.create(**{champ: type_cible, 'nom_composant': nom[:100]})


class Command(BaseCommand):
    help = "Importe le CR mensuel SK (onglets Activités et Plaintes) vers le planning et les points de vigilance"

    def add_arguments(self, parser):
        parser.add_argument('fichier')
        parser.add_argument('--appliquer', action='store_true', help="Écrit réellement en base (sinon simulation)")
        parser.add_argument('--sans-plaintes', action='store_true')
        parser.add_argument('--seulement-plaintes', action='store_true',
                            help="Importe uniquement l'onglet Plaintes (aucune activité n'est touchée)")
        parser.add_argument('--sans-cloture', action='store_true',
                            help="Ne pas terminer les autres activités des ouvrages concernés")

    def handle(self, *args, **opts):
        try:
            wb = openpyxl.load_workbook(opts['fichier'], data_only=True)
        except Exception as exc:
            raise CommandError(f"Fichier illisible : {exc}")
        ws_act = next((w for w in wb.worksheets if norm(w.title) == 'activites'), wb.worksheets[0])
        ws_pla = next((w for w in wb.worksheets if norm(w.title) == 'plaintes'), None)
        appliquer = opts['appliquer']
        ctx = Contexte()
        try:
            with transaction.atomic():
                if not opts['seulement_plaintes']:
                    self.importer_activites(ws_act, ctx, appliquer, opts['sans_cloture'])
                if ws_pla is not None and not opts['sans_plaintes']:
                    self.importer_plaintes(ws_pla, ctx, appliquer)
                self.afficher(ctx, appliquer)
                if not appliquer:
                    transaction.set_rollback(True)
        finally:
            pass

    # ------------------------------------------------------------------ activités
    def importer_activites(self, ws, ctx, appliquer, sans_cloture):
        lignes = [(i, r) for i, r in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2) if any(r[:8])]
        self.stdout.write(f"[INFO] Onglet Activités : {len(lignes)} ligne(s)")
        creees_ids, ouvrages_vus, cles_fichier = set(), {}, {}
        a_creer = []
        for n, r in lignes:
            date_brute, emp_nom, ouv_nom, cible_nom, activite, composant, commentaire, statut_brut = r[:8]
            d = parser_date(date_brute)
            if d is None:
                ctx.noter('Date invalide (ligne ignorée)', f"ligne {n} : {date_brute!r} / {txt(ouv_nom)} / {txt(activite)}")
                continue
            emp = ctx.employe(emp_nom)
            if emp is None:
                ctx.noter('Employé introuvable (ligne ignorée)', f"ligne {n} : {txt(emp_nom)!r}")
                continue
            ouvrage, approx = ctx.ouvrage(ouv_nom)
            if ouvrage is None:
                ctx.noter('Ouvrage introuvable (ligne ignorée)', f"ligne {n} : {txt(ouv_nom)!r}")
                continue
            if approx:
                ctx.noter('Ouvrage rapproché par préfixe', f"ligne {n} : {txt(ouv_nom)!r} -> {ouvrage.nom_ouvrage!r}")
            if not txt(activite):
                ctx.noter('Activité vide (ligne ignorée)', f"ligne {n}")
                continue
            statut = STATUTS.get(norm(statut_brut)) if txt(statut_brut) else None
            if txt(statut_brut) and statut is None:
                ctx.noter('Statut inconnu (traité « en cours »)', f"ligne {n} : {statut_brut!r}")
            if not txt(statut_brut):
                ctx.noter('Statut vide (traité « en cours »)', f"ligne {n} : {txt(ouv_nom)} / {txt(activite)} / {d}")
            statut = statut or 'en_cours'
            cible = resoudre_cible(ctx, ouvrage, cible_nom)
            note = ''
            non_resolue = cible[0] == '?'
            if cible[0] == '?':
                ctx.noter('Cible non résolue (activité importée sans cible)', f"ligne {n} : {txt(ouv_nom)} / {cible[1]}")
                note = f"Cible : {txt(cible_nom)}"
                cible = (None, None)
            elif cible[0] is None and txt(cible_nom) and norm(cible_nom) not in ('ensemble de l ouvrage',):
                note = f"Cible : {txt(cible_nom)}"
            comp = None
            if txt(composant):
                comp = resoudre_composant(composant, cible, appliquer, ctx)
                if cible[0] is None:
                    note = (note + ' ; ' if note else '') + f"Composant : {txt(composant)}"
                    ctx.noter('Composant sans cible (noté en remarque)', f"ligne {n} : {txt(composant)}")
            fiche = ctx.fiche(txt(activite))
            if isinstance(fiche, CreationFiche):
                ctx.creations[f"fiche de poste à créer ({fiche.nom_type}) : {fiche.tache}"] += 1
                if appliquer:
                    type_act = ctx.types.get(norm(fiche.nom_type)) or TypeActivite.objects.create(nomtype=fiche.nom_type)
                    ctx.types[norm(fiche.nom_type)] = type_act
                    fiche = FichePoste.objects.create(tache=fiche.tache, description=fiche.tache,
                                                      type_activites=type_act, dans_planning=True)
                    ctx.fiches[norm(fiche.tache)] = fiche
            remarque = ' ; '.join(p for p in (txt(commentaire), note) if p)
            cle = (ouvrage.pk, getattr(fiche, 'pk', None) or ('?', norm(activite)),
                   cible[1].pk if cible[0] == 'eq' else None, cible[1].pk if cible[0] == 'pe' else None,
                   comp.pk if comp else (norm(composant) if txt(composant) and cible[0] is None else None))
            ouvrages_vus[ouvrage.pk] = ouvrage
            a_creer.append(dict(n=n, date=d, emp=emp, ouvrage=ouvrage, fiche=fiche, cible=cible, comp=comp,
                                statut=statut, remarque=remarque, cle=cle, non_resolue=non_resolue,
                                cible_txt=norm(cible_nom)))

        # --- écriture ---
        nb_crees = nb_maj = nb_supp = nb_term = nb_garde_detail = 0
        deja = set()
        for item in a_creer:
            ident = (item['date'], item['emp'].pk, item['cle'], item['cible_txt'], norm(item['remarque']))
            if ident in deja:
                ctx.noter('Doublon exact dans le fichier (fusionné)', f"ligne {item['n']}")
                continue
            deja.add(ident)
            fiche_id = getattr(item['fiche'], 'pk', None)
            filtre = dict(ouvrage=item['ouvrage'], fiche_poste_id=fiche_id,
                          cible_equipement=item['cible'][1] if item['cible'][0] == 'eq' else None,
                          cible_point_eau=item['cible'][1] if item['cible'][0] == 'pe' else None)
            existants = self._activites(filtre) if fiche_id else []
            if item['comp'] is not None:
                existants = [p for p in existants if self._a_composant(p, item['comp'])]
            else:
                existants = [p for p in existants if not (p.composants_equipement.exists() or p.composants_point_eau.exists())]
            identique = [p for p in existants
                         if valeur_id(p, 'employe') == item['emp'].pk and jour_activite(p) == item['date']]
            if identique:
                cible_p = identique[0]
                nb_maj += 1
                if appliquer:
                    champs = affecter(cible_p, statut=item['statut'], remarque=item['remarque'] or cible_p.remarque)
                    enregistrer(cible_p, champs)
                creees_ids.add(cible_p.pk if appliquer else ('sim', item['n']))
                reste = [p for p in existants if p.pk != cible_p.pk]
            else:
                reste = existants
                nb_crees += 1
                if appliquer:
                    # Refonte du planning (lot 4) : création dans la table métier de la fiche.
                    p = creer_activite(
                        table_pour_fiche(item['fiche']), jour_=item['date'], fiche=item['fiche'],
                        employe=item['emp'], ouvrage_id=item['ouvrage'].pk,
                        cible_equipement_id=getattr(filtre['cible_equipement'], 'pk', None),
                        cible_point_eau_id=getattr(filtre['cible_point_eau'], 'pk', None),
                        statut=item['statut'], remarque=item['remarque'] or None)
                    if item['comp'] is not None:
                        (p.composants_equipement if isinstance(item['comp'], ComposantTypeEquipement)
                         else p.composants_point_eau).add(item['comp'])
                    creees_ids.add(p.pk)
                else:
                    creees_ids.add(('sim', item['n']))
            # lignes en conflit (même clé, date/employé différents) non terminées -> remplacées
            if item['non_resolue']:
                continue
            for p in reste:
                if p.pk in creees_ids or statut_commun(p) in ('termine', 'annule'):
                    continue
                if PlanningDetail.objects.filter(activite_id=p.pk).exists() or est_validee(p):
                    nb_garde_detail += 1
                    ctx.noter('Ligne en conflit conservée (matériel ou validée) et terminée',
                              f"{item['ouvrage'].nom_ouvrage} / {txt(getattr(item['fiche'], 'tache', ''))} / {jour_activite(p)}")
                    if appliquer:
                        enregistrer(p, affecter(p, statut='termine'))
                    continue
                nb_supp += 1
                if appliquer:
                    from apps.core.views_ouvrage_interventions import _supprimer_intervention
                    _supprimer_intervention(p)
                else:
                    ctx.noter('Ligne en conflit supprimée', f"{item['ouvrage'].nom_ouvrage} / {p.pk} / {jour_activite(p)}")

        # --- autres activités des ouvrages concernés : terminées (même définition que le widget) ---
        if not sans_cloture:
            from apps.planning.suivi_activites import est_activite_widget, filtre_non_terminees, fiches_reparation_ids
            fiches_ids = fiches_reparation_ids()
            garder = {i for i in creees_ids if not isinstance(i, tuple)}
            maintenant = datetime.datetime.now(TZ)
            debut_jour = TZ.localize(datetime.datetime(maintenant.year, maintenant.month, maintenant.day))
            # seules les activités ÉCHUES, sans statut / en cours / reportées (périmètre du widget) sont
            # terminées ; le planning futur et les « planifié » passés (à revoir à la main) ne sont pas touchés
            nb_term = 0
            for table in sorted(TABLES_TRAVAIL):
                candidats = (MODELES[table].objects
                             .filter(ouvrage_id__in=list(ouvrages_vus),
                                     **{f"{champ(table, 'date_debut')}__lt": debut_jour})
                             .filter(filtre_non_terminees(inclure_planifie=False, table=table))
                             .select_related('fiche_poste__type_activites', 'type_activite')
                             .defer(champ(table, 'photo')))
                a_terminer = [p.pk for p in candidats if p.pk not in garder and est_activite_widget(p, fiches_ids)]
                nb_term += len(a_terminer)
                if appliquer and a_terminer:
                    statut_fin = srep.statut_reparation('termine') if table == 'reparations' else 'termine'
                    MODELES[table].objects.filter(pk__in=a_terminer).update(statut=statut_fin)
        ctx.compteurs = dict(crees=nb_crees, mises_a_jour=nb_maj, supprimes=nb_supp, termines_autres=nb_term,
                             conflits_avec_materiel=nb_garde_detail, ouvrages=len(ouvrages_vus))

    @staticmethod
    def _activites(filtre):
        """Activités (toutes tables de travail) d'un ouvrage, d'une fiche et d'une cible."""
        out = []
        for table in sorted(TABLES_TRAVAIL):
            out += list(MODELES[table].objects.filter(
                ouvrage=filtre['ouvrage'], fiche_poste_id=filtre['fiche_poste_id'],
                **{champ(table, 'cible_equipement'): filtre['cible_equipement'],
                   champ(table, 'cible_point_eau'): filtre['cible_point_eau']},
            ).defer(champ(table, 'photo')))
        return out

    @staticmethod
    def _a_composant(p, comp):
        rel = p.composants_equipement if isinstance(comp, ComposantTypeEquipement) else p.composants_point_eau
        return rel.filter(pk=comp.pk).exists()

    # ------------------------------------------------------------------ plaintes
    def importer_plaintes(self, ws, ctx, appliquer):
        lignes = [(i, r) for i, r in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2) if any(r[:9])]
        self.stdout.write(f"[INFO] Onglet Plaintes : {len(lignes)} ligne(s)")
        nb_vig = nb_plan = nb_resolu = 0
        for n, r in lignes:
            mois, date_p, description, ouv_nom, cible_nom, suite, date_t, participants, remarque = (list(r) + [None] * 9)[:9]
            if not txt(description):
                continue
            ouvrage, approx = (ctx.ouvrage(ouv_nom) if txt(ouv_nom) else (None, False))
            if ouvrage is None:
                ctx.noter('Plainte importée SANS ouvrage (à rattacher dans la page Points de vigilance)',
                          f"ligne {n} : {txt(ouv_nom) or '(vide)'} / {txt(description)[:60]}")
            elif approx:
                ctx.noter('Ouvrage rapproché par préfixe', f"plainte ligne {n} : {txt(ouv_nom)!r} -> {ouvrage.nom_ouvrage!r}")
            d_sig, d_trait = parser_date(date_p), parser_date(date_t)
            cible = resoudre_cible(ctx, ouvrage, cible_nom) if ouvrage is not None else (None, None)
            if cible[0] == '?':
                cible = (None, None)
            resolu = bool(d_trait) or bool(re.search(r"\b(resolu|résolu|remplac|déjà|deja|complét|complet)", txt(remarque) + ' ' + txt(description), re.I))
            nb_resolu += resolu
            defauts = dict(
                point_eau=cible[1] if cible[0] == 'pe' else None,
                equipement=cible[1] if cible[0] == 'eq' else None,
                suite_a_donner=txt(suite), statut='resolu' if resolu else 'ouvert',
                date_traitement=d_trait, participants=txt(participants)[:255],
                remarque=txt(remarque), source=SOURCE)
            if appliquer:
                if ouvrage is not None:
                    # get_or_create : un statut / une remarque modifiés dans la page ne sont jamais écrasés
                    PointVigilance.objects.get_or_create(
                        ouvrage=ouvrage, description=txt(description), date_signalement=d_sig,
                        cible_libelle=txt(cible_nom)[:255], defaults=defauts)
                else:
                    # clé = texte d'origine ; une ligne déjà rattachée ou modifiée à la main n'est pas écrasée
                    if not PointVigilance.objects.filter(
                            ouvrage_libelle=txt(ouv_nom)[:255], description=txt(description),
                            date_signalement=d_sig, cible_libelle=txt(cible_nom)[:255]).exists():
                        PointVigilance.objects.create(
                            ouvrage=None, ouvrage_libelle=txt(ouv_nom)[:255], description=txt(description),
                            date_signalement=d_sig, cible_libelle=txt(cible_nom)[:255], **defauts)
            nb_vig += 1
            if d_trait and txt(suite) and ouvrage is not None:
                nb_plan += 1
                if appliquer:
                    fiche = ctx.fiche(txt(suite).split('(')[0].strip()[:60] or 'Réunion')
                    if isinstance(fiche, CreationFiche):
                        type_act = ctx.types.get(norm(fiche.nom_type)) or TypeActivite.objects.create(nomtype=fiche.nom_type)
                        ctx.types[norm(fiche.nom_type)] = type_act
                        fiche = FichePoste.objects.create(tache=fiche.tache, description=fiche.tache,
                                                          type_activites=type_act, dans_planning=True)
                        ctx.fiches[norm(fiche.tache)] = fiche
                    jour = vers_datetime(d_trait)
                    deja_la = any(
                        MODELES[table].objects.filter(ouvrage=ouvrage, fiche_poste=fiche,
                                                      **{champ(table, 'date_debut'): jour}).exists()
                        for table in TABLES_TRAVAIL)
                    if not deja_la:
                        try:
                            creer_activite(
                                table_pour_fiche(fiche), jour_=d_trait, fiche=fiche, ouvrage_id=ouvrage.pk,
                                cible_equipement_id=cible[1].pk if cible[0] == 'eq' else None,
                                cible_point_eau_id=cible[1].pk if cible[0] == 'pe' else None, statut='termine',
                                remarque=f"Plainte traitée : {txt(description)} (participants : {txt(participants)})")
                        except MissionError as exc:
                            ctx.noter('Plainte traitée non planifiée', f"ligne {n} : {exc}")
        ctx.compteurs_plaintes = dict(points_de_vigilance=nb_vig, dont_resolus=nb_resolu, plannings_termines=nb_plan)

    # ------------------------------------------------------------------ rapport
    def afficher(self, ctx, appliquer):
        self.stdout.write("")
        if getattr(ctx, 'compteurs', None):
            self.stdout.write("[OK] Activités : " + ', '.join(f"{k}={v}" for k, v in ctx.compteurs.items()))
        if hasattr(ctx, 'compteurs_plaintes'):
            self.stdout.write("[OK] Plaintes : " + ', '.join(f"{k}={v}" for k, v in ctx.compteurs_plaintes.items()))
        for cle, nb in sorted(ctx.creations.items()):
            self.stdout.write(f"[INFO] {cle}" + (f" x{nb}" if nb > 1 else ''))
        for cle, items in ctx.rapport.items():
            self.stdout.write(f"[WARNING] {cle} : {len(items)}")
            for it in items[:12]:
                self.stdout.write(f"    - {it}")
            if len(items) > 12:
                self.stdout.write(f"    ... (+{len(items) - 12})")
        self.stdout.write("[OK] Écriture effectuée." if appliquer else "[INFO] SIMULATION : rien n'a été écrit (--appliquer pour importer).")
