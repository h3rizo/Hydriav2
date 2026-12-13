"""
Commande Django pour nettoyer automatiquement les activités passées

Usage:
    python manage.py nettoyer_plannings_passes [--dry-run] [--days N]

Options:
    --dry-run    : Affiche ce qui serait modifié sans appliquer les changements
    --days N     : Nombre de jours dans le passé (défaut: 30)

Refonte du planning (lot 5) : les activités sont lues et validées dans les 8 tables métier
(registre commun pour les lignes liées).

Règles appliquées:
    1. Activités commençant il y a plus de N jours (défaut 30) :
       - Passe est_validee=True si False

    2. PlanningDetails liés à ces activités :
       - Passe retour=True si False
       - Passe date_retour=jour de l'activité (Madagascar) si NULL

    3. BonLivraison liés à ces activités :
       - Passe retour=True si False
       - Passe date_retour=début de l'activité si NULL

    4. PaiementForfaitaire créés il y a plus de N jours :
       - Passe paye=True si False
       - Passe date_paiement=date_facture ou created_at si NULL
"""

from datetime import timedelta

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.billing.models import PaiementForfaitaire
from apps.planning.models import BonLivraison, PlanningDetail
from apps.planning.models_activites import ActiviteRegistre
from apps.planning.services_absences import TZ
from apps.planning.services_lecture import MODELES, champ


def _jour(debut):
    """Jour (Madagascar) d'un début d'activité."""
    return debut.astimezone(TZ).date() if debut else None


