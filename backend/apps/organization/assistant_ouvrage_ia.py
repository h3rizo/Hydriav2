"""
Assistant IA de création d'ouvrage (page /organisations/ouvrages/assistant/).

L'utilisateur écrit en français ou en malgache ; le modèle pose les questions de
chaque étape de l'assistant (ouvrage, points d'eau, gestion, responsable), vérifie
les réponses avec les outils ci-dessous, puis REMPLIT le formulaire de la page.
Rien n'est écrit en base ici : l'enregistrement est fait par le formulaire existant
(mêmes API que la saisie manuelle), après confirmation de l'utilisateur sur un
récapitulatif.

Le serveur est sans état : la page envoie l'historique de la conversation et l'état
de l'assistant (étape, ouvrage choisi, proposition en attente) à chaque message.
Les outils renvoient au modèle des résultats vérifiés et accumulent des « actions »
que la page applique (remplir une étape, proposer l'enregistrement, changer d'étape).
"""
import logging
import re
import unicodedata
from datetime import date, datetime

from django.conf import settings

logger = logging.getLogger(__name__)

ETAPES = {1: 'Ouvrage', 2: "Points d'eau", 3: 'Gestion', 4: 'Responsable'}

SYSTEM_PROMPT = """Tu es l'assistant de création d'ouvrage de Hydria (gestion de l'eau, ONG Soakoja, Madagascar).
Tu guides un employé pour enregistrer un nouvel ouvrage (point d'eau collectif : AEPG, forage, PMH...)
de bout en bout. Réponds TOUJOURS dans la langue de l'utilisateur : français, ou malgache s'il écrit en malgache.
Date du jour : {date}. Utilisateur : {utilisateur}.

ÉTAT DE L'ASSISTANT (page) :
{etat}

RÉFÉRENTIELS (valeurs autorisées, inutile d'appeler un outil pour les lister) :
{referentiels}

ÉTAPES, dans cet ordre :
1. Ouvrage : nom (obligatoire), type d'ouvrage (obligatoire), année de réalisation, intervenant/constructeur,
   saisonnier (oui/non), observation. Avant de créer, appelle chercher_ouvrage avec le nom : s'il existe un ouvrage
   de même nom, demande s'il s'agit du même (alors choisir_ouvrage_existant) ou d'un nouveau.
2. Points d'eau (facultatif, un ou plusieurs) : nom du point d'eau ou de l'abonné, type de point d'eau, type d'abonné
   (seulement parmi ceux autorisés pour ce type : appelle types_point_eau), date de branchement, tarif forfaitaire
   (oui/non) et, si oui, pourcentage dérogatoire éventuel. Un point d'eau à la fois. Demande ensuite s'il y en a
   d'autres ; sinon passe à l'étape 3 (aller_etape).
3. Gestion : type de gestion (privée ou comité eau), modalité de paiement (forfaitaire, au volume, cotisation
   annuelle, mixte), organisation gestionnaire (chercher_gestionnaire), employé responsable de la gestion
   (chercher_employe), date de début (obligatoire).
4. Responsable(s) d'ouvrage : employé (chercher_employe), date de début, responsable principal (oui/non),
   recevoir les alertes (oui/non). Seul le Directeur peut faire cette étape : si l'état indique que l'utilisateur
   n'est pas directeur, explique-le et termine (aller_etape avec "fin").

MÉTHODE :
- Pose 1 à 3 questions à la fois, courtes. Ne redemande pas ce qui est déjà connu.
- Vérifie chaque réponse avec les outils : n'invente jamais un identifiant, un type, un employé ou une organisation.
  S'il y a plusieurs correspondances, demande laquelle (liste courte).
- Économise les appels : utilise les référentiels ci-dessus ; quand une étape est complète, appelle dans le
  MÊME tour remplir_... puis proposer_enregistrement.
- Quand une étape est complète, appelle l'outil remplir_... de l'étape. S'il renvoie des erreurs, corrige-les
  avec l'utilisateur. S'il réussit, présente un récapitulatif court puis appelle proposer_enregistrement :
  la page affiche un bouton « Enregistrer ». Ne dis JAMAIS qu'une étape est enregistrée tant que l'état de la page
  ne l'indique pas (un message « [Résultat] » te le confirme).
- Si l'utilisateur confirme par écrit (oui, ok, eny, marina...) alors qu'une proposition est en attente pour
  cette étape, appelle enregistrer.
- Dates : format AAAA-MM-JJ dans les outils ; « aujourd'hui » = date du jour.
- Vocabulaire : AEPG = adduction d'eau potable gravitaire ; PMH = pompe à motricité humaine ; BP = branchement
  privé ; BF = borne fontaine ; fokontany = subdivision de commune. Malgache : rano = eau, paompy = pompe,
  fantsakana = point d'eau, mpanjifa = abonné.
- Réponses brèves (2 à 6 lignes). Nombres avec séparateur de milliers par espace.
"""


