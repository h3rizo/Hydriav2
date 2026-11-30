"""Create and remove a synthetic head/downstream meter network for local preview."""
from datetime import date, timedelta
from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.db import connections, transaction

from apps.billing.models import CompteurTete, PointEau, Releve, ReleveCompteurTete, TypePointEau
from apps.infrastructure.models import (
    EquipementConstitutif,
    LiaisonHydraulique,
    TypeEquipement,
    TypeOuvrage,
)
from apps.organization.models import Ouvrage

NOM_OUVRAGE_DEMO = 'DEMO LOCAL - comparaison tete / aval'
CODE_COMPTEUR_DEMO = 'DEMO-CT-LOCAL'
CODE_EQUIPMENT_DEMO = 'DEMO-LOCAL-COLLECTEUR'
CODE_POINT_PREFIX = 'DEMO-LOCAL-PE-'
MARQUE_DEMO = '[DEMO LOCAL - donnees synthetiques]'


class Command(BaseCommand):
    help = 'Create or remove a synthetic network, only on local hydria PostgreSQL.'

    def add_arguments(self, parser):
        parser.add_argument('--retirer', action='store_true', help='Remove only demo records.')

    def handle(self, *args, retirer, **options):
        db = connections['default'].settings_dict
        host = str(db.get('HOST') or '').strip().lower()
        port = str(db.get('PORT') or '')
        name = str(db.get('NAME') or '')
        if host not in {'localhost', '127.0.0.1'} or port != '5432' or name != 'hydria':
            raise CommandError(
                'Refus de continuer : cette commande est autorisee seulement sur localhost:5432/hydria.'
            )

        with transaction.atomic():
            if retirer:
                self._retirer_demo()
            else:
                self._creer_demo()

    def _retirer_demo(self):
        ouvrage_ids = Ouvrage.objects.filter(nom_ouvrage=NOM_OUVRAGE_DEMO).values_list('id', flat=True)
        compteur_ids = CompteurTete.objects.filter(
            numerocompteur=CODE_COMPTEUR_DEMO,
            ouvrage_id__in=ouvrage_ids,
        ).values_list('id', flat=True)
        point_ids = PointEau.objects.filter(
            code_point_eau__startswith=CODE_POINT_PREFIX,
            ouvrage_id__in=ouvrage_ids,
        ).values_list('id', flat=True)

        demo_head_ids = ReleveCompteurTete.objects.filter(
            compteur_tete_id__in=compteur_ids,
            explication_ecart__startswith=MARQUE_DEMO,
        ).values_list('id', flat=True)
        demo_downstream_ids = Releve.objects.filter(
            point_eau_id__in=point_ids,
            remarque=MARQUE_DEMO,
        ).values_list('id', flat=True)
        deleted_links, _ = LiaisonHydraulique.objects.filter(ouvrage_id__in=ouvrage_ids).delete()
        deleted_downstream, _ = Releve.objects.filter(pk__in=demo_downstream_ids).delete()
        deleted_head, _ = ReleveCompteurTete.objects.filter(pk__in=demo_head_ids).delete()
        deleted_points, _ = PointEau.objects.filter(pk__in=point_ids).delete()
        deleted_counters, _ = CompteurTete.objects.filter(pk__in=compteur_ids).delete()
        deleted_equipment, _ = EquipementConstitutif.objects.filter(
            code_equipement=CODE_EQUIPMENT_DEMO,
            ouvrage_id__in=ouvrage_ids,
        ).delete()
        deleted_ouvrages, _ = Ouvrage.objects.filter(
            pk__in=ouvrage_ids,
            nom_ouvrage=NOM_OUVRAGE_DEMO,
        ).delete()
        deleted = sum((
            deleted_head,
            deleted_downstream,
            deleted_links,
            deleted_counters,
            deleted_points,
            deleted_equipment,
            deleted_ouvrages,
        ))
        self.stdout.write(self.style.SUCCESS(
            f'{deleted} objet(s) DEMO LOCAL supprime(s), dont {deleted_head} releve(s) de tete.'
        ))

    def _creer_demo(self):
        if (
            Ouvrage.objects.filter(nom_ouvrage=NOM_OUVRAGE_DEMO).exists()
            or CompteurTete.objects.filter(numerocompteur=CODE_COMPTEUR_DEMO).exists()
            or PointEau.objects.filter(code_point_eau__startswith=CODE_POINT_PREFIX).exists()
            or EquipementConstitutif.objects.filter(code_equipement=CODE_EQUIPMENT_DEMO).exists()
            or ReleveCompteurTete.objects.filter(
                compteur_tete__numerocompteur=CODE_COMPTEUR_DEMO,
                compteur_tete__ouvrage__nom_ouvrage=NOM_OUVRAGE_DEMO,
                explication_ecart__startswith=MARQUE_DEMO,
            ).exists()
        ):
            raise CommandError('Des objets DEMO LOCAL existent deja. Retirez-les avant de relancer.')

        type_ouvrage = TypeOuvrage.objects.filter(nomtype='AEPG').first()
        type_equipement = TypeEquipement.objects.filter(nom_type__icontains='compteur').first()
        type_point = TypePointEau.objects.filter(nom_type='BF').first()
        if not type_ouvrage or not type_equipement or not type_point:
            raise CommandError(
                "Types requis introuvables : type ouvrage 'AEPG', type equipement contenant "
                "'compteur' et type de point d'eau 'BF'. Aucune donnee n'a ete creee."
            )

        ouvrage = Ouvrage.objects.create(
            nom_ouvrage=NOM_OUVRAGE_DEMO,
            type_ouvrage=type_ouvrage,
        )
        compteur = CompteurTete.objects.create(
            ouvrage=ouvrage,
            numerocompteur=CODE_COMPTEUR_DEMO,
            statut='operationnel',
            index_initial=Decimal('0.00'),
        )
        equipement = EquipementConstitutif.objects.create(
            ouvrage=ouvrage,
            nom='DEMO LOCAL - collecteur aval',
            code_equipement=CODE_EQUIPMENT_DEMO,
            type_equipement=type_equipement,
        )

        liaison_tete = LiaisonHydraulique(
            ouvrage=ouvrage,
            amont_compteur_tete=compteur,
            aval_equipement=equipement,
            actif=True,
        )
        liaison_tete.full_clean()
        liaison_tete.save()

        points = []
        for point_index in range(1, 4):
            point = PointEau.objects.create(
                nomabonne=f'DEMO LOCAL - point aval {point_index}',
                code_point_eau=f'{CODE_POINT_PREFIX}{point_index}',
                ouvrage=ouvrage,
                type_point_eau=type_point,
            )
            points.append(point)
            liaison_point = LiaisonHydraulique(
                ouvrage=ouvrage,
                amont_equipement=equipement,
                aval_point_eau=point,
                actif=True,
            )
            liaison_point.full_clean()
            liaison_point.save()

        start = date(2026, 1, 1)
        volumes = [
            (100.00, (29.00, 30.00, 32.00)),
            (100.00, (29.00, 30.00, 33.00)),
            (100.00, (29.00, 30.40, 33.00)),
            (100.00, (29.00, 31.00, 33.00)),
            (100.00, (30.00, 31.00, 33.00)),
            (100.00, (29.00, 30.40, 33.00)),
            (100.00, (29.00, 30.00, 32.80)),
        ]
        previous_index = Decimal('0.00')
        created_downstream = 0
        for period_index, (head_volume, point_volumes) in enumerate(volumes, start=1):
            current_date = start + timedelta(days=30 * period_index)
            head = Decimal(str(head_volume)).quantize(Decimal('0.01'))
            current_index = previous_index + head
            downstream_total = sum(
                (Decimal(str(value)) for value in point_volumes), Decimal('0.00')
            )
            ReleveCompteurTete.objects.create(
                compteur_tete=compteur,
                date_releve=current_date,
                ancien_index=previous_index,
                nouvel_index=current_index,
                volume_tete=head,
                volume_aval=downstream_total,
                ecart_volume=head - downstream_total,
                nb_points_eau_aval=len(points),
                explication_ecart=f'{MARQUE_DEMO} - releve de tete fictif.',
            )
            for point, point_volume in zip(points, point_volumes):
                volume = Decimal(str(point_volume)).quantize(Decimal('0.01'))
                Releve.objects.create(
                    point_eau=point,
                    abonne=point.nomabonne,
                    datereleve=current_date,
                    ancienindex=0,
                    nouvelindex=float(volume),
                    consommation=float(volume),
                    remarque=MARQUE_DEMO,
                    statut='en_attente',
                )
                created_downstream += 1
            previous_index = current_index

        self.stdout.write(self.style.SUCCESS(
            f'Demo creee : {ouvrage.nom_ouvrage}, {len(volumes)} releves tete et '
            f'{created_downstream} releves aval. Aucune donnee preexistante modifiee.'
        ))
        self.stdout.write(
            'Affichage : /organisations/compteurs/releves/?classement=tous\n'
            'Retrait : python manage.py charger_demo_compteurs_local --retirer'
        )
