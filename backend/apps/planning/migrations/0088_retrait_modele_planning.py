"""Refonte du planning (lot 8, 2/2) : retrait des liens vers plannings et des modèles Planning /
PlanningEmploye.

- les colonnes planning_id de planningdetails, planning_pieces, bons_livraison, indemnites,
  pointages_gps et reparations sont supprimées (remplacées par activite_id ; contrôlé sur la copie :
  aucune ligne avec planning_id sans activite_id, et reparations.planning_id = id partout) ;
- Planning et PlanningEmploye ne sont retirés que de l'ÉTAT Django : les tables plannings,
  planning_employees et plannings_composants_* restent en base (archive figée, plus écrite) jusqu'au
  DROP final, sur accord explicite de l'utilisateur.
"""
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('planning', '0087_retrait_miroir_plannings'),
        ('billing', '0111_retrait_paiement_planning'),
        ('employees', '0091_retrait_recuperation_planning'),
        ('inspections', '0019_retrait_action_planning_genere'),
        ('messaging', '0009_retrait_relance_reparation_plannings'),
        ('core', '0021_widgets_interventions_activite'),
    ]

    operations = [
        migrations.RemoveField(model_name='planningdetail', name='planning'),
        migrations.RemoveField(model_name='planningpiece', name='planning'),
        migrations.RemoveField(model_name='pointagegps', name='planning'),
        migrations.RemoveField(model_name='indemnite', name='planning'),
        migrations.RemoveIndex(model_name='bonlivraison', name='bons_livrai_plannin_7499c2_idx'),
        migrations.RemoveField(model_name='bonlivraison', name='planning'),
        migrations.AddIndex(model_name='bonlivraison',
                            index=models.Index(fields=['activite'], name='bons_livrai_activit_c2e681_idx')),
        migrations.RemoveField(model_name='reparation', name='planning'),
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.DeleteModel(name='PlanningEmploye'),
                migrations.DeleteModel(name='Planning'),
            ],
            database_operations=[
                # plus aucune contrainte vers plannings depuis les autres tables (colonnes retirées) ;
                # les tables elles-mêmes sont gardées jusqu'au DROP final.
            ],
        ),
    ]
