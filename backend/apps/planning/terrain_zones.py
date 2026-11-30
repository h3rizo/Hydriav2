"""Zones geographiques collectees par l'app Terrain : photos et autorites locales.

Une zone (region, district, commune, fokontany, village, parcelle) est rattachee a un ouvrage par la chaine
PointEau -> parcelle -> village -> fokontany -> commune -> district -> region. A collecter :

- la photo de chaque zone (une seule suffit pour les points ; le champ `photos` accepte plusieurs photos) ;
- pour un fokontany : nom et telephone du chef fokontany ; pour une commune : nom et telephone du maire
  (referentiel `usagers.Autorite`, types `chef_fokontany` et `maire`).

Le meme module sert la serialisation du snapshot terrain, la synchro (`photo_zone`, `update_authority`)
et le calcul des points negatifs (champs vides par zone, dedoubles par employe).
"""
from django.db import transaction

NIVEAUX = ('region', 'district', 'commune', 'fokontany', 'village', 'parcelle')
TYPE_AUTORITE = {'fokontany': 'chef_fokontany', 'commune': 'maire'}
LIBELLE_AUTORITE = {'fokontany': 'Chef fokontany', 'commune': 'Maire'}
LIBELLE_NIVEAU = {
    'region': 'Region', 'district': 'District', 'commune': 'Commune',
    'fokontany': 'Fokontany', 'village': 'Village', 'parcelle': 'Parcelle',
}


def _modele(niveau):
    from apps.geography import models as geo
    return {
        'region': geo.Region, 'district': geo.District, 'commune': geo.Commune,
        'fokontany': geo.Fokontany, 'village': geo.Village, 'parcelle': geo.Parcelle,
    }[niveau]


def _nom_champ(niveau):
    return 'reference_parcelle' if niveau == 'parcelle' else f'nom_{niveau}'


def photos_de(instance):
    """Photos d'une zone (retombe sur l'ancien champ `photo` si `photos` est vide)."""
    photos = list(getattr(instance, 'photos', None) or [])
    if not photos and getattr(instance, 'photo', None):
        photos = [instance.photo]
    return photos


def _vide(valeur):
    return valeur is None or (isinstance(valeur, str) and not valeur.strip())


def _chaine_par_ouvrage(ouvrage_ids):
    """[(ouvrage_id, {niveau: id})] distincts, pour les points d'eau des ouvrages."""
    from apps.billing.models import PointEau

    lignes = PointEau.objects.filter(ouvrage_id__in=list(ouvrage_ids), parcelle__isnull=False).values_list(
        'ouvrage_id', 'parcelle_id', 'parcelle__village_id', 'parcelle__village__fokontany_id',
        'parcelle__village__fokontany__commune_id', 'parcelle__village__fokontany__commune__district_id',
        'parcelle__village__fokontany__commune__district__region_id',
    ).distinct()
    resultat = set()
    for ouvrage_id, parcelle, village, fokontany, commune, district, region in lignes:
        ids = {'parcelle': parcelle, 'village': village, 'fokontany': fokontany,
               'commune': commune, 'district': district, 'region': region}
        resultat.add((ouvrage_id, tuple((niveau, ids[niveau]) for niveau in NIVEAUX if ids[niveau])))
    return [(ouvrage_id, dict(chaine)) for ouvrage_id, chaine in resultat]


def zones_par_ouvrage(ouvrage_ids):
    """{ouvrage_id: {(niveau, zone_id), ...}}."""
    resultat = {}
    for ouvrage_id, chaine in _chaine_par_ouvrage(ouvrage_ids):
        resultat.setdefault(ouvrage_id, set()).update((niveau, zone_id) for niveau, zone_id in chaine.items())
    return resultat


def _autorites(niveau, zone_ids):
    """{zone_id: Autorite} : l'autorite active la plus recente de la zone (chef fokontany / maire)."""
    from apps.usagers.models_reunions import Autorite

    colonne = f'{niveau}_id'
    autorites = Autorite.objects.filter(
        type_autorite=TYPE_AUTORITE[niveau], actif=True, **{f'{colonne}__in': list(zone_ids)},
    ).order_by('updated_at')
    return {getattr(autorite, colonne): autorite for autorite in autorites}


def _manques(photos, autorite, niveau):
    """(champs_vides, champs_controles) d'une zone."""
    vides = int(not photos)
    total = 1
    if niveau in TYPE_AUTORITE:
        vides += int(autorite is None or _vide(autorite.nom)) + int(autorite is None or _vide(autorite.contact))
        total += 2
    return vides, total


def manques_zones(zones_ids):
    """{(niveau, zone_id): (champs_vides, champs_controles)} pour un ensemble de zones."""
    par_niveau = {}
    for niveau, zone_id in zones_ids:
        par_niveau.setdefault(niveau, set()).add(zone_id)
    resultat = {}
    for niveau, ids in par_niveau.items():
        autorites = _autorites(niveau, ids) if niveau in TYPE_AUTORITE else {}
        for zone in _modele(niveau).objects.filter(id__in=ids).only('id', 'photo', 'photos'):
            resultat[(niveau, zone.id)] = _manques(photos_de(zone), autorites.get(zone.id), niveau)
    return resultat


