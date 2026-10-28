import uuid

from django.conf import settings
from django.db import models


class ExplicationBPNonPaye(models.Model):
    """Pourquoi un branchement privé installé n'a pas de paiement d'installation en comptabilité.

    Sert à distinguer, dans l'onglet « Installés non payés » de la page demandes-bp, les cas
    expliqués (installation gratuite, paiement antérieur à 2025...) de ceux à régulariser.
    """

    MOTIF_GRATUIT = 'gratuit'
    MOTIF_PAYE_AVANT = 'paye_avant_2025'
    MOTIF_AUTRE = 'autre'
    MOTIF_CHOICES = [
        (MOTIF_GRATUIT, 'Installé gratuitement'),
        (MOTIF_PAYE_AVANT, 'Payé avant 2025'),
        (MOTIF_AUTRE, 'Autre raison'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    point_eau = models.OneToOneField(
        'billing.PointEau', on_delete=models.CASCADE, related_name='explication_bp_non_paye',
    )
    motif = models.CharField(max_length=20, choices=MOTIF_CHOICES)
    commentaire = models.TextField(blank=True, default='')
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'bp_explications_non_paye'
        verbose_name = 'Explication BP installé non payé'
        verbose_name_plural = 'Explications BP installés non payés'

    def __str__(self):
        return f"{self.point_eau_id} : {self.get_motif_display()}"