def _norm(texte):
    texte = unicodedata.normalize('NFKD', str(texte or '')).encode('ascii', 'ignore').decode('ascii')
    return re.sub(r'\s+', ' ', re.sub(r'[^a-z0-9]+', ' ', texte.lower())).strip()


def _bool(valeur):
    if isinstance(valeur, bool):
        return valeur
    return _norm(valeur) in ('oui', 'o', 'yes', 'true', '1', 'eny', 'eka', 'marina', 'vrai')


def _date(valeur, nom, erreurs, obligatoire=False):
    texte = str(valeur or '').strip()
    if not texte:
        if obligatoire:
            erreurs.append(f"{nom} : obligatoire (AAAA-MM-JJ)")
        return ''
    for fmt in ('%Y-%m-%d', '%d/%m/%Y', '%d-%m-%Y'):
        try:
            d = datetime.strptime(texte, fmt).date()
        except ValueError:
            continue
        if d.year < 1900 or d > date(date.today().year + 1, 12, 31):
            erreurs.append(f"{nom} : date hors limites ({texte})")
            return ''
        return d.isoformat()
    erreurs.append(f"{nom} : date illisible ({texte}), attendu AAAA-MM-JJ")
    return ''


def _nom_employe(e):
    return e.surnom or e.nom or str(e.pk)


def _resoudre(modele_qs, valeur, champ_nom, erreurs, libelle):
    """Identifiant ou nom (exact, sans accents ni casse) -> objet unique, sinon erreur."""
    texte = str(valeur or '').strip()
    if not texte:
        return None
    try:
        obj = modele_qs.filter(pk=texte).first()
    except Exception:  # identifiant mal formé (UUID...)
        obj = None
    if obj:
        return obj
    cible = _norm(texte)
    trouves = [o for o in modele_qs if _norm(getattr(o, champ_nom)) == cible]
    if len(trouves) == 1:
        return trouves[0]
    erreurs.append(f"{libelle} : « {texte} » introuvable ou ambigu, utiliser l'outil de recherche")
    return None


