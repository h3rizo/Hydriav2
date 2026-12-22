"""Rapprochement caisse/banque et pointage des tiers (Match ecrit dans Access)."""
import json
import sys
import os
from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from apps.accounting.models import BaseDiameX, SoldesReels
from apps.accounting.services import rapprochements as svc

F = 'Base test.accde'

BACKEND = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if BACKEND not in sys.path:
    sys.path.insert(0, BACKEND)
import diamex_access_rapprochement as acc  # noqa: E402


def ligne(id_access, journal, compte, m_in=0, m_out=0, date_m=date(2026, 10, 1), date_rec=None, **kw):
    return BaseDiameX.objects.create(
        fichier_source=F, id_access=id_access, journal_code=journal, compte_code=compte,
        montant_in=m_in, montant_out=m_out, date_m=date_m, date_rec=date_rec or date_m, **kw)


class CaisseTests(TestCase):
    def setUp(self):
        ligne(1, 'CVTN', '601001', m_in=1000, date_m=date(2026, 9, 1))
        ligne(2, 'CVTN', '601001', m_out=200, date_rec=date(2026, 10, 3))
        ligne(3, 'CVTN', '601001', m_out=50, date_rec=date(2026, 10, 3))
        # cheque emis en octobre, encaisse en novembre
        ligne(4, 'CVTN', '606100', m_out=300, date_rec=date(2026, 10, 20), bank_rec=date(2026, 11, 2))
        ligne(5, '00PERS', '00PERS', m_in=99)
        SoldesReels.objects.create(fichier_source=F, journal='CVTN', date_m=date(2026, 10, 1), ccy=Decimal('750'))

    def test_bankrec_decale_le_mois(self):
        d = svc.donnees_caisse(F, 'CVTN', date(2026, 10, 1))
        self.assertEqual(d['ouverture'], Decimal('1000.00'))
        self.assertEqual(d['cloture'], Decimal('750.00'))
        self.assertEqual(d['ecart'], Decimal('0.00'))
        self.assertEqual([j['cle'] for j in d['jours']], ['2026-10-03'])
        self.assertEqual(len(d['reportees']), 1)
        nov = svc.donnees_caisse(F, 'CVTN', date(2026, 11, 1))
        self.assertEqual(nov['ouverture'], Decimal('750.00'))
        self.assertEqual(nov['cloture'], Decimal('450.00'))
        self.assertTrue(nov['jours'][0]['operations'][0]['decalee'])

    def test_journaux_sans_tiers(self):
        self.assertEqual(svc.journaux_du_fichier(F), ['CVTN'])

    def test_etats_memes_soldes_que_la_page(self):
        etats = svc.etats_rapprochement(F, ['CVTN'], aujourd_hui=date(2030, 1, 1))['CVTN']
        mois_ops = svc.mois_du_journal(F, 'CVTN')
        self.assertTrue(mois_ops)
        for mois in mois_ops:
            d = svc.donnees_caisse(F, 'CVTN', mois)
            self.assertEqual(etats[mois]['cloture'], d['cloture'], mois)
            if d['reel'] is not None:
                self.assertEqual(etats[mois]['ecart'], d['ecart'], mois)
                self.assertEqual(etats[mois]['etat'], 'ok' if d['ecart'] == 0 else 'ecart')
            else:
                self.assertEqual(etats[mois]['etat'], 'sans_reel')

    def test_journal_ferme_si_dernier_solde_nul(self):
        SoldesReels.objects.create(fichier_source=F, journal='BEPI', date_m=date(2025, 4, 1), ccy=Decimal('500'))
        SoldesReels.objects.create(fichier_source=F, journal='BEPI', date_m=date(2025, 5, 1), ccy=Decimal('0'))
        # caisse a 0 en septembre mais encore utilisee en octobre : ouverte
        ligne(30, 'CVHP', '601001', m_in=10, date_m=date(2026, 10, 1))
        SoldesReels.objects.create(fichier_source=F, journal='CVHP', date_m=date(2026, 9, 1), ccy=Decimal('0'))
        # CVTN : 0 saisi pour le mois en cours (decembre) : ignore, novembre = 750
        SoldesReels.objects.create(fichier_source=F, journal='CVTN', date_m=date(2026, 11, 1), ccy=Decimal('750'))
        SoldesReels.objects.create(fichier_source=F, journal='CVTN', date_m=date(2026, 12, 1), ccy=Decimal('0'))
        self.assertEqual(svc.journaux_fermes(F, aujourd_hui=date(2026, 12, 22)), {'BEPI'})
        # BRF : solde non nul mais plus aucune operation depuis plus de 12 mois
        ligne(31, 'BRF', '601001', m_in=10, date_m=date(2025, 4, 1))
        SoldesReels.objects.create(fichier_source=F, journal='BRF', date_m=date(2025, 3, 1), ccy=Decimal('81947.70'))
        self.assertEqual(svc.journaux_fermes(F, aujourd_hui=date(2026, 12, 22)), {'BEPI', 'BRF'})
        self.assertEqual(svc.journaux_fermes(F, aujourd_hui=date(2026, 3, 1)), {'BEPI'})


