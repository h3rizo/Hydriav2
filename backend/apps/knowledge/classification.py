"""Classement automatique des mails de la Mémoire (mêmes règles que le classement manuel).

`classify(item)` est une fonction pure : elle lit le mail et les références (régions, communes,
ouvrages, employés) et renvoie un dict, sans rien écrire. `apply_classification(item)` écrit le résultat,
uniquement si le mail n'a encore aucune affectation.

Ordre des règles (la première qui s'applique gagne) : expéditeur SharePoint, expéditeurs hors travail,
expéditeurs IT, objet personnel, regex de thème sur l'objet (départage par le corps), newsletter,
regex de thème sur le corps, sinon « À qualifier ».
"""
import logging
import re
import time
import unicodedata

from django.conf import settings
from django.db import transaction

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------------------------
# Thèmes : (thème, workflow, regex sur texte normalisé). L'ordre départage les égalités.
# ---------------------------------------------------------------------------------------------
THEMES = [
    ('RH / Recrutement', 'rh', r"candidat|recrutement|demande d.?emploi|curriculum|\bcv\b|lettre de motivation|offre d.?emploi|annonce .*poste|entretien d.?embauche|\bpostul|test psycho|agent de recouvrement|\bposte (de|d.)"),
    ('RH / Contrats & personnel', 'rh', r"contrat de travail|\bcdd\b|\bcdi\b|avenant au contrat|fin de contrat|licenciement|demission|reglement interieur|\bri\b|code de conduite|relations? sociales?|demande d.?explication|sanction|\bstage\b|\bstc\b|organigramme|fiche de poste|delegues? (du )?personnel|fifidianana|convention d.?emploi|certificat (de travail|d.?existence)|lettre de recommandation|demande de reference|logement|depart.*arrivee|jour chome"),
    ('RH / Paie & primes', 'rh', r"salaire|\bpaie\b|bulletin|\birsa\b|grille|\bld[12]\b|\bprime\b|frais de scolarite|treizieme"),
    ('RH / Déclarations sociales', 'rh', r"cnaps|fmfp|ostie|\bsmie\b|cotisation|\bdns\b|9c2137"),
    ('RH / Congés & absences', 'rh', r"\bconges?\b|absence|out of office|automatic reply|reponse automatique|permission"),
    ('RH / Santé & frais médicaux', 'rh', r"frais medicaux|medecin|mutuelle|hospitalis|remboursement.*medic"),
    ('RH / Formation & évaluation', 'rh', r"formation|renforcement de capacite|evaluation (annuelle|du personnel|\w+ 20\d\d)|entretien annuel"),
    ('Finance / Banque', 'compta', r"releve|avis de (credit|debit)|avis (credit|debit)|virement|\brib\b|taux de change|mvola|mandataire|ouverture de compte|fermeture de compte|cheque|\bbred\b|sgmada|societe generale|\bboa\b"),
    ('Finance / Comptabilité mensuelle', 'compta', r"\bcompta\b|comptabilite|pointage|pieces? (comptables|justificatives)|grand livre|journal|depenses .*via log|comptes de tiers|bordereau de versement|justificatifs?|encaissement|decaissement|\bcapi\b|procedure.*(encaissement|achat)"),
    ('Finance / Fonds & caisse', 'compta', r"demande (de|d.)\s?(envoi de )?fonds|alimentation.*caisse|besoin.*alimentation|\bcaisse\b|plan de decaissement"),
    ('Finance / États financiers & audit', 'compta', r"etats? financiers?|\baudit\b|commissaire aux comptes|cabinet comptable"),
    ('Finance / Budget', 'compta', r"\bbudget|previsionnel|atterrissage|previsions"),
    ('Finance / Fiscalité & administratif', 'compta', r"\bimpots?\b|\bnif\b|\bstat\b|fiscal|\btva\b|dedouanement|carte fiscale|recepisse|\bpv\b"),
    ('Logistique / Achats', 'compta', r"devis|proforma|demande de prix|bon de commande|\bcommande\b|facture|demande d.?achat|\bbl\b|bon de livraison"),
    ('Logistique / Carburant', 'compta', r"carburant|gasoil|essence"),
    ('Logistique / Véhicules', '', r"\bmotos?\b|voiture|vehicule|land cruiser|pick ?up|carte grise|assurance auto|visite technique|\b\d{4} ?t[a-z]{2}\b|roulement|ctx|citerne"),
    ('Logistique / Matériel & stock', '', r"galva|\bpehd\b|tuyau|plascom|accessoires|robinet|\bstock\b|inventaire|pieces detachees|pompes? im"),
    ('Exploitation / Tarification', 'exploitation', r"tarif|redevance|deliberation"),
    ('Exploitation / Facturation & recouvrement', 'exploitation', r"recouvrement|impayes?|facturation|forfaitaire|abonnes?|gestion au volume|modes? de gestion|modalites de paiement|satisfaction client"),
    ('Exploitation / Kiosques & BF', 'exploitation', r"kiosque|\bbf\b|\bbp\b|borne.?fontaine|branchement"),
    ('Exploitation / Compteurs de tête', 'compteur_tete', r"compteurs? de tete|volumetrique|tableau de bord"),
    ('Exploitation / Réparations & maintenance', 'reparation', r"reparation|maintenance|panne|\bfuite|cyclone|degats?"),
    ('Exploitation / Gestion déléguée', 'exploitation', r"delegation de gestion|contrat de gestion|gestion directe|convention.*commune|structure locale|comite (de gestion|eau)"),
    ('Exploitation / Ressource & qualité eau', 'exploitation', r"qualite de l.?eau|analyse.*eau|chlor|bacteriolog|potabilite|etiage|ressources? en eau|source"),
    ('Construction / Chantiers AEP', '', r"chantier|travaux|\baepg?\b|reservoir|captage|extension|reception (provisoire|definitive|livraison)|plan de masse"),
    ('Construction / Réhabilitation', 'reparation', r"rehab"),
    ('Construction / Puits & PMH', '', r"\bpuits\b|fonceur|\bbuses?\b|\bpmh\b|\bfpmh\b|\bppmh\b|forage"),
    ('Construction / Études techniques', '', r"etude|faisabilite|topograph|jaugeage|dimensionnement|\balv\b"),
    ('Construction / Appels d’offres', '', r"appel d.?offres?|\bdao\b|manifestation d.?interet|\bami\b|consultation"),
    ('Animation / Sensibilisation & WASH', '', r"sensibilisation|animation|mobilisation|\bwash\b|hygiene|assainissement|latrine"),
    ('Animation / JME', '', r"\bjme\b|journee mondiale de l.?eau"),
    ('Partenaires / Missions Inter Aide', 'partenariat', r"mission|notes? de mission"),
    ('Partenaires / Fonds Eau & agences', 'partenariat', r"fonds? eau|fonds? d.?eau|agences? de l.?eau|ran.?eau|\bsedif\b|\bsiaap\b|oudin|lady mi|fondation|agences|appel a projets|eau.?scar|scar\b"),
    ('Partenaires / Bailleurs & OSC', 'partenariat', r"\bafd\b|\bgiz\b|\bedf\b|\bpis\b|\bosc\b|marcq|bailleur|financement|\btdr\b|reach|unicef|pf4c"),
    ('Partenaires / Secteur EAH & État', 'partenariat', r"\bdreah\b|\bmeah\b|ministere|\beah\b|\bgire\b|rano ?manga|atelier|plateforme|commune|maire"),
    ('Partenaires / Tehyna', 'partenariat', r"tehyna"),
    ('Partenaires / Fanainga & DiameX', 'partenariat', r"fanainga|diamex|\bdiame|codediame|\bloop\b|saisie achats|\bpes\b|\blp ong"),
    ('Stratégie / Décentralisation & antennes', 'strategie', r"decentralis|antenne|directeur adjoint|responsable operationnel"),
    ('Stratégie / Gouvernance & bilans', 'strategie', r"conseil d.?administration|\bca\b|assemblee generale|\bstatuts?\b|gouvernance|pouvoir de signature|strateg|capitalisation|\bbilan|rapport d.?activites|plan d.?action|rapport|realisation|evaluation (fin|du projet|projet)|sedra|procedures?|ouvrages soakoja|enquete"),
    ('Planning & coordination', 'planning', r"planning|reunion|compte.?rendu|\bcr\b|point soakoja|hebdo|visio|rencontre|visite|point\b|lien pour"),
    ('Communication & cartographie', '', r"video|film|brochure|flyers?|photos?|\bspot\b|banderole|carte|cartograph|google earth|\bsig\b|qgis|logo|imprimer"),
    ('Hydria', '', r"hydria|\bhdx\b|\bodk\b"),
    ('IT / Hébergement & comptes', '', r"\bvps\b|madanet|hebergement|\bdomaine\b|hostinger|\blws\b|\bovh\b|madagascar internet|github|dropbox|mot de passe|export|sharepoint|base de donnees"),
]