class OuvrageAssistantToolbox:
    """Outils du modèle. `actions` = ce que la page doit appliquer après la réponse."""

    def __init__(self, request, etat):
        self.request = request
        self.etat = etat or {}
        self.actions = []
        self.etapes_remplies = set()

    # ------------------------------------------------------------------ outils
    def declarations(self):
        texte = {'type': 'string'}
        booleen = {'type': 'boolean'}
        return [
            {'name': 'chercher_type_ouvrage', 'description': "Types d'ouvrage existants (filtrés par un texte, vide = tous).",
             'parameters': {'type': 'object', 'properties': {'texte': texte}}},
            {'name': 'chercher_ouvrage', 'description': "Ouvrages existants dont le nom ressemble au texte (doublons, ouvrage existant).",
             'parameters': {'type': 'object', 'properties': {'nom': texte}, 'required': ['nom']}},
            {'name': 'types_point_eau', 'description': "Types de point d'eau actifs et types d'abonné autorisés pour chacun.",
             'parameters': {'type': 'object', 'properties': {}}},
            {'name': 'chercher_gestionnaire', 'description': "Organisations gestionnaires (filtrées par un texte, vide = toutes).",
             'parameters': {'type': 'object', 'properties': {'texte': texte}}},
            {'name': 'chercher_employe', 'description': "Employés actifs dont le surnom ou le nom contient le texte.",
             'parameters': {'type': 'object', 'properties': {'texte': texte}, 'required': ['texte']}},
            {'name': 'choisir_ouvrage_existant', 'description': "Utiliser un ouvrage existant (id renvoyé par chercher_ouvrage) au lieu d'en créer un.",
             'parameters': {'type': 'object', 'properties': {'ouvrage_id': texte}, 'required': ['ouvrage_id']}},
            {'name': 'remplir_ouvrage', 'description': "Étape 1 : vérifie et remplit le formulaire de création d'ouvrage.",
             'parameters': {'type': 'object', 'properties': {
                 'nom_ouvrage': texte, 'type_ouvrage': {'type': 'string', 'description': "id ou nom exact du type"},
                 'annee_realisation': {'type': 'integer'}, 'intervenant': texte, 'saisonnier': booleen, 'observation': texte},
                 'required': ['nom_ouvrage', 'type_ouvrage']}},
            {'name': 'remplir_point_eau', 'description': "Étape 2 : vérifie et remplit le formulaire d'un point d'eau.",
             'parameters': {'type': 'object', 'properties': {
                 'nomabonne': texte, 'type_point_eau': {'type': 'string', 'description': "id ou nom du type"},
                 'typeabonne': {'type': 'string', 'description': "code du type d'abonné (voir types_point_eau)"},
                 'datebranchement': {'type': 'string', 'description': 'AAAA-MM-JJ'}, 'est_forfaitaire': booleen,
                 'pourcentage_derogatoire': {'type': 'number'}},
                 'required': ['nomabonne', 'type_point_eau']}},
            {'name': 'remplir_gestion', 'description': "Étape 3 : vérifie et remplit la modalité de gestion.",
             'parameters': {'type': 'object', 'properties': {
                 'type_gestion': {'type': 'string', 'description': 'privee ou comite_eau'},
                 'modalitepaiement': {'type': 'string', 'description': 'forfaitaire, au_volume, cotisation_annuelle ou mixte'},
                 'gestionnaire': {'type': 'string', 'description': "id ou nom de l'organisation gestionnaire"},
                 'employe': {'type': 'string', 'description': "id ou surnom de l'employé"},
                 'date_debut': {'type': 'string', 'description': 'AAAA-MM-JJ'}},
                 'required': ['type_gestion', 'date_debut']}},
            {'name': 'remplir_responsable', 'description': "Étape 4 : vérifie et remplit l'affectation d'un responsable d'ouvrage.",
             'parameters': {'type': 'object', 'properties': {
                 'employe': {'type': 'string', 'description': "id ou surnom de l'employé"},
                 'date_debut': {'type': 'string', 'description': 'AAAA-MM-JJ'},
                 'est_responsable_principal': booleen, 'recevoir_alertes': booleen},
                 'required': ['employe', 'date_debut']}},
            {'name': 'proposer_enregistrement', 'description': "Affiche le récapitulatif et le bouton Enregistrer pour l'étape remplie.",
             'parameters': {'type': 'object', 'properties': {
                 'etape': {'type': 'integer', 'description': '1 à 4'}, 'recapitulatif': texte}, 'required': ['etape', 'recapitulatif']}},
            {'name': 'enregistrer', 'description': "L'utilisateur a confirmé par écrit : enregistre l'étape proposée.",
             'parameters': {'type': 'object', 'properties': {'etape': {'type': 'integer'}}, 'required': ['etape']}},
            {'name': 'aller_etape', 'description': "Affiche une étape (1 à 4) ou termine l'assistant (\"fin\").",
             'parameters': {'type': 'object', 'properties': {'etape': texte}, 'required': ['etape']}},
        ]

    def execute(self, nom, args):
        methode = getattr(self, f'_outil_{nom}', None)
        if methode is None:
            return {'erreur': f'Outil inconnu : {nom}'}
        try:
            return methode(**(args or {}))
        except TypeError as exc:
            return {'erreur': f'Paramètres invalides : {exc}'}
        except Exception as exc:  # un outil ne doit jamais casser la conversation
            logger.exception('[ERROR] outil assistant ouvrage %s', nom)
            return {'erreur': f'Erreur interne : {exc}'}

    # ------------------------------------------------------------ recherches
    def _outil_chercher_type_ouvrage(self, texte=''):
        from apps.organization.models import TypeOuvrage
        cible = _norm(texte)
        types = [{'id': str(t.pk), 'nom': t.nom_type_ouvrage}
                 for t in TypeOuvrage.objects.order_by('nom_type_ouvrage')
                 if not cible or cible in _norm(t.nom_type_ouvrage)]
        return {'types': types} if types else {'types': [], 'info': 'Aucun type ne correspond : proposer la liste complète'}

    def _outil_chercher_ouvrage(self, nom=''):
        from apps.organization.models import Ouvrage
        cible = _norm(nom)
        if len(cible) < 2:
            return {'erreur': 'Nom trop court'}
        mots = cible.split()
        trouves = []
        for o in Ouvrage.objects.select_related('type_ouvrage').only('id', 'nom_ouvrage', 'type_ouvrage__nom_type_ouvrage'):
            n = _norm(o.nom_ouvrage)
            if n == cible or all(m in n for m in mots):
                trouves.append({'id': str(o.pk), 'nom': o.nom_ouvrage,
                                'type': o.type_ouvrage.nom_type_ouvrage if o.type_ouvrage_id else '',
                                'meme_nom': n == cible})
        trouves.sort(key=lambda x: (not x['meme_nom'], x['nom']))
        return {'ouvrages': trouves[:10], 'nombre': len(trouves)}

    def _outil_types_point_eau(self):
        from apps.billing.models import TypePointEau
        from apps.billing.types_abonne import abonne_par_defaut, abonnes_autorises, libelle_abonne
        return {'types': [
            {'id': str(t.pk), 'nom': t.nom_type,
             'abonnes_autorises': [{'code': c, 'libelle': libelle_abonne(c)} for c in abonnes_autorises(t.nom_type)],
             'abonne_par_defaut': abonne_par_defaut(t.nom_type) or ''}
            for t in TypePointEau.objects.filter(actif=True).order_by('nom_type')]}

    def _outil_chercher_gestionnaire(self, texte=''):
        from apps.organization.scoping import get_gestionnaire_organisations_queryset
        cible = _norm(texte)
        return {'gestionnaires': [
            {'id': str(o.pk), 'nom': o.nom_organisation}
            for o in get_gestionnaire_organisations_queryset() if not cible or cible in _norm(o.nom_organisation)][:15]}

    def _employes_actifs(self):
        from apps.employees.models import Employe
        return Employe.objects.filter(date_debauchage__actif=True).select_related('poste')

    def _outil_chercher_employe(self, texte=''):
        cible = _norm(texte)
        if not cible:
            return {'erreur': 'Donner un surnom ou un nom'}
        trouves = [
            {'id': str(e.pk), 'nom': _nom_employe(e), 'poste': e.poste.nom_poste if e.poste_id else ''}
            for e in self._employes_actifs()
            if cible in _norm(e.surnom) or cible in _norm(e.nom)
        ]
        return {'employes': trouves[:10], 'nombre': len(trouves)}

    # ------------------------------------------------------------- actions
    def _outil_choisir_ouvrage_existant(self, ouvrage_id=''):
        from apps.organization.models import Ouvrage
        try:
            ouvrage = Ouvrage.objects.filter(pk=ouvrage_id).first()
        except Exception:
            ouvrage = None
        if not ouvrage:
            return {'erreur': 'Ouvrage introuvable : utiliser un id renvoyé par chercher_ouvrage'}
        self.actions.append({'type': 'choisir_ouvrage', 'id': str(ouvrage.pk), 'nom': ouvrage.nom_ouvrage})
        return {'ok': True, 'info': f"Ouvrage « {ouvrage.nom_ouvrage} » sélectionné ; passer à l'étape 2."}

    def _remplir(self, etape, valeurs, libelles, erreurs, avertissements=None):
        if erreurs:
            return {'ok': False, 'erreurs': erreurs}
        self.etapes_remplies.add(etape)
        self.actions.append({'type': 'remplir', 'etape': etape, 'valeurs': valeurs, 'libelles': libelles})
        resultat = {'ok': True, 'valeurs_retenues': libelles}
        if avertissements:
            resultat['avertissements'] = avertissements
        return resultat

    def _outil_remplir_ouvrage(self, nom_ouvrage='', type_ouvrage='', annee_realisation=None,
                               intervenant='', saisonnier=False, observation=''):
        from apps.organization.models import Ouvrage, TypeOuvrage
        erreurs, avertissements = [], []
        nom = str(nom_ouvrage or '').strip()
        if not nom:
            erreurs.append("Nom de l'ouvrage : obligatoire")
        elif len(nom) > 255:
            erreurs.append("Nom de l'ouvrage : 255 caractères au plus")
        elif any(_norm(o) == _norm(nom) for o in Ouvrage.objects.values_list('nom_ouvrage', flat=True)):
            avertissements.append("Un ouvrage porte déjà ce nom : confirmer qu'il s'agit d'un nouvel ouvrage")
        type_obj = _resoudre(TypeOuvrage.objects.all(), type_ouvrage, 'nom_type_ouvrage', erreurs, "Type d'ouvrage")
        if not str(type_ouvrage or '').strip():
            erreurs.append("Type d'ouvrage : obligatoire")
        annee = ''
        if annee_realisation not in (None, ''):
            try:
                annee = int(annee_realisation)
                if not 1900 <= annee <= date.today().year + 1:
                    erreurs.append(f"Année de réalisation : {annee} hors limites")
            except (TypeError, ValueError):
                erreurs.append(f"Année de réalisation illisible : {annee_realisation}")
        saison = _bool(saisonnier)
        valeurs = {'nom_ouvrage': nom, 'type_ouvrage': str(type_obj.pk) if type_obj else '',
                   'annee_realisation': str(annee) if annee else '', 'intervenant': str(intervenant or '').strip(),
                   'saisonnier': saison, 'observation': str(observation or '').strip()}
        libelles = {"Nom": nom, 'Type': type_obj.nom_type_ouvrage if type_obj else '',
                    'Année de réalisation': valeurs['annee_realisation'] or '-',
                    'Intervenant': valeurs['intervenant'] or '-', 'Saisonnier': 'Oui' if saison else 'Non',
                    'Observation': valeurs['observation'] or '-'}
        return self._remplir(1, valeurs, libelles, erreurs, avertissements)

    def _outil_remplir_point_eau(self, nomabonne='', type_point_eau='', typeabonne='', datebranchement='',
                                 est_forfaitaire=False, pourcentage_derogatoire=None):
        from apps.billing.models import TypePointEau
        from apps.billing.types_abonne import abonne_par_defaut, abonnes_autorises, libelle_abonne
        erreurs = []
        if not self.etat.get('ouvrage_id'):
            erreurs.append("Aucun ouvrage enregistré ou choisi : terminer l'étape 1 d'abord")
        nom = str(nomabonne or '').strip()
        if not nom:
            erreurs.append("Nom du point d'eau / de l'abonné : obligatoire")
        type_obj = _resoudre(TypePointEau.objects.filter(actif=True), type_point_eau, 'nom_type', erreurs, "Type de point d'eau")
        abonne = ''
        if type_obj:
            autorises = abonnes_autorises(type_obj.nom_type)
            code = _norm(typeabonne).replace(' ', '')
            correspondance = {c: c for c in autorises}
            correspondance.update({_norm(libelle_abonne(c)).replace(' ', ''): c for c in autorises})
            if autorises:
                abonne = correspondance.get(code) or (abonne_par_defaut(type_obj.nom_type) if not code else '')
                if not abonne:
                    erreurs.append(f"Type d'abonné « {typeabonne} » non autorisé pour {type_obj.nom_type} : "
                                   + ', '.join(libelle_abonne(c) for c in autorises))
        jour = _date(datebranchement, 'Date de branchement', erreurs)
        forfait = _bool(est_forfaitaire)
        derog = ''
        if forfait and pourcentage_derogatoire not in (None, ''):
            try:
                derog = float(pourcentage_derogatoire)
                if not 0 <= derog <= 1000:
                    erreurs.append('Pourcentage dérogatoire : entre 0 et 1000')
            except (TypeError, ValueError):
                erreurs.append(f'Pourcentage dérogatoire illisible : {pourcentage_derogatoire}')
        valeurs = {'nomabonne': nom, 'type_point_eau': str(type_obj.pk) if type_obj else '', 'typeabonne': abonne,
                   'datebranchement': jour, 'est_forfaitaire': forfait,
                   'pourcentage_derogatoire': '' if derog == '' else f'{derog:g}'}
        libelles = {'Nom': nom, 'Type': type_obj.nom_type if type_obj else '',
                    "Type d'abonné": libelle_abonne(abonne) if abonne else '-',
                    'Date de branchement': jour or '-', 'Tarif forfaitaire': 'Oui' if forfait else 'Non',
                    'Pourcentage dérogatoire': valeurs['pourcentage_derogatoire'] or '-'}
        return self._remplir(2, valeurs, libelles, erreurs)

    def _outil_remplir_gestion(self, type_gestion='', modalitepaiement='', gestionnaire='', employe='', date_debut=''):
        from apps.billing.models import ModaliteGestion
        from apps.organization.scoping import get_gestionnaire_organisations_queryset
        erreurs = []
        if not self.etat.get('ouvrage_id'):
            erreurs.append("Aucun ouvrage enregistré ou choisi : terminer l'étape 1 d'abord")
        types = {'privee': 'privee', 'prive': 'privee', 'comite eau': 'comite_eau', 'comite': 'comite_eau',
                 'comite_eau': 'comite_eau'}
        tg = types.get(_norm(type_gestion)) or types.get(str(type_gestion or '').strip())
        if not tg:
            erreurs.append("Type de gestion : privee ou comite_eau")
        paiements = dict(ModaliteGestion._meta.get_field('modalitepaiement').choices)
        mp = ''
        if str(modalitepaiement or '').strip():
            cible = _norm(modalitepaiement).replace(' ', '_')
            mp = next((c for c, l in paiements.items() if cible in (c, _norm(l).replace(' ', '_'))), '')
            if not mp:
                erreurs.append('Modalité de paiement : ' + ', '.join(paiements))
        org = _resoudre(get_gestionnaire_organisations_queryset(), gestionnaire, 'nom_organisation', erreurs, 'Organisation gestionnaire')
        emp = self._resoudre_employe(employe, erreurs)
        jour = _date(date_debut, 'Date de début', erreurs, obligatoire=True)
        valeurs = {'type_gestion': tg or '', 'modalitepaiement': mp, 'gestionnaire_id': str(org.pk) if org else '',
                   'employe_id': str(emp.pk) if emp else '', 'date_debut': jour}
        libelles = {'Type de gestion': {'privee': 'Privée', 'comite_eau': 'Comité eau'}.get(tg, ''),
                    'Modalité de paiement': paiements.get(mp, '-') if mp else '-',
                    'Gestionnaire': org.nom_organisation if org else '-',
                    'Employé responsable': _nom_employe(emp) if emp else '-', 'Date de début': jour}
        return self._remplir(3, valeurs, libelles, erreurs)

    def _resoudre_employe(self, valeur, erreurs):
        texte = str(valeur or '').strip()
        if not texte:
            return None
        qs = self._employes_actifs()
        try:
            emp = qs.filter(pk=texte).first()
        except Exception:
            emp = None
        if emp:
            return emp
        cible = _norm(texte)
        exacts = [e for e in qs if cible in (_norm(e.surnom), _norm(e.nom))]
        if len(exacts) == 1:
            return exacts[0]
        erreurs.append(f"Employé « {texte} » introuvable ou ambigu : utiliser chercher_employe")
        return None

    def _outil_remplir_responsable(self, employe='', date_debut='', est_responsable_principal=False, recevoir_alertes=True):
        erreurs = []
        if not self.etat.get('ouvrage_id'):
            erreurs.append("Aucun ouvrage enregistré ou choisi : terminer l'étape 1 d'abord")
        if not self.etat.get('est_directeur'):
            erreurs.append("Seul le Directeur peut affecter un responsable d'ouvrage")
        emp = self._resoudre_employe(employe, erreurs)
        if not str(employe or '').strip():
            erreurs.append('Employé : obligatoire')
        jour = _date(date_debut, 'Date de début', erreurs, obligatoire=True)
        principal, alertes = _bool(est_responsable_principal), _bool(recevoir_alertes)
        valeurs = {'employe_id': str(emp.pk) if emp else '', 'date_debut': jour,
                   'est_responsable_principal': principal, 'recevoir_alertes': alertes}
        libelles = {'Employé': _nom_employe(emp) if emp else '', 'Date de début': jour,
                    'Responsable principal': 'Oui' if principal else 'Non', 'Alertes': 'Oui' if alertes else 'Non'}
        return self._remplir(4, valeurs, libelles, erreurs)

    def _outil_proposer_enregistrement(self, etape=0, recapitulatif=''):
        etape = int(etape or 0)
        if etape not in ETAPES:
            return {'erreur': 'Étape 1 à 4'}
        if etape not in self.etapes_remplies:
            return {'erreur': f"Appeler d'abord remplir_... de l'étape {etape} (dans ce même tour) et vérifier qu'il réussit"}
        self.actions.append({'type': 'proposer', 'etape': etape, 'recapitulatif': str(recapitulatif or '')})
        return {'ok': True, 'info': "Bouton Enregistrer affiché. Attendre la confirmation de l'utilisateur."}

    def _outil_enregistrer(self, etape=0):
        etape = int(etape or 0)
        if int(self.etat.get('proposition_en_attente') or 0) != etape:
            return {'erreur': "Aucune proposition en attente pour cette étape : remplir puis proposer d'abord"}
        self.actions.append({'type': 'enregistrer', 'etape': etape})
        return {'ok': True, 'info': "Enregistrement lancé par la page ; le résultat arrivera dans un message [Résultat]."}

    def _outil_aller_etape(self, etape=''):
        cle = str(etape).strip().lower()
        if cle in ('fin', 'done', 'terminer'):
            self.actions.append({'type': 'aller_etape', 'etape': 'done'})
            return {'ok': True}
        if cle not in ('1', '2', '3', '4'):
            return {'erreur': 'Étape 1 à 4 ou "fin"'}
        if cle != '1' and not self.etat.get('ouvrage_id'):
            return {'erreur': "Aucun ouvrage enregistré ou choisi : impossible d'aller plus loin que l'étape 1"}
        self.actions.append({'type': 'aller_etape', 'etape': int(cle)})
        return {'ok': True}


