# Generated manually for the Hydria memory archive.
import uuid
from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    initial = True
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ('employees', '0001_initial'),
        ('organization', '0001_initial'),
        ('geography', '0001_initial'),
    ]
    operations = [
        migrations.CreateModel(
            name='KnowledgeTag',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('name', models.CharField(max_length=80, unique=True)),
                ('color', models.CharField(default='#0f766e', max_length=7)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
            ],
            options={'ordering': ['name'], 'verbose_name': 'Mot-clé mémoire', 'verbose_name_plural': 'Mots-clés mémoire'},
        ),
        migrations.CreateModel(
            name='KnowledgeItem',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('kind', models.CharField(choices=[('email', 'Mail'), ('document', 'Document'), ('note', 'Note')], db_index=True, max_length=20)),
                ('title', models.CharField(max_length=500)), ('content', models.TextField(blank=True)),
                ('sender_name', models.CharField(blank=True, max_length=255)), ('sender_email', models.EmailField(blank=True, max_length=254)),
                ('recipients', models.TextField(blank=True)), ('source_date', models.DateTimeField(blank=True, db_index=True, null=True)),
                ('source_ref', models.CharField(blank=True, max_length=500)), ('original_file', models.FileField(blank=True, null=True, upload_to='knowledge/%Y/%m/')),
                ('workflow', models.CharField(blank=True, choices=[('', 'Aucun workflow'), ('compta', 'Comptabilité'), ('exploitation', 'Exploitation'), ('planning', 'Planning'), ('reparation', 'Réparations'), ('rh', 'Ressources humaines'), ('partenariat', 'Partenariats'), ('strategie', 'Stratégie')], db_index=True, max_length=30)),
                ('is_favorite', models.BooleanField(default=False)), ('is_archived', models.BooleanField(default=False)),
                ('created_at', models.DateTimeField(auto_now_add=True)), ('updated_at', models.DateTimeField(auto_now=True)),
                ('commune', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='knowledge_items', to='geography.commune')),
                ('correspondent', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='knowledge_items', to='employees.employe')),
                ('created_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, to=settings.AUTH_USER_MODEL)),
                ('organisation', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='knowledge_items', to='organization.organisation')),
                ('ouvrage', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='knowledge_items', to='organization.ouvrage')),
                ('region', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='knowledge_items', to='geography.region')),
                ('tags', models.ManyToManyField(blank=True, related_name='items', to='knowledge.knowledgetag')),
            ],
            options={'ordering': ['-source_date', '-created_at'], 'verbose_name': 'Élément mémoire', 'verbose_name_plural': 'Éléments mémoire'},
        ),
        migrations.CreateModel(
            name='KnowledgeExcerpt',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)), ('label', models.CharField(blank=True, max_length=160)), ('text', models.TextField()), ('topic', models.CharField(blank=True, max_length=160)),
                ('workflow', models.CharField(blank=True, choices=[('', 'Aucun workflow'), ('compta', 'Comptabilité'), ('exploitation', 'Exploitation'), ('planning', 'Planning'), ('reparation', 'Réparations'), ('rh', 'Ressources humaines'), ('partenariat', 'Partenariats'), ('strategie', 'Stratégie')], max_length=30)), ('created_at', models.DateTimeField(auto_now_add=True)),
                ('commune', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='knowledge_excerpts', to='geography.commune')), ('created_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, to=settings.AUTH_USER_MODEL)), ('item', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='excerpts', to='knowledge.knowledgeitem')), ('ouvrage', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='knowledge_excerpts', to='organization.ouvrage')), ('region', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='knowledge_excerpts', to='geography.region')), ('tags', models.ManyToManyField(blank=True, related_name='excerpts', to='knowledge.knowledgetag')),
            ],
            options={'ordering': ['-created_at'], 'verbose_name': 'Extrait classé', 'verbose_name_plural': 'Extraits classés'},
        ),
        migrations.AddIndex(model_name='knowledgeitem', index=models.Index(fields=['kind', 'is_archived'], name='knowledge_k_kind_d1cc7f_idx')),
        migrations.AddIndex(model_name='knowledgeitem', index=models.Index(fields=['workflow', 'source_date'], name='knowledge_k_workflo_086b3b_idx')),
        migrations.AddIndex(model_name='knowledgeitem', index=models.Index(fields=['sender_email'], name='knowledge_k_sender__22a2a1_idx')),
    ]
