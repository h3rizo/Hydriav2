import uuid

from django.conf import settings
from django.contrib.postgres.indexes import GinIndex
from django.contrib.postgres.search import SearchVectorField
from django.db import models


class KnowledgeTag(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=80, unique=True)
    color = models.CharField(max_length=7, default='#0f766e')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']
        verbose_name = 'Mot-clé mémoire'
        verbose_name_plural = 'Mots-clés mémoire'

    def __str__(self):
        return self.name


class GmailConnection(models.Model):
    AUTH_CHOICES = [('oauth', 'OAuth'), ('imap', 'Mot de passe d’application')]
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='knowledge_gmail_connections')
    email = models.EmailField()
    auth_mode = models.CharField(max_length=10, choices=AUTH_CHOICES, default='oauth')
    access_token = models.TextField(blank=True)
    refresh_token_encrypted = models.TextField(blank=True)
    imap_password_encrypted = models.TextField(blank=True)
    token_expires_at = models.DateTimeField(null=True, blank=True)
    last_synced_at = models.DateTimeField(null=True, blank=True)
    last_imap_uid = models.PositiveBigIntegerField(default=0)
    # Curseur du dossier « Tous les messages » (reçus + envoyés + archivés + brouillons).
    all_mail_last_uid = models.PositiveBigIntegerField(default=0)
    all_mail_uidvalidity = models.PositiveBigIntegerField(default=0)
    last_sync_count = models.PositiveIntegerField(default=0)
    last_error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.email

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['user', 'email'], name='knowledge_gmail_user_email_uniq'),
        ]