def serialiser_zones(ouvrage_ids):
    """Liste des zones a collecter pour ces ouvrages (une entree par zone, avec les ouvrages concernes)."""
    par_ouvrage = zones_par_ouvrage(ouvrage_ids)
    ouvrages_de_zone = {}
    for ouvrage_id, zones in par_ouvrage.items():
        for cle in zones:
            ouvrages_de_zone.setdefault(cle, []).append(str(ouvrage_id))

    par_niveau = {}
    for niveau, zone_id in ouvrages_de_zone:
        par_niveau.setdefault(niveau, set()).add(zone_id)

    resultat = []
    for niveau in NIVEAUX:
        ids = par_niveau.get(niveau)
        if not ids:
            continue
        autorites = _autorites(niveau, ids) if niveau in TYPE_AUTORITE else {}
        champ_nom = _nom_champ(niveau)
        for zone in _modele(niveau).objects.filter(id__in=ids).order_by(champ_nom):
            autorite = autorites.get(zone.id)
            photos = photos_de(zone)
            entree = {
                'id': str(zone.id),
                'type': niveau,
                'type_libelle': LIBELLE_NIVEAU[niveau],
                'nom': getattr(zone, champ_nom) or '',
                'has_photo': bool(photos),
                'photo_count': len(photos),
                'ouvrage_ids': sorted(ouvrages_de_zone[(niveau, zone.id)]),
            }
            if niveau in TYPE_AUTORITE:
                entree['autorite'] = {
                    'id': str(autorite.id) if autorite else '',
                    'libelle': LIBELLE_AUTORITE[niveau],
                    'nom': (autorite.nom or '').strip() if autorite else '',
                    'telephone': (autorite.contact or '').strip() if autorite else '',
                    'has_name': bool(autorite and not _vide(autorite.nom)),
                    'has_phone': bool(autorite and not _vide(autorite.contact)),
                }
            resultat.append(entree)
    return resultat


def stats_zones(zones, ouvrage_ids=None):
    """Compteurs de ce qui manque dans les zones (celles liees a `ouvrage_ids` si fourni)."""
    gardees = [
        zone for zone in zones
        if ouvrage_ids is None or set(zone['ouvrage_ids']) & {str(i) for i in ouvrage_ids}
    ]
    autorites = [zone['autorite'] for zone in gardees if zone.get('autorite')]
    return {
        'total_zones': len(gardees),
        'zones_sans_photo': sum(not zone['has_photo'] for zone in gardees),
        'autorites_sans_nom': sum(not item['has_name'] for item in autorites),
        'autorites_sans_telephone': sum(not item['has_phone'] for item in autorites),
    }


def zone_autorisee(niveau, zone_id, ouvrage_ids):
    """La zone (instance) si elle est rattachee a l'un des ouvrages autorises, sinon None."""
    if niveau not in NIVEAUX:
        return None
    zone = _modele(niveau).objects.filter(id=zone_id).first()
    if zone is None:
        return None
    for zones in zones_par_ouvrage(ouvrage_ids).values():
        if (niveau, zone.id) in zones:
            return zone
    return None


def ajouter_photo(zone, photo_data_url):
    """Ajoute une photo (data URL) a la zone ; renvoie True si la zone n'avait aucune photo avant."""
    etait_vide = not photos_de(zone)
    photos = photos_de(zone)
    if photo_data_url not in photos:
        photos.append(photo_data_url)
    zone.photos = photos
    zone.photo = photos[0]
    zone.save(update_fields=['photos', 'photo'])
    return etait_vide


@transaction.atomic
def enregistrer_autorite(niveau, zone, nom, telephone):
    """Cree ou met a jour le chef fokontany / maire de la zone.

    Renvoie (autorite, nom_etait_vide, telephone_etait_vide) ; `None` pour un champ non fourni.
    """
    from apps.usagers.models_reunions import Autorite

    colonne = niveau
    autorite = Autorite.objects.filter(
        type_autorite=TYPE_AUTORITE[niveau], actif=True, **{colonne: zone},
    ).order_by('-updated_at').first()
    if autorite is None:
        autorite = Autorite(type_autorite=TYPE_AUTORITE[niveau], fonction=LIBELLE_AUTORITE[niveau], **{colonne: zone})
        if niveau == 'fokontany':
            autorite.commune = zone.commune
    nom_vide = _vide(autorite.nom)
    tel_vide = _vide(autorite.contact)
    if nom is not None:
        autorite.nom = nom.strip()[:255]
    if telephone is not None:
        autorite.contact = telephone.strip()[:50] or None
    autorite.save()
    return autorite, (nom_vide if nom is not None else None), (tel_vide if telephone is not None else None)
