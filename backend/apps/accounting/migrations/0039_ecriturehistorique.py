import uuid

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('accounting', '0038_livraisonarticle'),
        ('organization', '0038_ouvrage_marque_non_fonctionnel'),
    ]

    operations = [
        migrations.CreateModel(
            name='EcritureHistorique',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('fichier_source', models.CharField(max_length=255, verbose_name='Fichier source')),
                ('ligne_source', models.IntegerField(verbose_name='Ligne dans le fichier')),
                ('exercice', models.IntegerField(db_index=True, verbose_name='Exercice')),
                ('numero_piece', models.IntegerField(blank=True, null=True, verbose_name='N° de pièce')),
                ('date_ecriture', models.DateField(db_index=True, verbose_name='Date')),
                ('compte', models.CharField(db_index=True, max_length=12, verbose_name='Compte')),
                ('nom_compte', models.CharField(blank=True, default='', max_length=255, verbose_name='Nom du compte')),
                ('famille', models.CharField(
                    choices=[('volume', "Vente d'eau au volume (7074xx)"),
                             ('bp', 'Installation BP (748201-748203)'),
                             ('autre', 'Autre')],
                    db_index=True, default='autre', max_length=10, verbose_name='Famille de recette')),
                ('site', models.CharField(blank=True, default='', max_length=20, verbose_name='Site')),
                ('libelle', models.CharField(blank=True, default='', max_length=500, verbose_name='Libellé')),
                ('reste_libelle', models.CharField(blank=True, default='', max_length=500, verbose_name='Reste libellé')),
                ('debit', models.DecimalField(decimal_places=2, default=0, max_digits=15, verbose_name='Débit')),
                ('credit', models.DecimalField(decimal_places=2, default=0, max_digits=15, verbose_name='Crédit')),
                ('client', models.CharField(blank=True, default='', max_length=255, verbose_name='Client (gestion)')),
                ('ancien_numero_ouvrage', models.IntegerField(blank=True, db_index=True, null=True)),
                ('ancien_numero_pdo', models.IntegerField(blank=True, null=True)),
                ('mois_facture', models.DateField(blank=True, db_index=True, null=True, verbose_name='Mois de facture')),
                ('annee_paiement_usagers', models.IntegerField(blank=True, null=True)),
                ('pointe', models.BooleanField(default=False, verbose_name='Pointé')),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('ouvrage', models.ForeignKey(
                    blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                    related_name='ecritures_historiques', to='organization.ouvrage',
                    verbose_name='Ouvrage Hydria')),
            ],
            options={
                'verbose_name': 'Écriture historique',
                'verbose_name_plural': 'Écritures historiques',
                'db_table': 'compta_historique',
                'ordering': ['date_ecriture', 'numero_piece', 'ligne_source'],
            },
        ),
        migrations.AddConstraint(
            model_name='ecriturehistorique',
            constraint=models.UniqueConstraint(
                fields=('fichier_source', 'ligne_source'), name='uniq_compta_historique_source'),
        ),
        migrations.AddIndex(
            model_name='ecriturehistorique',
            index=models.Index(fields=['famille', 'date_ecriture'], name='compta_hist_fam_date_idx'),
        ),
        migrations.AddIndex(
            model_name='ecriturehistorique',
            index=models.Index(fields=['famille', 'ouvrage'], name='compta_hist_fam_ouv_idx'),
        ),
    ]
