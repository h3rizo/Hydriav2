"""Saisie guidee : libelles par compte + identite fiscale du fournisseur."""
import json

from django.contrib.auth import get_user_model
from django.test import RequestFactory, TestCase, SimpleTestCase

from apps.accounting import views_regles_saisie as v
from apps.accounting.regles_saisie.libelles_comptes import (
    appliquer_libelles_compte, extraire_libelle, libelles_historiques,
    suggestions_libelles, verifier_libelle,
)
from apps.accounting.regles_saisie.schema import valider_config
from apps.accounting.regles_saisie.seed_data import REGLES
from apps.billing.models import Fournisseur


def _config(compte_cible):
    return next(r for r in REGLES if r["compte_cible"] == compte_cible)["config"]


def _champ(cfg, code):
    return next(c for c in cfg["champs"] if c["code"] == code)


class LibellesComptesTests(SimpleTestCase):
    def test_606100_essence_litre_imposes(self):
        cfg = appliquer_libelles_compte(_config("606100"), "606100")
        self.assertEqual((_champ(cfg, "libelle")["type"], _champ(cfg, "libelle")["fixe"]), ("fixe", "Essence"))
        self.assertEqual((_champ(cfg, "unite")["type"], _champ(cfg, "unite")["fixe"]), ("fixe", "L"))
        self.assertEqual(valider_config(cfg), [])

    def test_606107_gasoil_ou_essence(self):
        cfg = appliquer_libelles_compte(_config("606107"), "606107")
        lib = _champ(cfg, "libelle")
        self.assertEqual(lib["type"], "select")
        self.assertIsNone(lib["fixe"])
        self.assertEqual([o["val"] for o in lib["options"]], ["Gasoil", "Essence"])
        self.assertEqual(_champ(cfg, "unite")["fixe"], "L")
        self.assertEqual(valider_config(cfg), [])

    def test_626110_ouvrage_de_destination_en_fin_de_libelle(self):
        from types import SimpleNamespace
        from apps.accounting.regles_saisie.engine import composer_ecriture
        from apps.accounting.regles_saisie.seed_data import REGLES
        cfg = next(r for r in REGLES if r["compte_cible"] == "626110")
        regle = SimpleNamespace(config=cfg["config"], sens="out")
        objets = {"fournisseur": SimpleNamespace(nom_fournisseur="JUDI", numero_nif="", nif_ou_isi="ISI", idxls=""),
                  "ouvrage": SimpleNamespace(nom_ouvrage="Vohilengo AEPG")}
        out = composer_ecriture(regle, {
            "fournisseur": "f1", "libelle": "Frais colis tuyau", "unite": "Fft", "pu": "5000",
            "reste": "Ar", "cible": "ouvrage", "ouvrage": "o1",
        }, resolver=lambda kind, pk: objets.get(kind))
        self.assertEqual(out.description, "ISI PREST_JUDI_Frais colis tuyau_Fft_5000_Ar Vohilengo AEPG")
        champ_cible = next(c for c in cfg["config"]["champs"] if c["code"] == "cible")
        self.assertFalse(champ_cible["obligatoire"])

    def test_613100_loyers_liste_fermee(self):
        cfg = appliquer_libelles_compte(_config("613100"), "613100")
        lib = _champ(cfg, "libelle")
        self.assertEqual(lib["type"], "select")
        self.assertIn("Loyer bureau", [o["val"] for o in lib["options"]])
        self.assertEqual(len(verifier_libelle("613100", {"libelle": "Loyer buro vvt"})), 1)

    def test_compte_libre_suggestions_et_unites_du_compte(self):
        cfg = appliquer_libelles_compte(_config("615100"), "615100")
        lib = _champ(cfg, "libelle")
        self.assertEqual(lib["type"], "texte")
        self.assertTrue(lib["suggestions"])
        self.assertIn("Lavage moto", lib["recommandes"])
        self.assertEqual([o["val"] for o in _champ(cfg, "unite")["options"]], ["Fft", "U"])

    def test_prefixe_218_et_config_d_origine_intacte(self):
        origine = _config("218")
        cfg = appliquer_libelles_compte(origine, "218010")
        self.assertEqual([o["val"] for o in _champ(cfg, "unite")["options"]], ["Fft", "U", "Kg", "m"])
        self.assertNotIn("suggestions", _champ(origine, "libelle"))

    def test_compte_inconnu_unites_courantes(self):
        cfg = appliquer_libelles_compte(_config("601011"), "601011")
        self.assertTrue(_champ(cfg, "libelle")["suggestions"])
        unites = [o["val"] for o in _champ(cfg, "unite")["options"]]
        self.assertIn("Fft", unites)
        self.assertNotIn("Forfait", unites)

    def test_verifier_libelle(self):
        self.assertEqual(verifier_libelle("606107", {"libelle": "gasoil", "unite": "L"}), [])
        self.assertEqual(len(verifier_libelle("606100", {"libelle": "Huile", "unite": "Fft"})), 2)
        self.assertEqual(verifier_libelle("615100", {"libelle": "Peinture moto"}), [])

    def test_extraction_et_historique(self):
        self.assertEqual(extraire_libelle("NIF PREST_GARAGE_Lavage moto_Fft_5000_1234 TAA"),
                         ("Lavage moto", "Fft"))
        self.assertIsNone(extraire_libelle("Paiement forfaitaire_U_3_75000_X"))
        descs = ["ISI_A_Lavage moto_Fft_5000", "ISI_B_lavage Moto_Fft_5000",
                 "ISI_C_Lavage moto_Fft_4000", "ISI_D_Pneu [split 1/2]_U_3000"]
        rows = libelles_historiques(descs)
        self.assertEqual(rows[0], {"val": "Lavage moto", "n": 3})
        self.assertEqual(rows[1]["val"], "Pneu")
        self.assertEqual([r["val"] for r in libelles_historiques(descs, q="pne")], ["Pneu"])

    def test_suggestions_recommandes_puis_historique(self):
        descs = ["ISI_A_Lavage moto_Fft_5000", "ISI_A_Graissage_Fft_5000"]
        items = suggestions_libelles("615100", descs)
        self.assertTrue(items[0]["recommande"])
        self.assertEqual(items[0]["n"], 1)
        self.assertIn("Graissage", [i["val"] for i in items if not i["recommande"]])
        # liste fermee : jamais d'historique
        self.assertEqual([i["val"] for i in suggestions_libelles("606107", ["ISI_A_Essence perso_L_1"])],
                         ["Gasoil", "Essence"])


