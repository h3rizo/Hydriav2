"""
Outils de l'assistant Hydria (appeles par le LLM via function calling).

Principe : le bot reutilise les MEMES fonctions de calcul que les pages
(tableau de bord principal, synthese des recettes). Ses chiffres sont donc
identiques a ceux affiches a l'ecran, et il peut renvoyer un lien vers la
page deja filtree.

Confidentialite (palier gratuit Gemini = donnees reutilisees par Google) :
les outils ne renvoient que des agregats (comptages, sommes, taux) et des
noms de lieux ou d'ouvrages. Aucun nom, telephone ou numero d'abonne.
L'outil SQL libre est desactive par defaut (HYDRIA_BOT_SQL_ENABLED).
"""
import difflib
import logging
import re
import unicodedata
from datetime import datetime
from decimal import Decimal

from django.conf import settings
from django.db import connection, transaction

from . import page_catalog

logger = logging.getLogger(__name__)

NIVEAUX = ['region', 'district', 'commune', 'fokontany', 'village']
COULEURS = ['#2563eb', '#16a34a', '#dc2626', '#d97706', '#7c3aed', '#0891b2', '#db2777', '#65a30d']
MAX_ANNEES_EVOLUTION = 6


def normaliser(texte):
    texte = unicodedata.normalize('NFKD', str(texte or '')).encode('ascii', 'ignore').decode()
    return re.sub(r'\s+', ' ', re.sub(r"[^a-z0-9' -]+", ' ', texte.lower())).strip()


def _num(valeur):
    """Decimal/float -> nombre JSON (montants arrondis a l'ariary)."""
    if isinstance(valeur, Decimal):
        valeur = float(valeur)
    if isinstance(valeur, float):
        return round(valeur)
    return valeur


# =============================================================================
# Declarations des outils (JSON Schema, format commun Gemini / Claude)
# =============================================================================

_LIEU_PROPS = {
    'niveau': {'type': 'string', 'enum': NIVEAUX,
               'description': "Niveau du lieu renvoye par chercher_lieu. Vide = tout le reseau."},
    'lieu_id': {'type': 'string', 'description': "Identifiant (UUID) du lieu renvoye par chercher_lieu."},
}

