"""Pilote « Impression terrain & Facturation périodique » (docs/PILOTE_IMPRESSION_TERRAIN.md).

Lot D : pilote (socle minimal du module A), fiches d'audit de tickets, incidents, bilans mensuels figés et
évaluation finale. Les noms de la demande d'origine (TicketAuditSheet, PilotIncident, PilotEvaluationSummary)
sont rappelés dans les docstrings.
"""
import uuid
from datetime import date

from django.db import models
from django.utils import timezone


def _mois_visite_defaut():
    return [3, 6, 9, 12]


class PiloteFacturation(models.Model):
    STATUT_CHOICES = [
        ('preparation', 'En préparation'),
        ('en_cours', 'En cours'),
        ('cloture', 'Clôturé'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    nom = models.CharField(max_length=150)
    date_debut = models.DateField()
    date_fin_prevue = models.DateField(null=True, blank=True)
    statut = models.CharField(max_length=15, choices=STATUT_CHOICES, default='preparation')
    visites_par_an_reference = models.PositiveSmallIntegerField(default=12)
    visites_par_an_pilote = models.PositiveSmallIntegerField(default=4)
    mois_visite = models.JSONField(default=_mois_visite_defaut, help_text="Mois des visites, ex. [3, 6, 9, 12]")
    jours_tolerance_visite = models.PositiveSmallIntegerField(default=10)
    delai_paiement_jours = models.PositiveSmallIntegerField(default=15)
    ouvrages = models.ManyToManyField('organization.Ouvrage', blank=True, related_name='pilotes_facturation')
    groupe_temoin = models.ManyToManyField('organization.Ouvrage', blank=True, related_name='pilotes_facturation_temoin',
                                           help_text="Ouvrages comparables restés en facturation mensuelle")
    notes = models.TextField(blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'pilotes_facturation'
        ordering = ['-date_debut', 'nom']
        verbose_name = "Pilote de facturation"

    def __str__(self):
        return self.nom


class FicheAuditTicket(models.Model):
    """TicketAuditSheet : contrôle d'un ticket conservé par l'abonné."""

    LISIBILITE_CHOICES = [('bonne', 'Bonne'), ('palie', 'Pâlie'), ('illisible', 'Illisible')]
    CONSERVATION_CHOICES = [
        ('bonne', 'Bien conservé (rangé, à l\'abri)'),
        ('moyenne', 'Conservation moyenne (froissé, plié)'),
        ('mauvaise', 'Mauvaise (humidité, soleil, déchiré)'),
        ('perdu', 'Ticket perdu'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    pilote = models.ForeignKey(PiloteFacturation, on_delete=models.CASCADE, related_name='audits')
    numero_ticket = models.CharField(max_length=40, blank=True, default='', help_text="receipt_id")
    releve = models.ForeignKey('billing.Releve', on_delete=models.SET_NULL, null=True, blank=True, related_name='audits_pilote')
    point_eau = models.ForeignKey('billing.PointEau', on_delete=models.SET_NULL, null=True, blank=True, related_name='audits_pilote')
    date_ticket = models.DateField(null=True, blank=True)
    date_audit = models.DateField(default=date.today)
    age_ticket_jours = models.PositiveIntegerField(null=True, blank=True)
    lisibilite = models.CharField(max_length=10, choices=LISIBILITE_CHOICES)
    conservation = models.CharField(max_length=10, choices=CONSERVATION_CHOICES)
    montant_volume_conformes = models.BooleanField(null=True, blank=True)
    observations = models.TextField(blank=True, default='')
    auditeur = models.ForeignKey('employees.Employe', on_delete=models.SET_NULL, null=True, blank=True, related_name='audits_tickets_pilote')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'pilote_audits_tickets'
        ordering = ['-date_audit', '-created_at']

    def save(self, *args, **kwargs):
        if self.releve_id and not self.date_ticket:
            self.date_ticket = self.releve.datereleve
        if self.releve_id and not self.point_eau_id:
            self.point_eau_id = self.releve.point_eau_id
        self.age_ticket_jours = (self.date_audit - self.date_ticket).days if self.date_ticket and self.date_audit else None
        if self.age_ticket_jours is not None and self.age_ticket_jours < 0:
            self.age_ticket_jours = 0
        super().save(*args, **kwargs)


class IncidentPilote(models.Model):
    """PilotIncident."""

    CATEGORIE_CHOICES = [
        ('imprimante', 'Imprimante'),
        ('papier', 'Papier / rouleaux'),
        ('cycle_facturation', 'Cycle de facturation'),
        ('ecart_caisse', 'Écart de caisse'),
        ('reclamation', 'Réclamation abonné'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    pilote = models.ForeignKey(PiloteFacturation, on_delete=models.CASCADE, related_name='incidents')
    date_incident = models.DateTimeField(default=timezone.now)
    categorie = models.CharField(max_length=20, choices=CATEGORIE_CHOICES)
    description = models.TextField()
    impact_financier_estime = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    action_resolution = models.TextField(blank=True, default='')
    resolu_le = models.DateTimeField(null=True, blank=True)
    delai_resolution_heures = models.PositiveIntegerField(null=True, blank=True)
    ouvrage = models.ForeignKey('organization.Ouvrage', on_delete=models.SET_NULL, null=True, blank=True, related_name='incidents_pilote')
    signale_par = models.ForeignKey('employees.Employe', on_delete=models.SET_NULL, null=True, blank=True, related_name='incidents_pilote')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'pilote_incidents'
        ordering = ['-date_incident']

    def save(self, *args, **kwargs):
        if self.resolu_le and self.date_incident:
            self.delai_resolution_heures = max(0, int((self.resolu_le - self.date_incident).total_seconds() // 3600))
        else:
            self.delai_resolution_heures = None
        super().save(*args, **kwargs)


class BilanMensuelPilote(models.Model):
    """Synthèse mensuelle figée (PilotEvaluationSummary, partie mensuelle)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    pilote = models.ForeignKey(PiloteFacturation, on_delete=models.CASCADE, related_name='bilans')
    mois = models.DateField(help_text="Premier jour du mois")
    donnees = models.JSONField(default=dict)
    commentaire = models.TextField(blank=True, default='')
    fige_le = models.DateTimeField(auto_now=True)
    fige_par = models.ForeignKey('employees.Employe', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')

    class Meta:
        db_table = 'pilote_bilans_mensuels'
        ordering = ['-mois']
        constraints = [models.UniqueConstraint(fields=['pilote', 'mois'], name='pilote_bilan_mois_unique')]


class EvaluationPilote(models.Model):
    """PilotEvaluationSummary : grille des 4 questions finales et décision par mesure."""

    DECISION_CHOICES = [
        ('CONTINUE', 'Continuer'),
        ('PHASE_2_STRESS_TEST', 'Phase 2 : test à plus grande échelle'),
        ('ADJUST_RETEST', 'Ajuster et retester'),
        ('STOP', 'Arrêter'),
    ]
    QUESTIONS = [
        ('temps_travail', "Temps de travail des agents"),
        ('regles', "Compréhension et application des règles"),
        ('suivi', "Suivi des montants et des volumes"),
        ('economie', "Justification économique"),
    ]
    MESURES = [
        ('periodicite', "Facturation trimestrielle (4 visites/an)"),
        ('impression', "Impression des factures sur le terrain"),
        ('rachat', "Rachat des imprimantes par les agents"),
        ('antifraude', "Contrôles anti-fraude"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    pilote = models.OneToOneField(PiloteFacturation, on_delete=models.CASCADE, related_name='evaluation')
    note_temps_travail = models.PositiveSmallIntegerField(null=True, blank=True)
    commentaire_temps_travail = models.TextField(blank=True, default='')
    note_regles = models.PositiveSmallIntegerField(null=True, blank=True)
    commentaire_regles = models.TextField(blank=True, default='')
    note_suivi = models.PositiveSmallIntegerField(null=True, blank=True)
    commentaire_suivi = models.TextField(blank=True, default='')
    note_economie = models.PositiveSmallIntegerField(null=True, blank=True)
    commentaire_economie = models.TextField(blank=True, default='')
    decision_periodicite = models.CharField(max_length=20, choices=DECISION_CHOICES, blank=True, default='')
    decision_impression = models.CharField(max_length=20, choices=DECISION_CHOICES, blank=True, default='')
    decision_rachat = models.CharField(max_length=20, choices=DECISION_CHOICES, blank=True, default='')
    decision_antifraude = models.CharField(max_length=20, choices=DECISION_CHOICES, blank=True, default='')
    conclusion = models.TextField(blank=True, default='')
    evalue_par = models.ForeignKey('employees.Employe', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'pilote_evaluations'


class TourneePeriodique(models.Model):
    """Visite trimestrielle d'un ouvrage du pilote (module A). L'avancement est calculé à partir des relevés."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    pilote = models.ForeignKey(PiloteFacturation, on_delete=models.CASCADE, related_name='tournees')
    ouvrage = models.ForeignKey('organization.Ouvrage', on_delete=models.CASCADE, related_name='tournees_pilote')
    mois = models.DateField(help_text="Premier jour du mois de visite")
    date_prevue = models.DateField()
    agent = models.ForeignKey('employees.Employe', on_delete=models.SET_NULL, null=True, blank=True, related_name='tournees_pilote')
    notes = models.TextField(blank=True, default='')
    incident = models.ForeignKey(IncidentPilote, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
                                 help_text="Incident « cycle de facturation » signalé pour une visite ratée")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'pilote_tournees'
        ordering = ['mois', 'date_prevue']
        constraints = [models.UniqueConstraint(fields=['pilote', 'ouvrage', 'mois'], name='pilote_tournee_unique')]


class TraitementAlertePilote(models.Model):
    """Décision sur une alerte du pilote. Les alertes elles-mêmes sont recalculées à chaque affichage
    (`pilote_alertes.py`) à partir des relevés ; seule la décision est conservée, par clé `CODE:releve_id`."""

    STATUT_CHOICES = [('justifiee', 'Justifiée'), ('fraude_averee', 'Fraude avérée')]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    pilote = models.ForeignKey(PiloteFacturation, on_delete=models.CASCADE, related_name='traitements_alertes')
    cle = models.CharField(max_length=80)
    code = models.CharField(max_length=40)
    releve = models.ForeignKey('billing.Releve', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    statut = models.CharField(max_length=15, choices=STATUT_CHOICES)
    commentaire = models.TextField(blank=True, default='')
    traite_par = models.ForeignKey('employees.Employe', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    traite_le = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'pilote_traitements_alertes'
        constraints = [models.UniqueConstraint(fields=['pilote', 'cle'], name='pilote_alerte_cle_unique')]