class ActivParDefautTests(SimpleTestCase):
    def test_volet_puis_nom_de_base(self):
        from types import SimpleNamespace as B
        from apps.accounting.views_saisie_workflow import activ_par_defaut
        self.assertEqual(activ_par_defaut(B(volet="EHAFNVSKJ", nom_base="Fénérive Est")), "EHAFNVSKJ")
        self.assertEqual(activ_par_defaut(B(volet=None, nom_base="Vavatenina IA")), "EHAVAVSKJ")
        self.assertEqual(activ_par_defaut(B(volet="", nom_base="Fénérive Est")), "EHAFNVSKJ")
        self.assertEqual(activ_par_defaut(B(volet=None, nom_base="Tana IA")), "EHATANSKJ")
        self.assertEqual(activ_par_defaut(B(volet=None, nom_base="Siège")), "")
        self.assertEqual(activ_par_defaut(None), "")


class FinSuggestionTests(TestCase):
    def _ligne(self, i, fin, journal="CFNR", prog="P1", compte="606100", date="2026-11-01"):
        from apps.accounting.models import BaseDiameX
        BaseDiameX.objects.create(id_access=i, fichier_source="t", compte_code=compte, fin=fin,
                                  journal_code=journal, prog=prog, date_m=date, description="x")

    def test_journal_puis_recent(self):
        from datetime import date
        from apps.accounting.fin_suggestion import proposer_fin
        vals = ("RL Activités", "RL Autres", "FAN", "MEB")
        i = 0
        for _ in range(5):
            i += 1; self._ligne(i, "FAN", journal="CFAN")
        for _ in range(4):
            i += 1; self._ligne(i, "RL Activités")
        for _ in range(9):   # ancien : ignore tant que le recent suffit
            i += 1; self._ligne(i, "RL Autres", date="2025-03-01")
        for _ in range(6):
            i += 1; self._ligne(i, "", journal="CFNR")
        jour = date(2026, 12, 22)
        s = proposer_fin("606100", journal_code="CFAN", prog="P1", valeurs_permises=vals, aujourd_hui=jour)
        self.assertEqual((s["valeur"], s["part"]), ("FAN", 100))
        s = proposer_fin("606100", journal_code="CFNR", prog="P1", valeurs_permises=vals, aujourd_hui=jour)
        self.assertEqual(s["valeur"], "RL Activités")
        self.assertIn("2 derniers mois", s["niveau"])
        self.assertIsNone(proposer_fin("627999", valeurs_permises=vals, aujourd_hui=jour))


class FournisseurIdentiteApiTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("compta_test", password="x")
        self.f = Fournisseur.objects.create(idxls=987654, nom_fournisseur="QUINCAILLERIE TEST",
                                            nif_ou_isi="ISI")
        self.rf = RequestFactory()

    def _post(self, payload):
        req = self.rf.post("/x/", data=json.dumps(payload), content_type="application/json")
        req.user = self.user
        return v.api_fournisseur_identite(req)

    def test_get_par_label_idxls(self):
        req = self.rf.get("/x/", {"ref": "987654 - QUINCAILLERIE TEST"})
        req.user = self.user
        d = json.loads(v.api_fournisseur_identite(req).content)
        self.assertEqual(d["fournisseur"]["id"], str(self.f.id))
        self.assertEqual(d["fournisseur"]["numero_nif"], "")

    def test_ajout_nif_passe_en_nif(self):
        resp = self._post({"id": str(self.f.id), "numero_nif": "400 123 4567", "numero_stat": ""})
        self.assertEqual(resp.status_code, 200)
        self.f.refresh_from_db()
        self.assertEqual((self.f.numero_nif, self.f.nif_ou_isi), ("4001234567", "NIF"))

    def test_format_invalide(self):
        resp = self._post({"id": str(self.f.id), "cin": "12345"})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("12 chiffres", json.loads(resp.content)["error"])

    def test_ouvrage_propose_d_apres_l_adresse(self):
        from apps.organization.models import Ouvrage, TypeOuvrage
        t = TypeOuvrage.objects.create(nom_type_ouvrage="ZzTypeAdresse")
        o = Ouvrage.objects.create(nom_ouvrage="ZzAEPG Adresse", type_ouvrage=t)
        self.f.adresse = "zzaepg  adresse"
        self.f.save()
        self.assertEqual(v._ouvrage_de_adresse(self.f), {"id": str(o.id), "nom": "ZzAEPG Adresse", "faible": False})
        self.f.adresse = "Ailleurs"
        self.f.save()
        self.assertIsNone(v._ouvrage_de_adresse(self.f))
        terrain = TypeOuvrage.objects.create(nom_type_ouvrage="Terrain")
        Ouvrage.objects.create(nom_ouvrage="ZzVille", type_ouvrage=terrain)
        self.f.adresse = "ZzVille"
        self.f.save()
        self.assertIsNone(v._ouvrage_de_adresse(self.f))     # type Terrain : jamais propose

    def test_cin_deja_porte_par_une_autre_fiche(self):
        autre = Fournisseur.objects.create(idxls=987600, nom_fournisseur="RAKOTO Jean", cin="1" * 12)
        resp = self._post({"id": str(self.f.id), "cin": "111 111 111 111"})
        self.assertEqual(resp.status_code, 409)
        d = json.loads(resp.content)
        self.assertEqual(d["doublon"]["id"], str(autre.id))
        self.assertIn("987600 - RAKOTO Jean", d["error"])
        self.f.refresh_from_db()
        self.assertIsNone(self.f.cin)                       # rien d'enregistre
        resp = self._post({"id": str(self.f.id), "cin": "1" * 12, "ignorer_doublon": True})
        self.assertEqual(resp.status_code, 200)              # autre personne confirmee
        self.f.refresh_from_db()
        self.assertEqual(self.f.cin, "1" * 12)

    def test_remplacement_demande_confirmation(self):
        self.f.numero_stat = "1" * 17
        self.f.save()
        resp = self._post({"id": str(self.f.id), "numero_stat": "2" * 17})
        self.assertEqual(resp.status_code, 409)
        self.assertTrue(json.loads(resp.content)["confirmation_requise"])
        resp = self._post({"id": str(self.f.id), "numero_stat": "2" * 17, "remplacer": True})
        self.assertEqual(resp.status_code, 200)
        self.f.refresh_from_db()
        self.assertEqual(self.f.numero_stat, "2" * 17)

    def test_adresse_existante_liee_et_nouvelle_a_confirmer(self):
        from apps.billing.models import AdresseFournisseur
        a = AdresseFournisseur.objects.create(adresse="Fénérive Est")
        resp = self._post({"id": str(self.f.id), "adresse": "  fenerive   est "})
        self.assertEqual(resp.status_code, 200)
        self.f.refresh_from_db()
        self.assertEqual((self.f.adresse, self.f.adresse_fournisseur_id), ("Fénérive Est", a.id))
        resp = self._post({"id": str(self.f.id), "adresse": "Fenerve Est", "remplacer": True})
        self.assertEqual(resp.status_code, 409)
        self.assertTrue(json.loads(resp.content)["confirmation_adresse"])
        self.assertFalse(AdresseFournisseur.objects.filter(adresse="Fenerve Est").exists())
        req = self.rf.get("/x/", {"q": "fener"}); req.user = self.user
        items = json.loads(v.api_fournisseur_adresses(req).content)["items"]
        self.assertEqual(items[0], {"adresse": "Fénérive Est", "n": 1})

    def test_date_cin_et_adresse(self):
        resp = self._post({"id": str(self.f.id), "date_cin": "2010-03-12", "adresse": "  Lot II  A 45  Vavatenina ",
                           "nouvelle_adresse": True})
        self.assertEqual(resp.status_code, 200)
        d = json.loads(resp.content)["fournisseur"]
        self.assertEqual((d["date_cin"], d["adresse"]), ("2010-03-12", "Lot II A 45 Vavatenina"))
        self.assertEqual(self._post({"id": str(self.f.id), "date_cin": "12/03/2010"}).status_code, 400)
        self.assertEqual(self._post({"id": str(self.f.id), "adresse": "Autre"}).status_code, 409)
        self.assertEqual(self._post({"id": str(self.f.id), "adresse": "Autre", "remplacer": True,
                                     "nouvelle_adresse": True}).status_code, 200)

    def test_doublon_signale(self):
        Fournisseur.objects.create(idxls=987655, nom_fournisseur="AUTRE", numero_nif="4001234567")
        d = json.loads(self._post({"id": str(self.f.id), "numero_nif": "4001234567"}).content)
        self.assertTrue(d["success"])
        self.assertTrue(any("AUTRE" in a for a in d["avertissements"]))


