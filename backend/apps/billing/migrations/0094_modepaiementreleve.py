import uuid

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('employees', '0001_initial'),
        ('billing', '0093_etalonnage_compteur_facultatif'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='ModePaiementReleve',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('local_uuid', models.UUIDField(blank=True, null=True, unique=True)),
                ('mode', models.CharField(choices=[('mvola', 'MVola'), ('bureau', 'Au bureau'), ('abonne', "Chez l'abonné")], max_length=10)),
                ('passages_rates', models.PositiveSmallIntegerField(default=0)),
                ('date_paiement', models.DateField()),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('agent', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='modes_paiement_releves', to='employees.employe')),
                ('created_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='modes_paiement_releves_saisis', to=settings.AUTH_USER_MODEL)),
                ('releve', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name='mode_paiement_terrain', to='billing.releve')),
            ],
            options={
                'verbose_name': 'Mode de paiement de relevé',
                'verbose_name_plural': 'Modes de paiement de relevés',
                'db_table': 'modes_paiement_releves',
                'ordering': ['-date_paiement', '-created_at'],
            },
        ),
    ]
