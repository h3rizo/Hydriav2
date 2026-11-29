"""Pieces jointes RH rattachees a un employe (et eventuellement a un contrat ou a une dotation)."""
import os
import uuid

from django.conf import settings
from django.db import models


EXTENSIONS_AUTORISEES = {'.pdf', '.jpg', '.jpeg', '.png', '.webp', '.doc', '.docx', '.odt'}
TAILLE_MAX_OCTETS = 15 * 1024 * 1024


def document_employe_upload_to(instance, filename):
    """Nom de fichier non devinable : les documents RH sont confidentiels."""
    ext = os.path.splitext(filename or '')[1].lower()[:10]
    return f"documents_rh/{instance.employe_id}/{uuid.uuid4().hex}{ext}"


class DocumentEmploye(models.Model):
    TYPE_CONTRAT = 'contrat'
    TYPE_AVENANT = 'avenant'
    TYPE_AVERTISSEMENT = 'avertissement'
    TYPE_VEHICULE_PERSO = 'vehicule_perso'
    TYPE_MISE_A_DISPOSITION = 'mise_a_disposition'
    TYPE_AUTRE = 'autre'

    TYPE_CHOICES = [
        (TYPE_CONTRAT, 'Contrat signe'),
        (TYPE_AVENANT, 'Avenant'),
        (TYPE_AVERTISSEMENT, 'Avertissement ecrit'),
        (TYPE_VEHICULE_PERSO, "Demande d'utilisation de vehicule a titre personnel"),
        (TYPE_MISE_A_DISPOSITION, "Mise a disposition d'equipement"),
        (TYPE_AUTRE, 'Autre document'),
    ]
    TYPES_CONTRAT = (TYPE_CONTRAT, TYPE_AVENANT)

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    employe = models.ForeignKey(
        'employees.Employe', on_delete=models.CASCADE, related_name='documents_rh',
    )
    contrat = models.ForeignKey(
        'employees.Contrat', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='documents',
        help_text="Contrat concerne (pour les contrats signes et avenants).",
    )
    # Reference a la dotation (inventory.FicheStock) sans cle etrangere, pour ne pas
    # creer de dependance de migration employees -> inventory.
    fiche_stock_id = models.UUIDField(
        null=True, blank=True, db_index=True,
        help_text="Dotation d'equipement concernee (mise a disposition).",
    )
    type_document = models.CharField(max_length=30, choices=TYPE_CHOICES)
    titre = models.CharField(max_length=255, blank=True)
    date_document = models.DateField(null=True, blank=True, verbose_name="Date du document")
    notes = models.TextField(blank=True)
    fichier = models.FileField(upload_to=document_employe_upload_to, max_length=255)
    nom_fichier_origine = models.CharField(max_length=255, blank=True)
    taille_octets = models.PositiveIntegerField(default=0)
    ajoute_par = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='documents_rh_ajoutes',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'employes_documents_rh'
        verbose_name = 'Document RH employe'
        verbose_name_plural = 'Documents RH employes'
        ordering = ['-date_document', '-created_at']

    def __str__(self):
        return f"{self.get_type_document_display()} - {self.titre or self.nom_fichier_origine}"
