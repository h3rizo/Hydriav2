from datetime import date
from decimal import Decimal
from io import BytesIO

import openpyxl
from django.contrib.auth import get_user_model
from django.test import TestCase

from apps.accounting import ddf_calcul
from apps.accounting.models import BaseDiameX
from apps.accounting.models_ddf import DemandeFondsDiame, PrevisionManuelleDiame, SoldeCompteDate
from apps.employees.models import Contrat, Employe, GrilleSalaire, Poste, Salaire
from apps.organization.models import Base, Compte, ConfigDiame, Journal, Organisation

NOV = date(2026, 11, 1)


class DdfTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.org = Organisation.objects.create(nom_organisation='Soakoja')
        cls.base = Base.objects.create(nom_base='Tana', organisation=cls.org, volet='EHATANSKJ')
        cls.carbu = ConfigDiame.objects.create(code_diame='J01CAM', libelle_diame='Carburant motos', mode_prevision='compta_n1')
        cls.vol = ConfigDiame.objects.create(code_diame='Y6VVOL', libelle_diame='Vente eau volumétrique', mode_prevision='compta_n1')
        cls.sal = ConfigDiame.objects.create(code_diame='D12SAS', libelle_diame='Salaire Assistant', codes_generate='D12-Sal.ass.RP')
        cls.irsa = ConfigDiame.objects.create(code_diame='D90IRS', libelle_diame='IRSA')
        cls.mat = ConfigDiame.objects.create(code_diame='B66SMA', libelle_diame='Matériaux maintenance')
        Compte.objects.create(nom_compte='Carburant', compte='606101', organisation=cls.org, config_diame=cls.carbu)
        Compte.objects.create(nom_compte='Vente volume', compte='707401', organisation=cls.org, config_diame=cls.vol)
        c_sal = Compte.objects.create(nom_compte='Salaires', compte='641000', organisation=cls.org, config_diame=cls.sal)
        c_irsa = Compte.objects.create(nom_compte='IRSA', compte='431000', organisation=cls.org, config_diame=cls.irsa)
        poste = Poste.objects.create(nom_poste='Assistante', organisation=cls.org, compte_salaire=c_sal, compte_irsa=c_irsa,
                                     compte_cnaps_fmfp_sante=c_sal)
        emp = Employe.objects.create(nom_employe='LYDIE', nom='R', surnom='LYDIE', base=cls.base)
        cls.contrat = Contrat.objects.create(employe=emp, debut_contrat=date(2024, 1, 1), poste=poste)
        g = GrilleSalaire.objects.create(contrat=cls.contrat, date_salaire=date(2026, 9, 1))
        # save() recalcule net et IRSA depuis le brut : on fixe les montants directement.
        GrilleSalaire.objects.filter(pk=g.pk).update(salaire_net=Decimal('1000000'), irsa=Decimal('20000'))
        for m in (7, 8, 9):
            Salaire.objects.create(grille_salaire=g, date_paiement=date(2026, m, 28), cnaps_paye=Decimal('100'),
                                   fmfp_paye=Decimal('10'), mutuelle_sante_paye=Decimal('5'))
        # Compta de septembre (n-1 pour une demande de novembre) et d'octobre (ignorée)
        for i, (code, out, inn, mois) in enumerate([('606101', 300000, 0, 9), ('606101', 82000, 0, 9),
                                                     ('707401', 0, 4108800, 9), ('606101', 999, 0, 10)]):
            BaseDiameX.objects.create(id_access=i, fichier_source='Tana', date_m=date(2026, mois, 15),
                                      compte_code=code, montant_out=out, montant_in=inn, activ='EHATANSKJ')
        BaseDiameX.objects.create(id_access=99, fichier_source='Fen', date_m=date(2026, 9, 15),
                                  compte_code='606101', montant_out=777, montant_in=0, activ='AUTRE')
        cls.admin = get_user_model().objects.create_superuser('adm', 'a@a.mg', 'x')

    def _demande(self, mois=NOV):
        return DemandeFondsDiame.objects.create(base=self.base, mois_demande=mois, taux_change=Decimal('5000'))

    def test_mois_de_reference(self):
        self.assertEqual(ddf_calcul.mois_en_cours(NOV), date(2026, 10, 1))
        self.assertEqual(ddf_calcul.mois_compta(NOV), date(2026, 9, 1))

    def test_compta_n1_par_base_et_mois(self):
        totaux = {l['code'].code_diame: l['montant'] for l in ddf_calcul.lignes_compta_n1(self.base, NOV)}
        self.assertEqual(totaux['J01CAM'], Decimal('382000'))   # octobre et autre base exclus
        self.assertEqual(totaux['Y6VVOL'], Decimal('-4108800'))  # recette = négatif

    def test_salaires_depuis_la_grille(self):
        lignes, alertes = ddf_calcul.lignes_salaires(self.base, NOV)
        self.assertEqual(alertes, [])
        self.assertEqual({(l['code'].code_diame, l['montant']) for l in lignes},
                         {('D12SAS', Decimal('1000000')), ('D90IRS', Decimal('20000'))})

    def test_employe_debauche_ignore(self):
        poste = self.contrat.poste
        parti = Employe.objects.create(nom_employe='PARTI', nom='P', surnom='PARTI', base=self.base,
                                       date_debauchage=date(2026, 8, 31))
        contrat = Contrat.objects.create(employe=parti, debut_contrat=date(2024, 1, 1), poste=poste)  # sans date de fin
        g = GrilleSalaire.objects.create(contrat=contrat, date_salaire=date(2026, 9, 1))
        GrilleSalaire.objects.filter(pk=g.pk).update(salaire_net=Decimal('500000'), irsa=Decimal('1'))
        Salaire.objects.create(grille_salaire=g, date_paiement=date(2026, 8, 28), cnaps_paye=Decimal('1000'))
        lignes, _ = ddf_calcul.lignes_salaires(self.base, NOV)
        self.assertNotIn('PARTI', ' '.join(l['detail'] for l in lignes))
        # Charges du 3e trimestre : juillet estimé + août payé, rien après son départ.
        charges, _ = ddf_calcul.lignes_charges(self.base, date(2026, 10, 1))
        self.assertEqual([l['montant'] for l in charges if l['detail'].startswith('PARTI')], [Decimal('2000')])

    def test_charges_seulement_les_mois_de_trimestre(self):
        self.assertEqual(ddf_calcul.lignes_charges(self.base, NOV)[0], [])
        lignes, _ = ddf_calcul.lignes_charges(self.base, date(2026, 10, 1))
        self.assertEqual(lignes[0]['montant'], Decimal('345'))  # 3 mois x (100 + 10 + 5)

    def test_synthese_et_fonds_necessaires(self):
        d = self._demande()
        ddf_calcul.recalculer(d)
        SoldeCompteDate.objects.create(base=self.base, numero_compte='512011', date=date(2026, 10, 1), solde=Decimal('2000000'))
        PrevisionManuelleDiame.objects.create(base=self.base, mois=date(2026, 10, 1), code_diame=self.mat, montant=Decimal('500000'))
        PrevisionManuelleDiame.objects.create(base=self.base, mois=NOV, code_diame=self.mat, montant=Decimal('3000000'))
        d.date_soldes = date(2026, 10, 1)
        s = ddf_calcul.synthese(d)
        self.assertEqual(s['solde_previsionnel'], Decimal('1500000'))
        # 382 000 - 4 108 800 + 1 000 000 + 20 000 + 3 000 000
        self.assertEqual(s['total_depenses'], Decimal('293200'))
        self.assertEqual(s['securite'], Decimal('14660.00'))
        self.assertEqual(s['fonds_necessaires'], Decimal('0'))   # solde suffisant

    def test_export_onglets_tableaux_formules(self):
        d = self._demande()
        ddf_calcul.recalculer(d)
        self.client.force_login(self.admin)
        r = self.client.get(f'/comptabilite/demandes-fonds/ddf/{d.id}/export/')
        self.assertEqual(r.status_code, 200)
        wb = openpyxl.load_workbook(BytesIO(r.content))
        self.assertEqual(wb.sheetnames[:5], ['DDF', 'Forfaitaire', 'Prévisions à partir compta', 'Prévisions manuel', 'CompilPrévision'])
        tables = {t for ws in wb for t in ws.tables}
        self.assertTrue({'T_DIAME', 'DATA', 'Prevision_manuel', 'Base_sur_le_mois_precedent', 'Tableau_RH',
                         'Tableau_CNaPS', 'CompilPrévision', 'Solde_dans_les_comptes'} <= tables)
        self.assertTrue(str(wb['CompilPrévision']['B2'].value).startswith('=SUMIF('))
        self.assertEqual(wb.properties.creator, d.soumise_par or 'Comptabilité')

    def test_parcours_pages(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get('/comptabilite/demandes-fonds/').status_code, 200)
        directeur = Poste.objects.create(nom_poste='Directeur', organisation=self.org)
        Employe.objects.create(nom_employe='HERIZO', nom='R', surnom='HERIZO', base=self.base, poste=directeur)
        Employe.objects.create(nom_employe='PARTI', nom='P', surnom='PARTI', base=self.base, poste=directeur,
                               date_debauchage=date(2020, 1, 1))
        self.assertEqual(self.client.get('/comptabilite/demandes-fonds/').context['signataires'], ['HERIZO'])
        r = self.client.post('/comptabilite/demandes-fonds/creer/', {'base': self.base.id, 'mois_demande': '2026-11',
                                                                   'taux_change': '4989,5', 'soumise_par': 'HERIZO'})
        d = DemandeFondsDiame.objects.get()
        self.assertRedirects(r, f'/comptabilite/demandes-fonds/ddf/{d.id}/')
        self.assertEqual((d.taux_change, d.soumise_par), (Decimal('4989.50'), 'HERIZO'))
        # LYDIE (Assistante, poste hors liste) n'est pas proposée et est refusée.
        self.client.post(f'/comptabilite/demandes-fonds/ddf/{d.id}/action/', {'action': 'entete', 'soumise_par': 'LYDIE'})
        d.refresh_from_db()
        self.assertEqual(d.soumise_par, '')
        self.assertTrue(d.lignes.exists())
        for onglet in ('soldes', 'manuel', 'auto', 'ddf'):
            self.assertEqual(self.client.get(f'/comptabilite/demandes-fonds/ddf/{d.id}/?onglet={onglet}').status_code, 200)
        self.client.post(f'/comptabilite/demandes-fonds/ddf/{d.id}/action/',
                         {'action': 'prevision_ajouter', 'mois': '2026-11', 'code_diame': self.mat.id, 'montant': '1 000', 'libelle': 'x'})
        self.assertEqual(PrevisionManuelleDiame.objects.get().montant, Decimal('1000'))

    def test_soldes_par_journal_et_panneaux_de_l_onglet_ddf(self):
        autre = Base.objects.create(nom_base='Fénérive', organisation=self.org, volet='EHAFEN')
        journal = Journal.objects.create(base=self.base, code='CA1', nom_journal='Caisse Tana')
        etranger = Journal.objects.create(base=autre, code='CF1', nom_journal='Caisse Fénérive')
        d = self._demande()
        ddf_calcul.recalculer(d)
        self.client.force_login(self.admin)
        url, action = f'/comptabilite/demandes-fonds/ddf/{d.id}/', f'/comptabilite/demandes-fonds/ddf/{d.id}/action/'

        page = self.client.get(url + '?onglet=soldes').content.decode()
        self.assertIn('CA1 - Caisse Tana', page)
        self.assertNotIn('Caisse Fénérive', page)   # journaux exclusifs à la base

        # Un journal d'une autre base est refusé ; celui de la base renseigne N° et nom.
        self.client.post(action, {'action': 'solde_ajouter', 'journal': etranger.id, 'date': '2026-10-20', 'solde': '5'})
        self.assertFalse(SoldeCompteDate.objects.exists())
        r = self.client.post(action, {'action': 'solde_ajouter', 'journal': journal.id, 'date': '2026-10-20', 'solde': '2 000 000',
                                      'onglet': 'ddf', 'panneau': 'soldes'})
        self.assertRedirects(r, url + '?onglet=ddf&panneau=soldes', fetch_redirect_response=False)
        solde = SoldeCompteDate.objects.get()
        self.assertEqual((solde.numero_compte, solde.nom_compte), ('CA1', 'Caisse Tana'))

        self.client.post(action, {'action': 'solde_modifier', 'id': solde.id, 'solde': '1500000', 'onglet': 'ddf', 'panneau': 'soldes'})
        self.assertEqual(SoldeCompteDate.objects.get().solde, Decimal('1500000'))

        p = PrevisionManuelleDiame.objects.create(base=self.base, mois=date(2026, 10, 1), code_diame=self.mat, montant=Decimal('10'))
        cle = f'reste:{self.mat.id}'
        r = self.client.post(action, {'action': 'prevision_modifier', 'id': p.id, 'montant': '250000', 'libelle': 'Ciment',
                                      'onglet': 'ddf', 'panneau': cle})
        self.assertRedirects(r, f'{url}?onglet=ddf&panneau={cle.replace(":", "%3A")}', fetch_redirect_response=False)
        p.refresh_from_db()
        self.assertEqual((p.montant, p.libelle), (Decimal('250000'), 'Ciment'))

        for panneau in ('soldes', cle, 'prevu', f'prevu:{self.carbu.id}', 'nimporte'):
            self.assertEqual(self.client.get(url, {'onglet': 'ddf', 'panneau': panneau}).status_code, 200)

    def test_validation_par_le_directeur_avant_envoi(self):
        User = get_user_model()
        directeur = Poste.objects.create(nom_poste='Directeur', organisation=self.org)
        u_dir = User.objects.create_user('dir', password='x')
        Employe.objects.create(nom_employe='HERIZO', nom='R', surnom='HERIZO', base=self.base, poste=directeur, user=u_dir)
        autre_org = Organisation.objects.create(nom_organisation='Tehyna')
        u_autre = User.objects.create_user('dir2', password='x')
        Employe.objects.create(nom_employe='X', nom='X', surnom='X', poste=Poste.objects.create(nom_poste='Directeur', organisation=autre_org),
                               base=Base.objects.create(nom_base='T', organisation=autre_org, volet='T'), user=u_autre)
        d = self._demande()
        action = f'/comptabilite/demandes-fonds/ddf/{d.id}/action/'

        def faire(user, **donnees):
            self.client.force_login(user)
            self.client.post(action, donnees)
            d.refresh_from_db()
            return d.statut

        self.assertEqual(faire(self.admin, action='envoyer'), 'brouillon')        # pas encore validée
        self.assertEqual(faire(self.admin, action='soumettre'), 'soumise')
        self.assertEqual(faire(self.admin, action='valider'), 'soumise')         # un superutilisateur n'est pas le Directeur
        self.assertEqual(faire(u_autre, action='valider'), 'soumise')            # Directeur d'une autre organisation
        self.assertEqual(faire(u_dir, action='refuser'), 'soumise')              # motif obligatoire
        self.assertEqual(faire(u_dir, action='refuser', commentaire_validation='Revoir le carburant'), 'brouillon')
        self.assertEqual(d.commentaire_validation, 'Revoir le carburant')
        faire(self.admin, action='soumettre')
        self.assertEqual(faire(u_dir, action='valider'), 'validee')
        self.assertEqual(d.valide_par, u_dir)
        faire(self.admin, action='entete', soumise_par='', taux_change='1')     # contenu verrouillé après validation
        self.assertEqual(d.taux_change, Decimal('5000'))
        self.assertEqual(faire(self.admin, action='envoyer'), 'envoyee')
        self.assertEqual(faire(u_dir, action='rouvrir'), 'brouillon')
        self.assertIsNone(d.valide_par)

    def test_comparaison_avec_la_ddf_precedente(self):
        precedente = self._demande(date(2026, 10, 1))
        PrevisionManuelleDiame.objects.create(base=self.base, mois=date(2026, 10, 1), code_diame=self.mat, montant=Decimal('400'))
        PrevisionManuelleDiame.objects.create(base=self.base, mois=NOV, code_diame=self.mat, montant=Decimal('700'))
        d = self._demande()
        self.client.force_login(self.admin)
        comparaison = self.client.get(f'/comptabilite/demandes-fonds/ddf/{d.id}/?onglet=manuel').context['comparaison']
        self.assertTrue(precedente.pk)
        self.assertEqual([(c['code'].code_diame, c['saisi'], c['avant'], c['ecart']) for c in comparaison],
                         [('B66SMA', Decimal('700'), Decimal('400'), Decimal('300'))])
