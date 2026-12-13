from django.test import SimpleTestCase

from apps.planning import services_fusion_activites as svc

VOCAB = [
    {'nom': 'Robinet', 'fold': 'robinet'},
    {'nom': 'Clapet anti-retour', 'fold': 'clapet anti-retour'},
    {'nom': 'Clapet', 'fold': 'clapet'},
    {'nom': 'Flotteur', 'fold': 'flotteur'},
]


def propre(tache):
    noms, spans = svc.detect_composants(tache, VOCAB)
    return noms, svc.strip_spans(tache, spans)


class FoldTests(SimpleTestCase):
    def test_same_length_and_accents(self):
        text = 'Réparation Été à côté'
        self.assertEqual(len(svc.fold(text)), len(text))
        self.assertEqual(svc.fold(text), 'reparation ete a cote')


class DetectComposantsTests(SimpleTestCase):
    def test_simple(self):
        self.assertEqual(propre('Remplacement robinet'), (['Robinet'], 'Remplacement'))

    def test_article_and_suffix_kept_out_of_name(self):
        self.assertEqual(propre('Remplacement du robinet'), (['Robinet'], 'Remplacement'))
        self.assertEqual(propre("Remplacement d'un robinet"), (['Robinet'], 'Remplacement'))

    def test_plural_and_case_and_accent(self):
        self.assertEqual(propre('REMPLACEMENT ROBINETS'), (['Robinet'], 'REMPLACEMENT'))
        self.assertEqual(propre('Réparation flotteur'), (['Flotteur'], 'Réparation'))

    def test_longest_match_wins(self):
        self.assertEqual(propre('Remplacement clapet anti-retour'), (['Clapet anti-retour'], 'Remplacement'))

    def test_several_components(self):
        noms, name = propre('Remplacement robinet et clapet')
        self.assertEqual(noms, ['Robinet', 'Clapet'])
        self.assertEqual(name, 'Remplacement')

    def test_no_partial_word_match(self):
        self.assertEqual(propre('Nettoyage des robinetteries'), ([], 'Nettoyage des robinetteries'))

    def test_nothing_detected(self):
        self.assertEqual(propre('Réparation fuite'), ([], 'Réparation fuite'))

    def test_label_only_component_leaves_empty_stem(self):
        self.assertEqual(propre('Robinet'), (['Robinet'], ''))

    def test_middle_component_keeps_rest(self):
        self.assertEqual(propre('Remplacement robinet BF'), (['Robinet'], 'Remplacement BF'))


class SplitComposantsTextTests(SimpleTestCase):
    def test_split_and_dedup(self):
        self.assertEqual(svc.split_composants_text('Robinet, robinet ; Clapet\nÉlément'), ['Robinet', 'Clapet', 'Élément'])
        self.assertEqual(svc.split_composants_text(''), [])
        self.assertEqual(svc.split_composants_text(['a', ' A ']), ['a'])


from django.test import TestCase
from django.utils import timezone

from apps.billing.models import PointEau, TypePointEau
from apps.core.models import RepairActivityPointTypePolicy
from apps.employees.models import FichePoste
from apps.inspections.models import ComposantTypePointEau
from apps.planning.models import FusionFichePosteLog, TypeActivite
from apps.planning.services_lecture import MODELES
from apps.planning.services_missions import creer_activite

# Refonte du planning (lot 5) : les activités sont créées dans une table métier (entretien).
TABLE = 'activites_entretien'


def recharger(obj):
    return MODELES[TABLE].objects.get(id=obj.id)


class FusionIntegrationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.type_rep = TypeActivite.objects.create(nomtype='Réparation')
        cls.type_bp = TypePointEau.objects.create(nom_type='Borne fontaine')
        cls.robinet = ComposantTypePointEau.objects.create(type_point_eau=cls.type_bp, nom_composant='Robinet')
        cls.pe = PointEau.objects.create(type_point_eau=cls.type_bp)
        mk = lambda t: FichePoste.objects.create(type_activites=cls.type_rep, tache=t, description='-',
                                                categorie_activite='entretien')
        cls.cible = mk('Remplacement')
        cls.dbl1 = mk('Remplacement robinet')
        cls.dbl2 = mk('Remplacement du clapet')
        jour = timezone.localdate()
        mka = lambda fiche, **kw: creer_activite(TABLE, jour_=jour, fiche=fiche, type_activite_id=cls.type_rep.id, **kw)
        cls.p_cible = mka(cls.cible)
        cls.p1 = mka(cls.dbl1, cible_point_eau_id=cls.pe.id)
        cls.p2 = mka(cls.dbl1)  # sans cible
        cls.p3 = mka(cls.dbl2, cible_point_eau_id=cls.pe.id)
        cls.policy = RepairActivityPointTypePolicy.objects.create(type_point_eau=cls.type_bp)
        cls.policy.allowed_activities.add(cls.dbl1)

    def payload(self, **extra):
        return {
            'target_id': str(self.cible.id),
            'source_ids': [str(self.dbl1.id), str(self.dbl2.id)],
            'composants': {str(self.dbl1.id): 'Robinet', str(self.dbl2.id): 'Clapet'},
            **extra,
        }

    def test_apercu_ne_modifie_rien(self):
        res = svc.apercu(self.payload())
        self.assertEqual(res['composants']['sans_cible'], 1)
        self.assertEqual([m['composant'] for m in res['composants']['manquants']], ['Clapet'])
        self.assertEqual(recharger(self.p1).fiche_poste_id, self.dbl1.id)
        self.assertEqual(FusionFichePosteLog.objects.count(), 0)

    def test_composant_manquant_bloque_sans_confirmation(self):
        with self.assertRaises(svc.FusionError):
            svc.appliquer(self.payload(), None)
        self.assertEqual(recharger(self.p1).fiche_poste_id, self.dbl1.id)  # rien n'a bougé

    def test_appliquer_puis_annuler(self):
        res = svc.appliquer(self.payload(creer_composants_manquants=True), None)
        self.assertEqual(res['resume']['plannings'], 3)

        for p in (self.p1, self.p2, self.p3):
            self.assertEqual(recharger(p).fiche_poste_id, self.cible.id)
        self.assertEqual([c.nom_composant for c in recharger(self.p1).composants_point_eau.all()], ['Robinet'])
        self.assertEqual([c.nom_composant for c in recharger(self.p3).composants_point_eau.all()], ['Clapet'])
        self.assertEqual(recharger(self.p2).composants_point_eau.count(), 0)  # pas de cible -> pas de composant
        clapet = ComposantTypePointEau.objects.get(nom_composant='Clapet')
        self.assertFalse(clapet.est_obligatoire)

        self.dbl1.refresh_from_db()
        self.assertIsNone(self.dbl1.type_activites_id)
        self.assertTrue(self.dbl1.tache.startswith('[Fusionnée] '))
        self.assertEqual(list(self.policy.allowed_activities.all()), [self.cible])

        svc.annuler(res['log_id'], None)
        for p, fiche in ((self.p1, self.dbl1), (self.p2, self.dbl1), (self.p3, self.dbl2)):
            p = recharger(p)
            self.assertEqual(p.fiche_poste_id, fiche.id)
            self.assertEqual(p.composants_point_eau.count(), 0)
        self.dbl1.refresh_from_db()
        self.assertEqual((self.dbl1.tache, self.dbl1.type_activites_id), ('Remplacement robinet', self.type_rep.id))
        self.assertFalse(ComposantTypePointEau.objects.filter(nom_composant='Clapet').exists())
        self.assertEqual(list(self.policy.allowed_activities.all()), [self.dbl1])
        with self.assertRaises(svc.FusionError):
            svc.annuler(res['log_id'], None)

    def test_deduit_la_cible_du_materiel_saisi(self):
        from apps.planning.models import Designation, PlanningDetail
        from apps.organization.models import Ouvrage, TypeOuvrage
        ouvrage = Ouvrage.objects.create(nom_ouvrage='Ouvrage test', type_ouvrage=TypeOuvrage.objects.create(nom_type_ouvrage='AEPG'))
        PointEau.objects.filter(id=self.pe.id).update(ouvrage=ouvrage)
        MODELES[TABLE].objects.filter(id=self.p2.id).update(ouvrage=ouvrage)
        self.pe.refresh_from_db()
        des = Designation.objects.create(nom='Robinet 1/2', prix_unitaire=1000)
        from apps.planning.services_lecture import liens_activite
        PlanningDetail.objects.create(**liens_activite(self.p2), designation=des, quantity=1, pu=1000, montant=1000, point_eau=self.pe)
        res = svc.appliquer({'target_id': str(self.cible.id), 'source_ids': [str(self.dbl1.id)],
                             'composants': {str(self.dbl1.id): 'Robinet'}}, None)
        p2 = recharger(self.p2)
        self.assertEqual(p2.cible_point_eau_id, self.pe.id)
        self.assertEqual(p2.composants_point_eau.count(), 1)
        svc.annuler(res['log_id'], None)
        self.assertIsNone(recharger(self.p2).cible_point_eau_id)

    def test_changement_de_type_exige_confirmation(self):
        autre = TypeActivite.objects.create(nomtype='Réhabilitation')
        src = FichePoste.objects.create(type_activites=autre, tache='Remplacement robinet BF', description='-')
        with self.assertRaises(svc.FusionError):
            svc.appliquer({'target_id': str(self.cible.id), 'source_ids': [str(src.id)]}, None)

    def test_fusion_deplace_dans_la_table_de_la_cible(self):
        # Décision de l'utilisateur (2026-12-13) : les activités suivent la catégorie de la fiche cible.
        from apps.planning.models_activites import ActiviteRegistre
        FichePoste.objects.filter(id=self.cible.id).update(categorie_activite='rehabilitation')
        self.cible.refresh_from_db()
        res = svc.appliquer(self.payload(creer_composants_manquants=True), None)
        self.assertEqual(res['resume']['deplacees'], 3)
        tables = dict(ActiviteRegistre.objects.filter(id__in=[self.p1.id, self.p2.id, self.p3.id])
                      .values_list('id', 'activite_table'))
        self.assertEqual(set(tables.values()), {'activites_rehabilitation'})
        self.assertEqual(MODELES['activites_rehabilitation'].objects.get(id=self.p1.id).fiche_poste_id, self.cible.id)
        svc.annuler(res['log_id'], None)
        tables = dict(ActiviteRegistre.objects.filter(id__in=[self.p1.id, self.p2.id, self.p3.id])
                      .values_list('id', 'activite_table'))
        self.assertEqual(set(tables.values()), {TABLE})
        self.assertEqual(recharger(self.p1).fiche_poste_id, self.dbl1.id)
        self.assertEqual(recharger(self.p1).composants_point_eau.count(), 0)
