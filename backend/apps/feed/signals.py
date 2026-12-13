"""
Signaux Django pour créer automatiquement des posts dans le fil d'actualité
lors de changements dans les paiements forfaitaires et réparations.
"""
from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver
from django.utils import timezone
from django.contrib.contenttypes.models import ContentType
from decimal import Decimal

from apps.feed.models import Post
from apps.employees.models import Employe


def get_system_user():
    """Retourne None pour les posts automatiques (affichera 'Système')"""
    return None


def calculate_paiement_stats():
    """Calcule les statistiques globales des paiements forfaitaires"""
    from django.db.models import Sum, Count, Q
    from apps.billing.models import PointEau, ModaliteGestion
    from apps.planning.models import Designation, PlanningDetail

    # Filtrer les modalités forfaitaires ET mixtes actives (comme le dashboard)
    modalites_forfait = ModaliteGestion.objects.filter(
        modalitepaiement__in=['forfaitaire', 'mixte'],  # Inclure mixte aussi
        date_fin__isnull=True
    )

    # Stats globales
    total_modalites = modalites_forfait.count()

    # Compter les points d'eau avec tarif forfaitaire (modalité forfaitaire OU mixte)
    points_eau_forfait = PointEau.objects.filter(
        ouvrage__modalites_gestion__modalitepaiement__in=['forfaitaire', 'mixte'],
        ouvrage__modalites_gestion__date_fin__isnull=True,
        tarifforfaitaire__isnull=False
    ).distinct()

    nb_points_eau = points_eau_forfait.count()

    # Calculer montant prévu (tarif * 4 trimestres)
    montant_prevu = sum([
        Decimal(str(pe.tarifforfaitaire)) * 4
        for pe in points_eau_forfait
        if pe.tarifforfaitaire
    ]) or Decimal('0')

    # Montant payé : détails « forfait » réellement payés (numeroDiameX) d'activités de l'année courante
    # (début de l'activité dans l'année, heure de Madagascar ; bornes calculées en Python, somme en SQL).
    try:
        from django.db.models import Sum
        from apps.planning.services_absences import bornes_jour
        from datetime import date as date_cls

        designation_forfait = Designation.objects.filter(
            nom__icontains='forfait'  # Corrigé: nom au lieu de nom_designation
        ).first()

        if designation_forfait:
            annee_courante = timezone.localdate().year
            debut_annee = bornes_jour(date_cls(annee_courante, 1, 1))[0]
            fin_annee = bornes_jour(date_cls(annee_courante, 12, 31))[1]
            montant_paye = PlanningDetail.objects.filter(
                designation=designation_forfait,
                numeroDiameX__isnull=False,  # Seulement les paiements réellement payés
                activite__date_debut__gte=debut_annee,
                activite__date_debut__lt=fin_annee,
            ).aggregate(total=Sum('montant'))['total'] or Decimal('0')
        else:
            montant_paye = Decimal('0')
    except Exception:
        montant_paye = Decimal('0')

    # Taux de recouvrement
    taux_recouvrement = 0
    if montant_prevu > 0:
        taux_recouvrement = int(round((float(montant_paye) / float(montant_prevu)) * 100))

    return {
        'total_modalites': total_modalites,
        'nb_points_eau': nb_points_eau,
        'montant_prevu': montant_prevu,
        'montant_paye': montant_paye,
        'taux_recouvrement': taux_recouvrement,
    }


def _fiches_par_famille():
    """{famille: [id de fiche de poste]} : réparation / réhabilitation = type d'activité de la fiche
    contenant « réparation » / « réhabilitation », panne = libellé de la fiche contenant « panne »
    (mêmes critères que l'ancien calcul sur les activités du planning)."""
    from apps.employees.models import FichePoste

    fiches = FichePoste.objects.all()
    return {
        'reparation': list(fiches.filter(type_activites__nomtype__icontains='réparation').values_list('id', flat=True)),
        'rehabilitation': list(
            fiches.filter(type_activites__nomtype__icontains='réhabilitation').values_list('id', flat=True)),
        'panne': list(fiches.filter(tache__icontains='panne').values_list('id', flat=True)),
    }


