"""Suivi des activités des employés qui ne sont pas rattachées à un ouvrage, et points de
vigilance transverses.

- ``ActiviteSuivie`` : une ligne de mission / d'activité avec son résultat attendu, son livrable,
  son échéance, son avancement et la **suite à donner** (équivalent, hors ouvrage, du suivi des
  réhabilitations). Alimentée par import Excel (« Récap Mission ») ou saisie.
- ``PointVigilanceTransverse`` : un point d'attention (organisation, RH, procédure...) qui
  n'engage **aucune suite à donner** : on l'observe, on le lève quand il disparaît.
"""
import calendar
import datetime as dt
import uuid

from django.db import models


MOIS_NOMS = ['janvier', 'février', 'mars', 'avril', 'mai', 'juin', 'juillet', 'août',
             'septembre', 'octobre', 'novembre', 'décembre']


def _ajouter_mois(date, n):
    """Premier jour du mois situé n mois après celui de ``date``."""
    total = date.year * 12 + (date.month - 1) + n
    return dt.date(total // 12, total % 12 + 1, 1)


class ActivitePeriodique(models.Model):
    """Activité qui revient (mensuelle, trimestrielle, semestrielle, annuelle).

    Chaque période donne une occurrence ``ActiviteSuivie`` (le suivi : statut, échéance,
    avancement, suite à donner), créée automatiquement quand la période approche. L'occurrence
    reçoit une copie des champs descriptifs : la modifier ne touche ni l'activité ni les autres
    occurrences.
    """
    PERIODICITE_CHOICES = [
        ('mensuelle', 'Mensuelle'),
        ('trimestrielle', 'Trimestrielle'),
        ('semestrielle', 'Semestrielle'),
        ('annuelle', 'Annuelle'),
    ]
    MOIS_PAR_PERIODE = {'mensuelle': 1, 'trimestrielle': 3, 'semestrielle': 6, 'annuelle': 12}
    CHAMPS_COPIES = ('mission', 'domaine', 'base', 'resultat_attendu', 'livrable', 'responsable',
                     'responsable_libelle', 'employe_suivi', 'employe_suivi_libelle')

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    mission = models.CharField(max_length=255, verbose_name="Activité")
    domaine = models.CharField(max_length=120, blank=True, default='', verbose_name="Domaine")
    base = models.CharField(max_length=60, blank=True, default='', verbose_name="Base")
    resultat_attendu = models.TextField(blank=True, default='', verbose_name="Résultats attendus")
    livrable = models.TextField(blank=True, default='', verbose_name="Livrable")
    periodicite = models.CharField(max_length=14, choices=PERIODICITE_CHOICES, verbose_name="Périodicité")
    mois_echeance = models.PositiveSmallIntegerField(
        null=True, blank=True, verbose_name="Mois de l'échéance",
        help_text="Rang du mois dans la période (1 = premier mois). Vide = dernier mois de la période. "
                  "Peut dépasser la période : 13 pour une activité annuelle = janvier de l'année suivante.")
    jour_echeance = models.PositiveSmallIntegerField(
        default=31, verbose_name="Jour de l'échéance", help_text="31 = dernier jour du mois.")
    date_debut = models.DateField(verbose_name="À partir du", help_text="Première période suivie : celle qui contient cette date.")
    date_fin = models.DateField(null=True, blank=True, verbose_name="Jusqu'au", help_text="Vide = sans fin.")
    anticipation_jours = models.PositiveSmallIntegerField(
        default=30, verbose_name="Créer l'occurrence (jours avant la période)",
        help_text="L'occurrence apparaît dans le suivi ce nombre de jours avant le début de sa période.")
    active = models.BooleanField(default=True, verbose_name="Active")

    employe_suivi = models.ForeignKey(
        'employees.Employe', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='activites_periodiques_suivies', verbose_name="Employé suivi")
    employe_suivi_libelle = models.CharField(max_length=120, blank=True, default='', verbose_name="Employé suivi (texte)")
    responsable = models.ForeignKey(
        'employees.Employe', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='activites_periodiques_a_charge', verbose_name="Responsable")
    responsable_libelle = models.CharField(max_length=255, blank=True, default='', verbose_name="Responsable (texte)")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'activites_periodiques'
        verbose_name = "Activité périodique"
        verbose_name_plural = "Activités périodiques"
        ordering = ['periodicite', 'mission', 'base']

    def __str__(self):
        return f"{self.mission} ({self.get_periodicite_display().lower()})"

    @property
    def mois_par_periode(self):
        return self.MOIS_PAR_PERIODE[self.periodicite]

    def debut_periode(self, date):
        """Premier jour de la période (alignée sur l'année civile) qui contient ``date``."""
        n = self.mois_par_periode
        return dt.date(date.year, (date.month - 1) // n * n + 1, 1)

    def echeance_pour(self, periode_debut):
        rang = self.mois_echeance or self.mois_par_periode
        mois = _ajouter_mois(periode_debut, rang - 1)
        jour = min(max(self.jour_echeance or 31, 1), calendar.monthrange(mois.year, mois.month)[1])
        return mois.replace(day=jour)

    def libelle_periode(self, periode_debut):
        if self.periodicite == 'mensuelle':
            return f"{MOIS_NOMS[periode_debut.month - 1].capitalize()} {periode_debut.year}"
        if self.periodicite == 'trimestrielle':
            return f"T{(periode_debut.month - 1) // 3 + 1} {periode_debut.year}"
        if self.periodicite == 'semestrielle':
            return f"S{(periode_debut.month - 1) // 6 + 1} {periode_debut.year}"
        return str(periode_debut.year)

    def periodes_dues(self, aujourdhui=None):
        """Débuts des périodes dont l'occurrence doit exister à la date ``aujourdhui``."""
        aujourdhui = aujourdhui or dt.date.today()
        limite = aujourdhui + dt.timedelta(days=self.anticipation_jours)
        debut = self.debut_periode(self.date_debut)
        while debut <= limite and (self.date_fin is None or debut <= self.date_fin):
            yield debut
            debut = _ajouter_mois(debut, self.mois_par_periode)

    @property
    def regle_echeance(self):
        """Phrase lisible : « le 15 du 1er mois après la période »..."""
        n = self.mois_par_periode
        rang = self.mois_echeance or n
        jour = "le dernier jour" if (self.jour_echeance or 31) >= 31 else f"le {self.jour_echeance}"
        if self.periodicite == 'mensuelle' and rang == 1:
            return f"{jour} du mois"
        if rang == n:
            return f"{jour} du dernier mois de la période"
        if rang > n:
            ecart = rang - n
            return f"{jour} du {ecart}{'er' if ecart == 1 else 'e'} mois après la période"
        return f"{jour} du {rang}{'er' if rang == 1 else 'e'} mois de la période"


class ActiviteSuivie(models.Model):
    STATUT_CHOICES = [
        ('a_faire', 'À faire'),
        ('en_cours', 'En cours'),
        ('en_attente', 'En attente'),
        ('fait', 'Fait'),
        ('abandonne', 'Abandonné'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    mission = models.CharField(max_length=255, blank=True, default='', verbose_name="Mission")
    domaine = models.CharField(max_length=120, blank=True, default='', verbose_name="Domaine")
    resultat_attendu = models.TextField(blank=True, default='', verbose_name="Résultats attendus")
    livrable = models.TextField(blank=True, default='', verbose_name="Livrable")
    echeance = models.DateField(null=True, blank=True, verbose_name="Échéance")
    echeance_libelle = models.CharField(
        max_length=120, blank=True, default='', verbose_name="Échéance (texte libre)",
        help_text="Quand la date n'est pas précise : « Fin décembre »...")
    statut = models.CharField(max_length=12, choices=STATUT_CHOICES, default='a_faire', verbose_name="Statut")
    date_realisation = models.DateField(null=True, blank=True, verbose_name="Date de réalisation")
    base = models.CharField(
        max_length=60, blank=True, default='', verbose_name="Base",
        help_text="Base concernée quand la même tâche est suivie par base (Fénérive, Vavatenina, Tana).")
    avancement = models.TextField(blank=True, default='', verbose_name="État d'avancement")
    suite_a_donner = models.TextField(blank=True, default='', verbose_name="Suite à donner")
    difficultes = models.TextField(blank=True, default='', verbose_name="Difficultés rencontrées")

    employe_suivi = models.ForeignKey(
        'employees.Employe', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='activites_suivies', verbose_name="Employé suivi")
    employe_suivi_libelle = models.CharField(
        max_length=120, blank=True, default='', verbose_name="Employé suivi (texte d'origine)")
    responsable = models.ForeignKey(
        'employees.Employe', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='activites_a_charge', verbose_name="Responsable")
    responsable_libelle = models.CharField(
        max_length=255, blank=True, default='', verbose_name="Responsable (texte d'origine)",
        help_text="Plusieurs noms possibles : « Annie, Hasina ».")

    activite_periodique = models.ForeignKey(
        ActivitePeriodique, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='occurrences', verbose_name="Activité périodique")
    periode_debut = models.DateField(null=True, blank=True, verbose_name="Début de la période")

    source_import = models.CharField(max_length=160, blank=True, default='', verbose_name="Fichier source")
    source_ligne = models.PositiveIntegerField(null=True, blank=True, verbose_name="Ligne source")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'activites_suivies'
        verbose_name = "Activité suivie"
        verbose_name_plural = "Activités suivies"
        ordering = ['echeance', 'mission', 'domaine']
        indexes = [models.Index(fields=['statut', 'echeance'], name='activsuiv_statut_ech_idx')]
        constraints = [
            models.UniqueConstraint(
                fields=['source_import', 'source_ligne'],
                condition=models.Q(source_ligne__isnull=False),
                name='activsuiv_source_row_unique',
            ),
            models.UniqueConstraint(
                fields=['activite_periodique', 'periode_debut'],
                condition=models.Q(activite_periodique__isnull=False),
                name='activsuiv_periodique_periode_unique',
            ),
        ]

    def __str__(self):
        return self.titre

    @property
    def titre(self):
        return self.mission or self.domaine or "Activité sans titre"

    @property
    def responsables_affiches(self):
        if self.responsable_id:
            return self.responsable.surnom or self.responsable.nom
        return self.responsable_libelle

    @property
    def employe_suivi_affiche(self):
        if self.employe_suivi_id:
            return self.employe_suivi.surnom or self.employe_suivi.nom
        return self.employe_suivi_libelle

    @property
    def periode_libelle(self):
        if self.activite_periodique_id and self.periode_debut:
            return self.activite_periodique.libelle_periode(self.periode_debut)
        return ''

    @property
    def est_en_retard(self):
        import datetime as dt
        return bool(self.echeance and self.echeance < dt.date.today()
                    and self.statut not in ('fait', 'abandonne'))


class CommentaireActiviteSuivie(models.Model):
    """Journal de suivi d'une activité (point d'étape, relance...)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    activite = models.ForeignKey(ActiviteSuivie, on_delete=models.CASCADE, related_name='commentaires')
    date_commentaire = models.DateField(verbose_name="Date")
    texte = models.TextField(verbose_name="Commentaire")
    auteur = models.ForeignKey(
        'employees.Employe', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='commentaires_activites_suivies')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'activites_suivies_commentaires'
        verbose_name = "Commentaire d'activité suivie"
        verbose_name_plural = "Commentaires d'activités suivies"
        ordering = ['date_commentaire', 'created_at']

    def __str__(self):
        return f"{self.activite.titre} - {self.date_commentaire}"


class PointVigilanceTransverse(models.Model):
    """Point de vigilance hors ouvrage, sans suite à donner (on observe, on lève)."""

    STATUT_CHOICES = [
        ('ouvert', 'À surveiller'),
        ('leve', 'Levé'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    description = models.TextField(verbose_name="Point de vigilance")
    domaine = models.CharField(max_length=120, blank=True, default='', verbose_name="Domaine")
    date_signalement = models.DateField(null=True, blank=True, verbose_name="Date de signalement")
    statut = models.CharField(max_length=8, choices=STATUT_CHOICES, default='ouvert', verbose_name="Statut")
    date_levee = models.DateField(null=True, blank=True, verbose_name="Date de levée")
    employe = models.ForeignKey(
        'employees.Employe', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='points_vigilance_transverses', verbose_name="Employé concerné")
    employe_libelle = models.CharField(
        max_length=255, blank=True, default='', verbose_name="Employé concerné (texte d'origine)")
    activite = models.ForeignKey(
        ActiviteSuivie, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='points_vigilance', verbose_name="Activité liée")
    remarque = models.TextField(blank=True, default='', verbose_name="Remarque")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'points_vigilance_transverses'
        verbose_name = "Point de vigilance transverse"
        verbose_name_plural = "Points de vigilance transverses"
        ordering = ['statut', '-date_signalement', '-created_at']
        indexes = [models.Index(fields=['statut', 'domaine'], name='ptvigtrans_statut_dom_idx')]

    def __str__(self):
        return self.description[:80]

    @property
    def employe_affiche(self):
        if self.employe_id:
            return self.employe.surnom or self.employe.nom
        return self.employe_libelle
