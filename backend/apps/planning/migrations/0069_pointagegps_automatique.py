from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('planning', '0068_alter_planning_statut'),
    ]

    operations = [
        migrations.AddField(
            model_name='pointagegps',
            name='automatique',
            field=models.BooleanField(
                db_index=True, default=False,
                help_text="Pointage fait par la tâche de fond du téléphone (toutes les heures), sans action de l'employé"),
        ),
    ]