def _texte_etat(etat):
    lignes = [
        f"- Étape affichée : {etat.get('etape') or 1}",
        f"- Ouvrage : {etat.get('ouvrage_nom') or 'aucun pour le moment'}"
        + (f" (id {etat['ouvrage_id']})" if etat.get('ouvrage_id') else ''),
        f"- Points d'eau déjà enregistrés pour cet ouvrage : {etat.get('pe_count') or 0}",
        f"- Modalité de gestion active : {'oui' if etat.get('modalite_id') else 'non'}",
        f"- Proposition en attente de confirmation : étape {etat.get('proposition_en_attente') or 'aucune'}",
        f"- Utilisateur directeur (peut faire l'étape 4) : {'oui' if etat.get('est_directeur') else 'non'}",
    ]
    return '\n'.join(lignes)


def _texte_referentiels():
    from apps.billing.models import TypePointEau
    from apps.billing.types_abonne import abonne_par_defaut, abonnes_autorises, libelle_abonne
    from apps.organization.models import TypeOuvrage
    from apps.organization.scoping import get_gestionnaire_organisations_queryset
    lignes = ["- Types d'ouvrage : " + ', '.join(
        TypeOuvrage.objects.order_by('nom_type_ouvrage').values_list('nom_type_ouvrage', flat=True))]
    lignes.append("- Types de point d'eau (types d'abonné autorisés : code = libellé, * = défaut) :")
    for t in TypePointEau.objects.filter(actif=True).order_by('nom_type'):
        defaut = abonne_par_defaut(t.nom_type)
        abonnes = ', '.join(f"{c} = {libelle_abonne(c)}{'*' if c == defaut else ''}" for c in abonnes_autorises(t.nom_type))
        lignes.append(f"  - {t.nom_type} : {abonnes or 'pas de type d abonne'}")
    lignes.append('- Organisations gestionnaires : ' + ', '.join(
        get_gestionnaire_organisations_queryset().values_list('nom_organisation', flat=True)[:40]))
    lignes.append('- Types de gestion : privee (Privée), comite_eau (Comité eau)')
    lignes.append('- Modalités de paiement : forfaitaire, au_volume, cotisation_annuelle, mixte')
    return chr(10).join(lignes)


