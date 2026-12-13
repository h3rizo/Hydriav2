"""Refonte du planning (lot 8) : les relances portent sur l'activité seule (retrait de reparation_id -> plannings)."""
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('messaging', '0008_relancereparations_activite'),
        ('planning', '0087_retrait_miroir_plannings'),
    ]

    operations = [
        migrations.RemoveConstraint(model_name='relancereparations', name='uniq_relance_reparation_employe_type_batch_hors_test'),
        migrations.RemoveIndex(model_name='relancereparations', name='messaging_r_reparat_dca9bc_idx'),
        migrations.RemoveField(model_name='relancereparations', name='reparation'),
        migrations.AddIndex(model_name='relancereparations',
                            index=models.Index(fields=['activite', 'employe'], name='messaging_r_activit_a61979_idx')),
        migrations.AddConstraint(
            model_name='relancereparations',
            constraint=models.UniqueConstraint(condition=models.Q(('est_test', False)),
                                               fields=('activite', 'employe', 'type_destinataire', 'batch_id'),
                                               name='uniq_relance_reparation_employe_type_batch_hors_test'),
        ),
    ]
