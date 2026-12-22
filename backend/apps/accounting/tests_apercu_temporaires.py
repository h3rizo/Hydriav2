import json
from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

from django.test import RequestFactory, TestCase

from apps.accounting import views_saisie_workflow as workflow
from apps.accounting.models import DiameXTemporaire
from apps.employees.models import Employe
from apps.organization.models import Base, Organisation


class ApercuTemporairesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        org = Organisation.objects.create(nom_organisation='ZzApercuTemp')
        base = Base.objects.create(nom_base='ZzApercuBase', organisation=org)
        cls.moi = Employe.objects.create(nom_employe='Moi', nom='Moi', surnom='MOI', base=base)
        cls.autre = Employe.objects.create(nom_employe='Autre', nom='Autre', surnom='AUTRE', base=base)
        for emp, statut, out in ((cls.moi, 'valide', 1000), (cls.moi, 'exporte', 500),
                                 (cls.autre, 'valide', 7000)):
            DiameXTemporaire.objects.create(
                type_transaction='depense', journal_code='CVAV', date_m=date(2025, 1, 1),
                description='Ligne ' + emp.surnom, montant_in=0, montant_out=out,
                compte_code='606100', statut=statut, created_by=emp,
            )

    def _appel(self, employe, directeur=False, superuser=False):
        request = RequestFactory().get('/x/')
        request.user = SimpleNamespace(is_authenticated=True, is_superuser=superuser, employe=employe)
        with patch('apps.employees.permissions.is_directeur_poste', return_value=directeur):
            response = workflow.api_saisie_temporaires_apercu.__wrapped__.__wrapped__(request)
        return json.loads(response.content)

    def test_employe_ne_voit_que_ses_lignes(self):
        d = self._appel(self.moi)
        self.assertFalse(d['tous'])
        self.assertEqual({l['description'] for l in d['lignes']}, {'Ligne MOI'})
        self.assertEqual(len(d['lignes']), 1)        # la ligne deja exportee n'apparait plus
        self.assertEqual({l['statut'] for l in d['lignes']}, {'valide'})
        self.assertEqual(d['a_exporter'], 1)
        self.assertEqual(d['total_out'], 1000)

    def test_directeur_voit_tout(self):
        d = self._appel(self.moi, directeur=True)
        self.assertTrue(d['tous'])
        self.assertEqual(len(d['lignes']), 2)
        self.assertEqual(d['a_exporter'], 2)
        self.assertIn('AUTRE', {l['auteur'] for l in d['lignes']})

    def test_regroupement_par_auteur_et_filtre(self):
        d = self._appel(self.moi, directeur=True)
        groupes = {g['auteur']: g for g in d['par_auteur']}
        self.assertEqual(groupes['MOI']['a_exporter'], 1)
        self.assertEqual(groupes['AUTRE']['total_out'], 7000)
        request = RequestFactory().get('/x/', {'auteur': str(self.autre.id)})
        request.user = SimpleNamespace(is_authenticated=True, is_superuser=False, employe=self.moi)
        with patch('apps.employees.permissions.is_directeur_poste', return_value=True):
            d2 = json.loads(workflow.api_saisie_temporaires_apercu.__wrapped__.__wrapped__(request).content)
        self.assertEqual({l['auteur'] for l in d2['lignes']}, {'AUTRE'})
        self.assertEqual(len(d2['par_auteur']), 2)

    def test_filtre_auteur_ignore_pour_un_employe(self):
        request = RequestFactory().get('/x/', {'auteur': str(self.autre.id)})
        request.user = SimpleNamespace(is_authenticated=True, is_superuser=False, employe=self.moi)
        with patch('apps.employees.permissions.is_directeur_poste', return_value=False):
            d = json.loads(workflow.api_saisie_temporaires_apercu.__wrapped__.__wrapped__(request).content)
        self.assertEqual({l['description'] for l in d['lignes']}, {'Ligne MOI'})

    def test_export_range_par_fichier_selon_le_prog(self):
        bases = [{'id': 'f-fnr', 'nom': 'DiameX v3.16.1 - 1 - Soakoja Fénérive_valid RAF Juin 26.accde'},
                 {'id': 'f-tana', 'nom': 'DiameX v3.16.1 - 3 - Soakoja Tana_valid RAF Juin 26.accde'},
                 {'id': 'f-vvt', 'nom': 'DiameX v3.16.1- Base 1 - Soakoja Vavatenina_valid RAF Juin 26.accde'}]
        self.assertEqual(workflow._fichier_pour_prog('EHA-Soakoja-Fenerive Est', bases), 'f-fnr')
        self.assertEqual(workflow._fichier_pour_prog('EHA-Soakoja-Tana', bases), 'f-tana')
        self.assertEqual(workflow._fichier_pour_prog('EHA-Soakoja-Vavatenina', bases), 'f-vvt')
        self.assertIsNone(workflow._fichier_pour_prog('', bases))
        DiameXTemporaire.objects.filter(created_by=self.moi).update(prog='EHA-Soakoja-Tana')
        with patch.object(workflow, '_bases_diamex_export', return_value=bases):
            d = self._appel(self.moi)
        attendus = list(DiameXTemporaire.objects.filter(
            created_by=self.moi, statut__in=('en_attente', 'valide')).values_list('id', flat=True))
        self.assertEqual(d['par_fichier']['f-tana'], attendus)
        self.assertEqual(d['par_fichier']['f-vvt'], [])
        self.assertEqual(d['hors_fichier'], 0)

    def test_bases_diamex_export_de_l_employe(self):
        from apps.employees.models import EmployeBaseDiameX
        champs = {f.name for f in EmployeBaseDiameX._meta.fields}
        donnees = {'employe': self.moi, 'base_diamex': 'BaseTest'}
        if 'chemin_base_diamex' in champs:
            donnees['chemin_base_diamex'] = 'C:/DiameX/test.accdb'
        EmployeBaseDiameX.objects.create(**donnees)
        user = SimpleNamespace(is_authenticated=True, is_superuser=False, employe=self.moi)
        bases = workflow._bases_diamex_export(user)
        self.assertEqual([b['nom'] for b in bases], ['BaseTest'])
        self.assertEqual(workflow._bases_diamex_export(SimpleNamespace(employe=None)), [])

    def _detail(self, employe, ids, directeur=False):
        request = RequestFactory().get('/x/', {'ids': ','.join(str(i) for i in ids)})
        request.user = SimpleNamespace(is_authenticated=True, is_superuser=False, employe=employe)
        with patch('apps.employees.permissions.is_directeur_poste', return_value=directeur):
            return json.loads(workflow.api_saisie_temporaires_detail.__wrapped__.__wrapped__(request).content)

    def test_detail_respecte_la_visibilite_et_le_statut(self):
        tous = list(DiameXTemporaire.objects.values_list('id', flat=True))
        d = self._detail(self.moi, tous)
        self.assertEqual([l['description'] for l in d['lignes']], ['Ligne MOI'])   # ni AUTRE, ni l'exportee
        self.assertEqual(d['lignes'][0]['compte'], '606100')
        d = self._detail(self.moi, tous, directeur=True)
        self.assertEqual(len(d['lignes']), 2)
        self.assertEqual(self._detail(self.moi, [])['lignes'], [])

    def test_detail_donne_l_idxls_du_fournisseur(self):
        from apps.billing.models import Fournisseur
        champs = {f.name for f in Fournisseur._meta.fields}
        donnees = {'nom_fournisseur': 'ZZ STATION TEST', 'idxls': 987654}
        f = Fournisseur.objects.create(**{k: v for k, v in donnees.items() if k in champs})
        t = DiameXTemporaire.objects.filter(created_by=self.moi, statut='valide').first()
        t.fournisseur = f
        t.save(update_fields=['fournisseur'])
        d = self._detail(self.moi, [t.id])
        self.assertEqual(d['lignes'][0]['fournisseur_idxls'], '987654')
        self.assertEqual(d['lignes'][0]['fournisseur'], 'ZZ STATION TEST')

    def test_export_refuse_un_compte_a_fournisseur_obligatoire_sans_idxls(self):
        from apps.accounting.views_export_access import _validate_access_tiers_requirements
        from apps.organization.models import Compte
        t = DiameXTemporaire.objects.filter(created_by=self.moi, statut='valide').first()
        with patch.object(Compte.objects, 'filter') as filtre:
            filtre.return_value.exists.return_value = True
            erreurs = _validate_access_tiers_requirements(t, 'CVAV', '606100', None, None)
            self.assertTrue(any('IDXLS manquant' in e for e in erreurs))
            self.assertEqual(_validate_access_tiers_requirements(t, 'CVAV', '606100', None, 12), [])

    def test_lignes_sans_auteur_et_paie_masquees(self):
        DiameXTemporaire.objects.create(
            type_transaction='depense', journal_code='CVAV', date_m=date(2025, 3, 15),
            description='_GARD RENE_IRSA_2025 02', montant_in=0, montant_out=6000,
            compte_code='631903', statut='en_attente', created_by=None)
        DiameXTemporaire.objects.create(
            type_transaction='depense', journal_code='CVAV', date_m=date(2025, 3, 15),
            description='AR BERY_Salaire_2025 11', montant_in=0, montant_out=395900,
            compte_code='641613', statut='valide', created_by=self.autre)
        d = self._appel(self.moi, directeur=True)
        self.assertEqual({l['description'] for l in d['lignes']}, {'Ligne MOI', 'Ligne AUTRE'})
        self.assertNotIn('(inconnu)', {g['auteur'] for g in d['par_auteur']})
        self.assertEqual(d['a_exporter'], 2)

    def _modifier(self, employe, ligne, corps, directeur=False):
        request = RequestFactory().post('/x/', data=json.dumps(corps), content_type='application/json')
        request.user = SimpleNamespace(is_authenticated=True, is_superuser=False, employe=employe)
        with patch('apps.employees.permissions.is_directeur_poste', return_value=directeur):
            response = workflow.api_saisie_temporaire_modifier.__wrapped__.__wrapped__(request, ligne.id)
        return response.status_code, json.loads(response.content)

    def test_modifier_sa_ligne(self):
        ligne = DiameXTemporaire.objects.get(description='Ligne MOI', statut='valide')
        code, d = self._modifier(self.moi, ligne, {
            'description': 'Ligne MOI corrigee', 'montant_out': '1500', 'date_rec': '2025-01-01',
            'pers': 'RAKOTO', 'detail': 'D1'})
        self.assertEqual(code, 200, d)
        ligne.refresh_from_db()
        self.assertEqual(ligne.description, 'Ligne MOI corrigee')
        self.assertEqual(ligne.montant_out, 1500)
        self.assertEqual(str(ligne.date_rec), '2025-01-01')
        self.assertEqual(str(ligne.date_m), '2025-01-01')
        self.assertEqual(ligne.pers, '')            # pas de 00PERS : PERS efface
        self.assertEqual(ligne.detail, 'D1')

    def test_modifier_refus(self):
        ligne_autre = DiameXTemporaire.objects.get(description='Ligne AUTRE')
        code, _ = self._modifier(self.moi, ligne_autre, {'description': 'x'})
        self.assertEqual(code, 404)                 # pas sa ligne
        code, _ = self._modifier(self.moi, ligne_autre, {'description': 'x'}, directeur=True)
        self.assertEqual(code, 200)                 # le directeur peut
        exportee = DiameXTemporaire.objects.get(description='Ligne MOI', statut='exporte')
        code, _ = self._modifier(self.moi, exportee, {'description': 'x'})
        self.assertEqual(code, 404)                 # deja exportee
        ligne = DiameXTemporaire.objects.get(description='Ligne MOI', statut='valide')
        code, d = self._modifier(self.moi, ligne, {'montant_in': '10'})
        self.assertEqual(code, 400)                 # In et Out a la fois
        code, d = self._modifier(self.moi, ligne, {'description': '  '})
        self.assertEqual(code, 400)

    def test_code_tiers_access_direct(self):
        from apps.accounting.views_export_access import _fournisseur_export_data_complet
        t = DiameXTemporaire.objects.create(
            type_transaction='depense', journal_code='CVTN', date_m=date(2026, 12, 1),
            description='AR Remi Francklin TOTO_Frais medicaux_2026 12', montant_in=0, montant_out=50000,
            compte_code='641613', statut='valide', created_by=self.moi,
            notes=json.dumps({'fournisseur_code': '', 'fournisseur_nom': 'SALMED'}))
        self.assertEqual(_fournisseur_export_data_complet(t), {'code': 'SALMED', 'nom': '', 'tiers_direct': True})
        t.notes = json.dumps({'fournisseur_code': '', 'fournisseur_nom': 'Quincaillerie Inconnue'})
        with self.assertRaises(ValueError):
            _fournisseur_export_data_complet(t)

    def test_sans_employe_rien(self):
        d = self._appel(None)
        self.assertEqual(d['lignes'], [])
