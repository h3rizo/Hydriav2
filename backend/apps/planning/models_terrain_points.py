"""Registre des points gagnes en renseignant les donnees de base (app Terrain).

Un point n'est accorde qu'UNE seule fois par (cible, champ), a vie : effacer puis
re-saisir une donnee ne rapporte rien, car la ligne du registre existe deja.
"""
import uuid

from django.db import models


class ConcoursTerrain(models.Model):
    """Un concours de contribution Terrain. Un seul est ouvert a la fois ; les points d'un concours clos
    restent en historique mais ne comptent plus pour le suivant."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    nom = models.CharField(max_length=120)
    debut = models.DateTimeField(auto_now_add=True)
    fin = models.DateTimeField(null=True, blank=True)
    cloture_par = models.ForeignKey(
        'employees.Employe', on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )

    class Meta:
        db_table = 'terrain_concours'
        ordering = ['-debut']

    def __str__(self):
        return self.nom


class ConcoursResultat(models.Model):
    """Classement final fige d'un concours clos (une ligne par agent)."""
    concours = models.ForeignKey(ConcoursTerrain, on_delete=models.CASCADE, related_name='resultats')
    employe = models.ForeignKey('employees.Employe', on_delete=models.SET_NULL, null=True, related_name='+')
    nom = models.CharField(max_length=120)
    rang = models.PositiveIntegerField()
    points = models.IntegerField()
    points_max = models.PositiveIntegerField()
    taux = models.PositiveIntegerField(help_text='Taux lisse en %, sans decimale')
    score = models.PositiveIntegerField()

    class Meta:
        db_table = 'terrain_concours_resultats'
        ordering = ['concours', 'rang']


class TerrainContribution(models.Model):
    CIBLE_POINT_EAU = 'point_eau'
    CIBLE_EQUIPEMENT = 'equipement'
    # Zones geographiques (photos, chef fokontany, maire) : cible_type = nom du niveau.
    CIBLES_ZONE = [
        ('region', 'Region'), ('district', 'District'), ('commune', 'Commune'),
        ('fokontany', 'Fokontany'), ('village', 'Village'), ('parcelle', 'Parcelle'),
    ]
    CIBLES = [(CIBLE_POINT_EAU, "Point d'eau"), (CIBLE_EQUIPEMENT, 'Equipement')] + CIBLES_ZONE

    CHAMP_GPS = 'gps'
    CHAMP_PHOTO = 'photo'
    CHAMP_NOM = 'nom_abonne'
    CHAMP_TELEPHONE = 'telephone'
    CHAMP_NOM_AUTORITE = 'nom_autorite'
    CHAMP_TEL_AUTORITE = 'tel_autorite'
    CHAMPS = [
        (CHAMP_GPS, 'Coordonnees GPS'),
        (CHAMP_PHOTO, 'Photo'),
        (CHAMP_NOM, "Nom d'abonne"),
        (CHAMP_TELEPHONE, 'Telephone'),
        (CHAMP_NOM_AUTORITE, "Nom de l'autorite (chef fokontany, maire)"),
        (CHAMP_TEL_AUTORITE, "Telephone de l'autorite"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    employe = models.ForeignKey(
        'employees.Employe', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='terrain_contributions',
    )
    cible_type = models.CharField(max_length=20, choices=CIBLES)
    cible_id = models.CharField(max_length=64)
    champ = models.CharField(max_length=20, choices=CHAMPS)
    points = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)
    concours = models.ForeignKey(
        ConcoursTerrain, on_delete=models.PROTECT, null=True, blank=True, related_name='contributions',
    )

    class Meta:
        db_table = 'terrain_contributions'
        constraints = [
            models.UniqueConstraint(
                fields=['cible_type', 'cible_id', 'champ'],
                name='uniq_terrain_contribution_cible_champ',
            ),
        ]
        indexes = [models.Index(fields=['employe', 'created_at'])]
