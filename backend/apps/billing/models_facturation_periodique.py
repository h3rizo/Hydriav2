"""Facturation périodique (annuelle ou trimestrielle, à l'avance) des branchements privés stables.

Un branchement privé à faible consommation et stable peut être facturé une fois par an (en janvier) ou une fois
par trimestre, À L'AVANCE, sur une prévision de consommation. Au relevé de clôture de la période (décembre pour
l'annuel ; mars/juin/septembre/décembre pour le trimestriel) on compare le réel à l'avance déjà facturée : la
facture suivante = ajustement (réel - avance) + nouvelle avance pour la période à venir.

Les factures périodiques restent des `Releve` (même numérotation, impression, pointage DiameX, tableaux
d'écarts) : seuls les champs `periodicite_facturation`, `montant_ajustement`, `montant_periode_suivante`,
`volume_prevu_periode` et `nb_mois_periode_suivante` du relevé les distinguent des factures mensuelles.
"""
import uuid

from django.conf import settings
from django.db import models


class ContratFacturationPeriodique(models.Model):
    PERIODICITE_ANNUELLE = 'annuelle'
    PERIODICITE_SEMESTRIELLE = 'semestrielle'
    PERIODICITE_TRIMESTRIELLE = 'trimestrielle'
    PERIODICITE_CHOICES = [
        (PERIODICITE_ANNUELLE, 'Annuelle'),
        (PERIODICITE_SEMESTRIELLE, 'Semestrielle'),
        (PERIODICITE_TRIMESTRIELLE, 'Trimestrielle'),
    ]
    NB_MOIS = {PERIODICITE_ANNUELLE: 12, PERIODICITE_SEMESTRIELLE: 6, PERIODICITE_TRIMESTRIELLE: 3}

    STATUT_PROPOSE = 'propose'
    STATUT_ACTIF = 'actif'
    STATUT_TERMINE = 'termine'
    STATUT_REFUSE = 'refuse'
    STATUT_CHOICES = [
        (STATUT_PROPOSE, 'Proposé'),
        (STATUT_ACTIF, 'Actif'),
        (STATUT_TERMINE, 'Terminé'),
        (STATUT_REFUSE, 'Refusé'),
    ]
    MOTIF_REFUS_CHOICES = [
        ('mensuel_prefere', 'Préfère payer chaque mois'),
        ('montant_avance', "Montant de l'avance trop élevé"),
        ('consommation_variable', 'Consommation trop variable (saison, travaux, location...)'),
        ('mefiance', 'Ne comprend pas ou se méfie du système'),
        ('injoignable', 'Abonné injoignable'),
        ('autre', 'Autre'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    point_eau = models.ForeignKey(
        'billing.PointEau', on_delete=models.CASCADE, related_name='contrats_facturation_periodique',
        verbose_name="Point d'eau",
    )
    periodicite = models.CharField(max_length=20, choices=PERIODICITE_CHOICES, verbose_name="Périodicité")
    statut = models.CharField(max_length=10, choices=STATUT_CHOICES, default=STATUT_PROPOSE)
    mois_cloture = models.PositiveSmallIntegerField(
        default=12,
        help_text="Mois du relevé de clôture (12 = décembre, facture en janvier). Semestriel : un relevé tous les 6 mois ; trimestriel : tous les 3 mois.",
    )
    volume_prevu_mensuel = models.DecimalField(
        max_digits=10, decimal_places=3, default=0,
        verbose_name="Volume prévu par mois (m³)",
        help_text="Prévision de consommation mensuelle servant à calculer l'avance de la période suivante.",
    )
    date_debut = models.DateField(
        null=True, blank=True,
        help_text="Début du régime périodique : le volume non encore facturé à cette date est régularisé au 1er relevé de clôture.",
    )
    date_fin = models.DateField(null=True, blank=True)
    # Réponse de l'abonné à la proposition (accord = activation, refus = statut « refuse » avec motif)
    date_reponse = models.DateField(null=True, blank=True, verbose_name="Date de réponse de l'abonné")
    motif_refus = models.CharField(max_length=30, choices=MOTIF_REFUS_CHOICES, blank=True, default='')
    motif_refus_detail = models.TextField(blank=True, default='')
    notes = models.TextField(blank=True, default='')
    # Mesures de l'analyse de consommation ayant motivé la proposition (traçabilité)
    moyenne_analysee = models.DecimalField(max_digits=10, decimal_places=3, null=True, blank=True)
    coefficient_variation = models.DecimalField(max_digits=6, decimal_places=3, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+',
    )

    class Meta:
        db_table = 'contrats_facturation_periodique'
        verbose_name = 'Contrat de facturation périodique'
        verbose_name_plural = 'Contrats de facturation périodique'
        ordering = ['-created_at']
        indexes = [models.Index(fields=['point_eau', 'statut'], name='contrat_fp_pe_statut_idx')]

    def __str__(self):
        return f"{self.point_eau_id} - {self.get_periodicite_display()} ({self.get_statut_display()})"

    @property
    def nb_mois(self):
        return self.NB_MOIS.get(self.periodicite, 12)

    def mois_releve_cloture(self):
        """Mois (1-12) des relevés de clôture : un pour l'annuel, deux pour le semestriel, quatre pour le trimestriel."""
        base = ((self.mois_cloture or 12) - 1) % 12 + 1
        pas = self.nb_mois
        return sorted({((base - 1 + pas * k) % 12) + 1 for k in range(12 // pas)})
