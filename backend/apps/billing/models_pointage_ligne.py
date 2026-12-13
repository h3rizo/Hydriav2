"""Pointage d'un relevé sur PLUSIEURS écritures DiameX (paiement en deux fois ou plus).

Le couple `Releve.numeroDiameX` / `baseDiameX` ne porte qu'une écriture. Quand une facture a été réglée en
plusieurs versements, chaque versement est enregistré ici avec sa part. L'écriture « principale » (voir
`choisir_ecriture_principale`) reste recopiée dans `Releve.numeroDiameX/baseDiameX` : tout le code qui teste
« payé = numeroDiameX renseigné » continue donc de fonctionner sans changement.
"""
import uuid
from datetime import date
from decimal import Decimal

from django.conf import settings
from django.db import models


class PointageReleveLigne(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    releve = models.ForeignKey(
        'billing.Releve', on_delete=models.CASCADE, related_name='lignes_pointage',
        verbose_name="Relevé",
    )
    numeroDiameX = models.CharField(max_length=50, verbose_name="Numéro DiameX (id_access)")
    baseDiameX = models.CharField(max_length=50, verbose_name="Base DiameX (prog)")
    montant = models.DecimalField(
        max_digits=12, decimal_places=2, verbose_name="Part de la facture réglée par cette écriture",
    )
    est_principale = models.BooleanField(
        default=False,
        help_text="Écriture recopiée dans Releve.numeroDiameX/baseDiameX",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+',
    )

    class Meta:
        db_table = 'pointage_releve_lignes'
        unique_together = ('releve', 'numeroDiameX', 'baseDiameX')
        indexes = [models.Index(fields=['numeroDiameX', 'baseDiameX'], name='pointage_re_numerodx_idx')]

    def __str__(self):
        return f"{self.releve_id} ← {self.numeroDiameX}/{self.baseDiameX} : {self.montant}"


TOLERANCE = Decimal('0.01')


def ecritures_pointees_par_releve(releves):
    """{releve_id: [(numeroDiameX, baseDiameX), ...]} des écritures liées par PointageReleveLigne.

    Sert aux tableaux de recouvrement : une écriture secondaire (2e versement) doit compter comme pointée,
    pas seulement l'écriture principale recopiée sur le relevé. Seuls les relevés pointés peuvent en avoir.
    """
    ids = [r.id for r in releves if str(getattr(r, 'numeroDiameX', '') or '').strip()]
    resultat = {}
    if not ids:
        return resultat
    lignes = PointageReleveLigne.objects.filter(releve_id__in=ids).values_list('releve_id', 'numeroDiameX', 'baseDiameX')
    for releve_id, numero, base in lignes:
        resultat.setdefault(releve_id, []).append((numero, base))
    return resultat


def choisir_ecriture_principale(parts):
    """Choisit, parmi les parts d'un relevé, celle dont l'écriture sera recopiée dans Releve.numeroDiameX.

    `parts` : liste de dicts {'numero': str, 'base': str, 'montant': Decimal, 'date': date | None},
    déjà validée (somme = montant du relevé). Renvoie l'élément retenu.
    """
    def tri(part):
        numero = part['numero']
        return (
            -part['montant'],                                  # la plus grosse part d'abord
            part['date'] or date.max,                          # à égalité, la plus ancienne (sans date : en dernier)
            (0, int(numero)) if numero.isdigit() else (1, 0),  # puis départage stable
            numero,
        )

    return min(parts, key=tri)