TOOLS = [
    {
        'name': 'chercher_lieu',
        'description': (
            "Trouve une region, un district, une commune, un fokontany ou un village par son nom "
            "(tolere les fautes et les accents). Renvoie l'identifiant et la chaine geographique. "
            "A appeler AVANT tout calcul ou lien portant sur un lieu nomme par l'utilisateur."
        ),
        'parameters': {
            'type': 'object',
            'properties': {
                'nom': {'type': 'string', 'description': 'Nom du lieu tel que tape par utilisateur.'},
                'niveau': {'type': 'string', 'enum': NIVEAUX, 'description': 'Optionnel : restreindre a un niveau.'},
            },
            'required': ['nom'],
        },
    },
    {
        'name': 'chercher_ouvrage',
        'description': "Trouve un ouvrage (AEPG, PMH, puits...) par son nom. Renvoie identifiant, type et commune.",
        'parameters': {
            'type': 'object',
            'properties': {'nom': {'type': 'string'}},
            'required': ['nom'],
        },
    },
    {
        'name': 'chercher_page',
        'description': (
            "Cherche dans le catalogue des pages Hydria celles qui repondent a un sujet "
            "(population, recettes, ouvrages...). Renvoie les pages, leurs filtres et l'outil de calcul associe."
        ),
        'parameters': {
            'type': 'object',
            'properties': {'sujet': {'type': 'string'}},
            'required': ['sujet'],
        },
    },
    {
        'name': 'stats_reseau',
        'description': (
            "Chiffres du tableau de bord principal (memes calculs que la page) : habitants, habitants "
            "desservis et taux de desserte, villages et villages desservis, ouvrages en service, points "
            "d'eau (prives, publics, coupes, abandonnes), ouvrages par modalite de paiement. "
            "Renvoie aussi le lien vers le tableau de bord filtre."
        ),
        'parameters': {
            'type': 'object',
            'properties': {
                **_LIEU_PROPS,
                'annee': {'type': 'integer', 'description': "Optionnel : situation cumulee a la fin de cette annee."},
            },
        },
    },
    {
        'name': 'recettes',
        'description': (
            "Synthese des recettes d'une annee (memes calculs que la page Synthese Recettes Eau) : "
            "prevu, paye, ecart, taux de recouvrement par categorie (forfaitaire, volume, cartes sociales). "
            "Filtrable par region, district, commune ou ouvrage (pas par fokontany ni village). "
            "Renvoie les liens vers la page de synthese et les pages de detail filtrees."
        ),
        'parameters': {
            'type': 'object',
            'properties': {
                **_LIEU_PROPS,
                'annee': {'type': 'integer', 'description': "Annee (defaut : annee en cours)."},
                'ouvrage_id': {'type': 'string', 'description': 'Optionnel : UUID renvoye par chercher_ouvrage.'},
            },
        },
    },
    {
        'name': 'evolution_recettes',
        'description': (
            "Evolution annuelle des recettes (prevu et paye) sur plusieurs annees, pour tout le reseau, "
            f"une region, un district, une commune ou un ouvrage. {MAX_ANNEES_EVOLUTION} ans maximum. "
            "Produit automatiquement un graphique."
        ),
        'parameters': {
            'type': 'object',
            'properties': {
                **_LIEU_PROPS,
                'annee_debut': {'type': 'integer'},
                'annee_fin': {'type': 'integer'},
                'ouvrage_id': {'type': 'string'},
            },
            'required': ['annee_debut', 'annee_fin'],
        },
    },
    {
        'name': 'lien_page',
        'description': (
            "Construit un lien vers une page du catalogue, deja filtree. Utiliser les page_id et filtres "
            "renvoyes par chercher_page, et les identifiants renvoyes par chercher_lieu / chercher_ouvrage. "
            "Ne jamais ecrire d'URL soi-meme."
        ),
        'parameters': {
            'type': 'object',
            'properties': {
                'page_id': {'type': 'string'},
                # Gemini exige des proprietes explicites pour un objet : union des filtres du catalogue
                'filtres': {
                    'type': 'object',
                    'description': 'Filtres acceptes par la page (voir chercher_page), valeurs = UUID ou annee.',
                    'properties': {nom: {'type': 'string'} for nom in sorted(
                        {f for p in page_catalog.PAGES for f in p.get('filtres', {})})},
                },
                'objet_id': {'type': 'string', 'description': "Pour les fiches (commune, village, ouvrage) : l'UUID."},
            },
            'required': ['page_id'],
        },
    },
    {
        'name': 'graphique',
        'description': (
            "Affiche un graphique sous la reponse a partir de chiffres deja obtenus par un autre outil. "
            "Ne jamais inventer de valeurs."
        ),
        'parameters': {
            'type': 'object',
            'properties': {
                'type': {'type': 'string', 'enum': ['bar', 'line', 'pie', 'doughnut']},
                'titre': {'type': 'string'},
                'etiquettes': {'type': 'array', 'items': {'type': 'string'}},
                'series': {
                    'type': 'array',
                    'items': {
                        'type': 'object',
                        'properties': {
                            'nom': {'type': 'string'},
                            'valeurs': {'type': 'array', 'items': {'type': 'number'}},
                        },
                        'required': ['nom', 'valeurs'],
                    },
                },
            },
            'required': ['type', 'titre', 'etiquettes', 'series'],
        },
    },
]