def _gemini_client():
    """Gemini, modèle léger d'abord (rapide, quota séparé), puis modèles de secours."""
    from chatbot.services.llm_client import GeminiClient

    modeles = [getattr(settings, 'OUVRAGE_ASSISTANT_GEMINI_MODEL', '') or 'gemini-flash-lite-latest']
    for m in list(getattr(settings, 'GEMINI_FALLBACK_MODELS', [])) + [getattr(settings, 'GEMINI_MODEL', 'gemini-flash-latest')]:
        if m and m not in modeles:
            modeles.append(m)

    modeles = modeles[:2]

    class Http:
        """25 s au plus par appel : 2 workers gunicorn seulement, et Nginx coupe à 60 s."""
        @staticmethod
        def post(url, **kwargs):
            import requests
            kwargs['timeout'] = min(kwargs.get('timeout') or 25, 25)
            return requests.post(url, **kwargs)

    class Client(GeminiClient):
        def _modeles(self):
            return modeles

    return Client(model=modeles[0], session=Http())


def get_client():
    """Client LLM de l'assistant : OUVRAGE_ASSISTANT_PROVIDER (gemini | anthropic | none)."""
    from chatbot.services.llm_client import AnthropicClient
    provider = (getattr(settings, 'OUVRAGE_ASSISTANT_PROVIDER', 'gemini') or 'none').strip().lower()
    if provider == 'gemini':
        return _gemini_client()
    if provider == 'anthropic':
        return AnthropicClient()
    return None


