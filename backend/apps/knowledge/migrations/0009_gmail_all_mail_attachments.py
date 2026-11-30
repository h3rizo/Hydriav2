import uuid

import django.db.models.deletion
from django.db import migrations, models
from django.db.models import F, Q
from django.db.models.functions import Lower

import apps.knowledge.models


def fill_direction(apps, schema_editor):
    """Les mails déjà importés venaient de la boîte de réception : reçus, sauf ceux écrits par le compte lui-même."""
    Item = apps.get_model('knowledge', 'KnowledgeItem')
    emails = Item.objects.filter(kind='email', direction='')
    own = emails.exclude(gmail_account='').annotate(s=Lower('sender_email'), a=Lower('gmail_account')).filter(s=F('a'))
    Item.objects.filter(pk__in=own.values('pk')).update(direction='envoye')
    Item.objects.filter(kind='email', direction='').update(direction='recu')


class Migration(migrations.Migration):

    dependencies = [
        ('knowledge', '0008_add_compteur_tete_workflow'),
    ]

    operations = [
        migrations.AddField(
            model_name='gmailconnection',
            name='all_mail_last_uid',
            field=models.PositiveBigIntegerField(default=0),
        ),
        migrations.AddField(
            model_name='gmailconnection',
            name='all_mail_uidvalidity',
            field=models.PositiveBigIntegerField(default=0),
        ),
        migrations.AddField(
            model_name='knowledgeitem',
            name='gm_msgid',
            field=models.CharField(blank=True, db_index=True, max_length=40),
        ),
        migrations.AddField(
            model_name='knowledgeitem',
            name='gmail_labels',
            field=models.TextField(blank=True),
        ),
        migrations.AddField(
            model_name='knowledgeitem',
            name='direction',
            field=models.CharField(blank=True, choices=[('recu', 'Reçu'), ('envoye', 'Envoyé'), ('brouillon', 'Brouillon')], db_index=True, max_length=12),
        ),
        migrations.AddConstraint(
            model_name='knowledgeitem',
            constraint=models.UniqueConstraint(condition=~Q(gm_msgid=''), fields=('gmail_account', 'gm_msgid'), name='knowledge_item_gmail_msgid_uniq'),
        ),
        migrations.CreateModel(
            name='KnowledgeAttachment',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('filename', models.CharField(max_length=255)),
                ('content_type', models.CharField(blank=True, max_length=120)),
                ('size', models.PositiveBigIntegerField(default=0)),
                ('sha256', models.CharField(blank=True, db_index=True, max_length=64)),
                ('file', models.FileField(blank=True, max_length=500, upload_to=apps.knowledge.models.attachment_upload_to)),
                ('extracted_text', models.TextField(blank=True)),
                ('extraction_status', models.CharField(choices=[('a_faire', 'À extraire'), ('ok', 'Texte extrait'), ('vide', 'Aucun texte (image, scan…)'), ('non_supporte', 'Format non lu'), ('erreur', 'Erreur de lecture'), ('trop_volumineux', 'Non stocké (trop volumineux)')], db_index=True, default='a_faire', max_length=20)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('item', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='attachments', to='knowledge.knowledgeitem')),
            ],
            options={
                'verbose_name': 'Pièce jointe mémoire',
                'verbose_name_plural': 'Pièces jointes mémoire',
                'ordering': ['filename'],
                'constraints': [models.UniqueConstraint(fields=('item', 'sha256', 'filename'), name='knowledge_attachment_item_file_uniq')],
            },
        ),
        migrations.RunPython(fill_direction, migrations.RunPython.noop),
    ]