class Command(BaseCommand):
    help = 'Nettoie automatiquement les activités et données associées de plus de N jours'

    def add_arguments(self, parser):
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Affiche ce qui serait modifié sans appliquer les changements'
        )
        parser.add_argument(
            '--days',
            type=int,
            default=30,
            help='Nombre de jours dans le passé (défaut: 30)'
        )

    def handle(self, *args, **options):
        dry_run = options['dry_run']
        nb_jours = options['days']
        nb_ignores = 0  # lignes refusées par leur validation (save/clean), signalées

        # Date limite : il y a N jours (instant, comparé aux débuts stockés en UTC)
        date_limite = timezone.now() - timedelta(days=nb_jours)

        self.stdout.write(self.style.WARNING(
            f"\n{'[DRY RUN] ' if dry_run else ''}Nettoyage des données de plus de {nb_jours} jours"
        ))
        self.stdout.write(self.style.WARNING(
            f"Date limite : {date_limite.astimezone(TZ).strftime('%Y-%m-%d %H:%M:%S')} (Madagascar)\n"))

        # ========================================
        # 1. ACTIVITÉS (8 tables métier)
        # ========================================
        self.stdout.write(self.style.HTTP_INFO("\n=== 1. ACTIVITES ==="))

        a_valider = {}
        for table, modele in MODELES.items():
            a_valider[table] = modele.objects.filter(**{f"{champ(table, 'date_debut')}__lt": date_limite},
                                                     est_validee=False)
        nb_par_table = {table: qs.count() for table, qs in a_valider.items()}
        nb_plannings = sum(nb_par_table.values())
        self.stdout.write(f"Activités à valider : {nb_plannings}")
        for table, nb in nb_par_table.items():
            if nb:
                self.stdout.write(f"  [{table}] {nb}")

        if nb_plannings > 0:
            exemples = []
            for table, qs in a_valider.items():
                c_emp, c_debut = champ(table, 'employe'), champ(table, 'date_debut')
                for row in qs.order_by(c_debut).values('id', f'{c_emp}__surnom', f'{c_emp}__nom',
                                                       'fiche_poste__tache', c_debut)[:5 - len(exemples)]:
                    exemples.append((row, c_emp, c_debut))
                if len(exemples) >= 5:
                    break
            for row, c_emp, c_debut in exemples:
                employe_nom = row[f'{c_emp}__surnom'] or row[f'{c_emp}__nom'] or "Sans employé"
                activite_nom = row['fiche_poste__tache'] or "Sans fiche de poste"
                jour = _jour(row[c_debut])
                self.stdout.write(
                    f"  - Activité {row['id']} | {employe_nom} | {activite_nom} | "
                    f"{jour.isoformat() if jour else 'Aucune date'}"
                )

            if nb_plannings > 5:
                self.stdout.write(f"  ... et {nb_plannings - 5} autre(s)")

            if not dry_run:
                nb_updated = sum(qs.update(est_validee=True) for qs in a_valider.values())
                self.stdout.write(self.style.SUCCESS(f"[OK] {nb_updated} activité(s) validée(s)"))

        # ========================================
        # 2. PLANNING DETAILS
        # ========================================
        self.stdout.write(self.style.HTTP_INFO("\n=== 2. PLANNING DETAILS ==="))

        # Activités passées (validées ou non), lues dans le registre commun
        activites_passees = ActiviteRegistre.objects.filter(date_debut__lt=date_limite)

        details_a_retourner = PlanningDetail.objects.filter(
            activite_id__in=activites_passees.values('id'),
            retour=False
        )

        nb_details = details_a_retourner.count()
        self.stdout.write(f"PlanningDetails à marquer retournés : {nb_details}")

        if nb_details > 0:
            exemples = details_a_retourner.select_related('designation', 'activite')[:5]
            for d in exemples:
                designation_nom = d.designation.nom if d.designation else "Sans désignation"
                jour = _jour(d.activite.date_debut) if d.activite_id else None
                self.stdout.write(
                    f"  - Detail {d.id} | {designation_nom} | Activité: {jour.isoformat() if jour else 'Aucune date'}"
                )

            if nb_details > 5:
                self.stdout.write(f"  ... et {nb_details - 5} autre(s)")

            if not dry_run:
                # Mettre à jour retour + date_retour (save() : mêmes recalculs que la saisie)
                nb_updated = 0
                for detail in details_a_retourner.select_related('activite'):
                    detail.retour = True
                    if not detail.date_retour and detail.activite_id:
                        detail.date_retour = _jour(detail.activite.date_debut)
                    try:
                        detail.save()
                    except ValidationError as exc:
                        nb_ignores += 1
                        self.stdout.write(self.style.WARNING(f"[WARNING] Detail {detail.id} ignore : {exc}"))
                        continue
                    nb_updated += 1

                self.stdout.write(self.style.SUCCESS(f"[OK] {nb_updated} detail(s) marqué(s) retourné(s)"))

        # ========================================
        # 3. BONS DE LIVRAISON
        # ========================================
        self.stdout.write(self.style.HTTP_INFO("\n=== 3. BONS DE LIVRAISON ==="))

        bons_a_retourner = BonLivraison.objects.filter(
            activite_id__in=activites_passees.values('id'),
            retour=False
        ).distinct()

        nb_bons = bons_a_retourner.count()
        self.stdout.write(f"Bons de livraison à marquer retournés : {nb_bons}")

        if nb_bons > 0:
            exemples = bons_a_retourner.select_related('activite')[:5]
            for b in exemples:
                magasin_nom = b.magasin if b.magasin else "Sans magasin"
                jour = _jour(b.activite.date_debut) if b.activite_id else None
                self.stdout.write(
                    f"  - Bon {b.numero_bon or b.id} | {magasin_nom} | Activité: {jour.isoformat() if jour else 'Aucune date'}"
                )

            if nb_bons > 5:
                self.stdout.write(f"  ... et {nb_bons - 5} autre(s)")

            if not dry_run:
                nb_updated = 0
                for bon in bons_a_retourner.select_related('activite'):
                    bon.retour = True
                    if not bon.date_retour and bon.activite_id:
                        bon.date_retour = bon.activite.date_debut
                    try:
                        # save() valide le bon (clean) : une incohérence de données ne doit pas
                        # interrompre le nettoyage à mi-chemin (l'ancienne commande s'arrêtait).
                        bon.save()
                    except ValidationError as exc:
                        nb_ignores += 1
                        self.stdout.write(self.style.WARNING(f"[WARNING] Bon {bon.numero_bon or bon.id} ignore : {exc}"))
                        continue
                    nb_updated += 1

                self.stdout.write(self.style.SUCCESS(f"[OK] {nb_updated} bon(s) marqué(s) retourné(s)"))

        # ========================================
        # 4. PAIEMENTS FORFAITAIRES
        # ========================================
        self.stdout.write(self.style.HTTP_INFO("\n=== 4. PAIEMENTS FORFAITAIRES ==="))

        paiements_a_payer = PaiementForfaitaire.objects.filter(
            created_at__lt=date_limite,
            paye=False
        )

        nb_paiements = paiements_a_payer.count()
        self.stdout.write(f"Paiements forfaitaires à marquer payés : {nb_paiements}")

        if nb_paiements > 0:
            # Afficher quelques exemples
            exemples = paiements_a_payer.select_related('point_eau')[:5]
            for p in exemples:
                point_eau_nom = p.point_eau.nomabonne if p.point_eau and p.point_eau.nomabonne else "Sans point d'eau"
                montant = p.montant if p.montant else 0
                date_reference = p.created_at.strftime('%Y-%m-%d') if p.created_at else p.date_facture.strftime('%Y-%m-%d')
                self.stdout.write(
                    f"  - Paiement {p.id} | {point_eau_nom} | Montant: {montant} Ar | Cree: {date_reference}"
                )

            if nb_paiements > 5:
                self.stdout.write(f"  ... et {nb_paiements - 5} autre(s)")

            if not dry_run:
                # Mettre à jour paye + date_paiement
                nb_updated = 0
                for paiement in paiements_a_payer:
                    paiement.paye = True
                    if not paiement.date_paiement:
                        paiement.date_paiement = paiement.date_facture or (
                            paiement.created_at.date() if paiement.created_at else None
                        )
                    paiement.save()
                    nb_updated += 1

                self.stdout.write(self.style.SUCCESS(f"[OK] {nb_updated} paiement(s) marqué(s) payé(s)"))

        # ========================================
        # RÉSUMÉ
        # ========================================
        self.stdout.write(self.style.HTTP_INFO("\n=== RÉSUMÉ ==="))

        if dry_run:
            self.stdout.write(self.style.WARNING("[DRY RUN] Aucune modification appliquée"))
            self.stdout.write("\nCe qui SERAIT modifié :")
        else:
            self.stdout.write(self.style.SUCCESS("[OK] Nettoyage terminé avec succès"))
            self.stdout.write("\nModifications appliquées :")

        self.stdout.write(f"  - Activités validées : {nb_plannings}")
        self.stdout.write(f"  - PlanningDetails retournés : {nb_details}")
        self.stdout.write(f"  - Bons de livraison retournés : {nb_bons}")
        self.stdout.write(f"  - Paiements forfaitaires payés : {nb_paiements}")

        if nb_ignores:
            self.stdout.write(self.style.WARNING(f"  - Lignes ignorées (données incohérentes) : {nb_ignores}"))

        total = nb_plannings + nb_details + nb_bons + nb_paiements
        self.stdout.write(f"\n  TOTAL : {total} enregistrement(s)")

        if dry_run:
            self.stdout.write(self.style.WARNING(
                f"\nPour appliquer ces modifications, relancez sans --dry-run :"
            ))
            self.stdout.write(f"  python manage.py nettoyer_plannings_passes --days {nb_jours}")