def repondre(request, message, historique, etat, client=None):
    """Un tour de conversation. Renvoie {'reponse': texte, 'actions': [...]}."""
    toolbox = OuvrageAssistantToolbox(request, etat)
    employe = getattr(request.user, 'employe', None)
    nom = (getattr(employe, 'surnom', None) or getattr(employe, 'nom', None) or request.user.username) if employe else request.user.username
    system = SYSTEM_PROMPT.format(date=date.today().isoformat(), utilisateur=nom, etat=_texte_etat(etat),
                                  referentiels=_texte_referentiels())
    client = client if client is not None else get_client()
    if client is None:
        raise RuntimeError("Assistant IA désactivé (OUVRAGE_ASSISTANT_PROVIDER=none)")
    resultat = client.run(system, historique, message, toolbox.declarations(), toolbox.execute)
    texte = (resultat.text or '').strip()
    if any(a['type'] == 'enregistrer' for a in toolbox.actions):
        # Le résultat réel arrive ensuite dans un message [Résultat] : ne jamais l'annoncer d'avance.
        texte = "Enregistrement en cours... / Eo am-pandraketana..."
    if not texte:
        texte = "Je n'ai pas compris. Pouvez-vous reformuler ? / Azafady, tsy azoko. Afaka averinao ve ?"
    return {'reponse': texte, 'actions': toolbox.actions}