class TiersTests(TestCase):
    def setUp(self):
        self.a = ligne(10, '00PERS', '707401', m_in=150, pers='Francklin')
        self.b = ligne(11, '00PERS', '621102', m_out=50, pers='FRANCKLIN ')
        self.c = ligne(12, 'CVTN', '00PERS', m_in=100, pers='FRANCKLIN')
        self.d = ligne(13, 'CVTN', '00PERS', m_in=5, pers='MICKI')

    def test_selection_premier_coche_et_total_nul(self):
        lignes, match = svc.verifier_pointage(F, [self.c.id, self.a.id, self.b.id])
        self.assertEqual(match, 12)
        with self.assertRaisesMessage(ValueError, 'non nul'):
            svc.verifier_pointage(F, [self.a.id, self.c.id])
        with self.assertRaisesMessage(ValueError, 'un seul PERS'):
            svc.verifier_pointage(F, [self.a.id, self.d.id])

    def test_liste_des_tiers(self):
        t = {x['cle']: x for x in svc.tiers_du_fichier(F)}
        self.assertEqual(t['FRANCKLIN']['non_pointees'], 3)
        self.assertEqual(t['FRANCKLIN']['solde_np'], Decimal('0.00'))


class ReglesModificationTests(TestCase):
    def test_montants_figes_si_pointee_ou_validee(self):
        libre = ligne(20, 'CVTN', '601001', m_out=100)
        pointee = ligne(21, 'CVTN', '00PERS', m_out=100, pers='X', match=21)
        validee = ligne(22, 'CVTN', '601001', m_out=100, validation='2.RAF ')
        _, ch, acc_maj = svc.preparer_modification(F, libre.id, {'montant_out': '120', 'description': 'Essence'})
        self.assertEqual(acc_maj, {'Out': '120.00', 'Description': 'Essence'})
        for l in (pointee, validee):
            with self.assertRaisesMessage(ValueError, 'Montant non modifiable'):
                svc.preparer_modification(F, l.id, {'montant_out': '120'})
            # le libelle reste modifiable
            _, ch, _ = svc.preparer_modification(F, l.id, {'description': 'Nouveau', 'montant_out': '100'})
            self.assertEqual(list(ch), ['description'])
        _, ch, acc_maj = svc.preparer_modification(F, validee.id, {'bank_rec': '2026-11-02'})
        self.assertEqual(acc_maj, {'BankRec': '2026-11-02'})
        with self.assertRaisesMessage(ValueError, 'pas les deux'):
            svc.preparer_modification(F, libre.id, {'montant_in': '5'})

    def test_suppression_interdite_si_pointee(self):
        from apps.accounting.verrous_diamex import verifier_suppression
        verifier_suppression(ligne(23, 'CVTN', '601001', m_out=1, validation='1.RP'))
        with self.assertRaisesMessage(ValueError, 'Suppression interdite'):
            verifier_suppression(ligne(24, '00PERS', '601001', m_out=1, pers='X', match=7))


class AccessFaux:
    """Curseur minimal : table DATA en memoire."""
    def __init__(self, data):
        self.data = data
        self.rowcount = -1
        self._rows = []

    def execute(self, sql, params=()):
        if sql.startswith('SELECT [ID], [Journal]'):
            self._rows = [(i, *self.data[i]) for i in params if i in self.data]
        elif sql.startswith('UPDATE [DATA] SET [Match] = ? WHERE [Match] IS NULL'):
            match, *ids = params
            self.rowcount = 0
            for i in ids:
                if self.data[i][5] is None:
                    self.data[i] = (*self.data[i][:5], match)
                    self.rowcount += 1
        return self

    def fetchall(self):
        return self._rows


class AgentAccessTests(TestCase):
    def test_pointer_controle_dans_access(self):
        data = {10: ('00PERS', '707401', 'FRANCKLIN', 150, 0, None),
                11: ('00PERS', '621102', 'FRANCKLIN', 0, 50, None),
                12: ('CVTN', '00PERS', 'FRANCKLIN', 100, 0, None)}
        cur = AccessFaux(data)
        with self.assertRaisesMessage(ValueError, 'non nul'):
            acc.pointer_tiers(cur, [12, 10], 12)
        self.assertEqual(acc.pointer_tiers(cur, [12, 10, 11], 12)['updated'], 3)
        self.assertEqual({v[5] for v in data.values()}, {12})
        with self.assertRaisesMessage(ValueError, 'deja pointees'):
            acc.pointer_tiers(cur, [12, 10], 12)

    def test_modification_montant_refusee_dans_access(self):
        class Cur:
            def __init__(self, row): self.row = row
            def execute(self, sql, params=()): return self
            def fetchone(self): return self.row
        acc.verifier_modification(Cur((None, None)), 5, ['Out'])
        acc.verifier_modification(Cur((9, '2.RAF')), 5, ['Description'])
        with self.assertRaisesMessage(ValueError, 'pointee'):
            acc.verifier_modification(Cur((9, None)), 5, ['In'])
        with self.assertRaisesMessage(ValueError, 'validee'):
            acc.verifier_modification(Cur((None, '1.RP')), 5, ['Out'])


