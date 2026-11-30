from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('recrutement', '0014_remove_candidatpreconfigure_note_age_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='posterecrutement',
            name='duree_test',
            field=models.PositiveIntegerField(
                default=30,
                help_text='Appliquée aux nouvelles sessions de test de ce poste.',
                verbose_name='Durée du test (minutes)',
            ),
        ),
        migrations.AddField(
            model_name='reponsecandidat',
            name='corrige_manuellement',
            field=models.BooleanField(default=False, verbose_name='Note corrigée manuellement'),
        ),
        migrations.AddField(
            model_name='reponsecandidat',
            name='points_auto',
            field=models.IntegerField(blank=True, null=True, verbose_name='Points calculés automatiquement'),
        ),
        migrations.AddField(
            model_name='reponsecandidat',
            name='commentaire_correction',
            field=models.TextField(blank=True, default='', verbose_name='Commentaire de correction'),
        ),
    ]
