"""Occupation des employés (refonte du planning, PLAN_revise.md).

Une ligne par employé et par activité (titulaire et participants). La base
garantit les règles de chevauchement (D1) :
- deux absences ne se chevauchent pas (contrainte EXCLUDE) ;
- une absence et un travail ne se chevauchent pas (trigger
  `occupation_controle_chevauchement`, sous verrou par employé) ;
- deux travaux peuvent se chevaucher.
En cas de conflit, PostgreSQL lève l'erreur 23P01 (IntegrityError côté Django).
"""
import uuid

from django.contrib.postgres.constraints import ExclusionConstraint
from django.contrib.postgres.fields import DateTimeRangeField, RangeOperators
from django.contrib.postgres.indexes import GistIndex
from django.db import models
from django.db.models import Q


class Occupation(models.Model):
    NATURE_ABSENCE = 'absence'
    NATURE_TRAVAIL = 'travail'
    NATURE_CHOICES = [
        (NATURE_ABSENCE, 'Absence'),
        (NATURE_TRAVAIL, 'Travail'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    employe = models.ForeignKey(
        'employees.Employe', on_delete=models.PROTECT, related_name='occupations',
        db_column='employe_id')
    periode = DateTimeRangeField(
        help_text="Période occupée, bornes [début, fin). Journée entière = 00 h-24 h heure de Madagascar.")
    nature = models.CharField(max_length=10, choices=NATURE_CHOICES)
    type_activite = models.CharField(
        max_length=30, help_text="Catégorie de l'activité : reparation, conge, recouvrement...")
    source_table = models.CharField(max_length=60, help_text="Table métier d'origine")
    source_id = models.UUIDField(help_text="Identifiant de la ligne dans la table métier")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'occupation'
        verbose_name = 'Occupation'
        verbose_name_plural = 'Occupations'
        constraints = [
            models.UniqueConstraint(
                fields=['source_table', 'source_id', 'employe'],
                name='occupation_source_employe_unique'),
            models.CheckConstraint(
                check=Q(nature__in=['absence', 'travail']),
                name='occupation_nature_valide'),
            ExclusionConstraint(
                name='occupation_absences_sans_chevauchement',
                expressions=[('employe', RangeOperators.EQUAL), ('periode', RangeOperators.OVERLAPS)],
                condition=Q(nature='absence'),
            ),
        ]
        indexes = [
            GistIndex(fields=['employe', 'periode'], name='occupation_employe_periode_gist'),
        ]

    def __str__(self):
        return f'{self.employe_id} {self.type_activite} {self.periode}'