class FournisseurTelephoneEtStatutTests(TestCase):
    """Telephone de la facture (fiche + point d'eau en 621102) et bandeau nouveau/existant."""

    def setUp(self):
        from apps.billing.models import PointEau
        self.user = get_user_model().objects.create_user("compta_tel", password="x")
        self.f = Fournisseur.objects.create(idxls=987655, nom_fournisseur="ABONNE TEL", nif_ou_isi="ISI")
        self.point = PointEau.objects.create(idxls="4242", nomabonne="ABONNE TEL")
        self.rf = RequestFactory()

    def _post(self, payload):
        from unittest.mock import patch
        from apps.billing.models import PointEau
        req = self.rf.post("/x/", data=json.dumps(payload), content_type="application/json")
        req.user = self.user
        with patch("apps.accounting.views_saisie_workflow._get_scoped_points_eau_queryset",
                   return_value=PointEau.objects.all()):
            return v.api_fournisseur_identite(req)

    def test_normalisation(self):
        self.assertEqual(v._normaliser_telephone("034 12 345 67"), "0341234567")
        self.assertEqual(v._normaliser_telephone("+261 34 12 345 67"), "0341234567")
        self.assertEqual(v._normaliser_telephone(""), "")
        self.assertIsNone(v._normaliser_telephone("12ab"))

    def test_telephone_fiche_et_point_eau(self):
        resp = self._post({"id": str(self.f.id), "telephone": "034 12 345 67",
                           "point_eau_id": str(self.point.id)})
        self.assertEqual(resp.status_code, 200, resp.content)
        d = json.loads(resp.content)
        self.f.refresh_from_db(); self.point.refresh_from_db()
        self.assertEqual(self.f.telephone, "0341234567")
        self.assertEqual(self.point.numeroteleph, "0341234567")
        self.assertEqual(d["point_eau"]["telephone"], "0341234567")

    def test_telephone_du_point_deja_different_demande_confirmation(self):
        self.point.numeroteleph = "0329999999"
        self.point.save()
        resp = self._post({"id": str(self.f.id), "telephone": "0341234567",
                           "point_eau_id": str(self.point.id)})
        self.assertEqual(resp.status_code, 409)
        resp = self._post({"id": str(self.f.id), "telephone": "0341234567",
                           "point_eau_id": str(self.point.id), "remplacer": True})
        self.assertEqual(resp.status_code, 200)
        self.point.refresh_from_db()
        self.assertEqual(self.point.numeroteleph, "0341234567")

    def test_telephone_invalide(self):
        resp = self._post({"id": str(self.f.id), "telephone": "abc"})
        self.assertEqual(resp.status_code, 400)

    def test_statut_nouveau_puis_existant(self):
        from datetime import date, timedelta
        from django.utils import timezone
        from apps.accounting.models import BaseDiameX
        self.assertTrue(v._fournisseur_usage(self.f)["nouveau"])          # cree aujourd'hui
        Fournisseur.objects.filter(pk=self.f.pk).update(created_at=timezone.now() - timedelta(days=90))
        self.f.refresh_from_db()
        self.assertTrue(v._fournisseur_usage(self.f)["nouveau"])          # jamais utilise
        BaseDiameX.objects.create(id_access=990001, date_m=date(2026, 11, 1), description="x", montant_in=0,
                                  montant_out=100, fournisseur=str(self.f.idxls))
        u = v._fournisseur_usage(self.f)
        self.assertFalse(u["nouveau"])
        self.assertEqual((u["ecritures"], u["derniere_ecriture"]), (1, "2026-11-01"))