def calculate_reparation_stats():
    """Calcule les statistiques globales des réparations de l'année en cours.

    Activités des tables métier dont la fiche de poste est de type réparation / réhabilitation ou
    porte sur une panne (_fiches_par_famille), commencées dans l'année (heure de Madagascar), terminées seulement, missions suivantes exclues
    (une réparation en plusieurs missions compte une fois). Comptages en SQL, une requête par table.
    """
    from datetime import date as date_cls
    from django.db.models import Count, Q
    from apps.planning.services_absences import bornes_jour
    from apps.planning.services_lecture import MODELES, STATUTS_ANNULES, TABLES_ABSENCE, champ

    current_year = timezone.localdate().year

    try:
        familles = _fiches_par_famille()
        toutes = [f for ids in familles.values() for f in ids]
        debut = bornes_jour(date_cls(current_year, 1, 1))[0]
        fin = bornes_jour(date_cls(current_year, 12, 31))[1]

        nb_reparations = 0
        nb_rehabilitations = 0
        nb_pannes = 0
        ouvrages = set()
        if toutes:
            for table, modele in MODELES.items():
                if table in TABLES_ABSENCE:
                    continue
                c_debut = champ(table, 'date_debut')
                qs = modele.objects.filter(**{
                    f'{c_debut}__gte': debut, f'{c_debut}__lt': fin, 'fiche_poste_id__in': toutes,
                })
                # Décision de l'utilisateur (2026-12-13) : seules les interventions terminées comptent.
                if table == 'reparations':
                    from apps.planning.services_reparations import statuts_reparation
                    qs = qs.filter(statut__in=statuts_reparation(['termine']))
                else:
                    qs = qs.filter(statut='termine')
                c_parente = champ(table, 'activite_parente')
                if any(f.name == c_parente for f in modele._meta.concrete_fields):
                    qs = qs.filter(**{f'{c_parente}__isnull': True})
                totaux = qs.aggregate(
                    rep=Count('id', filter=Q(fiche_poste_id__in=familles['reparation'])),
                    rehab=Count('id', filter=Q(fiche_poste_id__in=familles['rehabilitation'])),
                    panne=Count('id', filter=Q(fiche_poste_id__in=familles['panne'])),
                )
                nb_reparations += totaux['rep'] or 0
                nb_rehabilitations += totaux['rehab'] or 0
                nb_pannes += totaux['panne'] or 0
                ouvrages.update(qs.filter(ouvrage__isnull=False).values_list('ouvrage_id', flat=True).distinct())

        # Total d'interventions
        total_interventions = nb_reparations + nb_rehabilitations + nb_pannes

        # Compter les ouvrages uniques concernés
        ouvrages_concernes = len(ouvrages)

    except Exception:
        nb_reparations = 0
        nb_rehabilitations = 0
        nb_pannes = 0
        total_interventions = 0
        ouvrages_concernes = 0

    return {
        'nb_reparations': nb_reparations,
        'nb_rehabilitations': nb_rehabilitations,
        'nb_pannes': nb_pannes,
        'total_interventions': total_interventions,
        'ouvrages_concernes': ouvrages_concernes,
        'annee': current_year,
    }


