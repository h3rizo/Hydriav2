import uuid

import django.db.models.deletion
from django.db import migrations, models
from django.utils import timezone


def creer_concours_initial(apps, schema_editor):
    """Les points deja gagnes forment le « Concours 1 » (ouvert) : rien n'est perdu."""
    Concours = apps.get_model('planning', 'ConcoursTerrain')
    Contribution = apps.get_model('planning', 'TerrainContribution')
    concours = Concours.objects.create(nom='Concours 1')
    premiere = Contribution.objects.order_by('created_at').values_list('created_at', flat=True).first()
    Concours.objects.filter(pk=concours.pk).update(debut=premiere or timezone.now())
    Contribution.objects.filter(concours__isnull=True).update(concours=concours)


class Migration(migrations.Migration):

    dependencies = [
        ('employees', '0086_contrat_quotite_temps_travail'),
        ('planning', '0070_terrain_contributions_zones'),
    ]

    operations = [
        migrations.CreateModel(
            name='ConcoursTerrain',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('nom', models.CharField(max_length=120)),
                ('debut', models.DateTimeField(auto_now_add=True)),
                ('fin', models.DateTimeField(blank=True, null=True)),
                ('cloture_par', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to='employees.employe')),
            ],
            options={'db_table': 'terrain_concours', 'ordering': ['-debut']},
        ),
        migrations.CreateModel(
            name='ConcoursResultat',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('nom', models.CharField(max_length=120)),
                ('rang', models.PositiveIntegerField()),
                ('points', models.IntegerField()),
                ('points_max', models.PositiveIntegerField()),
                ('taux', models.PositiveIntegerField(help_text='Taux lisse en %, sans decimale')),
                ('score', models.PositiveIntegerField()),
                ('concours', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='resultats', to='planning.concoursterrain')),
                ('employe', models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to='employees.employe')),
            ],
            options={'db_table': 'terrain_concours_resultats', 'ordering': ['concours', 'rang']},
        ),
        migrations.AddField(
            model_name='terraincontribution',
            name='concours',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='contributions', to='planning.concoursterrain'),
        ),
        migrations.RunPython(creer_concours_initial, migrations.RunPython.noop),
    ]