TOOL_SQL = {
    'name': 'requete_sql',
    'description': (
        "DERNIER RECOURS, si aucun autre outil ne repond : execute une requete SELECT en lecture seule "
        "(PostgreSQL) sur les tables autorisees. Toujours agreger (COUNT, SUM, AVG, GROUP BY). "
        "Tables et colonnes autorisees : {schema}"
    ),
    'parameters': {
        'type': 'object',
        'properties': {'sql': {'type': 'string', 'description': 'Une seule requete SELECT.'}},
        'required': ['sql'],
    },
}


# =============================================================================
# Garde-fou SQL (fonction pure, testee sans base)
# =============================================================================

MOTS_INTERDITS = re.compile(
    r'\b(insert|update|delete|drop|alter|create|truncate|grant|revoke|copy|merge|call|do|execute|'
    r'vacuum|analyze|comment|lock|listen|notify|set|reset|refresh|security|pg_sleep|dblink|lo_import)\b',
    re.IGNORECASE,
)


def verifier_sql(sql, tables_autorisees, limite=200):
    """
    Renvoie (sql_sur, None) ou (None, message_erreur).
    Une seule requete SELECT/WITH, aucune ecriture, uniquement des tables autorisees,
    LIMIT impose.
    """
    if not sql or not sql.strip():
        return None, "Requete vide."
    propre = re.sub(r'--[^\n]*|/\*.*?\*/', ' ', sql, flags=re.DOTALL).strip().rstrip(';').strip()
    if ';' in propre:
        return None, "Une seule requete a la fois."
    if not re.match(r'^(select|with)\b', propre, re.IGNORECASE):
        return None, "Seules les requetes SELECT sont autorisees."
    if MOTS_INTERDITS.search(propre):
        return None, "Mot-cle interdit dans la requete (lecture seule)."
    if re.search(r'\bpg_|\binformation_schema\b', propre, re.IGNORECASE):
        return None, "Les tables systeme ne sont pas autorisees."

    autorisees = {t.lower() for t in tables_autorisees}
    ctes = {m.lower() for m in re.findall(r'(?:with|,)\s*([a-zA-Z_][\w]*)\s+as\s*\(', propre, re.IGNORECASE)}
    citees = re.findall(r'\b(?:from|join)\s+("?[\w.]+"?)', propre, re.IGNORECASE)
    for table in citees:
        nom = table.strip('"').split('.')[-1].lower()
        if nom == '(' or nom in ctes:
            continue
        if nom not in autorisees:
            return None, f"Table non autorisee : {nom}"
    if not citees:
        return None, "La requete doit lire au moins une table autorisee."

    if not re.search(r'\blimit\s+\d+\s*$', propre, re.IGNORECASE):
        propre = f"{propre}\nLIMIT {limite}"
    return propre, None


def construire_graphique(type_graphique, titre, etiquettes, series):
    """Configuration Chart.js lue telle quelle par chat_interface.html (metadata.chart_data)."""
    datasets = []
    for i, serie in enumerate(series or []):
        couleur = COULEURS[i % len(COULEURS)]
        ds = {'label': serie.get('nom', f'Serie {i + 1}'), 'data': [_num(v) for v in serie.get('valeurs', [])]}
        if type_graphique in ('pie', 'doughnut'):
            ds['backgroundColor'] = [COULEURS[j % len(COULEURS)] for j in range(len(ds['data']))]
        else:
            ds['backgroundColor'] = couleur
            ds['borderColor'] = couleur
            ds['fill'] = False
        datasets.append(ds)
    return {
        'type': type_graphique if type_graphique in ('bar', 'line', 'pie', 'doughnut') else 'bar',
        'data': {'labels': [str(e) for e in (etiquettes or [])], 'datasets': datasets},
        'options': {
            'responsive': True,
            'plugins': {'title': {'display': True, 'text': titre}, 'legend': {'display': len(datasets) > 1 or type_graphique in ('pie', 'doughnut')}},
        },
    }


# =============================================================================
# Execution des outils
# =============================================================================