def create_or_update_paiement_forfaitaire_post():
    """Crée ou met à jour le post quotidien des paiements forfaitaires"""
    stats = calculate_paiement_stats()

    # Chercher un post existant pour aujourd'hui
    today = timezone.now().date()
    existing_post = Post.objects.filter(
        type_post='paiement_forfaitaire',
        date_creation__date=today
    ).first()

    # Formatter le contenu
    titre = f"📊 Paiements Forfaitaires - {today.strftime('%d/%m/%Y')}"
    contenu = f"""
**Statistiques des Paiements Forfaitaires**

📌 **Vue d'ensemble**
- Total modalités forfaitaires actives : **{stats['total_modalites']:,}**
- Points d'eau avec tarif forfaitaire : **{stats['nb_points_eau']:,}**

💰 **Montants**
- Montant prévu total : **{stats['montant_prevu']:,.0f} Ar**
- Montant payé total : **{stats['montant_paye']:,.0f} Ar**
- Taux de recouvrement : **{stats['taux_recouvrement']}%**

🔗 [Voir le dashboard détaillé](/dashboard/paiements-forfaitaires/)
"""

    resume = f"Taux de recouvrement : {stats['taux_recouvrement']}% | {stats['nb_points_eau']} points d'eau"

    tags = f"paiement_forfaitaire,stats,montant:{stats['montant_paye']},taux:{stats['taux_recouvrement']}"

    if existing_post:
        # Mettre à jour le post existant
        existing_post.titre = titre
        existing_post.contenu = contenu
        existing_post.resume = resume
        existing_post.tags = tags
        existing_post.save()
    else:
        # Créer un nouveau post
        Post.objects.create(
            type_post='paiement_forfaitaire',
            statut='actif',
            titre=titre,
            contenu=contenu,
            resume=resume,
            auteur_employe=None,  # Post automatique, pas d'auteur
            auteur_user=None,
            tags=tags,
            priorite=False,
        )


def create_or_update_reparation_post():
    """Crée ou met à jour le post quotidien des réparations"""
    stats = calculate_reparation_stats()

    # Chercher un post existant pour aujourd'hui
    today = timezone.now().date()
    existing_post = Post.objects.filter(
        type_post='planning',
        tags__contains='reparations',
        date_creation__date=today
    ).first()

    # Formatter le contenu
    titre = f"🔧 Suivi Réparations & Réhabilitations - {today.strftime('%d/%m/%Y')}"

    contenu = f"""
**Suivi des Réparations - Année {stats['annee']}**

🔧 **Interventions réalisées**
- Réparations : **{stats['nb_reparations']}**
- Réhabilitations : **{stats['nb_rehabilitations']}**
- Réparations de pannes : **{stats['nb_pannes']}**
- **Total interventions : {stats['total_interventions']}**

🏗️ **Ouvrages concernés**
- Ouvrages ayant bénéficié d'interventions : **{stats['ouvrages_concernes']}**

🔗 [Voir le suivi détaillé](/plannings/reparations/)
"""

    resume = f"{stats['total_interventions']} interventions | {stats['ouvrages_concernes']} ouvrages concernés"

    tags = f"reparations,stats,annee:{stats['annee']},interventions:{stats['total_interventions']}"

    if existing_post:
        # Mettre à jour le post existant
        existing_post.titre = titre
        existing_post.contenu = contenu
        existing_post.resume = resume
        existing_post.tags = tags
        existing_post.save()
    else:
        # Créer un nouveau post
        Post.objects.create(
            type_post='planning',
            statut='actif',
            titre=titre,
            contenu=contenu,
            resume=resume,
            auteur_employe=None,  # Post automatique, pas d'auteur
            auteur_user=None,
            tags=tags,
            priorite=stats['total_interventions'] > 10,  # Prioritaire si beaucoup d'interventions
        )


def calculate_releves_stats(today):
    """Calcule les statistiques des relevés terrain saisis aujourd'hui"""
    from apps.billing.models import Releve

    releves_du_jour = Releve.objects.filter(terrain_captured_at__date=today)
    total = releves_du_jour.count()
    avec_photo = releves_du_jour.exclude(photo_releve='').filter(photo_releve__isnull=False).count()
    points_concernes = releves_du_jour.values('point_eau').distinct().count()

    return {
        'total': total,
        'avec_photo': avec_photo,
        'points_concernes': points_concernes,
    }


