"""Tests du moteur de saisie guidee (composition + resolution)."""
import json
from types import SimpleNamespace
from unittest.mock import patch

from django.test import RequestFactory, TestCase

from apps.accounting import views_regles_saisie as regles_views
from apps.accounting.models_regles_saisie import RegleSaisieCompte
from apps.accounting.regles_saisie.engine import (
    composer_ecriture, regle_fournisseur_dynamique, resoudre_regle,
)
from apps.accounting.regles_saisie.schema import valider_config
from apps.accounting.regles_saisie.seed_data import REGLES


# --- resolver factice : evite les fixtures DB pour les tests de composition ---
_FOURNS = {
    "F_NIF": SimpleNamespace(idxls=58, nom_fournisseur="QUINCAILLERIE SOA",
                             numero_nif="1234567890", nif_ou_isi="NIF"),
    "F_ISI": SimpleNamespace(idxls=99, nom_fournisseur="Ets DUPONT",
                             numero_nif="", nif_ou_isi="ISI"),
    "F_TOTAL": SimpleNamespace(idxls=312, nom_fournisseur="TOTAL",
                               numero_nif="9999999999", nif_ou_isi="NIF"),
}
_OUVRAGES = {"O1": SimpleNamespace(nom_ouvrage="Ambanja BP")}
_POSTE = SimpleNamespace(prefixe="RESP")
_EMPLOYES = {"E1": SimpleNamespace(nom_complet="Jean DUPONT", nom="DUPONT",
                                   surnom="JDUP", poste_id=1, poste=_POSTE)}
_VEHICULES = {"V1": SimpleNamespace(immatriculation="1234 TAA", type_vehicule="voiture")}


def _resolver(kind, pk):
    return {"fournisseur": _FOURNS, "ouvrage": _OUVRAGES,
            "employe": _EMPLOYES, "vehicule": _VEHICULES}.get(kind, {}).get(pk)


def _regle(compte_cible):
    r = next(x for x in REGLES if x["compte_cible"] == compte_cible)
    return RegleSaisieCompte(compte_cible=r["compte_cible"], est_prefixe=r["est_prefixe"],
                             mode=r["mode"], sens=r["sens"], libelle=r["libelle"], config=r["config"])


def _regle_dynamique(compte_cible):
    compte = SimpleNamespace(compte=compte_cible, organisation_id="org-test")
    return regle_fournisseur_dynamique(compte)


class ConfigSeedTest(TestCase):
    def test_toutes_les_configs_valides(self):
        for r in REGLES:
            self.assertEqual(valider_config(r["config"]), [], f"config {r['compte_cible']}")

    def test_pas_de_doublon_compte(self):
        codes = [r["compte_cible"] for r in REGLES]
        self.assertEqual(len(codes), len(set(codes)))


