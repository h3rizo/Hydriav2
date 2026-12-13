"""Fusionne les activités en doublon (même jour, même périmètre, même activité).

Refonte du planning (lot 5) : lit le registre commun des activités (`activite_registre`) et écrit dans
les tables métier. Les doublons ne sont cherchés qu'à l'intérieur d'une même table métier
(un recouvrement et une réparation ne se fusionnent pas). Simulation par défaut (--apply pour écrire).
"""
import unicodedata
from types import SimpleNamespace

from django.core.management.base import BaseCommand
from django.db import IntegrityError, transaction

from apps.billing.models import PaiementForfaitaire
from apps.planning.models import BonLivraison, PlanningDetail
from apps.planning.models_activites import ActiviteEmploye, ActiviteRegistre
from apps.planning.services_absences import TZ
from apps.planning.services_lecture import MODELES, champs_metier, liens_activite

# Activités sans ouvrage qui concernent tout le monde (comme views_simple.SHARED_NO_OUVRAGE_ACTIVITY_LABELS).
LIBELLES_PARTAGES_SANS_OUVRAGE = {'jour ferie'}


def _normaliser(valeur):
    if not valeur:
        return ''
    texte = unicodedata.normalize('NFKD', str(valeur))
    return texte.encode('ascii', errors='ignore').decode('ascii').lower().strip()


def _libelle(act):
    """Libellé de l'activité : fiche de poste, sinon type d'activité, sinon « Jour férié » noté en remarque."""
    if act.tache:
        return str(act.tache).strip()
    if act.nomtype:
        return str(act.nomtype).strip()
    if 'jour ferie' in _normaliser(act.remarque):
        return 'Jour férié'
    return ''


def cle_doublon(act, mode='activity'):
    """Clé de regroupement (même règle que views._build_duplicate_merge_group_key), table métier en plus.

    Le jour est celui de Madagascar (l'ancien code prenait le jour UTC)."""
    if act.date_debut is None:
        return None
    jour = act.date_debut.astimezone(TZ).date()
    libelle = _normaliser(_libelle(act))
    if not libelle:
        return None
    if act.ouvrage_id:
        perimetre = str(act.ouvrage_id)
    elif libelle in LIBELLES_PARTAGES_SANS_OUVRAGE:
        perimetre = 'shared:no-ouvrage'
    else:
        return None
    if mode == 'strict':
        return (act.table, jour, perimetre, str(act.employe_id or ''), str(act.fiche_poste_id or ''),
                str(act.type_activite_id or ''))
    return (act.table, jour, perimetre, libelle)


def nouveaux_participants(titulaire_id, candidats, existants):
    """Candidats (titulaires et participants des doublons) à ajouter : ni titulaire, ni déjà inscrits."""
    deja = {str(e) for e in existants if e}
    titulaire = str(titulaire_id or '')
    nouveaux = []
    for candidat in candidats:
        c = str(candidat or '').strip()
        if not c or c == titulaire or c in deja:
            continue
        deja.add(c)
        nouveaux.append(c)
    return nouveaux


def charger_activites():
    """Activités du registre (colonnes communes + libellés), triées par début, création, id."""
    lignes = list(
        ActiviteRegistre.objects.order_by('date_debut', 'created_at', 'id').values(
            'id', 'activite_table', 'date_debut', 'ouvrage_id', 'employe_id', 'fiche_poste_id',
            'type_activite_id', 'est_validee', 'fiche_poste__tache', 'type_activite__nomtype'))
    # La remarque ne sert qu'aux activités sans fiche ni type (jour férié noté en remarque).
    sans_libelle = [l['id'] for l in lignes if not l['fiche_poste__tache'] and not l['type_activite__nomtype']]
    remarques = champs_metier(sans_libelle, ['remarque']) if sans_libelle else {}
    return [
        SimpleNamespace(
            id=l['id'], table=l['activite_table'], date_debut=l['date_debut'], ouvrage_id=l['ouvrage_id'],
            employe_id=l['employe_id'], fiche_poste_id=l['fiche_poste_id'], type_activite_id=l['type_activite_id'],
            est_validee=l['est_validee'], tache=l['fiche_poste__tache'], nomtype=l['type_activite__nomtype'],
            remarque=(remarques.get(l['id']) or {}).get('remarque'))
        for l in lignes
    ]


def supprimer_activites(table, ids):
    """Supprime des activités de leur table métier (historique des réparations d'abord)."""
    if table == 'reparations':
        from apps.planning.models_reparations import HistoriqueReparation
        HistoriqueReparation.objects.filter(reparation_id__in=ids).delete()
    MODELES[table].objects.filter(id__in=ids).delete()


