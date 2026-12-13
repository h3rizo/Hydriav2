"""Tables métier des activités (refonte du planning, PLAN_revise.md, phase 3).

Chaque catégorie de fiche de poste (`FichePoste.categorie_activite`) a sa table :
suivi ouvrage, chantier, absence (congé), recouvrement, entretien, réhabilitation,
hors ouvrage. La réparation réutilise le modèle `Reparation` existant, adapté
(voir models_reparations.py, décision D6).

- L'identifiant d'une activité migrée est **le même UUID** que sa ligne `plannings` (D4).
- Les employés (titulaire et participants) sont dans `ActiviteEmploye`, qui alimente
  la table `occupation` (phase 4). Le champ `employe` garde le titulaire pour la vue
  de compatibilité `v_planning` (phase 7b).
- Période : [date_debut, date_fin). Une journée entière = 00 h-24 h heure de Madagascar.
"""
import uuid

from django.db import models
from django.db.models import F, Q


class ActiviteBase(models.Model):
    """Colonnes communes à toutes les activités (reprises de `plannings`)."""

    STATUT_CHOICES = [
        ('planifie', 'Planifié'),
        ('en_cours', 'En cours'),
        ('termine', 'Terminé'),
        ('annule', 'Annulé'),
        ('reporte', 'Reporté'),
    ]
    PRIORITE_SUIVI_CHOICES = [
        ('basse', 'Basse'),
        ('normale', 'Normale'),
        ('haute', 'Haute'),
        ('critique', 'Critique'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    date_debut = models.DateTimeField(verbose_name="Début")
    date_fin = models.DateTimeField(verbose_name="Fin (exclue)")
    employe = models.ForeignKey(
        'employees.Employe', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='activites_%(class)s', verbose_name="Titulaire")
    fiche_poste = models.ForeignKey(
        'employees.FichePoste', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='activites_%(class)s', verbose_name="Activité (fiche de poste)")
    type_activite = models.ForeignKey(
        'planning.TypeActivite', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='activites_%(class)s', verbose_name="Type d'activité")
    ouvrage = models.ForeignKey(
        'organization.Ouvrage', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='activites_%(class)s', verbose_name="Ouvrage")
    statut = models.CharField(max_length=20, choices=STATUT_CHOICES, null=True, blank=True)
    est_validee = models.BooleanField(null=True, blank=True, verbose_name="Validée")
    remarque = models.TextField(null=True, blank=True)
    bilan = models.TextField(null=True, blank=True)
    suite_a_donner = models.TextField(null=True, blank=True, verbose_name="Suite à donner")
    date_signalement = models.DateTimeField(null=True, blank=True)
    priorite_suivi = models.CharField(max_length=20, choices=PRIORITE_SUIVI_CHOICES, null=True, blank=True)
    verification = models.CharField(max_length=100, null=True, blank=True, verbose_name="Résultat vérification")
    commentaire_verification = models.TextField(null=True, blank=True, verbose_name="Commentaire vérification")
    photo = models.TextField(null=True, blank=True, verbose_name="Photos (JSON)")
    prevu_matinee = models.BooleanField(default=False, verbose_name="Prévu matinée")
    prevu_apres_midi = models.BooleanField(default=False, verbose_name="Prévu après-midi")
    prevu_nuitee = models.BooleanField(default=False, verbose_name="Prévu nuitée")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True
        ordering = ['-date_debut']
        constraints = [
            models.CheckConstraint(check=Q(date_fin__gt=F('date_debut')), name='%(class)s_periode_valide'),
        ]
        indexes = [
            models.Index(fields=['date_debut'], name='%(class)s_date_idx'),
            models.Index(fields=['employe', 'date_debut'], name='%(class)s_emp_date_idx'),
            models.Index(fields=['ouvrage', 'date_debut'], name='%(class)s_ouv_date_idx'),
        ]

    def __str__(self):
        return f'{self._meta.verbose_name} {self.date_debut:%Y-%m-%d} {self.employe_id or ""}'


class CibleMixin(models.Model):
    """Cible d'une intervention technique : équipement OU point d'eau, et composants concernés."""

    cible_equipement = models.ForeignKey(
        'infrastructure.EquipementConstitutif', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='activites_%(class)s', verbose_name="Équipement ciblé")
    cible_point_eau = models.ForeignKey(
        'billing.PointEau', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='activites_%(class)s', verbose_name="Point d'eau ciblé")
    composants_equipement = models.ManyToManyField(
        'inspections.ComposantTypeEquipement', blank=True,
        related_name='activites_%(class)s', verbose_name="Composants d'équipement concernés")
    composants_point_eau = models.ManyToManyField(
        'inspections.ComposantTypePointEau', blank=True,
        related_name='activites_%(class)s', verbose_name="Composants de point d'eau concernés")

    class Meta:
        abstract = True



class MissionMixin(models.Model):
    """Réparation ou intervention en plusieurs missions, et phase réalisée (comme plannings).

    La table reparations garde ses propres colonnes (reparation_parente -> reparations) ;
    les autres tables pointent vers le registre des activités."""

    activite_parente = models.ForeignKey(
        'planning.ActiviteRegistre', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='missions_%(class)s', verbose_name="Première mission")
    phase = models.ForeignKey(
        'planning.PhaseActivite', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='activites_%(class)s', verbose_name="Phase réalisée")

    class Meta:
        abstract = True

class SuiviOuvrage(MissionMixin, CibleMixin, ActiviteBase):
    """Fanarahamaso, contre-visites, relève au volume (D9)."""

    class Meta(ActiviteBase.Meta):
        db_table = 'activites_suivi_ouvrage'
        verbose_name = 'Suivi ouvrage'
        verbose_name_plural = 'Suivis ouvrage'


class ChantierActivite(MissionMixin, CibleMixin, ActiviteBase):
    """Chantier / construction (D10), rattachable au dossier du module chantiers."""

    chantier = models.ForeignKey(
        'chantiers.ChantierWorkflow', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='activites', verbose_name="Chantier")

    class Meta(ActiviteBase.Meta):
        db_table = 'activites_chantier'
        verbose_name = 'Activité de chantier'
        verbose_name_plural = 'Activités de chantier'


class Conge(ActiviteBase):
    """Absences : congé, permission, repos, jour férié, récupération, repos médical."""

    TYPE_ABSENCE_CHOICES = [
        ('conge', 'Congé'),
        ('permission', 'Permission'),
        ('repos', 'Repos'),
        ('ferie', 'Jour férié'),
        ('recuperation', 'Récupération'),
        ('repos_medical', 'Repos médical'),
        ('autre', 'Autre absence'),
    ]
    type_absence = models.CharField(max_length=20, choices=TYPE_ABSENCE_CHOICES)
    demande_conge = models.ForeignKey(
        'employees.DemandeConge', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='absences', verbose_name="Demande de congé")
    recuperation = models.ForeignKey(
        'employees.Recuperation', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='absences', verbose_name="Récupération")
    jour_ferie = models.ForeignKey(
        'employees.JourFerie', on_delete=models.PROTECT, null=True, blank=True,
        related_name='absences', verbose_name="Jour férié")

    class Meta(ActiviteBase.Meta):
        db_table = 'activites_conge'
        verbose_name = 'Absence'
        verbose_name_plural = 'Absences'
        constraints = ActiviteBase.Meta.constraints + [
            models.CheckConstraint(
                check=Q(type_absence='ferie') | Q(jour_ferie__isnull=True),
                name='conge_jour_ferie_si_ferie'),
        ]


class Recouvrement(MissionMixin, CibleMixin, ActiviteBase):
    """Recouvrement forfaitaire ; les paiements (`PaiementForfaitaire`) pointeront ici (phase 5)."""

    class Meta(ActiviteBase.Meta):
        db_table = 'activites_recouvrement'
        verbose_name = 'Recouvrement'
        verbose_name_plural = 'Recouvrements'


class EntretienOuvrage(MissionMixin, CibleMixin, ActiviteBase):
    """Entretien (D5). Nommé ainsi pour ne pas se confondre avec recrutement.Entretien."""

    debit_mesure = models.FloatField(null=True, blank=True, verbose_name="Débit mesuré")

    class Meta(ActiviteBase.Meta):
        db_table = 'activites_entretien'
        verbose_name = 'Entretien'
        verbose_name_plural = 'Entretiens'


class Rehabilitation(MissionMixin, CibleMixin, ActiviteBase):
    """Intervention de réhabilitation, rattachable à la demande suivie sur ouvrages.hydria.mg."""

    demande_rehabilitation = models.ForeignKey(
        'organization.DemandeRehabilitation', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='activites', verbose_name="Demande de réhabilitation")

    class Meta(ActiviteBase.Meta):
        db_table = 'activites_rehabilitation'
        verbose_name = 'Réhabilitation'
        verbose_name_plural = 'Réhabilitations'


class HorsOuvrage(MissionMixin, CibleMixin, ActiviteBase):
    """Bureau, logistique, saisie, réunions, encadrement.

    Rattachable à l'activité du module « Suivi des activités hors ouvrage » (D14).
    """

    activite_suivie = models.ForeignKey(
        'organization.ActiviteSuivie', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='activites_planning', verbose_name="Activité suivie (hors ouvrage)")

    class Meta(ActiviteBase.Meta):
        db_table = 'activites_hors_ouvrage'
        verbose_name = 'Activité hors ouvrage'
        verbose_name_plural = 'Activités hors ouvrage'


# Table métier -> modèle, pour ActiviteEmploye et occupation.source_table.
TABLES_ACTIVITES = [
    ('reparations', 'Réparation'),
    ('activites_suivi_ouvrage', 'Suivi ouvrage'),
    ('activites_chantier', 'Chantier'),
    ('activites_conge', 'Absence'),
    ('activites_recouvrement', 'Recouvrement'),
    ('activites_entretien', 'Entretien'),
    ('activites_rehabilitation', 'Réhabilitation'),
    ('activites_hors_ouvrage', 'Hors ouvrage'),
]

# Catégorie de fiche de poste -> table métier.
TABLE_PAR_CATEGORIE = {
    'reparation': 'reparations',
    'suivi_ouvrage': 'activites_suivi_ouvrage',
    'chantier': 'activites_chantier',
    'absence': 'activites_conge',
    'recouvrement': 'activites_recouvrement',
    'entretien': 'activites_entretien',
    'rehabilitation': 'activites_rehabilitation',
    'hors_ouvrage': 'activites_hors_ouvrage',
}


class ActiviteRegistre(models.Model):
    """Registre de toutes les activités (une ligne par activité, toutes tables confondues).

    Tenu à jour par trigger sur les 8 tables d'activités. Les tables liées (détails, bons de
    livraison, paiements forfaitaires...) y pointent par une vraie clé étrangère : un lien vers
    une activité qui n'existe pas devient impossible. L'id est celui de l'activité.
    """
    id = models.UUIDField(primary_key=True, editable=False)
    activite_table = models.CharField(max_length=40, choices=TABLES_ACTIVITES)
    created_at = models.DateTimeField(auto_now_add=True)
    # Colonnes communes (décision A, lot 2), recopiées par trigger depuis la table de l'activité :
    # lecture seule côté Django. Statut normalisé (réparations : planifiee -> planifie, etc.).
    date_debut = models.DateTimeField(null=True, editable=False)
    date_fin = models.DateTimeField(null=True, editable=False)
    employe = models.ForeignKey('employees.Employe', on_delete=models.DO_NOTHING, db_constraint=False, null=True,
                                editable=False, related_name='+', verbose_name="Titulaire")
    ouvrage = models.ForeignKey('organization.Ouvrage', on_delete=models.DO_NOTHING, db_constraint=False, null=True,
                                editable=False, related_name='+')
    fiche_poste = models.ForeignKey('employees.FichePoste', on_delete=models.DO_NOTHING, db_constraint=False,
                                    null=True, editable=False, related_name='+')
    type_activite = models.ForeignKey('planning.TypeActivite', on_delete=models.DO_NOTHING, db_constraint=False,
                                      null=True, editable=False, related_name='+')
    statut = models.CharField(max_length=20, null=True, editable=False)
    est_validee = models.BooleanField(null=True, editable=False)

    class Meta:
        db_table = 'activite_registre'
        verbose_name = 'Activité (registre)'
        verbose_name_plural = 'Activités (registre)'

    def __str__(self):
        return f'{self.activite_table}:{self.id}'

    @property
    def jour(self):
        """Date (Madagascar) de début de l'activité, ou None."""
        if not self.date_debut:
            return None
        import pytz
        return self.date_debut.astimezone(pytz.timezone('Indian/Antananarivo')).date()


class ActiviteEmploye(models.Model):
    """Employés d'une activité (titulaire et participants), source de la table occupation."""

    ROLE_CHOICES = [
        ('titulaire', 'Titulaire'),
        ('participant', 'Participant'),
    ]
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    activite_table = models.CharField(max_length=40, choices=TABLES_ACTIVITES)
    activite_id = models.UUIDField()
    employe = models.ForeignKey(
        'employees.Employe', on_delete=models.PROTECT, related_name='activites_employe')
    role = models.CharField(max_length=12, choices=ROLE_CHOICES, default='participant')
    is_present = models.BooleanField(default=True)
    notes = models.TextField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'activite_employe'
        verbose_name = "Employé d'une activité"
        verbose_name_plural = "Employés des activités"
        constraints = [
            models.UniqueConstraint(
                fields=['activite_table', 'activite_id', 'employe'], name='activite_employe_unique'),
            models.UniqueConstraint(
                fields=['activite_table', 'activite_id'], condition=Q(role='titulaire'),
                name='activite_employe_un_titulaire'),
        ]
        indexes = [
            models.Index(fields=['activite_table', 'activite_id'], name='activite_employe_act_idx'),
        ]

    def __str__(self):
        return f'{self.activite_table}:{self.activite_id} {self.employe_id} ({self.role})'