# urls completes de hydria non importables en local (billing) : celles de la compta seules
from django.urls import include, path  # noqa: E402
urlpatterns = [path('comptabilite/', include('apps.accounting.urls')), path('', include('apps.core.urls')),]


@override_settings(ROOT_URLCONF=__name__)
class ApiTests(TestCase):
    def setUp(self):
        from apps.employees.models import EmployeBaseDiameX
        self.user = get_user_model().objects.create_superuser('rap', 'r@x.mg', 'x')
        self.client.force_login(self.user)
        from apps.employees.models import Employe
        from apps.organization.models import Base, Organisation
        org = Organisation.objects.create(nom_organisation='ZzRapprochement')
        base = Base.objects.create(nom_base='ZzRapBase', organisation=org)
        emp = Employe.objects.create(nom_employe='Rap', nom='Rap', surnom='RAP', base=base)
        self.base = EmployeBaseDiameX.objects.create(employe=emp, chemin_base_diamex='C:/x', base_diamex=F)
        ligne(1, 'CVTN', '601001', m_in=1000)
        self.a = ligne(10, '00PERS', '707401', m_in=150, pers='FRANCKLIN')
        self.c = ligne(12, 'CVTN', '00PERS', m_in=150, pers='FRANCKLIN')
        ligne(14, '00PERS', '621102', m_out=5, pers='SOLDE', match=14)   # tout pointe : masque

    def test_bases_sans_ancien_fichier(self):
        from apps.employees.models import EmployeBaseDiameX
        EmployeBaseDiameX.objects.create(employe=self.base.employe, chemin_base_diamex='C:/x',
                                         base_diamex='Ancien nom dec25.accde')
        self.assertEqual([b.base_diamex for b in svc.bases_utilisateur(self.user)], [F])

    def test_pointage_puis_depointage(self):
        if self.base is None:
            self.skipTest('Employe non creable dans cette base de test')
        url = '/comptabilite/pointage-tiers/api/'
        corps = {'base': str(self.base.id), 'ids': [self.c.id, self.a.id]}
        p = self.client.post(url + 'preparer/', json.dumps(corps), content_type='application/json').json()
        self.assertEqual(p['agent'], {'ids': [12, 10], 'match': 12})
        f = self.client.post(url + 'finaliser/', json.dumps(corps), content_type='application/json').json()
        self.assertTrue(f['success'])
        self.a.refresh_from_db()
        self.assertEqual(self.a.match, 12)
        corps = {'base': str(self.base.id), 'action': 'depointer', 'match': 12}
        self.assertTrue(self.client.post(url + 'finaliser/', json.dumps(corps), content_type='application/json').json()['success'])
        self.a.refresh_from_db()
        self.assertIsNone(self.a.match)

    def test_solde_reel_et_pages(self):
        if self.base is None:
            self.skipTest('Employe non creable dans cette base de test')
        corps = {'base': str(self.base.id), 'journal': 'CVTN', 'mois': '2026-10', 'montant': '1 000,5'}
        url = '/comptabilite/rapprochement-caisse/api/solde/'
        p = self.client.post(url + 'preparer/', json.dumps(corps), content_type='application/json').json()
        self.assertEqual(p['agent']['montant'], '1000.50')
        self.assertTrue(self.client.post(url + 'finaliser/', json.dumps(corps), content_type='application/json').json()['success'])
        self.assertEqual(SoldesReels.objects.get(fichier_source=F, journal='CVTN').ccy, Decimal('1000.50'))
        # le gabarit de base exige toutes les routes du site : on verifie le contexte
        from unittest.mock import patch
        from django.http import HttpResponse
        vus = {}

        def faux_render(request, template, context):
            vus[template] = context
            return HttpResponse('ok')
        with patch('apps.accounting.views_rapprochements.render', faux_render):
            self.client.get('/comptabilite/rapprochement-caisse/', {'base': str(self.base.id), 'journal': 'CVTN', 'mois': '2026-10'})
            self.client.get('/comptabilite/pointage-tiers/', {'base': str(self.base.id), 'pers': 'francklin'})
        caisse = vus['accounting/rapprochement_caisse.html']['d']
        self.assertEqual(caisse['reel'], Decimal('1000.50'))
        # CVTN octobre : 1 000 + 150 (retour du tiers) = 1 150 theorique
        self.assertEqual(caisse['cloture'], Decimal('1150.00'))
        self.assertEqual(caisse['ecart'], Decimal('-149.50'))
        tiers = vus['accounting/pointage_tiers_access.html']
        self.assertEqual(tiers['cle'], 'FRANCKLIN')
        self.assertEqual([t['cle'] for t in tiers['tiers']], ['FRANCKLIN'])
        self.assertEqual(len(tiers['d']['non_pointees']), 2)