class BotToolbox:
    """Execute les outils pour l'utilisateur de `request` (permissions comprises)."""

    def __init__(self, request):
        self.request = request
        self.user = request.user
        self.liens = []          # liens proposes a l'utilisateur
        self.graphique = None    # derniere configuration Chart.js
        self.sql_actif = bool(getattr(settings, 'HYDRIA_BOT_SQL_ENABLED', False))

    # --- declarations -------------------------------------------------------
    def declarations(self):
        tools = list(TOOLS)
        if self.sql_actif:
            tool = dict(TOOL_SQL)
            tool['description'] = TOOL_SQL['description'].format(schema=self._schema_sql())
            tools.append(tool)
        return tools

    # --- point d'entree -----------------------------------------------------
    def execute(self, name, args):
        handler = getattr(self, f'outil_{name}', None)
        if handler is None or (name == 'requete_sql' and not self.sql_actif):
            return {'erreur': f"Outil inconnu : {name}"}
        try:
            return handler(**(args or {}))
        except TypeError as exc:
            return {'erreur': f"Parametres invalides pour {name} : {exc}"}
        except Exception as exc:  # l'erreur est renvoyee au modele, qui peut se corriger
            logger.exception("[ERROR] Outil bot %s", name)
            return {'erreur': f"Echec de {name} : {exc}"}

    def _ajouter_lien(self, lien):
        if lien and lien.get('url') and lien['url'] not in {l['url'] for l in self.liens}:
            self.liens.append({'url': lien['url'], 'titre': lien.get('titre', '')})
        return lien

    # --- geographie ---------------------------------------------------------
    def _modeles(self):
        from apps.geography.models import Commune, District, Fokontany, Region, Village
        return {
            'region': (Region, 'nom_region'),
            'district': (District, 'nom_district'),
            'commune': (Commune, 'nom_commune'),
            'fokontany': (Fokontany, 'nom_fokontany'),
            'village': (Village, 'nom_village'),
        }

    def chaine_geo(self, niveau, obj):
        """{'region': {'id','nom'}, 'district': ..., jusqu'au niveau de obj}."""
        chaine = {}
        courant, niv = obj, niveau
        parents = {'village': 'fokontany', 'fokontany': 'commune', 'commune': 'district', 'district': 'region'}
        champs = {n: c for n, (_, c) in self._modeles().items()}
        while courant is not None and niv:
            chaine[niv] = {'id': str(courant.pk), 'nom': getattr(courant, champs[niv], '')}
            parent = parents.get(niv)
            courant = getattr(courant, parent, None) if parent else None
            niv = parent
        return {n: chaine[n] for n in NIVEAUX if n in chaine}

    def _objet_lieu(self, niveau, lieu_id):
        if not niveau or not lieu_id:
            return None
        modele, _ = self._modeles()[niveau]
        return modele.objects.get(pk=lieu_id)

    def outil_chercher_lieu(self, nom, niveau=None):
        cible = normaliser(nom)
        if not cible:
            return {'erreur': 'Nom vide.'}
        niveaux = [niveau] if niveau in NIVEAUX else NIVEAUX
        resultats = []
        for niv in niveaux:
            modele, champ = self._modeles()[niv]
            candidats = list(modele.objects.filter(**{f'{champ}__icontains': nom.strip()})[:10])
            if not candidats:
                # Tolerance aux fautes et aux accents : comparaison sur les noms normalises
                noms = {}
                for pk, valeur in modele.objects.values_list('pk', champ):
                    noms.setdefault(normaliser(valeur), []).append(pk)
                proches = difflib.get_close_matches(cible, list(noms), n=5, cutoff=0.75)
                ids = [pk for p in proches for pk in noms[p]][:10]
                candidats = list(modele.objects.filter(pk__in=ids))
            for obj in candidats:
                score = difflib.SequenceMatcher(None, cible, normaliser(getattr(obj, champ))).ratio()
                resultats.append((score, niv, obj))
        resultats.sort(key=lambda r: (-r[0], NIVEAUX.index(r[1])))
        if not resultats:
            return {'resultats': [], 'message': f"Aucun lieu trouve pour '{nom}'."}
        return {
            'resultats': [
                {'niveau': niv, 'id': str(obj.pk), 'nom': getattr(obj, self._modeles()[niv][1]),
                 'chaine': self.chaine_geo(niv, obj), 'ressemblance_pct': int(score * 100)}
                for score, niv, obj in resultats[:8]
            ],
            'conseil': "Si plusieurs lieux correspondent (homonymes), demander lequel a l'utilisateur.",
        }

    # --- ouvrages -----------------------------------------------------------
    def _ouvrages_accessibles(self):
        """Meme perimetre que le tableau de bord principal (hydria.views.dashboard_api)."""
        from apps.employees.permissions import filter_queryset_by_permissions
        from apps.organization.models import Ouvrage
        from apps.organization.scoping import apply_user_responsable_ouvrage_scope

        qs = filter_queryset_by_permissions(Ouvrage.objects.all(), self.user)
        scoped = apply_user_responsable_ouvrage_scope(qs.values_list('id', flat=True), self.user)
        if scoped is not None:
            qs = qs.filter(id__in=scoped)
        return qs

    def outil_chercher_ouvrage(self, nom):
        qs = self._ouvrages_accessibles().filter(nom_ouvrage__icontains=nom.strip()).select_related('type_ouvrage')[:10]
        resultats = []
        for ouvrage in qs:
            pe = ouvrage.pointeau_set.select_related('parcelle__village__fokontany__commune').first()
            commune = getattr(getattr(getattr(getattr(pe, 'parcelle', None), 'village', None), 'fokontany', None), 'commune', None)
            resultats.append({
                'id': str(ouvrage.pk),
                'nom': ouvrage.nom_ouvrage,
                'type': getattr(ouvrage.type_ouvrage, 'nom_type_ouvrage', None),
                'commune': getattr(commune, 'nom_commune', None),
                'commune_id': str(commune.pk) if commune else None,
            })
        return {'resultats': resultats} if resultats else {'resultats': [], 'message': f"Aucun ouvrage accessible nomme '{nom}'."}

    # --- catalogue de pages -------------------------------------------------
    def outil_chercher_page(self, sujet):
        pages = page_catalog.chercher_pages(sujet)
        return {'pages': pages} if pages else {'pages': [], 'message': 'Aucune page du catalogue pour ce sujet.'}

    def outil_lien_page(self, page_id, filtres=None, objet_id=None):
        return self._ajouter_lien(page_catalog.construire_lien(page_id, filtres or {}, objet_id))

    # --- tableau de bord principal ------------------------------------------
    def outil_stats_reseau(self, niveau=None, lieu_id=None, annee=None):
        from hydria.views import _resolve_dashboard_organisation_filter, calculate_dashboard_stats_with_permissions

        geo = {f'{n}_id': None for n in NIVEAUX}
        chaine = {}
        if niveau and lieu_id:
            obj = self._objet_lieu(niveau, lieu_id)
            chaine = self.chaine_geo(niveau, obj)
            geo[f'{niveau}_id'] = str(obj.pk)
        organisation_id = _resolve_dashboard_organisation_filter(self.user, '')
        stats = calculate_dashboard_stats_with_permissions(
            self._ouvrages_accessibles(), geo['region_id'], geo['district_id'], geo['commune_id'],
            geo['fokontany_id'], geo['village_id'], str(annee) if annee else None, organisation_id,
        )
        cles = [
            'habitants', 'habitants_desservis', 'pct_habitants_desservis', 'habitants_prives',
            'habitants_publics', 'villages', 'villages_desservis', 'communes', 'districts', 'ouvrages',
            'points_eau_total', 'points_eau_prives', 'points_eau_publics', 'points_eau_coupes',
            'points_eau_abandonnes', 'ouvrages_forfaitaire', 'ouvrages_volume', 'ouvrages_mixte',
            'points_eau_forfaitaire', 'points_eau_volume', 'points_eau_mixte',
        ]
        filtres = page_catalog.filtres_geo_pour_page('dashboard_principal', {n: v['id'] for n, v in chaine.items()})
        if annee:
            filtres['annee'] = str(annee)
        lien = self._ajouter_lien(page_catalog.construire_lien('dashboard_principal', filtres))
        return {
            'perimetre': {n: v['nom'] for n, v in chaine.items()} or 'tout le reseau accessible',
            'annee': annee or 'situation actuelle',
            'chiffres': {k: _num(stats.get(k)) for k in cles if k in stats},
            'definitions': {
                'habitants_desservis': "habitants des parcelles reliees a un point d'eau actif",
                'pct_habitants_desservis': 'part des habitants desservis, en pourcentage entier',
            },
            'lien': lien.get('url'),
        }

    # --- recettes ------------------------------------------------------------
    def _filtres_recettes(self, annee, niveau, lieu_id, ouvrage_id):
        from apps.accounting.views_dashboard_recettes import filtres_recettes

        if niveau in ('fokontany', 'village'):
            raise ValueError("La synthese des recettes se filtre par region, district, commune ou ouvrage, "
                             "pas par fokontany ni village.")
        chaine = {}
        if niveau and lieu_id:
            chaine = self.chaine_geo(niveau, self._objet_lieu(niveau, lieu_id))
        ids = {n: v['id'] for n, v in chaine.items()}
        filters = filtres_recettes(
            annee=annee, region=ids.get('region', '') if niveau == 'region' else '',
            district=ids.get('district', '') if niveau == 'district' else '',
            commune=ids.get('commune', '') if niveau == 'commune' else '',
            ouvrage=ouvrage_id or '',
        )
        return filters, chaine

    def outil_recettes(self, annee=None, niveau=None, lieu_id=None, ouvrage_id=None):
        from apps.accounting.views_dashboard_recettes import calculer_synthese_recettes

        filters, chaine = self._filtres_recettes(annee, niveau, lieu_id, ouvrage_id)
        synthese = calculer_synthese_recettes(self.request, filters)
        total_prevu, total_paye = synthese['total_prevu'], synthese['total_paye']

        filtres_url = {'annee': str(filters['annee'])}
        for cle in ('region', 'district', 'commune', 'ouvrage'):
            if filters[f'filter_{cle}']:
                filtres_url[cle] = filters[f'filter_{cle}']
        lien = self._ajouter_lien(page_catalog.construire_lien('recettes_globales', filtres_url))
        liens_detail = {}
        for page_id in ('paiements_volume', 'paiements_forfaitaire'):
            l = page_catalog.construire_lien(page_id, filtres_url)
            liens_detail[page_id] = l.get('url')

        return {
            'annee': filters['annee'],
            'perimetre': {n: v['nom'] for n, v in chaine.items()} or 'tout le reseau accessible',
            'unite': 'ariary',
            'total': {
                'prevu': _num(total_prevu), 'paye': _num(total_paye), 'ecart': _num(synthese['ecart']),
                'taux_recouvrement_pct': int(total_paye / total_prevu * 100) if total_prevu > 0 else 0,
                'nb_ouvrages': len(synthese['ouvrages_couverts']),
            },
            'par_categorie': [
                {'categorie': c.get('label'), 'definition': c.get('description'),
                 'prevu': _num(c.get('prevision')), 'paye': _num(c.get('paye')), 'ecart': _num(c.get('ecart')),
                 'taux_pct': c.get('taux'), 'nb_ouvrages': c.get('nb_ouvrages')}
                for c in synthese['categories']
            ],
            'lien': lien.get('url'),
            'liens_detail': liens_detail,
        }

    def outil_evolution_recettes(self, annee_debut, annee_fin, niveau=None, lieu_id=None, ouvrage_id=None):
        from apps.accounting.views_dashboard_recettes import calculer_synthese_recettes

        annee_debut, annee_fin = int(annee_debut), int(annee_fin)
        annee_fin = min(annee_fin, datetime.now().year)
        if annee_debut > annee_fin:
            annee_debut, annee_fin = annee_fin, annee_debut
        annee_debut = max(annee_debut, annee_fin - MAX_ANNEES_EVOLUTION + 1)

        serie, chaine = [], {}
        for annee in range(annee_debut, annee_fin + 1):
            filters, chaine = self._filtres_recettes(annee, niveau, lieu_id, ouvrage_id)
            s = calculer_synthese_recettes(self.request, filters)
            serie.append({
                'annee': annee, 'prevu': _num(s['total_prevu']), 'paye': _num(s['total_paye']),
                'taux_pct': int(s['total_paye'] / s['total_prevu'] * 100) if s['total_prevu'] > 0 else 0,
            })

        perimetre = ' > '.join(v['nom'] for v in chaine.values()) or 'tout le reseau'
        self.graphique = construire_graphique(
            'bar', f'Recettes {annee_debut}-{annee_fin} - {perimetre} (Ar)',
            [str(p['annee']) for p in serie],
            [{'nom': 'Prevu', 'valeurs': [p['prevu'] for p in serie]},
             {'nom': 'Paye', 'valeurs': [p['paye'] for p in serie]}],
        )
        filtres_url = {'annee': str(annee_fin)}
        if niveau in ('region', 'district', 'commune') and lieu_id:
            filtres_url[niveau] = lieu_id
        if ouvrage_id:
            filtres_url['ouvrage'] = ouvrage_id
        lien = self._ajouter_lien(page_catalog.construire_lien('recettes_globales', filtres_url))
        return {
            'perimetre': perimetre, 'unite': 'ariary', 'serie': serie,
            'graphique': 'affiche automatiquement sous la reponse',
            'note': 'Les releves au volume ne sont suivis dans Hydria que depuis decembre 2024.',
            'lien_annee_la_plus_recente': lien.get('url'),
        }

    # --- graphique ------------------------------------------------------------
    def outil_graphique(self, type, titre, etiquettes, series):
        self.graphique = construire_graphique(type, titre, etiquettes, series)
        return {'ok': True, 'message': 'Graphique affiche sous la reponse.'}

    # --- SQL de secours ------------------------------------------------------
    def _tables_sql(self):
        return [t.strip() for t in getattr(settings, 'HYDRIA_BOT_SQL_TABLES', []) if t.strip()]

    def _schema_sql(self):
        lignes = []
        with connection.cursor() as cursor:
            for table in self._tables_sql():
                try:
                    colonnes = [c.name for c in connection.introspection.get_table_description(cursor, table)]
                except Exception:
                    continue
                lignes.append(f"{table}({', '.join(colonnes)})")
        return '; '.join(lignes) or 'aucune'

    def outil_requete_sql(self, sql):
        sur, erreur = verifier_sql(sql, self._tables_sql())
        if erreur:
            return {'erreur': erreur}
        delai = int(getattr(settings, 'HYDRIA_BOT_SQL_TIMEOUT_MS', 8000))
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute('SET TRANSACTION READ ONLY')
                cursor.execute(f'SET LOCAL statement_timeout = {delai:d}')
                cursor.execute(sur)
                colonnes = [c[0] for c in cursor.description]
                lignes = cursor.fetchall()
        return {'colonnes': colonnes, 'lignes': [[_num(v) if isinstance(v, (Decimal, float)) else v for v in l] for l in lignes],
                'nb_lignes': len(lignes), 'sql_execute': sur}
