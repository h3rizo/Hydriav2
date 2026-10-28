import uuid

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('billing', '0094_modepaiementreleve'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='ExplicationBPNonPaye',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('motif', models.CharField(choices=[('gratuit', 'Installé gratuitement'), ('paye_avant_2025', 'Payé avant 2025'), ('autre', 'Autre raison')], max_length=20)),
                ('commentaire', models.TextField(blank=True, default='')),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('created_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL)),
                ('point_eau', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name='explication_bp_non_paye', to='billing.pointeau')),
            ],
            options={
                'verbose_name': 'Explication BP installé non payé',
                'verbose_name_plural': 'Explications BP installés non payés',
                'db_table': 'bp_explications_non_paye',
            },
        ),
    ]
