"""Tests des contraintes specifiques du workflow de saisie comptable."""
import json
from types import SimpleNamespace
from unittest.mock import patch

from django.http import HttpResponse
from django.test import RequestFactory, TestCase
from django.utils import timezone

from apps.accounting import views_saisie_workflow as workflow
from apps.billing.models import Fournisseur, PointEau, TypePointEau
from apps.organization.models import Base, Compte, Journal, Ouvrage, Organisation, TypeOuvrage


class SaisieWorkflowContraintesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.org = Organisation.objects.create(nom_organisation='ZzWorkflowContraintes')
        cls.base = Base.objects.create(nom_base='ZzWorkflowBase', organisation=cls.org)
        cls.journal = Journal.objects.create(base=cls.base, nom_journal='ZzWorkflowJournal', code='ZW')
        cls.compte_volume = Compte.objects.create(
            compte='707401', nom_compte='Vente eau volume', organisation=cls.org)
        cls.compte_forfait = Compte.objects.create(
            compte='748411', nom_compte='Vente eau forfait', organisation=cls.org)
        cls.compte_indemnite = Compte.objects.create(
            compte='621102', nom_compte='Indemnites RBF', organisation=cls.org)
        cls.compte_normal = Compte.objects.create(
            compte='601', nom_compte='Achats', organisation=cls.org)
        cls.compte_pers = Compte.objects.create(
            compte='00PERS', nom_compte='Tiers', organisation=cls.org)
        cls.compte_pers_secondaire = Compte.objects.create(
            compte='00PERS01', nom_compte='Tiers secondaire', organisation=cls.org)
        cls.journal_pers = Journal.objects.create(
            base=cls.base, nom_journal='Journal tiers', code='00PERS')
        cls.user = SimpleNamespace(is_authenticated=True, is_superuser=True, employe=None)

    def payload(self, compte, **overrides):
        data = {
            'base_id': str(self.base.id),
            'journal_id': str(self.journal.id),
            'compte_id': str(compte.id),
            'date_m': '2026-01-15',
            'description': 'Ecriture de test',
            'montant_in': '100',
            'montant_out': '0',
            'articles': [],
        }
        data.update(overrides)
        return data

    def test_comptes_exportes_sont_des_erreurs_dures_non_derogeables(self):
        for compte in (self.compte_volume, self.compte_forfait):
            with self.subTest(compte=compte.compte):
                validation = workflow._validate_saisie_payload(self.payload(compte), self.user)
                self.assertFalse(validation['valid'])
                self.assertTrue(any(compte.compte in error for error in validation['errors']))
                self.assertFalse(workflow._derogation_accordee(
                    validation, {'derogation_motif': 'Accord direction suffisamment long'}))

    def test_identifiant_vide_ou_mal_forme_donne_une_erreur_lisible(self):
        # Le formulaire controle la ligne pendant la saisie, avant le choix du compte : compte_id = ''
        for champ, libelle in (('base_id', 'Base'), ('journal_id', 'Journal'), ('compte_id', 'Compte cat')):
            for valeur in ('', None, 'pas-un-uuid'):
                with self.subTest(champ=champ, valeur=valeur):
                    v = workflow._validate_saisie_payload(
                        self.payload(self.compte_normal, **{champ: valeur}), self.user)
                    self.assertFalse(v['valid'])
                    self.assertTrue(any(e.startswith(libelle) for e in v['errors']), v['errors'])

    def test_api_valider_sans_compte_repond_en_json(self):
        request = RequestFactory().post(
            '/comptabilite/saisie-workflow/api/valider/',
            json.dumps(self.payload(self.compte_normal, compte_id='')), content_type='application/json')
        request.user = self.user
        reponse = workflow.api_saisie_comptable_validate(request)
        self.assertEqual(reponse.status_code, 200)
        self.assertIn('Compte cat obligatoire : le choisir dans la liste.', json.loads(reponse.content)['errors'])

    def test_621102_out_seulement(self):
        compte = Compte.objects.create(compte='621102', nom_compte='Indemnites', organisation=self.org)
        validation = workflow._validate_saisie_payload(self.payload(compte), self.user)   # montant_in=100
        self.assertTrue(any('Out seulement' in e for e in validation['errors']))

    def test_pers_efface_hors_00pers(self):
        validation = workflow._validate_saisie_payload(
            self.payload(self.compte_normal, pers='RAKOTO Jean'), self.user)
        self.assertTrue(any('PERS efface' in w for w in validation['warnings']))
        normalized = validation.get('normalized') or {}
        if normalized:
            self.assertEqual(normalized['pers'], '')

    def test_seule_la_date_recue_suffit(self):
        # le formulaire n'envoie plus que la date recue : la date du mouvement la suit
        payload = self.payload(self.compte_normal, date_m='', date_rec='2026-01-01')
        validation = workflow._validate_saisie_payload(payload, self.user)
        self.assertFalse(any('Date' in e for e in validation['errors']))
        normalized = validation.get('normalized') or {}
        if normalized:
            self.assertEqual(str(normalized['date_m']), '2026-01-01')
            self.assertEqual(str(normalized['date_rec']), '2026-01-01')
        sans_date = workflow._validate_saisie_payload(
            self.payload(self.compte_normal, date_m='', date_rec=''), self.user)
        self.assertTrue(any('Date reçu invalide' in e for e in sans_date['errors']))

    def test_annee_sur_deux_chiffres_refusee(self):
        # 0026-12-21 : DiameX recevait DateM 01/12/0026 et Rec 1
        v = workflow._validate_saisie_payload(
            self.payload(self.compte_normal, date_m='', date_rec='0026-12-21'), self.user)
        self.assertTrue(any('année 0026 invalide' in e for e in v['errors']))
        from types import SimpleNamespace
        from datetime import date
        from apps.accounting.views_export_access import _validate_access_tiers_requirements
        erreurs = _validate_access_tiers_requirements(
            SimpleNamespace(date_rec=date(26, 12, 21)), 'CVTN', '606100', None, 295)
        self.assertTrue(any('année invalide' in e for e in erreurs))

    def test_pers_est_obligatoire_pour_le_compte_00pers_et_ses_sous_comptes(self):
        for compte in (self.compte_pers, self.compte_pers_secondaire):
            with self.subTest(compte=compte.compte, pers='vide'):
                validation = workflow._validate_saisie_payload(self.payload(compte), self.user)
                self.assertTrue(any('PERS' in error for error in validation['errors']))
            with self.subTest(compte=compte.compte, pers='renseigne'):
                validation = workflow._validate_saisie_payload(
                    self.payload(compte, pers='RAKOTO Jean'), self.user)
                self.assertFalse(any('PERS' in error for error in validation['errors']))

    def test_pers_est_obligatoire_aussi_quand_00pers_est_le_journal(self):
        payload = self.payload(
            self.compte_normal, journal_id=str(self.journal_pers.id), pers='',
        )
        validation = workflow._validate_saisie_payload(payload, self.user)
        self.assertTrue(any('PERS' in error for error in validation['errors']))

        payload['pers'] = 'RAKOTO Jean'
        validation = workflow._validate_saisie_payload(payload, self.user)
        self.assertFalse(any('PERS' in error for error in validation['errors']))

    def test_page_ne_propose_pas_les_comptes_exportes(self):
        Journal.objects.filter(code__iexact='00PERS').delete()
        request = RequestFactory().get('/comptabilite/saisie-workflow/')
        request.user = self.user
        with patch.object(workflow, 'render', return_value=HttpResponse()) as render_mock, \
                patch.object(workflow, '_get_scoped_saisie_queryset',
                             return_value=workflow.SaisieComptable.objects.none()):
            workflow.saisie_comptable_workflow(request)
        context = render_mock.call_args.args[2]
        codes = {item['compte'] for item in json.loads(context['comptes_json'])}
        self.assertNotIn('707401', codes)
        self.assertNotIn('748411', codes)
        journaux = {item['code'] for item in json.loads(context['journaux_json'])}
        self.assertIn('00PERS', journaux)
        self.assertTrue(Journal.objects.filter(
            base=self.base, code__iexact='00PERS').exists())
        self.assertIn('ouvrages_json', context)

    def test_page_propose_les_surnoms_des_employes_actifs(self):
        from datetime import timedelta
        from apps.employees.models import Employe

        employe = Employe.objects.create(
            nom_employe='Jean Rakoto', nom='Rakoto', prenom='Jean', surnom='RAKOTO',
            base=self.base,
        )
        Employe.objects.create(
            nom_employe='Ancien Employé', nom='Ancien', surnom='ANCIEN',
            base=self.base, date_debauchage=timezone.now().date() - timedelta(days=1),
        )
        autre_org = Organisation.objects.create(nom_organisation='ZzAutreOrganisation')
        autre_base = Base.objects.create(nom_base='ZzAutreBase', organisation=autre_org)
        Employe.objects.create(
            nom_employe='Autre Organisation', nom='Organisation', surnom='AUTRE',
            base=autre_base,
        )

        request = RequestFactory().get('/comptabilite/saisie-workflow/')
        request.user = SimpleNamespace(
            is_authenticated=True, is_superuser=False, employe=employe,
        )
        with patch.object(workflow, 'render', return_value=HttpResponse()) as render_mock, \
                patch.object(workflow, '_get_scoped_saisie_queryset',
                             return_value=workflow.SaisieComptable.objects.none()):
            workflow.saisie_comptable_workflow(request)

        context = render_mock.call_args.args[2]
        suggestions = json.loads(context['employes_pers_json'])
        self.assertEqual([item['value'] for item in suggestions], ['RAKOTO'])
        self.assertEqual(suggestions[0]['label'], 'Jean Rakoto (ZzWorkflowBase)')

    def test_autocomplete_fournisseurs_sans_limite_a_500(self):
        Fournisseur.objects.bulk_create([
            Fournisseur(
                idxls=900000 + index,
                nom_fournisseur=f'ZzPagination {index:03d}',
            )
            for index in range(1, 506)
        ])
        request = RequestFactory().get('/comptabilite/saisie-workflow/')
        request.user = self.user
        with patch.object(workflow, 'render', return_value=HttpResponse()) as render_mock, \
                patch.object(workflow, '_get_scoped_saisie_queryset',
                             return_value=workflow.SaisieComptable.objects.none()):
            workflow.saisie_comptable_workflow(request)

        context = render_mock.call_args.args[2]
        fournisseurs = json.loads(context['fournisseurs_json'])
        labels = {item['label'] for item in fournisseurs}
        self.assertGreaterEqual(len(fournisseurs), 505)
        self.assertIn('900505 - ZzPagination 505', labels)

    def test_api_points_eau_retourne_les_idxls(self):
        type_ouvrage = TypeOuvrage.objects.create(nom_type_ouvrage='ZzWorkflowApiType')
        ouvrage = Ouvrage.objects.create(nom_ouvrage='ZzWorkflowApiOuvrage', type_ouvrage=type_ouvrage)
        type_point = TypePointEau.objects.create(nom_type='BF')
        point = PointEau.objects.create(
            ouvrage=ouvrage, type_point_eau=type_point, idxls='42',
            nomabonne='Abonne API', datebranchement=timezone.now())
        PointEau.objects.create(
            ouvrage=ouvrage, type_point_eau=type_point, idxls=None,
            nomabonne='Sans IDXLS', datebranchement=timezone.now())

        request = RequestFactory().get('/api/points-eau/', {'ouvrage_id': str(ouvrage.id)})
        request.user = self.user
        response = workflow.api_saisie_indemnites_points(request)
        self.assertEqual(response.status_code, 200)
        data = json.loads(response.content)
        self.assertEqual(data['count'], 1)
        self.assertEqual(data['points_eau'][0]['id'], str(point.id))
        self.assertEqual(data['points_eau'][0]['idxls'], '42')

    def test_selection_621102_exige_ouvrage_et_idxls_dans_le_libelle(self):
        type_ouvrage = TypeOuvrage.objects.create(nom_type_ouvrage='ZzWorkflowType')
        ouvrage = Ouvrage.objects.create(nom_ouvrage='ZzWorkflowOuvrage', type_ouvrage=type_ouvrage)
        type_point = TypePointEau.objects.create(nom_type='BF')
        point = PointEau.objects.create(
            ouvrage=ouvrage, type_point_eau=type_point, idxls='42',
            nomabonne='Abonne test', datebranchement=timezone.now())
        description = f'Abone test_Indemnité RBF{point.idxls}_{ouvrage.nom_ouvrage}'
        payload = self.payload(
            self.compte_indemnite,
            description=description,
            indemnite_ouvrage_id=str(ouvrage.id),
            indemnite_point_eau_id=str(point.id),
            indemnite_nom_abonne='Abone test',
            indemnite_type='RBF',
        )

        with patch.object(workflow, '_get_scoped_ouvrages_queryset', return_value=Ouvrage.objects.all()), \
                patch.object(workflow, '_get_scoped_points_eau_queryset', return_value=PointEau.objects.all()):
            validation = workflow._validate_saisie_payload(payload, self.user)
            self.assertNotIn('Ouvrage 621102 invalide ou non autorise.', validation['errors'])
            self.assertNotIn('Point d\'eau 621102 invalide, sans IDXLS ou non autorise.', validation['errors'])
            self.assertFalse(any('doit contenir' in error for error in validation['errors']))

            from apps.accounting.extracteurs_description import extraire_ouvrage_et_mois_generique
            extraction = extraire_ouvrage_et_mois_generique(description, '621102')
            self.assertEqual(extraction['ouvrage_obj'].id, ouvrage.id)
            self.assertEqual(extraction['point_eau_idxls'], '42')

            payload['description'] = 'Libelle sans les coordonnees'
            validation = workflow._validate_saisie_payload(payload, self.user)
            self.assertTrue(any('nom de l\'ouvrage' in error for error in validation['errors']))
            self.assertTrue(any('IDXLS' in error for error in validation['errors']))

    def test_resolution_abonne_cree_puis_reutilise_le_fournisseur(self):
        from apps.accounting.saisie_indemnites import (
            prochain_idxls_disponible,
            resoudre_ou_creer_fournisseur_abonne,
        )

        type_ouvrage = TypeOuvrage.objects.create(nom_type_ouvrage='ZzWorkflowServiceType')
        ouvrage = Ouvrage.objects.create(nom_ouvrage='ZzWorkflowServiceOuvrage', type_ouvrage=type_ouvrage)
        nom = f'Abone Service {self._testMethodName}'
        attendu = prochain_idxls_disponible()

        fournisseur, created = resoudre_ou_creer_fournisseur_abonne(nom, ouvrage)
        self.assertTrue(created)
        self.assertEqual(fournisseur.idxls, attendu)
        self.assertEqual(fournisseur.adresse, ouvrage.nom_ouvrage)
        self.assertEqual(fournisseur.nom_fournisseur, nom)

        nombre = Fournisseur.objects.count()
        meme_fournisseur, created = resoudre_ou_creer_fournisseur_abonne(nom, ouvrage)
        self.assertFalse(created)
        self.assertEqual(meme_fournisseur.id, fournisseur.id)
        self.assertEqual(Fournisseur.objects.count(), nombre)

    def test_api_abonne_renvoie_le_code_et_le_libelle_pmh(self):
        type_ouvrage = TypeOuvrage.objects.create(nom_type_ouvrage='ZzWorkflowApiPmhType')
        ouvrage = Ouvrage.objects.create(nom_ouvrage='ZzWorkflowApiPmhOuvrage', type_ouvrage=type_ouvrage)
        type_point = TypePointEau.objects.create(nom_type='PMH')
        point = PointEau.objects.create(
            ouvrage=ouvrage, type_point_eau=type_point, idxls='77',
            nomabonne='Abonne API PMH', datebranchement=timezone.now())
        payload = {
            'indemnite_ouvrage_id': str(ouvrage.id),
            'indemnite_point_eau_id': str(point.id),
            'indemnite_nom_abonne': 'Abonne API PMH',
            'indemnite_type': 'PMH',
        }
        request = RequestFactory().post(
            '/api/abonne/', data=json.dumps(payload), content_type='application/json')
        request.user = self.user

        response = workflow.api_saisie_indemnites_abonne(request)
        self.assertEqual(response.status_code, 200, response.content)
        data = json.loads(response.content)
        self.assertTrue(data['created'])
        self.assertTrue(data['fournisseur_code'].isdigit())
        self.assertEqual(
            data['description'],
            f'Abonne API PMH_Indemnité PMH77_{ouvrage.nom_ouvrage}',
        )
        fournisseur = Fournisseur.objects.get(id=data['fournisseur_id'])
        self.assertEqual(fournisseur.adresse, ouvrage.nom_ouvrage)

    def test_enregistrement_621102_remplit_fournisseur_et_extrait_pmh(self):
        from apps.accounting.extracteurs_description import extraire_ouvrage_et_mois_generique
        from apps.accounting.models import SaisieComptable

        type_ouvrage = TypeOuvrage.objects.create(nom_type_ouvrage='ZzWorkflowSaveType')
        ouvrage = Ouvrage.objects.create(nom_ouvrage='ZzWorkflowSaveOuvrage', type_ouvrage=type_ouvrage)
        type_point = TypePointEau.objects.create(nom_type='PMH')
        point = PointEau.objects.create(
            ouvrage=ouvrage, type_point_eau=type_point, idxls='88',
            nomabonne='Abonne Save', datebranchement=timezone.now())
        description = f'Abonne Save_Indemnité PMH88_{ouvrage.nom_ouvrage}'
        payload = self.payload(
            self.compte_indemnite,
            mode='brouillon',
            description=description,
            montant_in='0',
            montant_out='100',
            fournisseur='',
            indemnite_ouvrage_id=str(ouvrage.id),
            indemnite_point_eau_id=str(point.id),
            indemnite_nom_abonne='Abonne Save',
            indemnite_type='PMH',
        )
        request = RequestFactory().post(
            '/comptabilite/saisie-workflow/api/enregistrer/',
            data=json.dumps(payload), content_type='application/json')
        request.user = self.user

        response = workflow.api_saisie_comptable_save(request)
        self.assertEqual(response.status_code, 200, response.content)
        data = json.loads(response.content)
        entry = SaisieComptable.objects.get(id=data['entry']['id'])
        fournisseur = Fournisseur.objects.get(idxls=int(entry.fournisseur))
        self.assertEqual(entry.description, description)
        self.assertEqual(fournisseur.nom_fournisseur, 'Abonne Save')
        self.assertEqual(fournisseur.adresse, ouvrage.nom_ouvrage)
        self.assertEqual(entry.fournisseur, str(fournisseur.idxls))

        extraction = extraire_ouvrage_et_mois_generique(entry.description, '621102')
        self.assertEqual(extraction['ouvrage_obj'].id, ouvrage.id)
        self.assertEqual(extraction['point_eau_idxls'], '88')

    def test_validation_cree_temporaire_sans_ligne_saisie_valide(self):
        from apps.accounting.models import DiameXTemporaire, SaisieComptable

        type_ouvrage = TypeOuvrage.objects.create(nom_type_ouvrage='ZzWorkflowDirectType')
        ouvrage = Ouvrage.objects.create(
            nom_ouvrage='ZzWorkflowDirectOuvrage', type_ouvrage=type_ouvrage)
        type_point = TypePointEau.objects.create(nom_type='PMH')
        point = PointEau.objects.create(
            ouvrage=ouvrage, type_point_eau=type_point, idxls='91',
            nomabonne='Abonne Direct', datebranchement=timezone.now())
        description = f'Abonne Direct_Indemnité PMH91_{ouvrage.nom_ouvrage}'
        payload = self.payload(
            self.compte_indemnite,
            mode='valider',
            description=description,
            montant_in='0',
            montant_out='100',
            fournisseur='',
            indemnite_ouvrage_id=str(ouvrage.id),
            indemnite_point_eau_id=str(point.id),
            indemnite_nom_abonne='Abonne Direct',
            # le controle plafond/forfaitaire n'est pas l'objet de ce test
            derogation_motif='Test : controle des indemnites hors sujet',
            indemnite_type='PMH',
        )
        request = RequestFactory().post(
            '/comptabilite/saisie-workflow/api/enregistrer/',
            data=json.dumps(payload), content_type='application/json')
        request.user = self.user

        response = workflow.api_saisie_comptable_save(request)
        self.assertEqual(response.status_code, 200, response.content)
        data = json.loads(response.content)
        self.assertTrue(data['success'])
        self.assertIn('transaction', data)
        self.assertFalse(SaisieComptable.objects.exists())

        transaction = DiameXTemporaire.objects.get()
        self.assertEqual(transaction.statut, 'valide')
        self.assertEqual(transaction.journal_code, 'ZW')
        self.assertEqual(transaction.type_transaction, 'depense')
        self.assertEqual(transaction.compte_code, '621102')
        self.assertEqual(transaction.fournisseur.nom_fournisseur, 'Abonne Direct')
        self.assertIn(str(transaction.fournisseur.idxls), transaction.notes)
        self.assertIn('fournisseur_nom', transaction.notes)

    def test_validation_avec_articles_conserve_stock_et_cree_temporaire(self):
        from apps.accounting.models import DiameXTemporaire, SaisieComptable
        from apps.planning.models import Designation, TypeDesignation

        compte_achat = Compte.objects.create(
            compte='601100', nom_compte='Achats test', organisation=self.org, achat=True)
        designation = Designation.objects.create(
            nom='Article test', type_designation=TypeDesignation.objects.create(nom='Type test'),
            prix_unitaire=1000,
        )
        payload = self.payload(
            compte_achat,
            mode='valider',
            description='Achat avec article',
            montant_in='0',
            montant_out='1000',
            articles=[{
                'designation_id': str(designation.id),
                'mode': 'stock',
                'quantite': '1',
                'quantite_recue': '1',
                'prix_unitaire': '1000',
            }],
        )
        request = RequestFactory().post(
            '/comptabilite/saisie-workflow/api/enregistrer/',
            data=json.dumps(payload), content_type='application/json')
        request.user = self.user

        with patch.object(workflow, 'appliquer_effets') as effets_mock:
            response = workflow.api_saisie_comptable_save(request)

        self.assertEqual(response.status_code, 200, response.content)
        data = json.loads(response.content)
        self.assertTrue(data['success'])
        effets_mock.assert_called_once()
        entry = SaisieComptable.objects.get(id=data['entry']['id'])
        self.assertEqual(entry.statut, 'valide')
        self.assertEqual(entry.articles.count(), 1)
        transaction = DiameXTemporaire.objects.get()
        self.assertEqual(transaction.statut, 'valide')
        self.assertEqual(transaction.compte_code, '601100')
        self.assertEqual(transaction.type_transaction, 'depense')

    def test_finalize_conserve_le_fournisseur_access_dans_les_notes(self):
        from unittest.mock import MagicMock
        from apps.accounting import views_export_access as export_views
        from apps.accounting.models import DiameXTemporaire

        transaction = DiameXTemporaire.objects.create(
            type_transaction='depense', description='Transaction test', montant_out=100,
            compte_code='601100', statut='valide',
            notes=json.dumps({
                'source_saisie_id': 'source-1',
                'fournisseur_code': '107',
                'fournisseur_nom': 'Ancien nom',
            }),
        )
        base = SimpleNamespace(base_diamex='Base1.accdb')
        fake_model = MagicMock()
        fake_model.objects.all.return_value.get.return_value = base
        request = RequestFactory().post(
            '/comptabilite/temporaire/api/export/finalize/',
            data=json.dumps({
                'base_id': '1',
                'prog': 'PROG1',
                'results': [{
                    'transaction_id': transaction.id,
                    'access_id': 501,
                    'success': True,
                    'fournisseur_access': {
                        'code': 108,
                        'nom': 'Abonné Access',
                        'table': 'Tiers',
                    },
                }],
            }),
            content_type='application/json',
        )
        request.user = SimpleNamespace(is_authenticated=True, is_superuser=True, is_staff=True)

        with patch.object(export_views, 'EmployeBaseDiameX', fake_model):
            response = export_views.export_to_access_finalize.__wrapped__(request)

        self.assertEqual(response.status_code, 200, response.content)
        transaction.refresh_from_db()
        self.assertEqual(transaction.statut, 'exporte')
        notes = json.loads(transaction.notes)
        self.assertEqual(notes['source_saisie_id'], 'source-1')
        self.assertEqual(notes['fournisseur_code'], '107')
        self.assertEqual(notes['fournisseur_nom'], 'Ancien nom')
        self.assertEqual(notes['fournisseur_access_code'], '108')
        self.assertEqual(notes['fournisseur_access_table'], 'Tiers')

    def test_page_expose_ouvrage_type_et_indemnite_pour_autocomplete(self):
        type_ouvrage = TypeOuvrage.objects.create(nom_type_ouvrage='AEPG')
        ouvrage = Ouvrage.objects.create(
            nom_ouvrage='ZzRegleAutocomplete', type_ouvrage=type_ouvrage)
        request = RequestFactory().get('/comptabilite/saisie-workflow/')
        request.user = self.user

        with patch.object(workflow, 'render', return_value=HttpResponse()) as render_mock, \
                patch.object(workflow, '_get_scoped_ouvrages_queryset',
                             return_value=Ouvrage.objects.filter(id=ouvrage.id)), \
                patch.object(workflow, '_get_scoped_saisie_queryset',
                             return_value=workflow.SaisieComptable.objects.none()):
            workflow.saisie_comptable_workflow(request)

        context = render_mock.call_args.args[2]
        data = json.loads(context['ouvrages_json'])
        self.assertEqual(data, [{
            'id': str(ouvrage.id),
            'nom': ouvrage.nom_ouvrage,
            'type': 'AEPG',
            'indemnite_type': 'RBF',
        }])

    def test_validation_621102_refuse_un_type_incompatible(self):
        type_ouvrage = TypeOuvrage.objects.create(nom_type_ouvrage='AEPG')
        ouvrage = Ouvrage.objects.create(
            nom_ouvrage='ZzRegleValidation', type_ouvrage=type_ouvrage)
        type_point = TypePointEau.objects.create(nom_type='BF')
        point = PointEau.objects.create(
            ouvrage=ouvrage, type_point_eau=type_point, idxls='43',
            nomabonne='Abonne incompatible', datebranchement=timezone.now())
        payload = self.payload(
            self.compte_indemnite,
            description=f'Abonne incompatible_Indemnité PMH43_{ouvrage.nom_ouvrage}',
            indemnite_ouvrage_id=str(ouvrage.id),
            indemnite_point_eau_id=str(point.id),
            indemnite_nom_abonne='Abonne incompatible',
            indemnite_type='PMH',
        )

        with patch.object(workflow, '_get_scoped_ouvrages_queryset', return_value=Ouvrage.objects.all()), \
                patch.object(workflow, '_get_scoped_points_eau_queryset', return_value=PointEau.objects.all()):
            validation = workflow._validate_saisie_payload(payload, self.user)

        self.assertIn(
            "Pour cet ouvrage, le type d'indemnité doit être RBF.",
            validation['errors'],
        )

    def test_api_abonne_accepte_les_types_imposes_par_ouvrage(self):
        cas = (
            ('AEPG', 'BF', 'RBF'),
            ('PPMH', 'PMH', 'PMH'),
            ('FPMH', 'PMH', 'PMH'),
        )
        for index, (type_ouvrage_nom, type_point_nom, indemnite_type) in enumerate(cas, 1):
            with self.subTest(type_ouvrage=type_ouvrage_nom):
                type_ouvrage = TypeOuvrage.objects.create(nom_type_ouvrage=type_ouvrage_nom)
                ouvrage = Ouvrage.objects.create(
                    nom_ouvrage=f'ZzRegleValide{index}', type_ouvrage=type_ouvrage)
                type_point, _ = TypePointEau.objects.get_or_create(nom_type=type_point_nom)
                idxls = str(100 + index)
                point = PointEau.objects.create(
                    ouvrage=ouvrage, type_point_eau=type_point, idxls=idxls,
                    nomabonne=f'Abonne valide {index}', datebranchement=timezone.now())
                payload = {
                    'indemnite_ouvrage_id': str(ouvrage.id),
                    'indemnite_point_eau_id': str(point.id),
                    'indemnite_nom_abonne': f'Abonne valide {index}',
                    'indemnite_type': indemnite_type,
                }
                request = RequestFactory().post(
                    '/api/abonne/', data=json.dumps(payload), content_type='application/json')
                request.user = self.user

                response = workflow.api_saisie_indemnites_abonne(request)

                self.assertEqual(response.status_code, 200, response.content)
                self.assertIn(
                    f'_Indemnité {indemnite_type}{idxls}_',
                    json.loads(response.content)['description'],
                )

    def test_api_abonne_refuse_type_incompatible_sans_creer_fournisseur(self):
        type_ouvrage = TypeOuvrage.objects.create(nom_type_ouvrage='PPMH')
        ouvrage = Ouvrage.objects.create(
            nom_ouvrage='ZzRegleApiPpmh', type_ouvrage=type_ouvrage)
        type_point = TypePointEau.objects.create(nom_type='PMH')
        point = PointEau.objects.create(
            ouvrage=ouvrage, type_point_eau=type_point, idxls='44',
            nomabonne='Abonné incompatible API', datebranchement=timezone.now())
        nom = f'Abonné incompatible API {self._testMethodName}'
        payload = {
            'indemnite_ouvrage_id': str(ouvrage.id),
            'indemnite_point_eau_id': str(point.id),
            'indemnite_nom_abonne': nom,
            'indemnite_type': 'RBF',
        }
        request = RequestFactory().post(
            '/api/abonne/', data=json.dumps(payload), content_type='application/json')
        request.user = self.user

        response = workflow.api_saisie_indemnites_abonne(request)

        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn('PMH', json.loads(response.content)['error'])
        self.assertFalse(Fournisseur.objects.filter(nom_fournisseur=nom).exists())

    def test_api_controle_indemnite_repond_au_paiement_effectif(self):
        from datetime import date
        from apps.billing.models import PaiementForfaitaire
        from apps.core import views_ouvrage_interventions as interventions

        year = timezone.localdate().year
        type_ouvrage = TypeOuvrage.objects.create(nom_type_ouvrage='ZzControleApiType')
        ouvrage = Ouvrage.objects.create(
            nom_ouvrage='ZzControleApiOuvrage', type_ouvrage=type_ouvrage)
        type_point = TypePointEau.objects.create(nom_type='BF')
        point = PointEau.objects.create(
            ouvrage=ouvrage, type_point_eau=type_point, idxls='42',
            nomabonne='Abonné Contrôle', datebranchement=timezone.now())
        PaiementForfaitaire.objects.create(
            point_eau=point, date_facture=date(year, 1, 15), quantite=2,
            prix_unitaire=10000, montant=20000, numeroDiameX='99', baseDiameX='P')
        request = RequestFactory().get('/comptabilite/saisie-workflow/api/indemnite-controle/', {
            'point_eau_id': str(point.id),
            'date_m': f'{year}-06-01',
            'montant_out': '10000',
            'indemnite_nom_abonne': 'Abonné Contrôle',
            'indemnite_type': 'RBF',
        })
        request.user = self.user

        with patch.object(interventions, '_rbf_indemnity_lines_by_ouvrage', return_value={}):
            response = workflow.api_saisie_indemnites_controle(request)

        self.assertEqual(response.status_code, 200, response.content)
        data = json.loads(response.content)
        self.assertTrue(data['success'])
        self.assertEqual(data['status'], 'ok')
        self.assertTrue(data['correspond'])
        self.assertEqual(data['details']['periodes_effectives'], 2)
        self.assertEqual(data['details']['capacite_indemnite'], 20000)
