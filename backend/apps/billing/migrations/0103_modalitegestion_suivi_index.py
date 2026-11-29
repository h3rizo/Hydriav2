from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('billing', '0102_pointeau_est_forfaitaire'),
    ]

    operations = [
        migrations.AddField(
            model_name='modalitegestion',
            name='suivi_index',
            field=models.BooleanField(default=False, help_text="Ouvrage sans paiement au volume dont on relève quand même les index : visible dans les relevés et les analyses de consommation, sans facture au volume.", verbose_name="Relevés d'index (suivi de consommation)"),
        ),
    ]
