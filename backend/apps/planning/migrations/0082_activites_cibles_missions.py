# Refonte du planning, phase 7a : cible, composants, mission et phase sur toutes les activités de travail
# (aucune perte quand l'aiguillage écrit une activité). Écrite à partir de makemigrations, sans les écarts anciens.

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('billing', '0109_paiementforfaitaire_activite'),
        ('infrastructure', '0030_equipement_types_cloture_essai'),
        ('inspections', '0018_actioncorrective_activite_generee'),
        ('planning', '0081_fiche_stock_bon_livraison_auto'),
    ]

    operations = [
        migrations.AddField(
            model_name='chantieractivite',
            name='activite_parente',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='missions_%(class)s', to='planning.activiteregistre', verbose_name='Première mission'),
        ),
        migrations.AddField(
            model_name='chantieractivite',
            name='phase',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='activites_%(class)s', to='planning.phaseactivite', verbose_name='Phase réalisée'),
        ),
        migrations.AddField(
            model_name='entretienouvrage',
            name='activite_parente',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='missions_%(class)s', to='planning.activiteregistre', verbose_name='Première mission'),
        ),
        migrations.AddField(
            model_name='entretienouvrage',
            name='phase',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='activites_%(class)s', to='planning.phaseactivite', verbose_name='Phase réalisée'),
        ),
        migrations.AddField(
            model_name='horsouvrage',
            name='activite_parente',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='missions_%(class)s', to='planning.activiteregistre', verbose_name='Première mission'),
        ),
        migrations.AddField(
            model_name='horsouvrage',
            name='cible_equipement',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='activites_%(class)s', to='infrastructure.equipementconstitutif', verbose_name='Équipement ciblé'),
        ),
        migrations.AddField(
            model_name='horsouvrage',
            name='cible_point_eau',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='activites_%(class)s', to='billing.pointeau', verbose_name="Point d'eau ciblé"),
        ),
        migrations.AddField(
            model_name='horsouvrage',
            name='composants_equipement',
            field=models.ManyToManyField(blank=True, related_name='activites_%(class)s', to='inspections.composanttypeequipement', verbose_name="Composants d'équipement concernés"),
        ),
        migrations.AddField(
            model_name='horsouvrage',
            name='composants_point_eau',
            field=models.ManyToManyField(blank=True, related_name='activites_%(class)s', to='inspections.composanttypepointeau', verbose_name="Composants de point d'eau concernés"),
        ),
        migrations.AddField(
            model_name='horsouvrage',
            name='phase',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='activites_%(class)s', to='planning.phaseactivite', verbose_name='Phase réalisée'),
        ),
        migrations.AddField(
            model_name='recouvrement',
            name='activite_parente',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='missions_%(class)s', to='planning.activiteregistre', verbose_name='Première mission'),
        ),
        migrations.AddField(
            model_name='recouvrement',
            name='cible_equipement',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='activites_%(class)s', to='infrastructure.equipementconstitutif', verbose_name='Équipement ciblé'),
        ),
        migrations.AddField(
            model_name='recouvrement',
            name='cible_point_eau',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='activites_%(class)s', to='billing.pointeau', verbose_name="Point d'eau ciblé"),
        ),
        migrations.AddField(
            model_name='recouvrement',
            name='composants_equipement',
            field=models.ManyToManyField(blank=True, related_name='activites_%(class)s', to='inspections.composanttypeequipement', verbose_name="Composants d'équipement concernés"),
        ),
        migrations.AddField(
            model_name='recouvrement',
            name='composants_point_eau',
            field=models.ManyToManyField(blank=True, related_name='activites_%(class)s', to='inspections.composanttypepointeau', verbose_name="Composants de point d'eau concernés"),
        ),
        migrations.AddField(
            model_name='recouvrement',
            name='phase',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='activites_%(class)s', to='planning.phaseactivite', verbose_name='Phase réalisée'),
        ),
        migrations.AddField(
            model_name='rehabilitation',
            name='activite_parente',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='missions_%(class)s', to='planning.activiteregistre', verbose_name='Première mission'),
        ),
        migrations.AddField(
            model_name='rehabilitation',
            name='phase',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='activites_%(class)s', to='planning.phaseactivite', verbose_name='Phase réalisée'),
        ),
        migrations.AddField(
            model_name='suiviouvrage',
            name='activite_parente',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='missions_%(class)s', to='planning.activiteregistre', verbose_name='Première mission'),
        ),
        migrations.AddField(
            model_name='suiviouvrage',
            name='cible_equipement',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='activites_%(class)s', to='infrastructure.equipementconstitutif', verbose_name='Équipement ciblé'),
        ),
        migrations.AddField(
            model_name='suiviouvrage',
            name='cible_point_eau',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='activites_%(class)s', to='billing.pointeau', verbose_name="Point d'eau ciblé"),
        ),
        migrations.AddField(
            model_name='suiviouvrage',
            name='composants_equipement',
            field=models.ManyToManyField(blank=True, related_name='activites_%(class)s', to='inspections.composanttypeequipement', verbose_name="Composants d'équipement concernés"),
        ),
        migrations.AddField(
            model_name='suiviouvrage',
            name='composants_point_eau',
            field=models.ManyToManyField(blank=True, related_name='activites_%(class)s', to='inspections.composanttypepointeau', verbose_name="Composants de point d'eau concernés"),
        ),
        migrations.AddField(
            model_name='suiviouvrage',
            name='phase',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='activites_%(class)s', to='planning.phaseactivite', verbose_name='Phase réalisée'),
        ),
    ]