THEME_SHAREPOINT = 'Notifications SharePoint Plannings'
THEME_HORS = 'Hors périmètre'
THEME_IT = 'IT / Hébergement & comptes'
THEME_QUALIFIER = 'À qualifier'

SHAREPOINT_SENDER = 'SharePoint Online'

NON_WORK_SENDERS = (
    r"^(LinkedIn|Alertes LinkedIn Jobs|LinkedIn Job Alerts|Pinterest|Sélection Quora|Quora Digest|Quora|Netflix"
    r"|Facebook|Facebook Groups|X|Alertes d'emploi de Google|Google Alerts|Meta for Business|Mobbin|Dribbble"
    r"|Fundora|Le Club IA.*|CGTrader Team|CGTrader|Vince de KreaCity|Prince Heaven|IESF.*|Esri France.*"
    r"|The Higgsfield.*|magasin shyam|Commercial Mora|Secrétariat école.*|Reprographie école|.*BOULANGER.*)$"
)
IT_SENDERS = r"^(Hostinger|Dropbox|GitHub|Experiential Labs|Google|Lws|MADANET INFO|contact@madanet\.info|MADAGASCAR INTERNET)$"
PERSONAL_SUBJECT = (
    r"ecole|lycee|parents d.?eleves|cheri|articles? (a vendre|dispo)|orthophon|bonne annee|voeux|anniversaire"
    r"|fashion|placement|receipt|delivery status|undeliverable|itineraire|hotel|\bbag\b|coaching|welcome|vanille"
    r"|impermeables|\*#\d+#|^test$|^teste|visa|passeport perso|livre perso|inscription en ce|colonialisme"
)
NEWSLETTER_RX = (
    r"unsubscribe|se desabonner|desinscri|view in browser|voir (la version|dans le navigateur)"
    r"|manage (your )?preferences|notification settings"
)

