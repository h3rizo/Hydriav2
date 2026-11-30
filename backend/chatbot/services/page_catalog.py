"""
Catalogue des pages Hydria connues de l'assistant.

Chaque entree decrit une page existante : a quoi elle sert, quels filtres
elle lit dans l'URL, et comment construire un lien deja filtre.

Le modele ne fabrique JAMAIS d'URL lui-meme : il demande un lien a
`construire_lien(page_id, filtres)`, qui verifie la page, le nom et le
format de chaque filtre, puis assemble l'URL avec reverse().

Pour ajouter une page : ajouter une entree dans PAGES (la page doit lire
ses filtres dans request.GET, ou en JavaScript depuis location.search).
"""
import re
import uuid
from urllib.parse import urlencode

from django.urls import NoReverseMatch, reverse

UUID_RE = re.compile(r'^[0-9a-fA-F-]{32,36}$')

# Types de filtre : 'uuid', 'annee', 'texte'
PAGES = [
    {
        'id': 'dashboard_principal',
        'titre': 'Tableau de bord principal',
        'url_name': 'dashboard_principal',
        'description': (
            "Indicateurs globaux du reseau : habitants, habitants desservis et taux de desserte, "
            "villages desservis, ouvrages en service, points d'eau (prives, publics, coupes, abandonnes), "
            "repartition par modalite de paiement (forfaitaire, volume, mixte), tableau par commune."
        ),
        'sujets': ['population', 'habitants', 'desserte', 'population desservie', 'villages desservis',
                   'ouvrages', "points d'eau", 'branchements', 'kiosques', 'coupures', 'modalites'],
        'filtres': {
            'region_id': 'uuid', 'district_id': 'uuid', 'commune_id': 'uuid',
            'fokontany_id': 'uuid', 'village_id': 'uuid', 'annee': 'annee', 'organisation': 'uuid',
        },
        # La page attend la chaine complete region > district > commune > ...
        'chaine_geo': {'region': 'region_id', 'district': 'district_id', 'commune': 'commune_id',
                       'fokontany': 'fokontany_id', 'village': 'village_id'},
        'outil_calcul': 'stats_reseau',
    },
    {
        'id': 'recettes_globales',
        'titre': 'Synthese des recettes eau',
        'url_name': 'accounting:dashboard_recettes_globales',
        'description': (
            "Recettes de l'annee : prevu, paye, ecart et taux de recouvrement, par categorie "
            "(forfaitaire, paiements au volume, cartes sociales), detail par commune. Filtrable par "
            "annee, region, district, commune, ouvrage."
        ),
        'sujets': ['recettes', 'recouvrement', 'paiements', 'impayes', 'ecart', 'prevu', 'paye',
                   'forfaitaire', 'volume', 'cartes sociales', 'chiffre d affaires'],
        'filtres': {
            'annee': 'annee', 'region': 'uuid', 'district': 'uuid', 'commune': 'uuid',
            'ouvrage': 'uuid', 'organisation': 'uuid',
        },
        'chaine_geo': {'region': 'region', 'district': 'district', 'commune': 'commune'},
        'outil_calcul': 'recettes',
    },
    {
        'id': 'paiements_volume',
        'titre': 'Paiements au volume (detail par ouvrage)',
        'url_name': 'accounting:dashboard_paiements_volume',
        'description': "Detail des paiements au volume par ouvrage et par mois : releves prevus, paiements DiameX 707401, ecarts.",
        'sujets': ['paiements au volume', 'releves', 'recouvrement volume', 'ecart par ouvrage', 'mensuel'],
        'filtres': {'annee': 'annee', 'region': 'uuid', 'district': 'uuid', 'commune': 'uuid',
                    'ouvrage': 'uuid', 'organisation': 'uuid'},
        'chaine_geo': {'region': 'region', 'district': 'district', 'commune': 'commune'},
        'outil_calcul': 'recettes',
    },
    {
        'id': 'paiements_forfaitaire',
        'titre': 'Paiements forfaitaires (detail par ouvrage)',
        'url_name': 'accounting:dashboard_paiements_forfaitaire',
        'description': "Detail des paiements forfaitaires par ouvrage et par trimestre : montants attendus, payes (compte 748411), retards.",
        'sujets': ['forfaitaire', 'paiements forfaitaires', 'trimestre', 'retards', 'BF', 'PMH'],
        'filtres': {'annee': 'annee', 'region': 'uuid', 'district': 'uuid', 'commune': 'uuid',
                    'ouvrage': 'uuid', 'organisation': 'uuid'},
        'chaine_geo': {'region': 'region', 'district': 'district', 'commune': 'commune'},
        'outil_calcul': 'recettes',
    },
    {
        'id': 'fiche_commune',
        'titre': "Fiche d'une commune",
        'url_name': 'geography:commune_detail',
        'description': "Fiche detaillee d'une commune : fokontany, villages, informations generales.",
        'sujets': ['commune', 'fiche commune', 'fokontany de la commune'],
        'parametre_chemin': 'commune',
    },
    {
        'id': 'fiche_village',
        'titre': "Fiche d'un village",
        'url_name': 'geography:village_detail',
        'description': "Fiche detaillee d'un village : parcelles, habitants, liaisons routieres.",
        'sujets': ['village', 'fiche village', 'acces', 'liaisons'],
        'parametre_chemin': 'village',
    },
    {
        'id': 'fiche_ouvrage',
        'titre': "Fiche d'un ouvrage",
        'url_name': 'ouvrages:ouvrage_detail',
        'description': "Fiche detaillee d'un ouvrage : points d'eau relies, equipements, modalite de gestion.",
        'sujets': ['ouvrage', 'fiche ouvrage', 'AEPG', 'PMH', 'puits', 'equipements'],
        'parametre_chemin': 'ouvrage',
    },
]

