"""
Demande de fonds (DDF) par code DIAME, sur le modèle du classeur « DDF Soakoja ».

Mois de référence pour une demande portant sur le mois M (mois demandé) :
- mois en cours  n   = M - 1 (saisie compta en cours) ;
- base compta    n-1 = M - 2 (dernier mois complet dans DiameX).

Les lignes de prévision du mois demandé sont des instantanés recalculables
(`LigneDemandeFondsDiame`) ; les prévisions manuelles et les soldes à date sont
saisis par base et réutilisés d'une demande à l'autre, comme dans le classeur.
"""
import uuid
from decimal import Decimal

from django.contrib.auth.models import User
from django.db import models


class SoldeCompteDate(models.Model):
    """Solde d'un compte de trésorerie à la date d'une demande (onglet « Soldes dans les comptes »).

    Distinct de SoldesReels, qui contient les soldes de fin de mois.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    base = models.ForeignKey('organization.Base', on_delete=models.CASCADE, related_name='soldes_ddf')
    numero_compte = models.CharField(max_length=20, verbose_name="N° de compte")
    nom_compte = models.CharField(max_length=255, blank=True, default='', verbose_name="Nom de la caisse")
    date = models.DateField(verbose_name="Date")
    solde = models.DecimalField(max_digits=15, decimal_places=2, default=0, verbose_name="Solde (Ar)")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'ddf_soldes_comptes'
        verbose_name = 'Solde à date (DDF)'
        verbose_name_plural = 'Soldes à date (DDF)'
        ordering = ['date', 'numero_compte']
        unique_together = ('base', 'numero_compte', 'date')

    def __str__(self):
        return f"{self.numero_compte} {self.date:%d/%m/%Y} : {self.solde}"


class PrevisionManuelleDiame(models.Model):
    """Dépense (ou recette, montant négatif) prévue à la main (onglet « Prévisions manuel »).

    `mois` = mois en cours n → reste à dépenser avant la fin du mois ;
    `mois` = mois demandé    → s'ajoute aux prévisions automatiques du mois demandé.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    base = models.ForeignKey('organization.Base', on_delete=models.CASCADE, related_name='previsions_ddf')
    mois = models.DateField(verbose_name="Mois dépenses", help_text="Premier jour du mois")
    code_diame = models.ForeignKey('organization.ConfigDiame', on_delete=models.PROTECT, related_name='previsions_ddf')
    libelle = models.CharField(max_length=255, blank=True, default='', verbose_name="Libellé")
    montant = models.DecimalField(max_digits=15, decimal_places=2, default=0, verbose_name="Dépenses (Ar)")
    cree_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'ddf_previsions_manuelles'
        verbose_name = 'Prévision manuelle (DDF)'
        verbose_name_plural = 'Prévisions manuelles (DDF)'
        ordering = ['mois', 'code_diame__code_diame', 'created_at']

    def __str__(self):
        return f"{self.mois:%m/%Y} {self.code_diame.code_diame} {self.montant}"


class DemandeFondsDiame(models.Model):
    # brouillon → soumise (au Directeur) → validee (par le Directeur) → envoyee
    STATUT_CHOICES = [
        ('brouillon', 'Brouillon'),
        ('soumise', 'À valider par le Directeur'),
        ('validee', 'Validée par le Directeur'),
        ('envoyee', 'Envoyée'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    base = models.ForeignKey('organization.Base', on_delete=models.PROTECT, related_name='demandes_fonds_diame')
    mois_demande = models.DateField(verbose_name="Mois demandé (n+1)", help_text="Premier jour du mois")
    taux_change = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('5000'),
                                      verbose_name="Taux de change (Ar pour 1 €)")
    soumise_par = models.CharField(max_length=255, blank=True, default='', verbose_name="Demande soumise par")
    date_soldes = models.DateField(null=True, blank=True, verbose_name="Date des soldes retenus")
    taux_securite = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('5'),
                                        verbose_name="Sécurité (% des dépenses prévues)")
    commentaire = models.TextField(blank=True, default='')
    statut = models.CharField(max_length=20, choices=STATUT_CHOICES, default='brouillon')
    valide_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
                                   verbose_name="Validée par")
    valide_le = models.DateTimeField(null=True, blank=True, verbose_name="Validée le")
    commentaire_validation = models.TextField(blank=True, default='',
                                              verbose_name="Commentaire du Directeur (motif de refus...)")
    # Instantané du dernier calcul (affiché dans la liste)
    montant_demande = models.DecimalField(max_digits=15, decimal_places=2, default=0)
    cree_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'ddf_demandes'
        verbose_name = 'Demande de fonds (DIAME)'
        verbose_name_plural = 'Demandes de fonds (DIAME)'
        ordering = ['-mois_demande', 'base__nom_base']
        unique_together = ('base', 'mois_demande')

    def __str__(self):
        return f"DDF {self.base} {self.mois_demande:%m/%Y}"


class LigneDemandeFondsDiame(models.Model):
    """Prévision automatique d'un code DIAME pour le mois demandé (une ligne par code et par source)."""
    SOURCE_CHOICES = [
        ('compta_n1', 'Compta du mois n-1'),
        ('salaires', 'Salaires et IRSA prévus'),
        ('charges', 'Charges CNaPS / FMFP / OSIEF du trimestre'),
        ('forfaitaire', 'Recettes forfaitaires'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    demande = models.ForeignKey(DemandeFondsDiame, on_delete=models.CASCADE, related_name='lignes')
    code_diame = models.ForeignKey('organization.ConfigDiame', on_delete=models.PROTECT, related_name='+')
    source = models.CharField(max_length=20, choices=SOURCE_CHOICES)
    detail = models.CharField(max_length=255, blank=True, default='',
                              verbose_name="Détail", help_text="Employé, ouvrage... (vide pour un total de compte)")
    montant = models.DecimalField(max_digits=15, decimal_places=2, default=0)
    commentaire = models.CharField(max_length=500, blank=True, default='')

    class Meta:
        db_table = 'ddf_lignes'
        ordering = ['code_diame__code_diame', 'source', 'detail']

    def __str__(self):
        return f"{self.code_diame.code_diame} {self.source} {self.montant}"