SUBJECT_TIE_CHARS = 6000
BODY_CHARS = 8000
BODY_MIN_HITS = 5

# Expéditeurs (nom ou adresse) d'homonymes externes : jamais associés à un employé.
# Compléter ici, ou via le réglage Django KNOWLEDGE_CLASSIFICATION_EXCLUDED_SENDERS (liste de mots).
EXCLUDED_EMPLOYEE_SENDERS = ('ambinintsoa', 'kadopub', 'grandjacques', 'sevrin', 'raherinjatovo')
# Noms qui ne désignent jamais un employé.
EXCLUDED_EMPLOYEE_NAMES = ('herizo', 'exemple', 'cheque')

OUVRAGE_MIN_LEN = 6
COMMUNE_MIN_LEN = 5
EXCLUDED_OUVRAGE_PREFIXES = ('antananarivo', 'toamasina', 'maevatanana', 'tamatave', 'cr ', 'terrain')
EXCLUDED_OUVRAGE_NAMES = ('analanjirofo', 'analamanga', 'fenerive', 'vavatenina')

REGION_KEYWORDS = ('analanjirofo', 'analamanga', 'atsinanana', 'antsinanana', 'alaotra mangoro', 'vatovavy',
                   'fitovinany', 'atsimo atsinanana', 'sava', 'diana', 'sofia')