class CompositionFournisseurTest(TestCase):
    def test_601011_ouvrage_sans_prestation(self):
        out = composer_ecriture(_regle("601011"), {
            "fournisseur": "F_NIF", "prestation": False, "libelle": "Ciment",
            "unite": "Sac", "pu": "45000", "cible": "ouvrage", "ouvrage": "O1", "reste": "",
        }, resolver=_resolver)
        self.assertEqual(out.description, "NIF_QUINCAILLERIE SOA_Ciment_Sac_45000 Ambanja BP")
        self.assertEqual(out.fournisseur, "58")
        self.assertEqual(out.sens, "out")
        self.assertEqual(out.warnings, [])

    def test_601011_prestation_isi(self):
        out = composer_ecriture(_regle("601011"), {
            "fournisseur": "F_ISI", "prestation": True, "libelle": "Pose",
            "unite": "Forfait", "pu": "120000", "cible": "magasin", "magasin": "Central", "reste": "urgence",
        }, resolver=_resolver)
        self.assertEqual(out.description, "ISI PREST_Ets DUPONT_Pose_Forfait_120000_urgence Central")
        self.assertEqual(out.fournisseur, "99")

    def test_601011_ouvrage_en_fin_apres_reste(self):
        out = composer_ecriture(_regle("601011"), {
            "fournisseur": "F_NIF", "prestation": False, "libelle": "Ciment",
            "unite": "Sac", "pu": "45000", "cible": "ouvrage", "ouvrage": "O1", "reste": "lot 2",
        }, resolver=_resolver)
        self.assertEqual(out.description, "NIF_QUINCAILLERIE SOA_Ciment_Sac_45000_lot 2 Ambanja BP")

    def test_migration_ancienne_description(self):
        from apps.accounting.management.commands.deplacer_cible_fin_description import (
            nouvelle_description,
        )
        config = dict(_regle("601011").config)
        attendu = config["description"]
        self.assertIsNone(nouvelle_description(config))  # deja au nouveau format
        config["description"] = [
            {"auto": "nif_fournisseur"}, {"lit": "_"}, {"champ": "fournisseur"}, {"lit": "_"},
            {"champ": "libelle"}, {"lit": "_"}, {"champ": "unite"}, {"lit": "_"}, {"champ": "pu"},
            {"lit": "_"}, {"si": "cible==ouvrage", "champ": "ouvrage"}, {"lit": "_"}, {"champ": "reste"},
        ]
        self.assertEqual(nouvelle_description(config), attendu)

    def test_621101_isi_achat_sans_nif(self):
        out = composer_ecriture(_regle_dynamique("621101"), {
            "fournisseur": "F_ISI", "prestation": False, "libelle": "Fournitures",
            "unite": "Lot", "pu": "25000", "reste": "Bureau",
        }, resolver=_resolver)
        self.assertEqual(out.description, "ISI_Ets DUPONT_Fournitures_Lot_25000_Bureau")
        self.assertEqual(out.fournisseur, "99")

    def test_621101_nif_prestation(self):
        out = composer_ecriture(_regle_dynamique("621101"), {
            "fournisseur": "F_NIF", "prestation": True, "libelle": "Pose",
            "unite": "Forfait", "pu": "120000", "reste": "Urgence",
        }, resolver=_resolver)
        self.assertEqual(
            out.description,
            "NIF PREST_QUINCAILLERIE SOA_Pose_Forfait_120000_Urgence",
        )

    def test_gabarit_generique_pour_601_et_606(self):
        for code in ("601", "606"):
            with self.subTest(compte=code):
                out = composer_ecriture(_regle_dynamique(code), {
                    "fournisseur": "F_ISI", "prestation": False, "libelle": "Achat",
                    "unite": "U", "pu": "1000", "reste": "",
                }, resolver=_resolver)
                self.assertEqual(out.description, "ISI_Ets DUPONT_Achat_U_1000")

    def test_606100_essence_vehicule(self):
        out = composer_ecriture(_regle("606100"), {
            "fournisseur": "F_TOTAL", "pu": "10000", "cible": "vehicule", "vehicule": "V1", "reste": "",
        }, resolver=_resolver)
        self.assertTrue(out.description.startswith("NIF_TOTAL_Essence_L_10000"))
        self.assertEqual(out.detail, "1234 TAA")  # immatriculation -> colonne Detail

    def test_748411_forfaitaire(self):
        out = composer_ecriture(_regle("748411"), {
            "ouvrage": "O1", "nb_tranches": "3", "tarif": "75000",
        }, resolver=_resolver)
        self.assertEqual(out.description, "Paiement forfaitaire_U_3_75000_Ambanja BP")
        self.assertEqual(out.sens, "in")


class CompositionEmployeTest(TestCase):
    def test_641_salaire(self):
        out = composer_ecriture(_regle("641"), {
            "employe": "E1", "nature": "Salaire", "annee_mois": "2025 03",
        }, resolver=_resolver)
        self.assertEqual(out.description, "RESP Jean DUPONT_Salaire_2025 03")
        self.assertEqual(out.fournisseur, "SALNET")
        self.assertEqual(out.detail, "JDUP")

    def test_641_frais_medicaux_marker(self):
        out = composer_ecriture(_regle("641"), {
            "employe": "E1", "nature": "Frais medicaux", "annee_mois": "2025 03",
        }, resolver=_resolver)
        self.assertEqual(out.fournisseur, "SALMED")

    def test_631_irsa_marker_fixe(self):
        out = composer_ecriture(_regle("631"), {
            "employe": "E1", "annee_mois": "2025 03",
        }, resolver=_resolver)
        self.assertEqual(out.description, "RESP Jean DUPONT_IRSA_2025 03")
        self.assertEqual(out.fournisseur, "SALIRSA")

    def test_625107_indemnite_terrain(self):
        out = composer_ecriture(_regle("625107"), {
            "employe": "E1", "nombre": "5", "pu": "10000", "annee_mois": "2025 03",
        }, resolver=_resolver)
        self.assertEqual(out.description, "RESP Jean DUPONT_Indemnite terrain_5 x 10000 2025 03")
        self.assertEqual(out.detail, "JDUP")