class Command(BaseCommand):
    help = (
        "Fusionne les activites en doublon selon le mode choisi. "
        "Deplace les details, bons de livraison et paiements forfaitaires "
        "vers la premiere activite, puis supprime les doublons (simulation par defaut)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--mode",
            choices=["strict", "activity"],
            default="activity",
            help=(
                "strict: date + scope + employe + activite + type_activite. "
                "activity: date + scope + activite."
            ),
        )
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Appliquer les changements (sinon dry-run).",
        )
        parser.add_argument(
            "--limit",
            type=int,
            default=None,
            help="Limiter le nombre de groupes traites.",
        )
        parser.add_argument(
            "--quiet",
            action="store_true",
            help="Ne pas afficher le detail par groupe.",
        )

    def handle(self, *args, **options):
        apply_changes = options["apply"]
        mode = options["mode"]
        limit = options["limit"]
        quiet = options["quiet"]

        groupes = {}
        for act in charger_activites():
            cle = cle_doublon(act, mode=mode)
            if cle:
                groupes.setdefault(cle, []).append(act)

        grouped_items = [items for items in groupes.values() if len(items) > 1]
        if limit:
            grouped_items = grouped_items[:limit]

        total_groups = 0
        total_duplicates = 0
        total_details = 0
        total_bons = 0
        total_paiements = 0
        total_participants = 0
        total_echecs = 0
        total_participants_ignores = 0

        for items in grouped_items:
            total_groups += 1
            primary = next((item for item in items if item.est_validee), None) or items[0]
            duplicates = [item for item in items if item.id != primary.id]
            duplicate_ids = [duplicate.id for duplicate in duplicates]
            if not duplicate_ids:
                continue
            table = primary.table

            details_count = PlanningDetail.objects.filter(activite_id__in=duplicate_ids).count()
            bons_count = BonLivraison.objects.filter(activite_id__in=duplicate_ids).count()
            paiements_count = PaiementForfaitaire.objects.filter(recouvrement_id__in=duplicate_ids).count()

            liaisons = list(ActiviteEmploye.objects.filter(activite_table=table, activite_id__in=duplicate_ids + [primary.id])
                            .values_list('activite_id', 'employe_id', 'role'))
            candidats = [d.employe_id for d in duplicates if d.employe_id] + [
                e for a, e, role in liaisons if a != primary.id and role == 'participant']
            existants = [e for a, e, _role in liaisons if a == primary.id]
            participants_to_add = nouveaux_participants(primary.employe_id, candidats, existants)

            total_duplicates += len(duplicate_ids)
            total_details += details_count
            total_bons += bons_count
            total_paiements += paiements_count
            total_participants += len(participants_to_add)

            if not quiet:
                self.stdout.write(
                    f"[{total_groups}] primary={primary.id} ({table}) -> {len(duplicate_ids)} doublon(s)"
                )

            if not apply_changes:
                continue

            try:
                with transaction.atomic():
                    liens = liens_activite(primary.id)
                    if details_count:
                        PlanningDetail.objects.filter(activite_id__in=duplicate_ids).update(**liens)
                    if bons_count:
                        BonLivraison.objects.filter(activite_id__in=duplicate_ids).update(**liens)
                    if paiements_count:
                        PaiementForfaitaire.objects.filter(recouvrement_id__in=duplicate_ids).update(
                            recouvrement_id=primary.id)
                    # Doublons supprimés avant d'inscrire leurs employés sur la première activité :
                    # sinon la table occupation refuse le même employé deux fois le même jour.
                    supprimer_activites(table, duplicate_ids)
                    for employe_id in participants_to_add:
                        try:
                            with transaction.atomic():
                                ActiviteEmploye.objects.get_or_create(
                                    activite_table=table, activite_id=primary.id, employe_id=employe_id,
                                    defaults={'role': 'participant', 'is_present': True})
                        except IntegrityError:
                            # comme l'ancien ignore_conflicts : employé déjà occupé ce jour (23P01), ignoré
                            total_participants_ignores += 1
            except IntegrityError as exc:
                # 23P01 : occupation (employé déjà occupé ce jour) ; autre : ligne liée qui bloque la suppression.
                total_echecs += 1
                code = getattr(getattr(exc, '__cause__', None), 'pgcode', None) or getattr(exc.__cause__, 'sqlstate', None)
                motif = "employe deja occupe ce jour (occupation)" if code == '23P01' else str(exc).splitlines()[0]
                self.stdout.write(self.style.WARNING(f"[WARNING] groupe {primary.id} non fusionne : {motif}"))

        mode_label = "APPLIQUE" if apply_changes else "DRY-RUN"
        self.stdout.write(
            f"{mode_label}({mode}): groupes={total_groups}, "
            f"doublons={total_duplicates}, "
            f"details={total_details}, "
            f"bons={total_bons}, "
            f"paiements={total_paiements}, "
            f"participants_ajoutes={total_participants}"
            + (f", groupes_en_echec={total_echecs}, participants_ignores={total_participants_ignores}"
               if apply_changes else "")
        )