def create_or_update_releves_post():
    """Crée ou met à jour le résumé quotidien des relevés terrain"""
    today = timezone.now().date()
    stats = calculate_releves_stats(today)
    if stats['total'] == 0:
        return

    existing_post = Post.objects.filter(type_post='releve_terrain', date_creation__date=today).first()

    titre = f"💧 Relevés du jour - {today.strftime('%d/%m/%Y')}"
    contenu = f"""
**Relevés terrain saisis aujourd'hui**

- Relevés saisis : **{stats['total']}**
- Dont avec photo : **{stats['avec_photo']}**
- Points d'eau concernés : **{stats['points_concernes']}**
"""
    resume = f"{stats['total']} relevé(s) | {stats['points_concernes']} point(s) d'eau"
    tags = f"releve_terrain,stats,total:{stats['total']}"

    if existing_post:
        existing_post.titre = titre
        existing_post.contenu = contenu
        existing_post.resume = resume
        existing_post.tags = tags
        existing_post.save()
    else:
        Post.objects.create(
            type_post='releve_terrain',
            statut='actif',
            titre=titre,
            contenu=contenu,
            resume=resume,
            auteur_employe=None,
            auteur_user=None,
            tags=tags,
            priorite=False,
        )


def calculate_gps_terrain_stats(today):
    """Calcule les statistiques des positions GPS mises à jour aujourd'hui"""
    from apps.navigation_terrain.models import GeoPositionAudit

    audits_du_jour = GeoPositionAudit.objects.filter(received_at__date=today)
    total = audits_du_jour.count()
    entites_concernees = audits_du_jour.values('entity_kind', 'entity_uuid').distinct().count()

    return {
        'total': total,
        'entites_concernees': entites_concernees,
    }


def create_or_update_gps_terrain_post():
    """Crée ou met à jour le résumé quotidien des positions GPS terrain"""
    today = timezone.now().date()
    stats = calculate_gps_terrain_stats(today)
    if stats['total'] == 0:
        return

    existing_post = Post.objects.filter(type_post='gps_terrain', date_creation__date=today).first()

    titre = f"📍 Positions GPS mises à jour - {today.strftime('%d/%m/%Y')}"
    contenu = f"""
**Positions GPS mises à jour aujourd'hui**

- Mises à jour de position : **{stats['total']}**
- Entités concernées : **{stats['entites_concernees']}**
"""
    resume = f"{stats['total']} mise(s) à jour | {stats['entites_concernees']} entité(s)"
    tags = f"gps_terrain,stats,total:{stats['total']}"

    if existing_post:
        existing_post.titre = titre
        existing_post.contenu = contenu
        existing_post.resume = resume
        existing_post.tags = tags
        existing_post.save()
    else:
        Post.objects.create(
            type_post='gps_terrain',
            statut='actif',
            titre=titre,
            contenu=contenu,
            resume=resume,
            auteur_employe=None,
            auteur_user=None,
            tags=tags,
            priorite=False,
        )


def calculate_photos_terrain_stats(today):
    """Calcule les statistiques des photos de repères ajoutées aujourd'hui"""
    from apps.navigation_terrain.models import ReperePhoto

    photos_du_jour = ReperePhoto.objects.filter(created_at__date=today)
    total = photos_du_jour.count()
    reperes_concernes = photos_du_jour.values('repere').distinct().count()

    return {
        'total': total,
        'reperes_concernes': reperes_concernes,
    }