REGION_ALIASES = {'antsinanana': 'atsinanana'}
ANALANJIROFO_HINT = r"\b(fnr|fenerive|vvt|vavatenina|anjahambe|mahambo|vohilengo|ampasina)\b"

_THEMES_COMPILED = [(name, workflow, re.compile(rx)) for name, workflow, rx in THEMES]
_THEME_WORKFLOW = {name: workflow for name, workflow, _ in THEMES}
_THEME_WORKFLOW.update({THEME_SHAREPOINT: 'planning', THEME_HORS: '', THEME_QUALIFIER: ''})
_PERSONAL_RX = re.compile(PERSONAL_SUBJECT)
_NEWSLETTER_RX = re.compile(NEWSLETTER_RX)
_ANALANJIROFO_RX = re.compile(ANALANJIROFO_HINT)


def norm(value):
    """Minuscules, sans accents, espaces multiples réduits."""
    text = unicodedata.normalize('NFD', str(value or '').lower())
    text = ''.join(ch for ch in text if unicodedata.category(ch) != 'Mn')
    return re.sub(r'\s+', ' ', text).strip()


_NON_WORK_RX = re.compile(norm(NON_WORK_SENDERS), re.IGNORECASE)
_IT_RX = re.compile(norm(IT_SENDERS), re.IGNORECASE)


def _word(name):
    return re.compile(r'\b' + re.escape(name) + r'\b')


def _excluded_senders():
    extra = getattr(settings, 'KNOWLEDGE_CLASSIFICATION_EXCLUDED_SENDERS', ()) or ()
    return {norm(x) for x in (*EXCLUDED_EMPLOYEE_SENDERS, *extra) if norm(x)}


# ---------------------------------------------------------------------------------------------
# Références (géographie, ouvrages, employés)
# ---------------------------------------------------------------------------------------------
class References:
    """Données de référence préparées une fois : listes de candidats déjà filtrées et triées.

    regions : [(id, nom)], communes : [(id, nom, region_id)],
    ouvrages : [(id, nom, [commune_id, ...])], linked_commune_ids : communes reliées à un ouvrage,
    employes : [(id, nom)].
    """

    def __init__(self, regions, communes, ouvrages, linked_commune_ids, employes):
        self.region_by_name = {}
        for pk, name in regions:
            self.region_by_name.setdefault(norm(name).replace('-', ' '), pk)
        commune_names = {}
        for _, name, _ in communes:
            commune_names[norm(name)] = commune_names.get(norm(name), 0) + 1
        self.commune_region = {pk: region_id for pk, _, region_id in communes}
        ouvrage_names = {}
        for _, name, _ in ouvrages:
            ouvrage_names[norm(name)] = ouvrage_names.get(norm(name), 0) + 1

        linked = set(linked_commune_ids)
        self.commune_candidates = sorted(
            ((pk, n, _word(n)) for pk, name, _ in communes
             for n in [norm(name)]
             if pk in linked and len(n) >= COMMUNE_MIN_LEN and commune_names[n] == 1),
            key=lambda row: -len(row[1]))

        def ouvrage_ok(n):
            return (len(n) >= OUVRAGE_MIN_LEN and ouvrage_names[n] == 1 and n not in commune_names
                    and not n.startswith(EXCLUDED_OUVRAGE_PREFIXES) and n not in EXCLUDED_OUVRAGE_NAMES)

        self.ouvrage_candidates = sorted(
            ((pk, n, _word(n), list(communes_ids)) for pk, name, communes_ids in ouvrages
             for n in [norm(name)] if ouvrage_ok(n)),
            key=lambda row: -len(row[1]))

        employe_names = {}
        for _, name in employes:
            employe_names[norm(name)] = employe_names.get(norm(name), 0) + 1
        self.employe_candidates = sorted(
            ((pk, n, _word(n)) for pk, name in employes
             for n in [norm(name)]
             if len(n) >= 4 and employe_names[n] == 1 and not re.search(r'\d', n)
             and n not in EXCLUDED_EMPLOYEE_NAMES),
            key=lambda row: -len(row[1]))


