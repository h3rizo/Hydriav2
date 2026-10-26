from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('accounting', '0039_ecriturehistorique'),
    ]

    operations = [
        migrations.AddField(
            model_name='ecriturehistorique',
            name='modifie_le',
            field=models.DateTimeField(blank=True, null=True, verbose_name='Modifié le'),
        ),
        migrations.AddField(
            model_name='ecriturehistorique',
            name='modifie_par',
            field=models.CharField(blank=True, default='', max_length=150, verbose_name='Modifié par'),
        ),
        migrations.AddField(
            model_name='ecriturehistorique',
            name='valeurs_origine',
            field=models.JSONField(
                blank=True, null=True, verbose_name="Valeurs d'origine",
                help_text="Libellé, N° ouvrage, N° pdo et ouvrage tels qu'importés (posé à la première correction).",
            ),
        ),
    ]
