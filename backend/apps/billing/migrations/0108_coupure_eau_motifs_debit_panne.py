from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('billing', '0107_pilote_alertes'),
    ]

    operations = [
        migrations.AlterField(
            model_name='coupureeau',
            name='raison',
            field=models.CharField(blank=True, choices=[('non_paiement', 'Non paiement'), ('debit_source', 'Débit insuffisant de la source'), ('panne_technique', 'Panne technique à réparer'), ('travaux', 'Travaux'), ('maintenance', 'Maintenance'), ('saison', 'Fermeture saisonnière'), ('autre', 'Autre')], help_text='Raison de la coupure/remise', max_length=20, null=True, verbose_name='Raison'),
        ),
    ]
