import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    """Refonte du planning (D14) : une activité hors ouvrage du planning peut être rattachée à une
    activité du module « Suivi des activités hors ouvrage ». Colonne facultative.
    """

    dependencies = [
        ('organization', '0051_activites_periodiques'),
        ('planning', '0076_activite_registre_liens'),
    ]

    operations = [
        migrations.AddField(
            model_name='horsouvrage',
            name='activite_suivie',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                                    related_name='activites_planning', to='organization.activitesuivie',
                                    verbose_name='Activité suivie (hors ouvrage)'),
        ),
    ]
