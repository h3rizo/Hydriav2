"""Volume physique d'un releve : ancien workflow de changement de compteur."""
from django.test import SimpleTestCase

from apps.billing.models import Releve


def releve(ancien, nouvel, non_facture=0.0, conso=None):
    return Releve(ancienindex=ancien, nouvelindex=nouvel, volume_non_facture=non_facture,
                  consommation=(nouvel - ancien) if conso is None else conso)


class VolumePhysiqueTests(SimpleTestCase):
    def test_cas_normal(self):
        self.assertAlmostEqual(releve(100, 112.5).volume_physique, 12.5)

    def test_non_facture_positif_ne_change_pas_le_volume_physique(self):
        self.assertAlmostEqual(releve(100, 112.5, non_facture=2.0).volume_physique, 12.5)

    def test_changement_de_compteur_ancien_workflow(self):  # PE 38 avril 2024 en production
        r = releve(1570.0, 0.29, non_facture=-1616.9402548, conso=0.0)
        self.assertAlmostEqual(r.volume_physique, 47.23, places=1)

    def test_index_en_baisse_sans_correction_est_inconnu(self):  # PE 93 avril 2026
        self.assertEqual(releve(1801.75, 0.56).volume_physique, 0)