class CompositionRecetteTest(TestCase):
    def test_707401_paiement_volume(self):
        out = composer_ecriture(_regle("707401"), {
            "ouvrage": "O1", "periode": "2026 03", "releves": "03/2026 9200; 04/2026 246500",
        }, resolver=_resolver)
        self.assertEqual(
            out.description,
            "Paiement au volume Ambanja BP 01/03/2026 03/2026 9200; 04/2026 246500",
        )
        self.assertEqual(out.sens, "in")

    def test_707401_sans_releves(self):
        out = composer_ecriture(_regle("707401"), {
            "ouvrage": "O1", "periode": "2026-11",
        }, resolver=_resolver)
        self.assertEqual(out.description, "Paiement au volume Ambanja BP 01/11/2026")

    def test_748415_cartes_sociales(self):
        out = composer_ecriture(_regle("748415"), {
            "ouvrage": "O1", "periode": "2026 11",
        }, resolver=_resolver)
        self.assertEqual(out.description, "Cartes sociales Ambanja BP 01/11/2026")
        self.assertEqual(out.sens, "in")

    def test_748201_installation_bp(self):
        out = composer_ecriture(_regle("748201"), {
            "abonne": "RAKOTO Jean", "type_bp": "BP", "idxls": "81", "ouvrage": "O1",
        }, resolver=_resolver)
        self.assertEqual(out.description, "RAKOTO Jean_Paiement pour installation BP_81_Ambanja BP")
        self.assertEqual(out.sens, "in")


class CompositionLibreTest(TestCase):
    def test_614100_libre(self):
        out = composer_ecriture(_regle("614100"), {"description": "Divers frais bureau"},
                                resolver=_resolver)
        self.assertEqual(out.description, "Divers frais bureau")
        self.assertEqual(out.sens, "out")


class RegleFournisseurAutomatiqueTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        from apps.organization.models import Compte, Organisation

        cls.org = Organisation.objects.create(nom_organisation="Test Org Fournisseurs")
        cls.compte_fournisseur = Compte.objects.create(
            organisation=cls.org, compte="621101", nom_compte="Maintenance",
            fournisseur_obligatoire=True,
        )
        cls.compte_indemnites = Compte.objects.create(
            organisation=cls.org, compte="621102", nom_compte="Indemnites",
            fournisseur_obligatoire=True,
        )
        cls.compte_sans_fournisseur = Compte.objects.create(
            organisation=cls.org, compte="699999", nom_compte="Autre compte",
            fournisseur_obligatoire=False,
        )
        cls.compte_personnalise = Compte.objects.create(
            organisation=cls.org, compte="601036", nom_compte="Reparations",
            fournisseur_obligatoire=True,
        )
        RegleSaisieCompte.objects.create(
            organisation=cls.org, compte_cible="601036", est_prefixe=False,
            mode="libre", sens="out", config={},
        )
        cls.compte_desactive = Compte.objects.create(
            organisation=cls.org, compte="622101", nom_compte="Comptable",
            fournisseur_obligatoire=True,
        )
        RegleSaisieCompte.objects.create(
            organisation=cls.org, compte_cible="622101", est_prefixe=False,
            mode="libre", sens="out", config={}, actif=False,
        )

    def test_compte_marque_herite_du_gabarit_fournisseur(self):
        regle = resoudre_regle(self.org.id, "621101")
        self.assertIsNotNone(regle)
        self.assertEqual(regle.mode, "fournisseur")
        self.assertTrue(getattr(regle, "_regle_dynamique", False))
        self.assertIsNone(regle.id)

        out = composer_ecriture(regle, {
            "fournisseur": "F_ISI", "prestation": False, "libelle": "Fournitures",
            "unite": "Lot", "pu": "25000", "reste": "Bureau",
        }, resolver=_resolver)
        self.assertEqual(out.description, "ISI_Ets DUPONT_Fournitures_Lot_25000_Bureau")
        self.assertEqual(out.fournisseur, "99")

    def test_compte_non_marque_ne_recoit_pas_le_gabarit(self):
        self.assertIsNone(resoudre_regle(self.org.id, "699999"))

    def test_621102_ne_recoit_pas_le_repli_fournisseur(self):
        self.assertIsNone(resoudre_regle(self.org.id, "621102"))

    def test_regle_exacte_reste_prioritaire(self):
        regle = resoudre_regle(self.org.id, "601036")
        self.assertEqual(regle.mode, "libre")
        self.assertFalse(getattr(regle, "_regle_dynamique", False))

    def test_regle_desactivee_n_est_pas_reactivee_par_le_repli(self):
        self.assertIsNone(resoudre_regle(self.org.id, "622101"))

    def test_api_pour_compte_expose_la_regle_automatique(self):
        request = RequestFactory().get(
            '/regles-saisie/api/pour-compte/', {'compte': '621101'},
        )
        request.user = SimpleNamespace(is_authenticated=True, is_superuser=True)
        with patch.object(regles_views, '_org', return_value=self.org):
            response = regles_views.api_regle_pour_compte(request)
        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertEqual(payload['regle']['mode'], 'fournisseur')
        self.assertTrue(payload['regle']['dynamique'])

    def test_liste_des_regles_marque_les_comptes_automatiques(self):
        request = RequestFactory().get('/regles-saisie/api/list/')
        request.user = SimpleNamespace(is_authenticated=True, is_superuser=True)
        with patch.object(regles_views, '_org', return_value=self.org):
            response = regles_views.api_regles_list(request)
        self.assertEqual(response.status_code, 200)
        rows = {row['compte']: row for row in json.loads(response.content)['regles']}
        self.assertTrue(rows['621101']['dynamique'])
        self.assertEqual(rows['621101']['mode'], 'fournisseur')
        self.assertIsNone(rows['621101']['id'])
        self.assertIsNone(rows['621102']['mode'])

    def test_creation_d_un_regle_personnalise_reprend_le_gabarit(self):
        request = RequestFactory().post(
            '/regles-saisie/api/creer/',
            data=json.dumps({'compte': '621101'}), content_type='application/json',
        )
        request.user = SimpleNamespace(is_authenticated=True, is_superuser=True)
        with patch.object(regles_views, '_org', return_value=self.org):
            response = regles_views.api_regle_creer_pour_compte(request)
        self.assertEqual(response.status_code, 200, response.content)
        regle = RegleSaisieCompte.objects.get(
            organisation=self.org, compte_cible='621101',
        )
        self.assertEqual(regle.mode, 'fournisseur')
        self.assertEqual(regle.config['description'][0]['auto'], 'nif_fournisseur')


class ResolutionRegleTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        from apps.organization.models import Organisation
        cls.org = Organisation.objects.create(nom_organisation="Test Org Regles")
        RegleSaisieCompte.objects.create(organisation=cls.org, compte_cible="641",
                                         est_prefixe=True, mode="employe", sens="out", config={})
        RegleSaisieCompte.objects.create(organisation=cls.org, compte_cible="641402",
                                         est_prefixe=False, mode="employe", sens="out", config={})
        RegleSaisieCompte.objects.create(organisation=cls.org, compte_cible="6",
                                         est_prefixe=True, mode="libre", sens="out", config={})

    def test_exact_gagne_sur_prefixe(self):
        r = resoudre_regle(self.org.id, "641402")
        self.assertEqual(r.compte_cible, "641402")

    def test_prefixe_le_plus_long(self):
        r = resoudre_regle(self.org.id, "641500")
        self.assertEqual(r.compte_cible, "641")

    def test_prefixe_court_en_dernier_recours(self):
        r = resoudre_regle(self.org.id, "601011")
        self.assertEqual(r.compte_cible, "6")

    def test_aucune_regle(self):
        self.assertIsNone(resoudre_regle(self.org.id, "999999"))