def build_references():
    from apps.billing.models import PointEau
    from apps.employees.models import Employe
    from apps.geography.models import Commune, Region
    from apps.organization.models import Ouvrage

    regions = list(Region.objects.values_list('pk', 'nom_region'))
    communes = list(Commune.objects.values_list('pk', 'nom_commune', 'district__region_id'))
    ouvrage_communes = {}
    rows = (PointEau.objects.filter(ouvrage__isnull=False, parcelle__village__fokontany__commune__isnull=False)
            .values_list('ouvrage_id', 'parcelle__village__fokontany__commune_id').distinct())
    for ouvrage_id, commune_id in rows:
        ouvrage_communes.setdefault(ouvrage_id, set()).add(commune_id)
    ouvrages = [(pk, name or '', sorted(ouvrage_communes.get(pk, ())))
                for pk, name in Ouvrage.objects.values_list('pk', 'nom_ouvrage')]
    linked = {c for ids in ouvrage_communes.values() for c in ids}
    employes = [(pk, surnom or nom or '') for pk, surnom, nom in Employe.objects.values_list('pk', 'surnom', 'nom')]
    return References(regions, communes, ouvrages, linked, employes)


_CACHE = {'refs': None, 'at': 0.0}
CACHE_SECONDS = 600


def get_references(refresh=False):
    if refresh or _CACHE['refs'] is None or time.time() - _CACHE['at'] > CACHE_SECONDS:
        _CACHE['refs'] = build_references()
        _CACHE['at'] = time.time()
    return _CACHE['refs']


# ---------------------------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------------------------
def _body_text(item):
    parts = [getattr(item, 'content', '') or '']
    attachments = getattr(item, 'attachments', None)
    if attachments is not None and getattr(item, 'pk', None) is not None and hasattr(attachments, 'all'):
        parts.extend(a.extracted_text or '' for a in attachments.all())
    elif isinstance(attachments, (list, tuple)):
        parts.extend(str(a) for a in attachments)
    return norm(' '.join(parts))


def _count(rx, text):
    return len(rx.findall(text))


def _theme(subject, sender_name, body):
    """Retourne (thème, méthode)."""
    if (sender_name or '').strip() == SHAREPOINT_SENDER:
        return THEME_SHAREPOINT, 'expediteur'
    sender = norm(sender_name)
    if _NON_WORK_RX.match(sender):
        return THEME_HORS, 'expediteur'
    if _IT_RX.match(sender):
        return THEME_IT, 'expediteur'
    if _PERSONAL_RX.search(subject):
        return THEME_HORS, 'objet_personnel'
    matches = [(name, rx) for name, _, rx in _THEMES_COMPILED if rx.search(subject)]
    if len(matches) == 1:
        return matches[0][0], 'objet'
    if matches:
        head = body[:SUBJECT_TIE_CHARS]
        best = max(matches, key=lambda m: _count(m[1], head))  # max() garde le premier en cas d'égalité
        return best[0], 'objet'
    head = body[:BODY_CHARS]
    if _NEWSLETTER_RX.search(head):
        return THEME_HORS, 'newsletter'
    scores = sorted(((_count(rx, head), -i, name) for i, (name, _, rx) in enumerate(_THEMES_COMPILED)), reverse=True)
    best, second = scores[0], scores[1]
    if best[0] >= BODY_MIN_HITS and best[0] >= 2 * second[0]:
        return best[2], 'corps'
    return THEME_QUALIFIER, 'aucune'


