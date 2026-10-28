import uuid

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('billing', '0086_fusion_bf_bp_branchement'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='PointageReleveLigne',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('numeroDiameX', models.CharField(max_length=50, verbose_name='Numéro DiameX (id_access)')),
                ('baseDiameX', models.CharField(max_length=50, verbose_name='Base DiameX (prog)')),
                ('montant', models.DecimalField(decimal_places=2, max_digits=12, verbose_name='Part de la facture réglée par cette écriture')),
                ('est_principale', models.BooleanField(default=False, help_text='Écriture recopiée dans Releve.numeroDiameX/baseDiameX')),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('created_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL)),
                ('releve', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='lignes_pointage', to='billing.releve', verbose_name='Relevé')),
            ],
            options={
                'db_table': 'pointage_releve_lignes',
                'indexes': [models.Index(fields=['numeroDiameX', 'baseDiameX'], name='pointage_re_numerodx_idx')],
                'unique_together': {('releve', 'numeroDiameX', 'baseDiameX')},
            },
        ),
    ]
