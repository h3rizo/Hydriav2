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