PAGES_PAR_ID = {p['id']: p for p in PAGES}


def _normaliser(texte):
    import unicodedata
    texte = unicodedata.normalize('NFKD', str(texte or '')).encode('ascii', 'ignore').decode()
    return re.sub(r"[^a-z0-9 ]+", ' ', texte.lower()).strip()


def chercher_pages(sujet, limite=4):
    """Pages dont le titre, la description ou les sujets correspondent le mieux."""
    mots = [m for m in _normaliser(sujet).split() if len(m) > 2]
    scores = []
    for page in PAGES:
        sujets_txt = _normaliser(' '.join(page.get('sujets', [])))
        texte = _normaliser(page['titre'] + ' ' + page['description'])
        score = sum(3 for m in mots if m in sujets_txt) + sum(1 for m in mots if m in texte)
        if score:
            scores.append((score, page))
    scores.sort(key=lambda s: -s[0])
    return [resume_page(p) for _, p in scores[:limite]]


def resume_page(page):
    return {
        'page_id': page['id'],
        'titre': page['titre'],
        'description': page['description'],
        'filtres_acceptes': sorted(page.get('filtres', {}).keys()) or (
            [page['parametre_chemin'] + '_id'] if page.get('parametre_chemin') else []),
        'outil_de_calcul': page.get('outil_calcul'),
    }


def _valider(type_filtre, valeur):
    valeur = str(valeur).strip()
    if type_filtre == 'uuid':
        if not UUID_RE.match(valeur):
            return None
        try:
            return str(uuid.UUID(valeur))
        except ValueError:
            return None
    if type_filtre == 'annee':
        return valeur if re.fullmatch(r'(19|20)\d{2}', valeur) else None
    return valeur[:100] or None


def construire_lien(page_id, filtres=None, objet_id=None):
    """
    Construit un lien filtre vers une page du catalogue.
    Renvoie {'url', 'titre', 'filtres_ignores'} ou {'erreur': ...}.
    """
    page = PAGES_PAR_ID.get(page_id)
    if not page:
        return {'erreur': f"Page inconnue : {page_id}. Pages possibles : {', '.join(PAGES_PAR_ID)}"}

    if page.get('parametre_chemin'):
        valeur = _valider('uuid', objet_id or (filtres or {}).get(page['parametre_chemin'] + '_id', ''))
        if not valeur:
            return {'erreur': f"Cette page demande l'identifiant ({page['parametre_chemin']}_id) obtenu avec chercher_lieu ou chercher_ouvrage."}
        try:
            url = reverse(page['url_name'], kwargs={'pk': valeur})
        except NoReverseMatch:
            return {'erreur': f"Route introuvable pour {page_id}"}
        return {'url': url, 'titre': page['titre'], 'filtres_ignores': []}

    try:
        base = reverse(page['url_name'])
    except NoReverseMatch:
        return {'erreur': f"Route introuvable pour {page_id}"}

    retenus, ignores = {}, []
    for nom, valeur in (filtres or {}).items():
        type_filtre = page['filtres'].get(nom)
        propre = _valider(type_filtre, valeur) if type_filtre and valeur not in (None, '') else None
        if propre:
            retenus[nom] = propre
        elif valeur not in (None, ''):
            ignores.append(nom)
    # Ordre stable des parametres dans l'URL
    ordre = list(page['filtres'].keys())
    query = urlencode([(k, retenus[k]) for k in ordre if k in retenus])
    return {'url': f"{base}?{query}" if query else base, 'titre': page['titre'], 'filtres_ignores': ignores}


def filtres_geo_pour_page(page_id, chaine):
    """
    Traduit une chaine geographique {'region': id, 'district': id, ...}
    dans les noms de filtres attendus par la page.
    """
    page = PAGES_PAR_ID.get(page_id) or {}
    correspondance = page.get('chaine_geo', {})
    return {correspondance[niveau]: valeur for niveau, valeur in chaine.items()
            if niveau in correspondance and valeur}