class FournisseurCreateAPITest(TestCase):
    def setUp(self):
        from apps.billing.models import Fournisseur

        self.Fournisseur = Fournisseur
        self.request_user = SimpleNamespace(is_authenticated=True, is_superuser=True)

    def post(self, payload):
        request = RequestFactory().post(
            '/regles-saisie/api/fournisseur/create/',
            data=json.dumps(payload), content_type='application/json',
        )
        request.user = self.request_user
        return regles_views.api_fournisseur_create(request)

    def test_creation_avec_tous_les_attributs_et_idxls_automatique(self):
        self.Fournisseur.objects.create(idxls=900, nom_fournisseur='Existant')
        response = self.post({
            'nom_fournisseur': 'Ets NOUVEAU',
            'numero_nif': '1234567890',
            'cin': '123456789012',
            'date_cin': '1990-01-02',
            'adresse': 'Antananarivo',
            'nouvelle_adresse': True,
        })
        self.assertEqual(response.status_code, 200, response.content)
        data = json.loads(response.content)
        self.assertTrue(data['created'])
        fournisseur = self.Fournisseur.objects.get(id=data['fournisseur']['id'])
        self.assertEqual(fournisseur.idxls, 901)
        self.assertEqual(fournisseur.numero_nif, '1234567890')
        self.assertEqual(fournisseur.nif_ou_isi, 'NIF')
        self.assertEqual(fournisseur.cin, '123456789012')
        self.assertEqual(fournisseur.date_cin.isoformat(), '1990-01-02')
        self.assertEqual(fournisseur.adresse, 'Antananarivo')
        self.assertEqual(fournisseur.adresse_fournisseur.adresse, 'Antananarivo')
        self.assertEqual(data['fournisseur']['label'], '901 - Ets NOUVEAU')

    def test_creation_adresse_inconnue_demande_confirmation(self):
        response = self.post({'nom_fournisseur': 'Ets ADRESSE', 'adresse': 'Antananarivoo'})
        self.assertEqual(response.status_code, 409)
        self.assertTrue(json.loads(response.content)['confirmation_adresse'])
        self.assertFalse(self.Fournisseur.objects.filter(nom_fournisseur='Ets ADRESSE').exists())

    def test_creation_sans_nif_est_un_isi(self):
        response = self.post({'nom_fournisseur': 'Service SANS NIF'})
        self.assertEqual(response.status_code, 200, response.content)
        fournisseur = self.Fournisseur.objects.get(
            nom_fournisseur='Service SANS NIF',
        )
        self.assertEqual(fournisseur.nif_ou_isi, 'ISI')
        self.assertIsNone(fournisseur.numero_nif)

    def test_nom_obligatoire_et_date_cin_validee(self):
        response = self.post({'nom_fournisseur': '   '})
        self.assertEqual(response.status_code, 400)
        response = self.post({
            'nom_fournisseur': 'Date invalide', 'date_cin': '02/01/1990',
        })
        self.assertEqual(response.status_code, 400)
        self.assertIn('Date CIN', json.loads(response.content)['error'])

    def test_nif_et_cin_doivent_avoir_le_bon_nombre_de_chiffres(self):
        response = self.post({'nom_fournisseur': 'NIF court', 'numero_nif': '123'})
        self.assertEqual(response.status_code, 400)
        response = self.post({'nom_fournisseur': 'CIN courte', 'cin': '123'})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.Fournisseur.objects.count(), 0)

    def test_doublon_de_nom_est_reutilise_sans_nouvelle_ligne(self):
        existant = self.Fournisseur.objects.create(
            idxls=50, nom_fournisseur='Ets DUPONT',
        )
        response = self.post({'nom_fournisseur': 'ets dupont'})
        self.assertEqual(response.status_code, 200, response.content)
        data = json.loads(response.content)
        self.assertFalse(data['created'])
        self.assertEqual(data['fournisseur']['id'], str(existant.id))
        self.assertEqual(self.Fournisseur.objects.count(), 1)

    def test_idxls_fourni_ne_peut_pas_etre_deja_utilise(self):
        self.Fournisseur.objects.create(idxls=50, nom_fournisseur='Existant')
        response = self.post({'nom_fournisseur': 'Nouveau', 'idxls': '50'})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.Fournisseur.objects.count(), 1)
