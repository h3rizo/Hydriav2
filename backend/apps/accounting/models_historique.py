"""
Comptabilité historique (avant 2025), écrite en partie double.

Table volontairement SÉPARÉE de BaseDiameX : BaseDiameX alimente les soldes, le
pointage et les rapprochements actuels, et l'historique ne doit pas les modifier.
Les pages de suivi des recettes (volume, installation BP) lisent cette table en
plus de BaseDiameX, en lecture seule.
"""
import uuid

from django.db import models


class EcritureHistorique(models.Model):
    FAMILLE_VOLUME = 'volume'
    FAMILLE_BP = 'bp'
    FAMILLE_AUTRE = 'autre'
    FAMILLE_CHOICES = [
        (FAMILLE_VOLUME, "Vente d'eau au volume (7074xx)"),
        (FAMILLE_BP, 'Installation BP (748201-748203)'),
        (FAMILLE_AUTRE, 'Autre'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    # Traçabilité de l'import (clé d'idempotence : fichier + ligne)
    fichier_source = models.CharField(max_length=255, verbose_name="Fichier source")
    ligne_source = models.IntegerField(verbose_name="Ligne dans le fichier")

    exercice = models.IntegerField(db_index=True, verbose_name="Exercice")
    numero_piece = models.IntegerField(null=True, blank=True, verbose_name="N° de pièce")
    date_ecriture = models.DateField(db_index=True, verbose_name="Date")

    compte = models.CharField(max_length=12, db_index=True, verbose_name="Compte")
    nom_compte = models.CharField(max_length=255, blank=True, default='', verbose_name="Nom du compte")
    famille = models.CharField(
        max_length=10, choices=FAMILLE_CHOICES, default=FAMILLE_AUTRE,
        db_index=True, verbose_name="Famille de recette",
    )
    site = models.CharField(max_length=20, blank=True, default='', verbose_name="Site")

    libelle = models.CharField(max_length=500, blank=True, default='', verbose_name="Libellé")
    reste_libelle = models.CharField(max_length=500, blank=True, default='', verbose_name="Reste libellé")
    debit = models.DecimalField(max_digits=15, decimal_places=2, default=0, verbose_name="Débit")
    credit = models.DecimalField(max_digits=15, decimal_places=2, default=0, verbose_name="Crédit")

    # Rattachement aux ouvrages / points d'eau (anciens numéros + objet Hydria si trouvé)
    client = models.CharField(max_length=255, blank=True, default='', verbose_name="Client (gestion)")
    ancien_numero_ouvrage = models.IntegerField(null=True, blank=True, db_index=True)
    ancien_numero_pdo = models.IntegerField(null=True, blank=True)
    ouvrage = models.ForeignKey(
        'organization.Ouvrage', null=True, blank=True, on_delete=models.SET_NULL,
        related_name='ecritures_historiques', verbose_name="Ouvrage Hydria",
    )

    # Période de la facture / du paiement (1er du mois), si connue
    mois_facture = models.DateField(null=True, blank=True, db_index=True, verbose_name="Mois de facture")
    annee_paiement_usagers = models.IntegerField(null=True, blank=True)
    pointe = models.BooleanField(default=False, verbose_name="Pointé")

    created_at = models.DateTimeField(auto_now_add=True)

    # Traçabilité des corrections faites dans Hydria (l'import ne les écrase jamais :
    # la clé fichier + ligne est déjà présente, la ligne est ignorée)
    modifie_le = models.DateTimeField(null=True, blank=True, verbose_name="Modifié le")
    modifie_par = models.CharField(max_length=150, blank=True, default='', verbose_name="Modifié par")
    valeurs_origine = models.JSONField(
        null=True, blank=True, verbose_name="Valeurs d'origine",
        help_text="Libellé, N° ouvrage, N° pdo et ouvrage tels qu'importés (posé à la première correction).",
    )

    class Meta:
        db_table = 'compta_historique'
        verbose_name = 'Écriture historique'
        verbose_name_plural = 'Écritures historiques'
        ordering = ['date_ecriture', 'numero_piece', 'ligne_source']
        constraints = [
            models.UniqueConstraint(
                fields=['fichier_source', 'ligne_source'], name='uniq_compta_historique_source',
            ),
        ]
        indexes = [
            models.Index(fields=['famille', 'date_ecriture'], name='compta_hist_fam_date_idx'),
            models.Index(fields=['famille', 'ouvrage'], name='compta_hist_fam_ouv_idx'),
        ]

    def __str__(self):
        return f"{self.date_ecriture} {self.compte} {self.libelle[:40]}"


class CorrespondanceCompteHistorique(models.Model):
    """Raccordement d'un ancien numéro de compte (avant 2025) à un compte actuel.

    Un ancien compte va vers un seul compte actuel (`compte_actuel`), ou est
    marqué « à ignorer » (tiers, trésorerie...). Sert uniquement aux analyses
    sur toute l'existence : aucune écriture n'est modifiée.
    """
    ancien_compte = models.CharField(max_length=12, unique=True, verbose_name="Ancien compte")
    compte_actuel = models.CharField(max_length=100, blank=True, default='', db_index=True, verbose_name="Compte actuel")
    ignore = models.BooleanField(default=False, verbose_name="À ignorer")
    note = models.CharField(max_length=255, blank=True, default='', verbose_name="Note")
    modifie_par = models.CharField(max_length=150, blank=True, default='', verbose_name="Modifié par")
    modifie_le = models.DateTimeField(auto_now=True, verbose_name="Modifié le")

    class Meta:
        db_table = 'compta_historique_correspondance'
        verbose_name = 'Raccordement de compte historique'
        verbose_name_plural = 'Raccordements de comptes historiques'
        ordering = ['ancien_compte']

    def __str__(self):
        cible = 'ignoré' if self.ignore else (self.compte_actuel or '?')
        return f"{self.ancien_compte} -> {cible}"


class RegroupementAnalyse(models.Model):
    """Ensemble nommé de comptes actuels analysés ensemble (ex. un poste)."""
    nom = models.CharField(max_length=150, unique=True, verbose_name="Nom")
    description = models.CharField(max_length=500, blank=True, default='', verbose_name="Description")
    cree_par = models.CharField(max_length=150, blank=True, default='', verbose_name="Créé par")
    modifie_le = models.DateTimeField(auto_now=True, verbose_name="Modifié le")

    class Meta:
        db_table = 'compta_regroupement_analyse'
        verbose_name = "Regroupement d'analyse"
        verbose_name_plural = "Regroupements d'analyse"
        ordering = ['nom']

    def __str__(self):
        return self.nom


class RegroupementAnalyseLigne(models.Model):
    """Un compte actuel d'un regroupement, avec sa rubrique et un filtre de préfixes.

    `prefixes` (ex. « ST,ARS ») ne garde que les lignes DiameX dont le libellé
    commence par l'un de ces préfixes de poste. Il ne s'applique qu'à partir de
    2025 : avant, les libellés ne portent pas le poste et l'ancien compte
    raccordé est pris entier.
    """
    regroupement = models.ForeignKey(
        RegroupementAnalyse, on_delete=models.CASCADE, related_name='lignes', verbose_name="Regroupement",
    )
    compte_actuel = models.CharField(max_length=100, verbose_name="Compte actuel")
    rubrique = models.CharField(max_length=100, blank=True, default='', verbose_name="Rubrique")
    prefixes = models.CharField(max_length=200, blank=True, default='', verbose_name="Préfixes de libellé")
    ordre = models.PositiveSmallIntegerField(default=0, verbose_name="Ordre")

    class Meta:
        db_table = 'compta_regroupement_analyse_ligne'
        verbose_name = "Ligne de regroupement d'analyse"
        verbose_name_plural = "Lignes de regroupement d'analyse"
        ordering = ['regroupement', 'ordre', 'compte_actuel']
        constraints = [
            models.UniqueConstraint(fields=['regroupement', 'compte_actuel'], name='uniq_regroupement_compte'),
        ]

    def liste_prefixes(self):
        return [p.strip().upper() for p in (self.prefixes or '').replace(';', ',').split(',') if p.strip()]
