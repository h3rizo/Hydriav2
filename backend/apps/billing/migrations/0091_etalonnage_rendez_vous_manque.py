import django.db.models.deletion
import uuid
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('billing', '0090_tarifvolumetrique_typeabonne'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='EtalonnageCompteur',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('local_uuid', models.UUIDField(blank=True, null=True, unique=True)),
                ('date_etalonnage', models.DateField()),
                ('index_mesure', models.DecimalField(decimal_places=2, max_digits=12, verbose_name='Index mesure au compteur')),
                ('volume_etalon', models.DecimalField(decimal_places=2, max_digits=12, verbose_name='Volume etalonne (m³)')),
                ('ecart', models.DecimalField(decimal_places=2, default=0, editable=False, help_text='Ecart signe = index mesure - volume etalonne (m³).', max_digits=12)),
                ('commentaire', models.TextField(blank=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('compteur', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='etalonnages', to='billing.compteurabonne')),
                ('created_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='etalonnages_compteurs_crees', to=settings.AUTH_USER_MODEL)),
                ('point_eau', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='etalonnages_compteurs', to='billing.pointeau')),
            ],
            options={
                'verbose_name': 'Etalonnage de compteur',
                'verbose_name_plural': 'Etalonnages de compteurs',
                'db_table': 'etalonnages_compteurs',
                'ordering': ['-date_etalonnage', '-created_at'],
            },
        ),
        migrations.AddIndex(
            model_name='etalonnagecompteur',
            index=models.Index(fields=['point_eau', 'date_etalonnage'], name='bill_etal_point_d_1d3a48_idx'),
        ),
        migrations.CreateModel(
            name='RendezVousManque',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('local_uuid', models.UUIDField(blank=True, null=True, unique=True)),
                ('date_passage', models.DateField()),
                ('motif', models.CharField(choices=[('absent', 'Abonne absent du domicile'), ('inaccessible', 'Acces au compteur impossible'), ('refus', 'Abonne indisponible ou refuse le releve'), ('autre', 'Autre explication')], max_length=20)),
                ('explication', models.TextField(blank=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('agent', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='rendez_vous_releve_manques', to='employees.employe')),
                ('created_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='rendez_vous_manques_saisis', to=settings.AUTH_USER_MODEL)),
                ('point_eau', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='rendez_vous_manques', to='billing.pointeau')),
            ],
            options={
                'verbose_name': 'Passage de releve manque',
                'verbose_name_plural': 'Passages de releve manques',
                'db_table': 'rendez_vous_manques_releves',
                'ordering': ['-date_passage', '-created_at'],
            },
        ),
        migrations.AddIndex(
            model_name='rendezvousmanque',
            index=models.Index(fields=['point_eau', 'date_passage'], name='bill_rdv_point__6c5ea9_idx'),
        ),
        migrations.AddIndex(
            model_name='rendezvousmanque',
            index=models.Index(fields=['agent', 'date_passage'], name='bill_rdv_agent__39f428_idx'),
        ),
    ]
