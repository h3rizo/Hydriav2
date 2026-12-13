"""Phases d'une activité (fiche de poste) réalisée en plusieurs missions.

Une réparation longue est une suite d'activités d'une même table métier : la première mission,
puis des missions suivantes qui pointent vers elle (Reparation.reparation_parente, ou
activite_parente pour les autres tables). Chaque mission indique la phase réalisée (champ
phase). La phase « finale » clôt la réparation. Voir services_missions.py.
"""
import uuid

from django.db import models
from django.db.models import Q


class PhaseActivite(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    fiche_poste = models.ForeignKey(
        'employees.FichePoste', on_delete=models.CASCADE, related_name='phases',
        verbose_name="Activité",
    )
    nom = models.CharField(max_length=120, verbose_name="Phase")
    ordre = models.PositiveIntegerField(default=0, verbose_name="Ordre")
    est_finale = models.BooleanField(
        default=False, verbose_name="Phase finale",
        help_text="Une mission terminée sur cette phase clôt la réparation.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'phases_activites'
        ordering = ['fiche_poste', 'ordre', 'nom']
        verbose_name = "Phase d'activité"
        verbose_name_plural = "Phases d'activité"
        constraints = [
            models.UniqueConstraint(fields=['fiche_poste', 'nom'], name='phase_activite_nom_unique_par_fiche'),
            models.UniqueConstraint(
                fields=['fiche_poste'], condition=Q(est_finale=True), name='phase_activite_une_finale_par_fiche',
            ),
        ]

    def __str__(self):
        return self.nom
