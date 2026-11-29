from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    """Liaison automatique ecriture DiameX -> facture par le libelle (IDXls entre parentheses)."""

    dependencies = [
        ('accounting', '0042_ddf_validation_directeur'),
    ]

    operations = [
        migrations.CreateModel(
            name='LiaisonLibelleDiameX',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('statut', models.CharField(
                    choices=[('liee', 'Liee'), ('incoherence', 'Incoherence'), ('resolue', 'Resolue')],
                    db_index=True, max_length=15)),
                ('motif', models.CharField(blank=True, default='', max_length=40)),
                ('detail', models.TextField(blank=True, default='')),
                ('cible_type', models.CharField(blank=True, default='', max_length=15)),
                ('cible_id', models.UUIDField(blank=True, null=True)),
                ('cree_le', models.DateTimeField(auto_now_add=True)),
                ('mis_a_jour_le', models.DateTimeField(auto_now=True)),
                ('ecriture', models.OneToOneField(
                    on_delete=django.db.models.deletion.CASCADE, related_name='liaison_libelle',
                    to='accounting.basediamex')),
            ],
            options={
                'verbose_name': 'Liaison libelle DiameX',
                'verbose_name_plural': 'Liaisons libelle DiameX',
                'db_table': 'accounting_liaison_libelle_diamex',
            },
        ),
    ]
