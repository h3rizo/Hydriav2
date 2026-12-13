from django.db import migrations, models


def niveau_0_vers_non_classe(apps, schema_editor):
    Compte = apps.get_model('organization', 'Compte')
    Compte.objects.using(schema_editor.connection.alias).filter(
        niveau_depense=0
    ).update(niveau_depense=None)


class Migration(migrations.Migration):

    dependencies = [
        ('organization', '0047_plaintes_interventions_rehabilitation'),
    ]

    operations = [
        migrations.RunPython(niveau_0_vers_non_classe, migrations.RunPython.noop),
        migrations.AlterField(
            model_name='compte',
            name='niveau_depense',
            field=models.PositiveSmallIntegerField(
                blank=True,
                choices=[
                    (1, 'Niveau 1 : Coeur du metier de la maintenance'),
                    (2, 'Niveau 2 : Supervision'),
                    (3, 'Niveau 3 : Developpement'),
                ],
                null=True,
                verbose_name='Niveau de dépenses',
            ),
        ),
    ]
