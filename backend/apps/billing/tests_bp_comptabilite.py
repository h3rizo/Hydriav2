from datetime import date, datetime

import pytz
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from apps.accounting.models import BaseDiameX
from apps.billing.bp_comptabilite import (
    TYPE_AUTRE,
    TYPE_DEMANDE,
    TYPE_INSTALLATION,
    classer_type_paiement,
)
from apps.billing.models import ModaliteGestion, PointEau, TypePointEau
from apps.organization.models import Organisation, Ouvrage, TypeOuvrage

TZ = pytz.timezone('Indian/Antananarivo')


class ClasserTypePaiementTests(SimpleTestCase):
    def test_demande(self):
        self.assertEqual(classer_type_paiement('Paiement demande installation BP'), TYPE_DEMANDE)
        self.assertEqual(classer_type_paiement('Paiement demande de devis'), TYPE_DEMANDE)

    def test_installation(self):
        self.assertEqual(classer_type_paiement('Paiement installation BP'), TYPE_INSTALLATION)

    def test_inconnu(self):
        self.assertEqual(classer_type_paiement(None), TYPE_AUTRE)


class RapprochementBPTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser('admin_bp2', 'a@example.com', 'x')
        self.client.force_login(self.user)
        org = Organisation.objects.create(
            nom_organisation='Org', type_organisation=Organisation.TYPE_GESTIONNAIRE
        )
        self.ouvrage = Ouvrage.objects.create(
            nom_ouvrage='Vohipeno', type_ouvrage=TypeOuvrage.objects.create(nom_type_ouvrage='Forage')
        )
        ModaliteGestion.objects.create(
            ouvrage=self.ouvrage, type_gestion='privee', gestionnaire=org,
            date_debut=date(2025, 1, 1), modalitepaiement='au_volume',
        )
        self.type_bp = TypePointEau.objects.create(nom_type='Branchement')
        self._rec = 0

    def pe(self, idxls, nom, branche=None):
        return PointEau.objects.create(
            nomabonne=nom, ouvrage=self.ouvrage, type_point_eau=self.type_bp,
            idxls=str(idxls), code_point_eau=f'BP-{idxls}', typeabonne='prive',
            datebranchement=TZ.localize(datetime(*branche, 12)) if branche else None,
        )

    def ecriture(self, description, montant, d=date(2025, 6, 10)):
        self._rec += 1
        return BaseDiameX.objects.create(
            id_access=self._rec, fichier_source='t.accde', prog='B1',
            compte_code='748201', description=description, montant_in=montant,
            date_rec=d, date_m=d,
        )

    def appeler(self, **params):
        response = self.client.get(reverse('billing:api_rapprochement_bp'), params)
        self.assertEqual(response.status_code, 200)
        return response.json()

    def noms(self, data, groupe):
        return sorted(r['nom_abonne'] for r in data['groupes'][groupe])

    def test_trois_groupes_et_ignorance_avant_2025(self):
        self.pe(1, 'Paye Installe', (2025, 7, 1))
        self.pe(2, 'Installe Non Paye', (2025, 8, 1))
        self.pe(3, 'Paye Non Installe')
        self.pe(4, 'Demande Seule')
        self.pe(5, 'Installe 2024', (2024, 11, 5))

        self.ecriture('Paiement pour installation BP_1_Vohipeno', 150000)
        self.ecriture('Paiement demande installation BP_1_Vohipeno', 10000)
        self.ecriture('Paiement pour installation BP_3_Vohipeno', 150000)
        self.ecriture('Paiement demande installation BP_4_Vohipeno', 10000)
        self.ecriture('Paiement pour installation BP_5_Vohipeno', 150000)
        self.ecriture('Paiement pour installation BP_1_Vohipeno', 99999, d=date(2024, 12, 20))

        data = self.appeler()
        self.assertEqual(self.noms(data, 'paye_installe'), ['Paye Installe'])
        self.assertEqual(self.noms(data, 'installe_non_paye'), ['Installe Non Paye'])
        self.assertEqual(self.noms(data, 'paye_non_installe'), ['Paye Non Installe'])
        self.assertEqual(self.noms(data, 'demande_seule'), ['Demande Seule'])

        ligne = data['groupes']['paye_installe'][0]
        self.assertEqual(ligne['montant_installation'], 150000)
        self.assertEqual(ligne['montant_demande'], 10000)
        self.assertEqual(ligne['date_branchement'], '01/07/2025')

        self.assertEqual(data['stats']['installations_avant_annee_ignorees'], 1)
        self.assertEqual(data['stats']['ecritures_avant_annee_ignorees'], 1)
        # l'écriture de 2024 n'est jamais comptée comme paiement
        self.assertEqual(data['stats']['montant_installation_total'], 300000)

    def test_rattachement_par_nom_quand_idxls_absent(self):
        self.pe(1, 'Rakoto Jean', (2025, 7, 1))
        self.pe(2, 'Rabe Marie', (2025, 7, 2))
        self.ecriture('_RAKOTO Jean_Paiement pour installation BP_Vohipeno', 150000)
        self.ecriture('_JEAN Rabé_Paiement pour installation BP_Vohipeno', 150000)

        data = self.appeler()
        self.assertEqual(self.noms(data, 'paye_installe'), ['Rakoto Jean'])
        self.assertEqual(data['stats']['non_rattachees'], 1)

    def test_ecriture_sans_point_eau_est_non_rattachee(self):
        self.pe(1, 'Abonne', (2025, 7, 1))
        self.ecriture('Paiement pour installation BP_99_Vohipeno', 150000)
        self.ecriture('Paiement pour installation BP_1_Inconnuville', 150000)

        data = self.appeler()
        self.assertEqual(data['stats']['non_rattachees'], 2)
        motifs = sorted(l['motif'] for l in data['non_rattachees'])
        self.assertEqual(motifs, [
            "Aucun point d'eau avec cet IDXLS dans l'ouvrage",
            'Ouvrage non reconnu',
        ])
        self.assertEqual(data['groupes']['paye_installe'], [])

    def test_meme_abonne_rattache_par_nom_pour_demande_et_installation(self):
        self.pe(1, 'Rakoto Jean Pierre', (2025, 7, 1))
        self.pe(2, 'Rabe Marie')
        self.ecriture('RAKOTO Jean Pierre_Paiement demande installation BP_Vohipeno', 10000)
        self.ecriture('_Pierre Jean RAKOTO_Paiement pour installation BP_Vohipeno', 150000)

        data = self.appeler()
        ligne = data['groupes']['paye_installe'][0]
        self.assertEqual(ligne['nom_abonne'], 'Rakoto Jean Pierre')
        self.assertEqual(len(ligne['ecritures']), 2)
        self.assertTrue(ligne['ecritures'][1]['par_nom'])  # nom dans un autre ordre
        self.assertEqual(data['stats']['non_rattachees'], 0)

    def test_nom_ambigu_ou_prenom_seul_reste_non_rattache(self):
        self.pe(1, 'Rakoto Jean', (2025, 7, 1))
        self.pe(2, 'Rakoto Jean')
        self.pe(3, 'Rabe Marie Claire', (2025, 7, 1))
        self.ecriture('_Rakoto Jean_Paiement pour installation BP_Vohipeno', 150000)
        self.ecriture('_Marie_Paiement pour installation BP_Vohipeno', 150000)

        data = self.appeler()
        self.assertEqual(data['stats']['non_rattachees'], 2)
        self.assertTrue(all("Nom d'abonné" in l['motif'] for l in data['non_rattachees']))

    def test_seuls_les_abonnes_prives_sont_suivis(self):
        for i, (nom, abonne) in enumerate([
            ('Prive Un', 'prive'), ('Institut Deux', 'institutionnel'), ('Public Trois', 'public'),
        ], start=1):
            pe = self.pe(i, nom, (2025, 7, 1))
            PointEau.objects.filter(id=pe.id).update(typeabonne=abonne)
        self.ecriture('Paiement pour installation BP_1_Vohipeno', 150000)
        self.ecriture('Paiement pour installation BP_2_Vohipeno', 150000)      # institutionnel, par IDXLS
        self.ecriture('_Public Trois_Paiement pour installation BP_Vohipeno', 150000)  # public, par nom

        data = self.appeler()
        self.assertEqual(self.noms(data, 'paye_installe'), ['Prive Un'])
        self.assertEqual(data['groupes']['installe_non_paye'], [])
        self.assertEqual(data['stats']['exclus_type_abonne'], 2)
        # leurs écritures sont écartées sans bruit, pas listées comme « non rattachées »
        self.assertEqual(data['stats']['non_rattachees'], 0)
        self.assertEqual(data['stats']['montant_installation_total'], 150000)

    def test_filtre_ouvrage_limite_a_ceux_de_la_page(self):
        autre = Ouvrage.objects.create(nom_ouvrage='Autre', type_ouvrage=self.ouvrage.type_ouvrage)
        ModaliteGestion.objects.create(
            ouvrage=autre, type_gestion='privee', gestionnaire=self.ouvrage.modalites_gestion.first().gestionnaire,
            date_debut=date(2025, 1, 1), modalitepaiement='au_volume',
        )
        Ouvrage.objects.create(nom_ouvrage='Sans BP', type_ouvrage=self.ouvrage.type_ouvrage)
        self.pe(1, 'Abonne A', (2025, 7, 1))
        PointEau.objects.create(
            nomabonne='Abonne B', ouvrage=autre, type_point_eau=self.type_bp, idxls='1',
            typeabonne='prive', datebranchement=TZ.localize(datetime(2025, 8, 1, 12)),
        )

        data = self.appeler()
        self.assertEqual([o['nom'] for o in data['ouvrages']], ['Autre', 'Vohipeno'])
        self.assertEqual(len(data['groupes']['installe_non_paye']), 2)

        self.ecriture('Paiement pour installation BP_9_Vohipeno', 1000)  # non rattachée, ouvrage Vohipeno
        self.ecriture('Paiement pour installation BP_9_Autre', 1000)  # non rattachée, ouvrage Autre
        self.assertEqual(self.appeler()['stats']['non_rattachees'], 2)
        sur_autre = self.appeler(ouvrage=str(autre.id))
        self.assertEqual([l['ouvrage'] for l in sur_autre['non_rattachees']], ['Autre'])
        self.assertEqual(sur_autre['stats']['non_rattachees'], 1)

        filtre = self.appeler(ouvrage=str(autre.id))
        self.assertEqual(self.noms(filtre, 'installe_non_paye'), ['Abonne B'])
        # la liste du filtre reste complète une fois un ouvrage choisi
        self.assertEqual([o['nom'] for o in filtre['ouvrages']], ['Autre', 'Vohipeno'])

    def test_tuiles_widget_installes_non_payes_et_payes_non_installes(self):
        from django.core.cache import cache
        from apps.core.views_widget import _bp_compta_stats

        cache.clear()
        self.pe(1, 'Installe Non Paye', (2025, 7, 1))
        self.pe(2, 'Paye Non Installe')
        self.pe(3, 'Paye Installe', (2025, 7, 2))
        self.pe(4, 'Installe 2024', (2024, 5, 2))
        self.ecriture('Paiement pour installation BP_2_Vohipeno', 150000)
        self.ecriture('Paiement pour installation BP_3_Vohipeno', 150000)
        # paiement d'installation sans point d'eau, et paiement de demande (ne compte pas)
        self.ecriture('_Nouveau Client_Paiement pour installation BP_77_Vohipeno', 200000)
        self.ecriture('_Autre Client_Paiement demande installation BP_78_Vohipeno', 10000)

        stats = _bp_compta_stats({'ouvrage_ids': [self.ouvrage.id]})
        self.assertEqual(stats['bp_installes_non_payes'], 1)
        self.assertEqual(stats['bp_installes_non_payes_ouvrages'], 1)
        # 1 payé non installé (PE 2) + 1 paiement d'installation sans point d'eau
        self.assertEqual(stats['bp_paiements_sans_installation'], 2)
        self.assertEqual(stats['bp_paiements_sans_installation_ouvrages'], 1)
        self.assertEqual(stats['bp_paiements_sans_installation_montant'], 350000)

        # un périmètre vide ne voit rien
        cache.clear()
        vide = _bp_compta_stats({'ouvrage_ids': []})
        self.assertEqual(vide['bp_installes_non_payes'], 0)
        self.assertEqual(vide['bp_paiements_sans_installation'], 0)

    def test_couple_branchement_et_prive_page_et_widget(self):
        from django.core.cache import cache
        from apps.core.views_widget import _bp_compta_stats

        cache.clear()
        autre_type = TypePointEau.objects.create(nom_type='Kiosque')
        PointEau.objects.create(  # Branchement privé installé non payé
            nomabonne='Prive Un', ouvrage=self.ouvrage, type_point_eau=self.type_bp, idxls='31',
            typeabonne='prive', datebranchement=TZ.localize(datetime(2025, 7, 1, 12)),
        )
        PointEau.objects.create(  # Branchement privé payé non installé
            nomabonne='Prive Deux', ouvrage=self.ouvrage, type_point_eau=self.type_bp, idxls='32',
            typeabonne='prive',
        )
        PointEau.objects.create(  # Branchement mais Public : hors page
            nomabonne='Public', ouvrage=self.ouvrage, type_point_eau=self.type_bp, idxls='33',
            typeabonne='public', datebranchement=TZ.localize(datetime(2025, 7, 1, 12)),
        )
        PointEau.objects.create(  # Privé mais pas un Branchement : hors page
            nomabonne='Kiosque Prive', ouvrage=self.ouvrage, type_point_eau=autre_type, idxls='34',
            typeabonne='prive', datebranchement=TZ.localize(datetime(2025, 7, 1, 12)),
        )
        self.ecriture('Paiement pour installation BP_32_Vohipeno', 150000)

        data = self.appeler()
        self.assertEqual(self.noms(data, 'installe_non_paye'), ['Prive Un'])
        self.assertEqual(self.noms(data, 'paye_non_installe'), ['Prive Deux'])
        self.assertEqual(data['stats']['exclus_type_abonne'], 1)

        stats = _bp_compta_stats({'ouvrage_ids': [self.ouvrage.id]})
        self.assertEqual(stats['bp_installes_non_payes'], 1)
        self.assertEqual(stats['bp_paiements_sans_installation'], 1)

    def test_creation_demande_pose_le_type_prive(self):
        reponse = self.client.post(
            reverse('billing:api_demande_bp_create'),
            {'nom_abonne': 'Nouveau', 'ouvrage_id': str(self.ouvrage.id), 'montant_demande': 1000},
            content_type='application/json',
        )
        self.assertEqual(reponse.status_code, 200, reponse.content)
        self.assertEqual(PointEau.objects.get(nomabonne='Nouveau').typeabonne, 'prive')

    def test_page_contient_les_modals(self):
        response = self.client.get(reverse('billing:demandes_bp'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="modal-details"')
        self.assertContains(response, 'id="modal-libelle"')

    def test_modifier_libelle_rattache_l_ecriture(self):
        self.pe(7, 'Rabe Jean', (2025, 7, 1))
        e = self.ecriture('Paiement pour installation BP_7_Vohipenoo', 150000)  # faute de frappe

        data = self.appeler()
        self.assertEqual(data['stats']['non_rattachees'], 1)

        url = reverse('billing:api_apercu_libelle_bp', args=[e.id])
        apercu = self.client.post(
            url, {'description': 'Paiement pour installation BP_7_Vohipeno'}, content_type='application/json'
        ).json()['apercu']
        self.assertTrue(apercu['rattache'])
        self.assertEqual(apercu['point_eau'], 'Rabe Jean')

        url = reverse('billing:api_modifier_libelle_bp', args=[e.id])
        reponse = self.client.post(
            url, {'description': 'Paiement pour installation BP_7_Vohipeno'}, content_type='application/json'
        )
        self.assertEqual(reponse.status_code, 200)
        e.refresh_from_db()
        self.assertEqual(e.description, 'Paiement pour installation BP_7_Vohipeno')

        data = self.appeler()
        self.assertEqual(data['stats']['non_rattachees'], 0)
        self.assertEqual(self.noms(data, 'paye_installe'), ['Rabe Jean'])

    def test_modifier_libelle_refuse_autre_compte_et_libelle_vide(self):
        autre = BaseDiameX.objects.create(
            id_access=900, fichier_source='t.accde', prog='B1', compte_code='707401',
            description='Paiement volume', montant_in=1, date_rec=date(2025, 6, 1), date_m=date(2025, 6, 1),
        )
        r = self.client.post(
            reverse('billing:api_modifier_libelle_bp', args=[autre.id]),
            {'description': 'x'}, content_type='application/json',
        )
        self.assertEqual(r.status_code, 400)

        e = self.ecriture('Paiement pour installation BP_99_Vohipeno', 1000)
        r = self.client.post(
            reverse('billing:api_modifier_libelle_bp', args=[e.id]),
            {'description': '  '}, content_type='application/json',
        )
        self.assertEqual(r.status_code, 400)


class ExplicationInstalleNonPayeTests(TestCase):
    """Raison d'un BP installé sans paiement d'installation + statistiques de la page."""

    def setUp(self):
        self.user = get_user_model().objects.create_superuser('admin_bp3', 'a3@example.com', 'x')
        self.client.force_login(self.user)
        org = Organisation.objects.create(
            nom_organisation='Org3', type_organisation=Organisation.TYPE_GESTIONNAIRE
        )
        ouvrage = Ouvrage.objects.create(
            nom_ouvrage='Vohipeno', type_ouvrage=TypeOuvrage.objects.create(nom_type_ouvrage='Forage')
        )
        ModaliteGestion.objects.create(
            ouvrage=ouvrage, type_gestion='privee', gestionnaire=org,
            date_debut=date(2025, 1, 1), modalitepaiement='au_volume',
        )
        type_bp = TypePointEau.objects.create(nom_type='Branchement')
        self.pe1 = PointEau.objects.create(
            nomabonne='Gratuit', ouvrage=ouvrage, type_point_eau=type_bp, idxls='1',
            code_point_eau='BP-1', typeabonne='prive', datebranchement=TZ.localize(datetime(2025, 8, 1, 12)),
        )
        self.pe2 = PointEau.objects.create(
            nomabonne='A Regulariser', ouvrage=ouvrage, type_point_eau=type_bp, idxls='2',
            code_point_eau='BP-2', typeabonne='prive', datebranchement=TZ.localize(datetime(2025, 8, 2, 12)),
        )

    def url(self, pe):
        return reverse('billing:api_explication_bp_non_paye', args=[pe.id])

    def rapprochement(self):
        return self.client.get(reverse('billing:api_rapprochement_bp')).json()

    def test_explication_separe_expliques_et_a_regulariser(self):
        r = self.client.post(self.url(self.pe1), {'motif': 'gratuit', 'commentaire': 'Geste social'},
                             content_type='application/json')
        self.assertEqual(r.status_code, 200, r.content)
        data = self.rapprochement()
        self.assertEqual(data['stats']['installe_non_paye'], 2)
        self.assertEqual(data['stats']['installe_non_paye_expliques'], 1)
        self.assertEqual(data['stats']['installe_non_paye_a_regulariser'], 1)
        par_nom = {l['nom_abonne']: l for l in data['groupes']['installe_non_paye']}
        self.assertEqual(par_nom['Gratuit']['explication']['motif'], 'gratuit')
        self.assertIsNone(par_nom['A Regulariser']['explication'])

    def test_motif_invalide_et_autre_sans_commentaire(self):
        for corps in ({'motif': 'inconnu'}, {'motif': 'autre', 'commentaire': ''}):
            r = self.client.post(self.url(self.pe1), corps, content_type='application/json')
            self.assertEqual(r.status_code, 400)

    def test_remplacement_puis_suppression(self):
        self.client.post(self.url(self.pe1), {'motif': 'gratuit'}, content_type='application/json')
        self.client.post(self.url(self.pe1), {'motif': 'paye_avant_2025', 'commentaire': 'Payé en 2024'},
                         content_type='application/json')
        self.assertEqual(self.pe1.explication_bp_non_paye.motif, 'paye_avant_2025')
        self.assertEqual(self.client.delete(self.url(self.pe1)).status_code, 200)
        self.assertEqual(self.rapprochement()['stats']['installe_non_paye_expliques'], 0)

    def test_stats_non_rattachees_installation_et_demande(self):
        for n, texte in enumerate(['_Inconnu_Paiement pour installation BP_99_Vohipeno',
                                   'Paiement demande installation BP_98_Vohipeno'], start=1):
            BaseDiameX.objects.create(
                id_access=900 + n, fichier_source='t.accde', prog='B1', compte_code='748201',
                description=texte, montant_in=20000, date_rec=date(2025, 6, 10), date_m=date(2025, 6, 10),
            )
        stats = self.rapprochement()['stats']
        self.assertEqual(stats['non_rattachees_installation'] + stats['non_rattachees_demande'], stats['non_rattachees'])
