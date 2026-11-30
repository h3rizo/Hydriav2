import json
import uuid
from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import RequestFactory, SimpleTestCase

from apps.accounting import views
from apps.accounting.models import BaseDiameX
from apps.billing.models import PointageReleveLigne, Releve
from apps.organization.models import Ouvrage


class ApiDetailsRecoupementTests(SimpleTestCase):
    def test_already_pointed_single_transaction_is_returned_without_segments(self):
        ouvrage_id = uuid.uuid4()
        point_eau = SimpleNamespace(
            id=uuid.uuid4(),
            ouvrage_id=ouvrage_id,
            idxls='12',
            nomabonne='Abonne',
            type_point_eau=None,
            datearretbranchement=None,
        )
        releve = SimpleNamespace(
            id=uuid.uuid4(),
            point_eau=point_eau,
            datereleve=date(2025, 1, 15),
            ancienindex=0,
            nouvelindex=10,
            consommation=10,
            montant=100,
            numeroDiameX='42',
            baseDiameX='base-A',
            remarque='',
        )
        entry = SimpleNamespace(
            id=1,
            id_access=42,
            prog='base-A',
            montant_in=100,
            description='Paiement simple',
            compte_code='707401',
            scan=None,
            date_rec=None,
            rec=None,
        )
        ouvrage = SimpleNamespace(id=ouvrage_id, nom_ouvrage='Ouvrage')

        releve_queryset = Mock()
        releve_queryset.exclude.return_value.select_related.return_value = [releve]
        global_queryset = Mock()
        global_queryset.values.return_value.annotate.return_value = []
        global_queryset.select_related.return_value = []
        diamex_scope_queryset = Mock()
        diamex_scope_queryset.filter.return_value = [entry]
        request = RequestFactory().get(
            '/comptabilite/api/details-recoupement-3e/',
            {'ouvrage_id': str(ouvrage_id), 'annee': '2025', 'mois': '2'},
        )
        request.user = SimpleNamespace(is_authenticated=True)

        with (
            patch.object(Releve.objects, 'filter', side_effect=[releve_queryset, global_queryset, global_queryset]),
            patch.object(PointageReleveLigne.objects, 'filter') as pointage_filter,
            patch.object(BaseDiameX.objects, 'filter', return_value=[]),
            patch.object(Ouvrage.objects, 'get', return_value=ouvrage),
            patch.object(views, '_get_user_scope_organisation_ids', return_value=None),
            patch.object(views, '_get_diamex_scope_by_prog', return_value=diamex_scope_queryset),
            patch.object(views, '_get_responsable_scoped_ouvrage_ids', return_value={str(ouvrage_id)}),
            patch.object(views, '_normalize_id_set', return_value={str(ouvrage_id)}),
            patch.object(views, '_build_coupure_periods_by_point', return_value={}),
            patch.object(views, '_is_releve_non_recouvrable', return_value=False),
            patch.object(views, 'build_auto_pointage_suggestions', return_value={}),
        ):
            pointage_filter.return_value.order_by.return_value = []
            response = views.api_details_recoupement_3e(request)

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertTrue(payload['success'])
        self.assertEqual(len(payload['transactions_diamex']), 1)
        self.assertFalse(payload['transactions_diamex'][0]['is_segment'])
        self.assertEqual(payload['transactions_diamex'][0]['montant_in'], 100.0)