def create_or_update_photos_terrain_post():
    """Crée ou met à jour le résumé quotidien des photos terrain"""
    today = timezone.now().date()
    stats = calculate_photos_terrain_stats(today)
    if stats['total'] == 0:
        return

    existing_post = Post.objects.filter(type_post='photo_terrain', date_creation__date=today).first()

    titre = f"📷 Nouvelles photos terrain - {today.strftime('%d/%m/%Y')}"
    contenu = f"""
**Photos terrain ajoutées aujourd'hui**

- Photos ajoutées : **{stats['total']}**
- Repères concernés : **{stats['reperes_concernes']}**
"""
    resume = f"{stats['total']} photo(s) | {stats['reperes_concernes']} repère(s)"
    tags = f"photo_terrain,stats,total:{stats['total']}"

    if existing_post:
        existing_post.titre = titre
        existing_post.contenu = contenu
        existing_post.resume = resume
        existing_post.tags = tags
        existing_post.save()
    else:
        Post.objects.create(
            type_post='photo_terrain',
            statut='actif',
            titre=titre,
            contenu=contenu,
            resume=resume,
            auteur_employe=None,
            auteur_user=None,
            tags=tags,
            priorite=False,
        )


# Signal pour détecter les nouveaux relevés terrain
@receiver(post_save, sender='billing.Releve')
def on_releve_save(sender, instance, created, **kwargs):
    """Déclenché quand un relevé est créé — met à jour le résumé du jour"""
    if created:
        create_or_update_releves_post()


# Signal pour détecter les changements de position GPS terrain
@receiver(post_save, sender='navigation_terrain.GeoPositionAudit')
def on_geo_position_audit_save(sender, instance, created, **kwargs):
    """Déclenché à chaque changement de position GPS — met à jour le résumé du jour"""
    if created:
        create_or_update_gps_terrain_post()


# Signal pour détecter les nouvelles photos de repères terrain
@receiver(post_save, sender='navigation_terrain.ReperePhoto')
def on_repere_photo_save(sender, instance, created, **kwargs):
    """Déclenché quand une photo de repère est ajoutée — met à jour le résumé du jour"""
    if created:
        create_or_update_photos_terrain_post()


# Signal pour détecter les changements dans les modalités de gestion
@receiver(post_save, sender='billing.ModaliteGestion')
def on_modalite_gestion_save(sender, instance, created, **kwargs):
    """Déclenché quand une modalité de gestion est créée ou modifiée"""
    # Ne créer/mettre à jour le post que pour les modalités forfaitaires
    if instance.modalitepaiement == 'forfaitaire':
        # Vérifier si le montant_paye a changé
        if not created:
            # Créer ou mettre à jour le post quotidien
            create_or_update_paiement_forfaitaire_post()


# Signal pour détecter les changements dans les inspections
@receiver(post_save, sender='inspections.Inspection')
def on_inspection_save(sender, instance, created, **kwargs):
    """Déclenché quand une inspection est créée ou modifiée"""
    # Créer ou mettre à jour le post quotidien des réparations
    create_or_update_reparation_post()


# Signal pour détecter les changements dans les activités de réparation / réhabilitation.
# Refonte du planning : les écritures passent par les tables métier ; on écoute donc les modèles
# métier, ce qui donne un seul événement par enregistrement.
def on_activite_save(sender, instance, created, **kwargs):
    """Déclenché quand une activité (table métier) est créée ou modifiée"""
    # Vérifier si c'est une activité de réparation ou réhabilitation
    fiche = getattr(instance, 'fiche_poste', None)
    type_obj = getattr(fiche, 'type_activites', None) if fiche else None
    if type_obj and getattr(type_obj, 'nomtype', None):
        import unicodedata
        type_nom = type_obj.nomtype.lower()
        type_nom_ascii = unicodedata.normalize("NFKD", type_nom).encode("ascii", "ignore").decode("ascii")
        if 'reparation' in type_nom_ascii or 'rehabilitation' in type_nom_ascii:
            # Creer ou mettre a jour le post quotidien des reparations
            create_or_update_reparation_post()


def _brancher_signaux_activites():
    from apps.planning.services_lecture import MODELES, TABLES_ABSENCE

    for table, modele in MODELES.items():
        if table in TABLES_ABSENCE:
            continue
        post_save.connect(on_activite_save, sender=modele, dispatch_uid=f'feed_activite_save_{table}')


_brancher_signaux_activites()