class KnowledgeItem(models.Model):
    EMAIL = 'email'
    DOCUMENT = 'document'
    NOTE = 'note'
    KIND_CHOICES = [(EMAIL, 'Mail'), (DOCUMENT, 'Document'), (NOTE, 'Note')]
    RECU = 'recu'
    ENVOYE = 'envoye'
    BROUILLON = 'brouillon'
    DIRECTION_CHOICES = [(RECU, 'Reçu'), (ENVOYE, 'Envoyé'), (BROUILLON, 'Brouillon')]
    WORKFLOW_CHOICES = [
        ('', 'Aucun workflow'),
        ('compta', 'Comptabilité'),
        ('compteur_tete', 'Compteur de tête'),
        ('exploitation', 'Exploitation'),
        ('planning', 'Planning'),
        ('reparation', 'Réparations'),
        ('rh', 'Ressources humaines'),
        ('partenariat', 'Partenariats'),
        ('strategie', 'Stratégie'),
    ]

    # Importance : 1 à 5 étoiles ; vide = pas encore évalué.
    IMPORTANCE_CHOICES = [
        (5, 'Très important'),
        (4, 'Important'),
        (3, 'Moyen'),
        (2, 'Moins important'),
        (1, 'Pas important'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    kind = models.CharField(max_length=20, choices=KIND_CHOICES, db_index=True)
    title = models.CharField(max_length=500)
    content = models.TextField(blank=True)
    sender_name = models.CharField(max_length=255, blank=True)
    sender_email = models.EmailField(blank=True)
    recipients = models.TextField(blank=True)
    source_date = models.DateTimeField(null=True, blank=True, db_index=True)
    source_ref = models.CharField(max_length=500, blank=True)
    gmail_message_id = models.CharField(max_length=255, unique=True, null=True, blank=True, db_index=True)
    gmail_thread_id = models.CharField(max_length=255, blank=True)
    gmail_account = models.EmailField(blank=True)
    imap_uid = models.CharField(max_length=100, blank=True)
    # Identifiant Gmail (X-GM-MSGID) : stable d'un dossier à l'autre, clé anti-doublon.
    gm_msgid = models.CharField(max_length=40, blank=True, db_index=True)
    gmail_labels = models.TextField(blank=True)
    direction = models.CharField(max_length=12, choices=DIRECTION_CHOICES, blank=True, db_index=True)
    original_file = models.FileField(upload_to='knowledge/%Y/%m/', null=True, blank=True)
    workflow = models.CharField(max_length=30, choices=WORKFLOW_CHOICES, blank=True, db_index=True)
    importance = models.PositiveSmallIntegerField(choices=IMPORTANCE_CHOICES, null=True, blank=True, db_index=True)
    tags = models.ManyToManyField(KnowledgeTag, blank=True, related_name='items')
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    correspondent = models.ForeignKey('employees.Employe', on_delete=models.SET_NULL, null=True, blank=True, related_name='knowledge_items')
    organisation = models.ForeignKey('organization.Organisation', on_delete=models.SET_NULL, null=True, blank=True, related_name='knowledge_items')
    ouvrage = models.ForeignKey('organization.Ouvrage', on_delete=models.SET_NULL, null=True, blank=True, related_name='knowledge_items')
    commune = models.ForeignKey('geography.Commune', on_delete=models.SET_NULL, null=True, blank=True, related_name='knowledge_items')
    region = models.ForeignKey('geography.Region', on_delete=models.SET_NULL, null=True, blank=True, related_name='knowledge_items')
    is_favorite = models.BooleanField(default=False)
    is_archived = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    search_vector = SearchVectorField(null=True, editable=False)

    class Meta:
        ordering = ['-source_date', '-created_at']
        indexes = [
            models.Index(fields=['kind', 'is_archived']),
            models.Index(fields=['workflow', 'source_date']),
            models.Index(fields=['sender_email']),
            GinIndex(fields=['search_vector'], name='knowledge_item_search_gin'),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['gmail_account', 'gm_msgid'], condition=~models.Q(gm_msgid=''),
                name='knowledge_item_gmail_msgid_uniq',
            ),
        ]
        verbose_name = 'Élément mémoire'
        verbose_name_plural = 'Éléments mémoire'

    def __str__(self):
        return self.title

    @property
    def display_date(self):
        return self.source_date or self.created_at

    @property
    def excerpt_count(self):
        return self.excerpts.count()


class ExpediteurImportant(models.Model):
    """Personne dont les mails reçoivent automatiquement une importance (par défaut « Très important »)."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    email = models.EmailField(unique=True)
    label = models.CharField(max_length=255, blank=True)
    employe = models.ForeignKey('employees.Employe', on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='expediteurs_importants')
    importance = models.PositiveSmallIntegerField(choices=KnowledgeItem.IMPORTANCE_CHOICES, default=5)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['label', 'email']
        verbose_name = 'Expéditeur important'
        verbose_name_plural = 'Expéditeurs importants'

    def save(self, *args, **kwargs):
        self.email = (self.email or '').strip().lower()
        super().save(*args, **kwargs)

    def __str__(self):
        return self.label or self.email


def attachment_upload_to(instance, filename):
    sha = instance.sha256 or 'sans-empreinte'
    return f'knowledge/pj/{sha[:2]}/{sha}/{filename}'


class KnowledgeAttachment(models.Model):
    EXTRACTION_CHOICES = [
        ('a_faire', 'À extraire'),
        ('ok', 'Texte extrait'),
        ('vide', 'Aucun texte (image, scan…)'),
        ('non_supporte', 'Format non lu'),
        ('erreur', 'Erreur de lecture'),
        ('trop_volumineux', 'Non stocké (trop volumineux)'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    item = models.ForeignKey(KnowledgeItem, on_delete=models.CASCADE, related_name='attachments')
    filename = models.CharField(max_length=255)
    content_type = models.CharField(max_length=120, blank=True)
    size = models.PositiveBigIntegerField(default=0)
    sha256 = models.CharField(max_length=64, blank=True, db_index=True)
    file = models.FileField(upload_to=attachment_upload_to, max_length=500, blank=True)
    extracted_text = models.TextField(blank=True)
    extraction_status = models.CharField(max_length=20, choices=EXTRACTION_CHOICES, default='a_faire', db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['filename']
        constraints = [
            models.UniqueConstraint(fields=['item', 'sha256', 'filename'], name='knowledge_attachment_item_file_uniq'),
        ]
        verbose_name = 'Pièce jointe mémoire'
        verbose_name_plural = 'Pièces jointes mémoire'

    def __str__(self):
        return self.filename

    @property
    def extension(self):
        return self.filename.rsplit('.', 1)[-1].lower() if '.' in self.filename else ''


class KnowledgeExcerpt(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    item = models.ForeignKey(KnowledgeItem, on_delete=models.CASCADE, related_name='excerpts')
    label = models.CharField(max_length=160, blank=True)
    text = models.TextField()
    topic = models.CharField(max_length=160, blank=True)
    workflow = models.CharField(max_length=30, choices=KnowledgeItem.WORKFLOW_CHOICES, blank=True)
    tags = models.ManyToManyField(KnowledgeTag, blank=True, related_name='excerpts')
    ouvrage = models.ForeignKey('organization.Ouvrage', on_delete=models.SET_NULL, null=True, blank=True, related_name='knowledge_excerpts')
    commune = models.ForeignKey('geography.Commune', on_delete=models.SET_NULL, null=True, blank=True, related_name='knowledge_excerpts')
    region = models.ForeignKey('geography.Region', on_delete=models.SET_NULL, null=True, blank=True, related_name='knowledge_excerpts')
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    search_vector = SearchVectorField(null=True, editable=False)

    class Meta:
        ordering = ['-created_at']
        indexes = [GinIndex(fields=['search_vector'], name='knowledge_excerpt_search_gin')]
        verbose_name = 'Extrait classé'
        verbose_name_plural = 'Extraits classés'

    def __str__(self):
        return self.label or self.text[:80]