def _links(subject, sender_name, sender_email, refs):
    region = commune = ouvrage = correspondent = None
    for pk, _, rx, commune_ids in refs.ouvrage_candidates:
        if rx.search(subject):
            ouvrage = pk
            if len(commune_ids) == 1:
                commune = commune_ids[0]
            break
    if commune is None:
        for pk, _, rx in refs.commune_candidates:
            if rx.search(subject):
                commune = pk
                break
    if commune is not None:
        region = refs.commune_region.get(commune)
    if region is None:
        spaced = subject.replace('-', ' ')
        for keyword in sorted(REGION_KEYWORDS, key=len, reverse=True):
            if _word(keyword).search(spaced):
                region = refs.region_by_name.get(REGION_ALIASES.get(keyword, keyword))
                if region is not None:
                    break
    if region is None and _ANALANJIROFO_RX.search(subject):
        region = refs.region_by_name.get('analanjirofo')

    sender = norm(sender_name)
    identity = f'{sender} {norm(sender_email)}'
    if not any(_word(x).search(identity) for x in _excluded_senders()):
        for pk, _, rx in refs.employe_candidates:
            if rx.search(sender):
                correspondent = pk
                break
    return region, commune, ouvrage, correspondent


def classify(item, refs=None):
    """Retourne {"tags", "workflow", "region", "commune", "ouvrage", "correspondent", "method"}. N'écrit rien."""
    subject = norm(getattr(item, 'title', ''))
    sender_name = getattr(item, 'sender_name', '') or ''
    body = _body_text(item)
    theme, method = _theme(subject, sender_name, body)
    result = {'tags': theme, 'workflow': _THEME_WORKFLOW.get(theme, ''), 'region': None, 'commune': None,
              'ouvrage': None, 'correspondent': None, 'method': method}
    if theme in (THEME_HORS, THEME_SHAREPOINT):
        return result
    refs = refs or get_references()
    result['region'], result['commune'], result['ouvrage'], result['correspondent'] = _links(
        subject, sender_name, getattr(item, 'sender_email', '') or '', refs)
    return result


# ---------------------------------------------------------------------------------------------
# Écriture
# ---------------------------------------------------------------------------------------------
def is_unassigned(item):
    """Aucune affectation : ni mots-clés, ni workflow, ni région/commune/ouvrage."""
    return not (item.workflow or item.region_id or item.commune_id or item.ouvrage_id
                or (item.pk and item.tags.exists()))


def apply_classification(item, result=None, refs=None):
    """Applique le classement si le mail est vierge. Retourne le résultat appliqué, ou None. Ne lève jamais."""
    try:
        from .models import KnowledgeItem, KnowledgeTag
        from .search import rebuild_item
        from .search_cache import invalidate_search_cache

        if item.kind != KnowledgeItem.EMAIL or not is_unassigned(item):
            return None
        result = result or classify(item, refs)
        with transaction.atomic():
            item.workflow = result['workflow']
            item.region_id = result['region']
            item.commune_id = result['commune']
            item.ouvrage_id = result['ouvrage']
            if result['correspondent'] and not item.correspondent_id:
                item.correspondent_id = result['correspondent']
            item.save(update_fields=['workflow', 'region', 'commune', 'ouvrage', 'correspondent', 'updated_at'])
            tag, _ = KnowledgeTag.objects.get_or_create(name=result['tags'], defaults={'color': '#0f766e'})
            item.tags.add(tag)
        rebuild_item(item.id)
        invalidate_search_cache()
        return result
    except Exception:
        logger.exception('[ERROR] Classement automatique du mail %s impossible', getattr(item, 'pk', None))
        return None
