"""Points négatifs des employés : champs non remplis dans les ouvrages dont ils répondent.

Un employé répond d'un ouvrage s'il en est responsable (EmployeOuvrages actif) ou si l'un de ses
subordonnés actifs, direct ou indirect, l'est (HierarchieEmploye). Sur chaque ouvrage on contrôle :

- chaque point d'eau : coordonnées GPS, photo, nom de l'abonné, téléphone (4 champs) ;
- chaque équipement constitutif : coordonnées GPS, photo (2 champs) ;
- chaque zone géographique rattachée à l'ouvrage (région, district, commune, fokontany, village, parcelle) :
  photo (1 champ), plus nom et téléphone du chef fokontany (fokontany) ou du maire (commune) ;
  une zone partagée par plusieurs ouvrages d'un même employé n'est comptée qu'une fois.

Deux nombres en sortie : les champs vides en valeur absolue, et leur part dans le total des champs
contrôlés. C'est un état à l'instant présent, pas un cumul sur une période.
"""
from datetime import date

from django.db.models import Q


POSTES_EXCLUS = ('Mpikojakoja ifotony', 'Caissière', 'Responsable administratif et financier')


def employes_exclus():
    """Ids des employés dont le poste est absent des classements."""
    from apps.employees.models import Employe
    return set(Employe.objects.filter(poste__nom_poste__in=POSTES_EXCLUS).values_list('pk', flat=True))


def _vide(valeur):
    return valeur is None or (isinstance(valeur, str) and not valeur.strip()) or valeur == [] or valeur == {}


def manques_par_ouvrage():
    """{ouvrage_id: [champs_vides, champs_controles]} pour tous les ouvrages ayant des points d'eau ou équipements."""
    from apps.billing.models import PointEau
    from apps.infrastructure.models import EquipementConstitutif

    resultat = {}

    def ajouter(ouvrage_id, vides, total):
        ligne = resultat.setdefault(ouvrage_id, [0, 0])
        ligne[0] += vides
        ligne[1] += total

    points = PointEau.objects.filter(ouvrage__isnull=False).values_list(
        'ouvrage_id', 'latitude', 'longitude', 'photos', 'nomabonne', 'numeroteleph')
    for ouvrage_id, latitude, longitude, photos, nom, telephone in points.iterator():
        vides = int(latitude is None or longitude is None) + int(_vide(photos)) + int(_vide(nom)) + int(_vide(telephone))
        ajouter(ouvrage_id, vides, 4)

    equipements = EquipementConstitutif.objects.filter(ouvrage__isnull=False).values_list(
        'ouvrage_id', 'latitude', 'longitude', 'photos')
    for ouvrage_id, latitude, longitude, photos in equipements.iterator():
        ajouter(ouvrage_id, int(latitude is None or longitude is None) + int(_vide(photos)), 2)
    return resultat


def ouvrages_par_employe(reference_date=None):
    """{employe_id: set(ouvrage_id)} : ouvrages en responsabilité directe plus ceux des subordonnés actifs."""
    from apps.employees.models import EmployeOuvrages, HierarchieEmploye

    reference_date = reference_date or date.today()
    directs = {}
    liens = EmployeOuvrages.objects.filter(date_debut__lte=reference_date).filter(
        Q(date_fin__isnull=True) | Q(date_fin__gte=reference_date)).values_list('employe_id', 'ouvrage_id')
    for employe_id, ouvrage_id in liens:
        directs.setdefault(employe_id, set()).add(ouvrage_id)

    enfants = {}
    relations = HierarchieEmploye.objects.filter(date_debut__lte=reference_date).filter(
        Q(date_fin__isnull=True) | Q(date_fin__gte=reference_date)).values_list('superieur_id', 'employe_id')
    for superieur_id, employe_id in relations:
        enfants.setdefault(superieur_id, set()).add(employe_id)

    resultat = {}
    for employe_id in set(directs) | set(enfants):
        vus, a_voir, ouvrages = {employe_id}, [employe_id], set()
        while a_voir:
            courant = a_voir.pop()
            ouvrages |= directs.get(courant, set())
            for enfant in enfants.get(courant, ()):
                if enfant not in vus:
                    vus.add(enfant)
                    a_voir.append(enfant)
        if ouvrages:
            resultat[employe_id] = ouvrages
    return resultat


def points_negatifs(reference_date=None):
    """{employe_id: {'absolu', 'total', 'relatif', 'nb_ouvrages'}} ; 'relatif' en % (0 si rien à contrôler)."""
    from apps.planning import terrain_zones

    manques = manques_par_ouvrage()
    par_employe = ouvrages_par_employe(reference_date)
    tous_ouvrages = set().union(*par_employe.values()) if par_employe else set()
    zones_ouvrage = terrain_zones.zones_par_ouvrage(tous_ouvrages) if tous_ouvrages else {}
    manques_zone = terrain_zones.manques_zones(set().union(*zones_ouvrage.values())) if zones_ouvrage else {}
    resultat = {}
    for employe_id, ouvrages in par_employe.items():
        vides = sum(manques.get(o, (0, 0))[0] for o in ouvrages)
        total = sum(manques.get(o, (0, 0))[1] for o in ouvrages)
        zones = set().union(*(zones_ouvrage.get(o, set()) for o in ouvrages))
        vides += sum(manques_zone.get(z, (0, 0))[0] for z in zones)
        total += sum(manques_zone.get(z, (0, 0))[1] for z in zones)
        resultat[employe_id] = {
            'absolu': vides,
            'total': total,
            'relatif': round(vides / total * 100, 1) if total else 0.0,
            'nb_ouvrages': len(ouvrages),
        }
    return resultat
