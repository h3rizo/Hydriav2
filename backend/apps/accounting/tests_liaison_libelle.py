"""Tests de la liaison automatique ecriture DiameX -> facture par le libelle (IDXls entre parentheses).

Sans base de donnees : les acces ORM sont remplaces par des doublures.

Lancement : python manage.py test apps.accounting.tests_liaison_libelle \
               --testrunner django.test.runner.DiscoverRunner
"""
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from apps.accounting import liaison_libelle as L
from apps.billing.models import PaiementForfaitaire, Releve

OUVRAGE = SimpleNamespace(id=1, nom_ouvrage='Anjahambe')
POINT = SimpleNamespace(id=7, idxls='40', nomabonne='Rakoto')


def ecriture(description, compte='707401', montant=1000):
    return SimpleNamespace(id=1, id_access=42, prog='P1', description=description, compte_code=compte,
                           montant_in=montant, date_m=date(2026, 11, 20))


def releve(montant=1000, remarque='', pointe=False):
    lignes = Mock()
    lignes.exists.return_value = False
    return SimpleNamespace(
        pk='r1', montant=montant, remarque=remarque, lignes_pointage=lignes,
        numeroDiameX='9' if pointe else None, baseDiameX='P0' if pointe else None)


class LireIdxlsTests(SimpleTestCase):
    def test_formes(self):
        self.assertEqual(L.lire_idxls_libelle('Paiement au volume Anjahambe 03/2026 (40)'), ('unique', '40'))
        self.assertEqual(L.lire_idxls_libelle('Paiement au volume X 03/2026 (40;90)'), ('multiple', ['40', '90']))
        self.assertEqual(L.lire_idxls_libelle('Paiement au volume X 03/2026'), ('aucun', None))
        self.assertEqual(L.lire_idxls_libelle('Paiement au volume X 03/2026 (3 releves)'), ('aucun', None))
        self.assertEqual(L.lire_idxls_libelle('Paiement X (12) [note]'), ('unique', '12'))


class VolumeTests(SimpleTestCase):
    def resoudre(self, description, gros=False, point=POINT, releves=(), montant=1000, mois=3, annee=2026):
        extraction = {'ouvrage_obj': OUVRAGE, 'mois': mois, 'annee': annee}
        with (
            patch('apps.accounting.extracteurs_description.extraire_ouvrage_et_mois_generique',
                  return_value=extraction),
            patch.object(L, 'ecriture_deja_pointee', return_value=False),
            patch.object(L, '_est_gros_ouvrage', return_value=gros),
            patch.object(L, '_point_eau', return_value=(point, None) if point else
                         (None, L._incoherence('idxls_inconnu'))),
            patch.object(Releve.objects, 'filter', return_value=list(releves)) as filtre,
        ):
            resultat = L.resoudre(ecriture(description, montant=montant))
            return resultat, filtre

    def test_lie_la_facture_du_mois_precedent(self):
        r = releve()
        resultat, filtre = self.resoudre('Paiement au volume Anjahambe 03/2026 (40)', releves=[r])
        self.assertEqual(resultat['statut'], L.LIEE)
        self.assertIs(resultat['cible'], r)
        # facture de mars = releve de fevrier
        kwargs = filtre.call_args.kwargs
        self.assertEqual(kwargs['datereleve__gte'], date(2026, 2, 1))
        self.assertEqual(kwargs['datereleve__lt'], date(2026, 3, 1))

    def test_facture_de_janvier_vient_du_releve_de_decembre(self):
        _, filtre = self.resoudre('Paiement au volume Anjahambe 01/2026 (40)', releves=[releve()], mois=1)
        self.assertEqual(filtre.call_args.kwargs['datereleve__gte'], date(2025, 12, 1))

    def test_montant_different_va_en_incoherence(self):
        resultat, _ = self.resoudre('Paiement au volume Anjahambe 03/2026 (40)', releves=[releve(1500)])
        self.assertEqual((resultat['statut'], resultat['motif']), (L.INCOHERENCE, 'montant_different'))

    def test_aucune_facture(self):
        resultat, _ = self.resoudre('Paiement au volume Anjahambe 03/2026 (40)', releves=[])
        self.assertEqual(resultat['motif'], 'aucune_facture')

    def test_releve_coupe(self):
        resultat, _ = self.resoudre('Paiement au volume Anjahambe 03/2026 (40)', releves=[releve(remarque='Coupé')])
        self.assertEqual(resultat['motif'], 'point_coupe')

    def test_facture_deja_pointee(self):
        resultat, _ = self.resoudre('Paiement au volume Anjahambe 03/2026 (40)', releves=[releve(pointe=True)])
        self.assertEqual(resultat['motif'], 'deja_pointe')

    def test_idxls_inconnu(self):
        resultat, _ = self.resoudre('Paiement au volume Anjahambe 03/2026 (40)', point=None)
        self.assertEqual(resultat['motif'], 'idxls_inconnu')

    def test_petit_ouvrage_sans_idxls_est_une_incoherence(self):
        resultat, _ = self.resoudre('Paiement au volume Anjahambe 03/2026', gros=False)
        self.assertEqual((resultat['statut'], resultat['motif']), (L.INCOHERENCE, 'idxls_absent'))

    def test_gros_ouvrage_sans_idxls_reste_a_l_ancien_procede(self):
        resultat, _ = self.resoudre('Paiement au volume Anjahambe 03/2026', gros=True)
        self.assertEqual(resultat['statut'], L.IGNOREE)

    def test_paiements_par_mois_avec_montants_petit_ouvrage_refuse_gros_ouvrage_ancien_procede(self):
        libelle = 'Paiement au volume Anjahambe 12/2025 41400; 01/2026 24200'
        petit, _ = self.resoudre(libelle, gros=False)
        gros, _ = self.resoudre(libelle, gros=True)
        self.assertEqual(petit['motif'], 'plusieurs_factures')
        self.assertEqual(gros['statut'], L.IGNOREE)

    def test_gros_ouvrage_avec_idxls_unique_est_lie(self):
        resultat, _ = self.resoudre('Paiement au volume Anjahambe 03/2026 (40)', gros=True, releves=[releve()])
        self.assertEqual(resultat['statut'], L.LIEE)


class ForfaitaireTests(SimpleTestCase):
    def resoudre(self, description, paiements=(), montant=1000, point=POINT):
        extraction = {'ouvrage_obj': OUVRAGE}
        with (
            patch('apps.accounting.extracteurs_description.extraire_ouvrage_paiement_forfaitaire',
                  return_value=extraction),
            patch.object(L, 'ecriture_deja_pointee', return_value=False),
            patch.object(L, '_point_eau', return_value=(point, None)),
            patch.object(PaiementForfaitaire.objects, 'filter', return_value=list(paiements)),
        ):
            return L.resoudre(ecriture(description, compte='748411', montant=montant))

    @staticmethod
    def paiement(montant=1000, pointe=False):
        return SimpleNamespace(pk='f1', montant=montant, numeroDiameX='9' if pointe else None,
                               baseDiameX='P0' if pointe else None)

    def test_lie_l_unique_paiement_ouvert_de_meme_montant(self):
        p = self.paiement()
        resultat = self.resoudre('Paiement forfaitaire_U_1_1000_Anjahambe (40)', paiements=[p, self.paiement(500, True)])
        self.assertEqual(resultat['statut'], L.LIEE)
        self.assertIs(resultat['cible'], p)

    def test_sans_idxls_l_ancien_procede_n_existe_plus(self):
        resultat = self.resoudre('Paiement forfaitaire_U_1_1000_Anjahambe')
        self.assertEqual((resultat['statut'], resultat['motif']), (L.INCOHERENCE, 'idxls_absent'))

    def test_plusieurs_idxls_refuse(self):
        resultat = self.resoudre('Paiement forfaitaire_U_2_1000_Anjahambe (40;90)')
        self.assertEqual(resultat['motif'], 'plusieurs_factures')

    def test_deux_paiements_identiques_ouverts_est_ambigu(self):
        resultat = self.resoudre('Paiement forfaitaire_U_1_1000_Anjahambe (40)',
                                 paiements=[self.paiement(), self.paiement()])
        self.assertEqual(resultat['motif'], 'facture_ambigue')

    def test_montant_different(self):
        resultat = self.resoudre('Paiement forfaitaire_U_1_1000_Anjahambe (40)', paiements=[self.paiement(2000)])
        self.assertEqual(resultat['motif'], 'montant_different')

    def test_aucun_paiement_ouvert(self):
        resultat = self.resoudre('Paiement forfaitaire_U_1_1000_Anjahambe (40)', paiements=[])
        self.assertEqual(resultat['motif'], 'aucune_facture')


class PerimetreTests(SimpleTestCase):
    def test_ecriture_deja_pointee_n_est_pas_touchee(self):
        with patch.object(L, 'ecriture_deja_pointee', return_value=True):
            self.assertEqual(L.resoudre(ecriture('Paiement au volume Anjahambe 03/2026 (40)'))['statut'], L.IGNOREE)

    def test_autre_compte_ignore(self):
        self.assertEqual(L.resoudre(ecriture('Achat', compte='601000'))['statut'], L.IGNOREE)


class PageIncoherencesTests(SimpleTestCase):
    def test_chaque_motif_a_une_consigne(self):
        from apps.accounting.views_liaison_libelle import QUE_FAIRE
        self.assertEqual(set(L.MOTIFS), set(QUE_FAIRE))

    def test_url_et_gabarit(self):
        from django.template.loader import get_template
        from django.urls import reverse
        self.assertEqual(reverse('accounting:liaisons_libelle'), '/comptabilite/liaisons-libelle/')
        get_template('accounting/liaisons_libelle.html')  # compile le gabarit

    def test_relance_refusee_sans_poste_autorise(self):
        from django.contrib.messages.storage.fallback import FallbackStorage
        from django.test import RequestFactory
        from apps.accounting import views_liaison_libelle as V

        request = RequestFactory().post('/comptabilite/liaisons-libelle/', {'motif': 'idxls_absent'})
        request.user = SimpleNamespace(is_authenticated=True, is_superuser=False, is_active=True)
        request.session = {}
        request._messages = FallbackStorage(request)
        with (
            patch.object(V, 'roles_utilisateur', return_value=[]),
            patch.object(V, '_perimetre', return_value=Mock()),
            patch.object(V.service, 'traiter') as traiter,
        ):
            response = V.liaisons_libelle(request)
        self.assertEqual(response.status_code, 302)
        traiter.assert_not_called()


# ---------------------------------------------------------------------------------------------------------------
# Libelle corrige apres liaison : delier l'ancienne facture, repointer sur la bonne
# ---------------------------------------------------------------------------------------------------------------
from contextlib import nullcontext  # noqa: E402


def entree(description='Paiement au volume Anjahambe 03/2026 (40)', **kw):
    base = dict(pk=1, compte_code='707401', id_access=42, prog='P1', date_m=date(2026, 11, 20), montant_in=1000,
                description=description)
    base.update(kw)
    return SimpleNamespace(**base)


def faux_modele(cible):
    """Doublure de Releve/PaiementForfaitaire : .objects.select_for_update().filter(pk=).first() -> cible."""
    modele = Mock()
    modele.objects.select_for_update.return_value.filter.return_value.first.return_value = cible
    return modele


def facture(numero='42', base='P1', lignes=False):
    obj = SimpleNamespace(numeroDiameX=numero, baseDiameX=base, save=Mock())
    liste = Mock()
    liste.exists.return_value = lignes
    obj.lignes_pointage = liste
    return obj


def liaison(**kw):
    base = dict(statut='liee', empreinte='ancienne', numero_lie='42', base_lie='P1', cible_type='releve',
                cible_id='r-ancien', save=Mock(), detail='', motif='', cible=None)
    base.update(kw)
    return SimpleNamespace(**base)


class EmpreinteTests(SimpleTestCase):
    def test_stable_et_sensible_au_libelle_au_montant_a_la_date(self):
        a = L.empreinte_ecriture(entree())
        self.assertEqual(a, L.empreinte_ecriture(entree()))
        self.assertNotEqual(a, L.empreinte_ecriture(entree('Paiement au volume Anjahambe 03/2026 (41)')))
        self.assertNotEqual(a, L.empreinte_ecriture(entree(montant_in=1500)))
        self.assertNotEqual(a, L.empreinte_ecriture(entree(date_m=date(2026, 11, 21))))


class DelierTests(SimpleTestCase):
    def delier(self, cible, **kw):
        with (patch.object(L, '_charger_cible', return_value=(faux_modele(cible), 'r-ancien')),
              patch.object(L.transaction, 'atomic', return_value=nullcontext())):
            return L.delier(liaison(**kw))

    def test_libere_la_facture_qui_porte_encore_le_couple_pose(self):
        f = facture()
        self.assertTrue(self.delier(f))
        self.assertIsNone(f.numeroDiameX)
        self.assertIsNone(f.baseDiameX)
        f.save.assert_called_once_with(update_fields=['numeroDiameX', 'baseDiameX'])

    def test_ne_touche_pas_une_facture_repointee_a_la_main_ailleurs(self):
        f = facture(numero='99')
        self.assertFalse(self.delier(f))
        self.assertEqual(f.numeroDiameX, '99')
        f.save.assert_not_called()

    def test_ne_touche_pas_une_facture_pointee_sur_plusieurs_ecritures(self):
        f = facture(lignes=True)
        self.assertFalse(self.delier(f))
        f.save.assert_not_called()

    def test_sans_couple_memorise_on_ne_touche_a_rien(self):
        f = facture()
        self.assertFalse(self.delier(f, numero_lie='', base_lie=''))
        f.save.assert_not_called()

    def test_facture_disparue(self):
        self.assertFalse(self.delier(None))


class ReprendreLigneModifieeTests(SimpleTestCase):
    def traiter(self, existante, nouveau_resultat, empreinte='nouvelle', delier_ok=True):
        modele = Mock()
        modele.objects.filter.return_value.first.return_value = existante
        appels = []
        with (
            patch('apps.accounting.models.LiaisonLibelleDiameX', modele),
            patch.object(L.transaction, 'atomic', return_value=nullcontext()),
            patch.object(L, 'empreinte_ecriture', return_value=empreinte),
            patch.object(L, 'delier', side_effect=lambda l: appels.append('delier') or delier_ok),
            patch.object(L, 'resoudre', side_effect=lambda e: appels.append('resoudre') or nouveau_resultat),
            patch.object(L, '_ecrire_pointage', side_effect=lambda e, r: appels.append('ecrire') or True),
            patch.object(L, 'ecriture_deja_pointee', return_value=False),
        ):
            bilan = L.traiter([entree()], appliquer=True)
        return bilan, modele, appels

    def test_libelle_corrige_delie_puis_repointe_sur_la_bonne_facture(self):
        bonne = SimpleNamespace(pk='r-nouveau')
        bilan, modele, appels = self.traiter(liaison(), L._resultat(L.LIEE, cible_type='releve', cible=bonne))
        self.assertEqual(appels, ['delier', 'resoudre', 'ecrire'])  # liberer AVANT de re-evaluer
        self.assertEqual((bilan['deliee'], bilan[L.LIEE]), (1, 1))
        defaults = modele.objects.update_or_create.call_args.kwargs['defaults']
        self.assertEqual(defaults['cible_id'], 'r-nouveau')
        self.assertEqual(defaults['empreinte'], 'nouvelle')
        self.assertEqual((defaults['numero_lie'], defaults['base_lie']), ('42', 'P1'))

    def test_libelle_inchange_rien_n_est_delie(self):
        _, _, appels = self.traiter(liaison(empreinte='nouvelle'), L._resultat(L.IGNOREE))
        self.assertNotIn('delier', appels)

    def test_libelle_corrige_mais_ne_se_lie_plus_devient_incoherence_expliquee(self):
        resultat = L._incoherence('montant_different', 'Ligne 1000 Ar, facture 2000 Ar')
        bilan, modele, _ = self.traiter(liaison(), resultat)
        self.assertEqual(bilan[L.INCOHERENCE], 1)
        defaults = modele.objects.update_or_create.call_args.kwargs['defaults']
        self.assertEqual(defaults['statut'], L.INCOHERENCE)
        self.assertIn('Libelle modifie apres liaison', defaults['detail'])
        self.assertEqual(defaults['numero_lie'], '')

    def test_libelle_corrige_vers_l_ancien_procede_ferme_la_liaison(self):
        existante = liaison()
        bilan, modele, _ = self.traiter(existante, L._resultat(L.IGNOREE))
        self.assertEqual(existante.statut, 'resolue')
        self.assertIsNone(existante.cible_id)
        self.assertEqual(bilan['resolue'], 1)
        modele.objects.update_or_create.assert_not_called()


class SignalTests(SimpleTestCase):
    def lancer(self, liaison_existante, empreinte_courante, created=False):
        from apps.accounting import signals as S
        modele = Mock()
        modele.objects.filter.return_value.first.return_value = liaison_existante
        with (
            patch('apps.accounting.models.LiaisonLibelleDiameX', modele),
            patch.object(S.BaseDiameX.objects, 'filter') as filtre,
            patch.object(L, 'empreinte_ecriture', return_value=empreinte_courante),
            patch.object(S.transaction, 'on_commit') as on_commit,
        ):
            filtre.return_value.first.return_value = entree()
            S.reprendre_liaison_libelle(sender=None, instance=entree(), created=created)
        return on_commit

    def test_modification_d_une_ligne_liee_planifie_la_reprise(self):
        self.lancer(liaison(), 'nouvelle').assert_called_once()

    def test_enregistrement_sans_changement_ne_fait_rien(self):
        self.lancer(liaison(empreinte='nouvelle'), 'nouvelle').assert_not_called()

    def test_ligne_sans_liaison_ne_fait_rien(self):
        self.lancer(None, 'nouvelle').assert_not_called()

    def test_creation_ne_fait_rien(self):
        self.lancer(liaison(), 'nouvelle', created=True).assert_not_called()


# ---------------------------------------------------------------------------------------------------------------
# Reconnaissance stricte de l'ouvrage : nom exact ou alias, jamais une simple ressemblance
# ---------------------------------------------------------------------------------------------------------------
from apps.organization.models import OuvrageAlias  # noqa: E402

OUVRAGE_LONG = SimpleNamespace(id=2, nom_ouvrage='Ambodimanga II Ampasina Maningory')


class OuvrageStrictTests(SimpleTestCase):
    def nomme(self, description, alias=()):
        with patch.object(OuvrageAlias.objects, 'filter') as filtre:
            filtre.return_value.values_list.return_value = list(alias)
            return L._ouvrage_nomme_dans_libelle(description, OUVRAGE_LONG)

    def test_nom_exact_accepte_casse_et_espaces_ignores(self):
        self.assertTrue(self.nomme('Paiement forfaitaire_U_1_75000_Ambodimanga II Ampasina Maningory (3)'))
        self.assertTrue(self.nomme('paiement forfaitaire_u_1_75000_AMBODIMANGAII  ampasinamaningory (3)'))

    def test_nom_partiel_refuse(self):
        self.assertFalse(self.nomme('Paiement forfaitaire_U_1_75000_Ambodimanga II (3)'))

    def test_alias_accepte(self):
        self.assertTrue(self.nomme('Paiement forfaitaire_U_1_75000_Ambodimanga II (3)', alias=['ambodimangaii']))

    def test_forfaitaire_nom_partiel_devient_incoherence_ouvrage_ambigu(self):
        extraction = {'ouvrage_obj': OUVRAGE_LONG}
        with (
            patch('apps.accounting.extracteurs_description.extraire_ouvrage_paiement_forfaitaire',
                  return_value=extraction),
            patch.object(L, 'ecriture_deja_pointee', return_value=False),
            patch.object(OuvrageAlias.objects, 'filter') as filtre,
            patch.object(L, '_point_eau') as point_eau,
        ):
            filtre.return_value.values_list.return_value = []
            resultat = L.resoudre(ecriture('Paiement forfaitaire_U_1_75000_Ambodimanga II (3)', compte='748411',
                                           montant=75000))
        self.assertEqual((resultat['statut'], resultat['motif']), (L.INCOHERENCE, 'ouvrage_ambigu'))
        self.assertIn('Ambodimanga II Ampasina Maningory', resultat['detail'])
        point_eau.assert_not_called()  # aucun rapprochement tente sur un ouvrage douteux

    def test_volume_nom_partiel_avec_idxls_incoherence_mais_ancien_procede_inchange(self):
        extraction = {'ouvrage_obj': OUVRAGE_LONG, 'mois': 3, 'annee': 2026}
        with (
            patch('apps.accounting.extracteurs_description.extraire_ouvrage_et_mois_generique', return_value=extraction),
            patch.object(L, 'ecriture_deja_pointee', return_value=False),
            patch.object(L, '_est_gros_ouvrage', return_value=False),
            patch.object(OuvrageAlias.objects, 'filter') as filtre,
        ):
            filtre.return_value.values_list.return_value = []
            avec_idxls = L.resoudre(ecriture('Paiement au volume Ambodimanga II 03/2026 (3)'))
        self.assertEqual(avec_idxls['motif'], 'ouvrage_ambigu')

        with (
            patch('apps.accounting.extracteurs_description.extraire_ouvrage_et_mois_generique', return_value=extraction),
            patch.object(L, 'ecriture_deja_pointee', return_value=False),
            patch.object(L, '_est_gros_ouvrage', return_value=True),
        ):
            # gros ouvrage, sans IDXls : ancien procede, la reconnaissance stricte ne s'applique pas
            sans_idxls = L.resoudre(ecriture('Paiement au volume Ambodimanga II 03/2026'))
        self.assertEqual(sans_idxls['statut'], L.IGNOREE)


# ---------------------------------------------------------------------------------------------------------------
# Branchement en fin d'import DiameX
# ---------------------------------------------------------------------------------------------------------------
class ApresImportTests(SimpleTestCase):
    def test_desactivable_par_reglage(self):
        with self.settings(LIAISON_LIBELLE_APRES_IMPORT=False), patch.object(L, 'traiter') as traiter:
            self.assertIsNone(L.lier_apres_import())
        traiter.assert_not_called()

    def test_traite_les_nouvelles_lignes_et_les_lignes_liees_modifiees(self):
        nouvelle, modifiee = entree(pk=1), entree(pk=2)
        bilan = {L.LIEE: 1, L.INCOHERENCE: 2, L.IGNOREE: 5, 'resolue': 0, 'deliee': 1, 'lignes': []}
        journal = []
        with (
            patch.object(L, 'ecritures_a_traiter', return_value=[nouvelle]),
            patch.object(L, 'ecritures_liees_modifiees', return_value=[modifiee]),
            patch.object(L, 'traiter', return_value=bilan) as traiter,
        ):
            resume = L.lier_apres_import(journal.append)
        traiter.assert_called_once_with([nouvelle, modifiee], appliquer=True)
        self.assertEqual((resume[L.LIEE], resume[L.INCOHERENCE], resume['deliee']), (1, 2, 1))
        self.assertTrue(journal and journal[0].startswith('[OK] Liaison par libelle'))
        self.assertNotIn('lignes', resume)

    def test_un_incident_ne_fait_jamais_echouer_l_import(self):
        journal = []
        with patch.object(L, 'ecritures_a_traiter', side_effect=RuntimeError('table absente')):
            resume = L.lier_apres_import(journal.append)  # ne leve pas
        self.assertIn('table absente', resume['erreur'])
        self.assertTrue(journal[0].startswith('[WARNING]'))

    def test_import_from_access_appelle_la_liaison_apres_le_dernier_lot(self):
        import inspect
        from apps.accounting import views
        source = inspect.getsource(views.import_from_access)
        self.assertIn('if is_last_chunk:', source)
        self.assertIn('lier_apres_import(log_progress)', source)
        self.assertIn("'liaison_libelle': liaison_libelle_stats", source)


# ---------------------------------------------------------------------------------------------------------------
# Reconnaissance des libelles 707401 / 748411 et corrections proposees aux operateurs
# ---------------------------------------------------------------------------------------------------------------
from apps.accounting import libelles_recettes as R  # noqa: E402
from apps.accounting.charte_verification import verifier_charte_compte  # noqa: E402

LONG = 'Ambodimanga II Ampasina Maningory'


class FormatForfaitaireCourtTests(SimpleTestCase):
    """« Paiement forfaitaire <Ouvrage> (<IDXls>) » est un libelle conforme pour 748411."""

    def test_charte_accepte_la_forme_courte_avec_idxls(self):
        res = verifier_charte_compte(f'Paiement forfaitaire {LONG} (3)', 'paiement_forfaitaire', '748411')
        self.assertTrue(res['conforme'], res['erreurs'])
        self.assertEqual(res['details']['ouvrage'], LONG)
        self.assertEqual(res['details']['idxls_list'], ['3'])

    def test_charte_accepte_toujours_la_forme_u_et_la_forme_courte_sans_idxls(self):
        for libelle in (f'Paiement forfaitaire_U_1_75000_{LONG} (3)', f'Paiement forfaitaire {LONG}'):
            self.assertTrue(verifier_charte_compte(libelle, 'paiement_forfaitaire', '748411')['conforme'], libelle)

    def test_charte_refuse_sans_ouvrage_et_cite_les_deux_formats(self):
        res = verifier_charte_compte('Paiement forfaitaire (3)', 'paiement_forfaitaire', '748411')
        self.assertFalse(res['conforme'])
        self.assertIn('Paiement forfaitaire [Ouvrage] (IDXls)', res['erreurs'][0])
        self.assertIn('Paiement forfaitaire_U_', res['erreurs'][0])

    def test_extracteur_lit_l_ouvrage_de_la_forme_courte(self):
        from apps.accounting import extracteurs_description as E
        ouvrage = SimpleNamespace(nom_ouvrage=LONG)
        with patch.object(E, '_trouver_ouvrage_par_nom', return_value=ouvrage):
            res = E.extraire_ouvrage_paiement_forfaitaire(f'Paiement forfaitaire {LONG} (3)')
        self.assertIs(res['ouvrage_obj'], ouvrage)
        self.assertEqual(res['info_supplementaire']['idxls_list'], ['3'])


class CorrectionsProposeesTests(SimpleTestCase):
    def aide(self, entry, ouvrage, ouvertes, mois=3, annee=2026):
        with (
            patch.object(R, '_ouvrage_et_mois', return_value=(ouvrage, mois, annee)),
            patch.object(R, '_factures_ouvertes', return_value=ouvertes),
            patch.object(OuvrageAlias.objects, 'filter') as alias,
        ):
            alias.return_value.values_list.return_value = []
            return R.proposer_libelles(entry)

    @staticmethod
    def facture(idxls, montant, abonne=''):
        return {'idxls': idxls, 'abonne': abonne, 'montant': Decimal(montant), 'date': date(2026, 2, 10)}

    def test_volume_sans_idxls_propose_l_idxls_dont_la_facture_a_le_bon_montant(self):
        entry = ecriture('Paiement au volume Anjahambe 03/2026', montant=4000)
        aide = self.aide(entry, OUVRAGE, [self.facture('40', '4000', 'Rakoto'), self.facture('41', '9000')])
        self.assertEqual([s['libelle'] for s in aide['suggestions']], ['Paiement au volume Anjahambe 01/03/2026 (40)'])
        self.assertIn('Rakoto', aide['suggestions'][0]['pourquoi'])

    def test_forfaitaire_sans_idxls_propose_la_forme_courte(self):
        entry = ecriture('Paiement forfaitaire_U_1_75000_Anjahambe', compte='748411', montant=75000)
        aide = self.aide(entry, OUVRAGE, [self.facture('3', '75000', 'PERLINE Ninie')])
        self.assertEqual(aide['suggestions'][0]['libelle'], 'Paiement forfaitaire Anjahambe (3)')

    def test_nom_partiel_propose_le_nom_exact_de_l_ouvrage(self):
        entry = ecriture('Paiement forfaitaire_U_1_75000_Ambodimanga II (3)', compte='748411', montant=75000)
        aide = self.aide(entry, SimpleNamespace(id=2, nom_ouvrage=LONG), [self.facture('3', '75000')])
        self.assertEqual(aide['suggestions'][0]['libelle'], f'Paiement forfaitaire {LONG} (3)')
        self.assertIn('nom exact', aide['suggestions'][0]['pourquoi'])

    def test_forfaitaire_plusieurs_idxls_propose_une_ligne_par_facture_avec_son_montant(self):
        entry = ecriture('Paiement forfaitaire Anjahambe (3;5)', compte='748411', montant=150000)
        aide = self.aide(entry, OUVRAGE, [self.facture('3', '75000'), self.facture('5', '75000')])
        self.assertEqual([(s['libelle'], s['montant']) for s in aide['suggestions']], [
            ('Paiement forfaitaire Anjahambe (3)', Decimal('75000')),
            ('Paiement forfaitaire Anjahambe (5)', Decimal('75000'))])

    def test_idxls_correct_mais_montant_different_oriente_vers_la_bonne_facture(self):
        entry = ecriture('Paiement au volume Anjahambe 03/2026 (40)', montant=6000)
        aide = self.aide(entry, OUVRAGE, [self.facture('40', '4000'), self.facture('90', '6000', 'Rabe')])
        self.assertEqual(aide['suggestions'][0]['libelle'], 'Paiement au volume Anjahambe 01/03/2026 (90)')

    def test_aucune_facture_de_ce_montant_demande_d_ajouter_l_idxls(self):
        entry = ecriture('Paiement au volume Anjahambe 03/2026', montant=777)
        aide = self.aide(entry, OUVRAGE, [self.facture('40', '4000')])
        self.assertEqual(aide['suggestions'][0]['libelle'], 'Paiement au volume Anjahambe 01/03/2026 (<IDXls>)')

    def test_ouvrage_non_reconnu_donne_les_formats_attendus_sans_suggestion(self):
        entry = ecriture('Paiement forfaitaire (3)', compte='748411')
        aide = self.aide(entry, None, [])
        self.assertEqual(aide['suggestions'], [])
        self.assertIn('Paiement forfaitaire <Ouvrage> (<IDXls>)', aide['formats_attendus'])
        self.assertTrue(aide['erreurs'])  # la charte explique ce qui manque

    def test_volume_sans_mois_ne_plante_pas(self):
        entry = ecriture('Paiement au volume Anjahambe', montant=4000)
        aide = self.aide(entry, OUVRAGE, [], mois=None, annee=None)
        self.assertIn('01/MM/AAAA', aide['suggestions'][0]['libelle'])


class DateMoisAnneeSeuleTests(SimpleTestCase):
    """La charte accepte « MM/AAAA » mais l'extracteur ne le lit pas pour un paiement simple."""

    def test_detection(self):
        self.assertTrue(L.date_mois_annee_seule('Paiement au volume Anjahambe 03/2026 (40)'))
        self.assertTrue(L.date_mois_annee_seule('Paiement au volume Anjahambe 03/2026'))
        self.assertFalse(L.date_mois_annee_seule('Paiement au volume Anjahambe 01/03/2026 (40)'))
        self.assertFalse(L.date_mois_annee_seule('Paiement au volume Anjahambe 2026 03 (40)'))
        self.assertFalse(L.date_mois_annee_seule('Paiement forfaitaire Anjahambe (3)'))

    def test_extracteur_reel_ne_lit_pas_mm_aaaa_seul_mais_lit_la_date_complete(self):
        from apps.accounting import extracteurs_description as E
        with patch.object(E, '_trouver_ouvrage_par_nom', return_value=OUVRAGE),                 patch.object(E.Ouvrage.objects, 'filter') as filtre:
            filtre.return_value.first.return_value = OUVRAGE
            seul = E.extraire_ouvrage_et_mois_paiement_volume('Paiement au volume Anjahambe 03/2026 (40)')
            complet = E.extraire_ouvrage_et_mois_paiement_volume('Paiement au volume Anjahambe 01/03/2026 (40)')
        self.assertIsNone(seul.get('ouvrage_obj'))
        self.assertEqual((complet['mois'], complet['annee']), (3, 2026))

    def test_la_liaison_dit_date_non_lue_et_non_ouvrage_introuvable(self):
        with (
            patch('apps.accounting.extracteurs_description.extraire_ouvrage_et_mois_generique',
                  return_value={'ouvrage_obj': None}),
            patch.object(L, 'ecriture_deja_pointee', return_value=False),
        ):
            resultat = L.resoudre(ecriture('Paiement au volume Anjahambe 03/2026 (40)'))
        self.assertEqual((resultat['statut'], resultat['motif']), (L.INCOHERENCE, 'date_absente'))
        self.assertIn('01/MM/AAAA', resultat['detail'])

    def test_aide_signale_mm_aaaa_et_propose_la_date_complete(self):
        entry = ecriture('Paiement au volume Anjahambe 03/2026 (40)', montant=4000)
        with (
            patch.object(R, '_ouvrage_et_mois', return_value=(OUVRAGE, 3, 2026)),
            patch.object(R, '_factures_ouvertes', return_value=[
                {'idxls': '40', 'abonne': '', 'montant': Decimal('4000'), 'date': date(2026, 2, 10)}]),
            patch.object(OuvrageAlias.objects, 'filter') as alias,
        ):
            alias.return_value.values_list.return_value = []
            aide = R.proposer_libelles(entry)
        self.assertTrue(any('MM/AAAA' in e and '01/MM/AAAA' in e for e in aide['erreurs']))
        self.assertIn('Paiement au volume <Ouvrage> 01/<MM>/<AAAA> (<IDXls>)', aide['formats_attendus'])


# ---------------------------------------------------------------------------------------------------------------
# Volume : une ligne, PLUSIEURS factures - « Paiement au volume Vohilengo AEPG 01/11/2026 (1;2;3;4;5;6;7) »
# ---------------------------------------------------------------------------------------------------------------
VOHILENGO = SimpleNamespace(id=3, nom_ouvrage='Vohilengo AEPG')
LIBELLE_7 = 'Paiement au volume Vohilengo AEPG 01/11/2026 (1;2;3;4;5;6;7)'


def releve_de(montant, remarque='', pointe=False):
    return releve(montant=montant, remarque=remarque, pointe=pointe)


class VolumeMultipleTests(SimpleTestCase):
    def resoudre(self, description, par_idxls, montant, gros=False, mois=11):
        """`par_idxls` : {'1': [releve, ...], ...} ; un IDXls absent du dict n'existe pas dans l'ouvrage."""
        extraction = {'ouvrage_obj': VOHILENGO, 'mois': mois, 'annee': 2026}
        points = {i: SimpleNamespace(id=int(i), idxls=i, nomabonne=f'Abonne {i}') for i in par_idxls}

        def point_eau(ouvrage, idxls):
            if idxls not in points:
                return None, L._incoherence('idxls_inconnu', f"IDXls {idxls} introuvable dans {ouvrage.nom_ouvrage}")
            return points[idxls], None

        appels = []

        def filtre(**kw):
            appels.append(kw)
            return list(par_idxls[kw['point_eau'].idxls])

        with (
            patch('apps.accounting.extracteurs_description.extraire_ouvrage_et_mois_generique', return_value=extraction),
            patch.object(L, 'ecriture_deja_pointee', return_value=False),
            patch.object(L, '_est_gros_ouvrage', return_value=gros),
            patch.object(L, '_point_eau', side_effect=point_eau),
            patch.object(Releve.objects, 'filter', side_effect=filtre),
        ):
            resultat = L.resoudre(ecriture(description, montant=montant))
        return resultat, appels

    @staticmethod
    def sept(**surcharges):
        """Sept points d'eau, releves de 1000 a 7000 Ar (total 28 000 Ar)."""
        data = {str(i): [releve_de(i * 1000)] for i in range(1, 8)}
        data.update(surcharges)
        return data

    def test_sept_factures_liees_quand_la_somme_correspond(self):
        resultat, appels = self.resoudre(LIBELLE_7, self.sept(), 28000)
        self.assertEqual(resultat['statut'], L.LIEE)
        self.assertEqual(len(resultat['cible']), 7)
        self.assertEqual(resultat['cible_type'], 'releve')
        # facture de novembre = releves d'octobre
        self.assertEqual(appels[0]['datereleve__gte'], date(2026, 10, 1))
        self.assertEqual(appels[0]['datereleve__lt'], date(2026, 11, 1))

    def test_gros_ouvrage_avec_liste_est_lie_aussi(self):
        resultat, _ = self.resoudre(LIBELLE_7, self.sept(), 28000, gros=True)
        self.assertEqual(resultat['statut'], L.LIEE)

    def test_somme_differente_tout_ou_rien_et_detail_chiffre(self):
        resultat, _ = self.resoudre(LIBELLE_7, self.sept(), 27000)
        self.assertEqual((resultat['statut'], resultat['motif']), (L.INCOHERENCE, 'montant_different'))
        self.assertIn('27000', resultat['detail'])
        self.assertIn('28000', resultat['detail'])
        self.assertIsNone(resultat['cible'])

    def test_une_facture_manquante_nomme_l_idxls_en_cause(self):
        resultat, _ = self.resoudre(LIBELLE_7, self.sept(**{'4': []}), 28000)
        self.assertEqual((resultat['statut'], resultat['motif']), (L.INCOHERENCE, 'aucune_facture'))
        self.assertIn('1 IDXls sur 7', resultat['detail'])
        self.assertIn('IDXls 4', resultat['detail'])

    def test_plusieurs_idxls_en_erreur_sont_tous_listes(self):
        data = self.sept(**{'2': [releve_de(2000, pointe=True)], '6': [releve_de(6000, remarque='Coupé')]})
        resultat, _ = self.resoudre(LIBELLE_7, data, 28000)
        self.assertEqual(resultat['motif'], 'deja_pointe')  # motif du premier probleme rencontre
        self.assertIn('2 IDXls sur 7', resultat['detail'])
        self.assertIn('IDXls 2', resultat['detail'])
        self.assertIn('IDXls 6', resultat['detail'])

    def test_idxls_inconnu_dans_la_liste(self):
        data = self.sept()
        del data['7']
        resultat, _ = self.resoudre(LIBELLE_7, data, 28000)
        self.assertEqual(resultat['motif'], 'idxls_inconnu')
        self.assertIn('IDXls 7', resultat['detail'])

    def test_idxls_repete_dans_la_liste(self):
        resultat, _ = self.resoudre('Paiement au volume Vohilengo AEPG 01/11/2026 (1;1;2)', self.sept(), 4000)
        self.assertEqual(resultat['motif'], 'idxls_double')

    def test_deux_releves_le_meme_mois_pour_un_point_est_ambigu(self):
        resultat, _ = self.resoudre(LIBELLE_7, self.sept(**{'3': [releve_de(1500), releve_de(1500)]}), 28000)
        self.assertEqual(resultat['motif'], 'facture_ambigue')

    def test_nom_d_ouvrage_partiel_refuse_aussi_pour_une_liste(self):
        with patch.object(OuvrageAlias.objects, 'filter') as alias:
            alias.return_value.values_list.return_value = []
            resultat, _ = self.resoudre('Paiement au volume Vohilengo 01/11/2026 (1;2)', self.sept(), 3000)
        self.assertEqual(resultat['motif'], 'ouvrage_ambigu')

    def test_mois_illisible(self):
        resultat, _ = self.resoudre(LIBELLE_7, self.sept(), 28000, mois=None)
        self.assertEqual(resultat['motif'], 'date_absente')


class EcrirePointageMultipleTests(SimpleTestCase):
    @staticmethod
    def fausses_factures(*numeros):
        """Autant de factures que de numeros ('' = libre) ; le registre repond a .objects.select_for_update().get(pk=)."""
        registre = {}

        class Fausse:
            objects = Mock()

        Fausse.objects.select_for_update.return_value.get.side_effect = lambda pk: registre[pk]
        for i, num in enumerate(numeros):
            obj = Fausse()
            obj.pk = f'r{i}'
            obj.numeroDiameX, obj.baseDiameX = (num or None), ('PX' if num else None)
            obj.save = Mock()
            registre[obj.pk] = obj
        return list(registre.values())

    def ecrire(self, factures):
        with patch.object(L.transaction, 'atomic', return_value=nullcontext()):
            return L._ecrire_pointage(entree(), L._resultat(L.LIEE, cible_type='releve', cible=factures))

    def test_pose_le_couple_sur_toutes_les_factures(self):
        factures = self.fausses_factures('', '', '')
        self.assertTrue(self.ecrire(factures))
        for f in factures:
            self.assertEqual((f.numeroDiameX, f.baseDiameX), ('42', 'P1'))
            f.save.assert_called_once_with(update_fields=['numeroDiameX', 'baseDiameX'])

    def test_si_une_facture_est_prise_rien_n_est_ecrit(self):
        factures = self.fausses_factures('', '99', '')
        self.assertFalse(self.ecrire(factures))
        for f in factures:
            f.save.assert_not_called()  # pas meme les factures libres : jamais de pointage partiel
        self.assertEqual(factures[0].numeroDiameX, None)


class DelierMultipleTests(SimpleTestCase):
    def test_libere_toutes_les_factures_qui_portent_encore_le_couple(self):
        registre = {}

        class Fausse:
            objects = Mock()

        Fausse.objects.select_for_update.return_value.filter.side_effect = (
            lambda pk: Mock(first=Mock(return_value=registre.get(pk))))
        for pk, num in (('a', '42'), ('b', '42'), ('c', '99')):  # 'c' a ete repointee a la main ailleurs
            obj = Fausse()
            obj.numeroDiameX, obj.baseDiameX = num, 'P1' if num == '42' else 'AUTRE'
            obj.lignes_pointage = Mock(exists=Mock(return_value=False))
            obj.save = Mock()
            registre[pk] = obj
        with (patch.object(L, '_charger_cible', return_value=(Fausse, None)),
              patch.object(L.transaction, 'atomic', return_value=nullcontext())):
            libere = L.delier(liaison(cible_id=None, cibles=['a', 'b', 'c']))
        self.assertTrue(libere)
        self.assertEqual((registre['a'].numeroDiameX, registre['b'].numeroDiameX), (None, None))
        self.assertEqual(registre['c'].numeroDiameX, '99')
        registre['c'].save.assert_not_called()

    def test_cibles_de_retombe_sur_l_ancien_cible_id(self):
        self.assertEqual(L._cibles_de(liaison(cible_id='x')), ['x'])
        self.assertEqual(L._cibles_de(liaison(cible_id=None, cibles=['a', 'b'])), ['a', 'b'])
        self.assertEqual(L._cibles_de(liaison(cible_id=None)), [])


class EnregistrementMultipleEtSignalementTests(SimpleTestCase):
    def traiter(self, existante, resultat):
        modele = Mock()
        modele.objects.filter.return_value.first.return_value = existante
        with (
            patch('apps.accounting.models.LiaisonLibelleDiameX', modele),
            patch.object(L.transaction, 'atomic', return_value=nullcontext()),
            patch.object(L, 'resoudre', return_value=resultat),
            patch.object(L, '_ecrire_pointage', return_value=True),
            patch.object(L, 'ecriture_deja_pointee', return_value=False),
        ):
            return L.traiter([entree()], appliquer=True), modele

    def test_liaison_multiple_memorise_toutes_les_cibles(self):
        cibles = [SimpleNamespace(pk=f'r{i}') for i in range(3)]
        bilan, modele = self.traiter(None, L._resultat(L.LIEE, cible_type='releve', cible=cibles))
        defaults = modele.objects.update_or_create.call_args.kwargs['defaults']
        self.assertEqual(defaults['cibles'], ['r0', 'r1', 'r2'])
        self.assertIsNone(defaults['cible_id'])  # plusieurs : pas de cible unique
        self.assertEqual((defaults['numero_lie'], defaults['base_lie']), ('42', 'P1'))
        self.assertEqual(bilan['nouvelles_incoherences'], [])

    def test_liaison_simple_garde_cible_id_et_cibles(self):
        _, modele = self.traiter(None, L._resultat(L.LIEE, cible_type='releve', cible=SimpleNamespace(pk='r9')))
        defaults = modele.objects.update_or_create.call_args.kwargs['defaults']
        self.assertEqual((defaults['cible_id'], defaults['cibles']), ('r9', ['r9']))

    def test_incoherence_nouvelle_est_signalee(self):
        resultat = L._incoherence('montant_different', 'Ligne 27000 Ar, somme 28000 Ar')
        bilan, _ = self.traiter(None, resultat)
        self.assertEqual(len(bilan['nouvelles_incoherences']), 1)

    def test_meme_incoherence_deja_enregistree_n_est_pas_resignalee(self):
        resultat = L._incoherence('montant_different', 'Ligne 27000 Ar, somme 28000 Ar')
        deja = liaison(statut='incoherence', motif='montant_different', detail=resultat['detail'])
        bilan, _ = self.traiter(deja, resultat)
        self.assertEqual(bilan['nouvelles_incoherences'], [])

    def test_incoherence_dont_le_detail_a_change_est_resignalee(self):
        deja = liaison(statut='incoherence', motif='montant_different', detail='ancien detail')
        bilan, _ = self.traiter(deja, L._incoherence('montant_different', 'nouveau detail'))
        self.assertEqual(len(bilan['nouvelles_incoherences']), 1)


class SignalementALImportTests(SimpleTestCase):
    def lancer(self, nouvelles, total_incoherences):
        bilan = {L.LIEE: 4, L.INCOHERENCE: total_incoherences, L.IGNOREE: 9, 'resolue': 0, 'deliee': 0,
                 'nouvelles_incoherences': nouvelles, 'lignes': []}
        journal = []
        with (
            patch.object(L, 'ecritures_a_traiter', return_value=[]),
            patch.object(L, 'ecritures_liees_modifiees', return_value=[]),
            patch.object(L, 'traiter', return_value=bilan),
        ):
            return L.lier_apres_import(journal.append), journal

    def test_les_nouvelles_incoherences_sont_detaillees_dans_le_resume_le_journal_et_le_message(self):
        e = entree('Paiement au volume Vohilengo AEPG 01/11/2026 (1;2;3)', id_access=5959)
        r = L._incoherence('aucune_facture', '1 IDXls sur 3 en erreur : IDXls 2 : pas de releve')
        resume, journal = self.lancer([(e, r)], 1)
        self.assertEqual(resume['nouvelles'], 1)
        self.assertEqual(resume['nouvelles_incoherences'][0]['id_access'], 5959)
        self.assertIn('IDXls 2', resume['nouvelles_incoherences'][0]['detail'])
        self.assertIn('NOUVELLE(S) INCOHERENCE(S) A CORRIGER', resume['message'])
        self.assertIn('Incoherences de liaison', resume['message'])
        self.assertTrue(journal[0].startswith('[OK] Liaison par libelle'))
        self.assertTrue(any(l.startswith('[WARNING] Liaison par libelle - ligne #5959') for l in journal))

    def test_sans_incoherence_le_message_reste_court(self):
        resume, journal = self.lancer([], 0)
        self.assertEqual(resume['message'], ' | Liaison par libelle : 4 ligne(s) liee(s) automatiquement')
        self.assertEqual(len(journal), 1)

    def test_incoherences_deja_signalees_ne_crient_pas_nouvelles(self):
        resume, _ = self.lancer([], 2)
        self.assertIn('2 incoherence(s) deja signalee(s)', resume['message'])
        self.assertNotIn('NOUVELLE', resume['message'])

    def test_un_incident_est_dit_dans_le_message(self):
        with patch.object(L, 'ecritures_a_traiter', side_effect=RuntimeError('table absente')):
            resume = L.lier_apres_import()
        self.assertIn('NON EXECUTEE', resume['message'])

    def test_la_vue_d_import_ajoute_le_message_a_la_reponse(self):
        import inspect
        from apps.accounting import views
        source = inspect.getsource(views.import_from_access)
        self.assertIn("liaison_message = (liaison_libelle_stats or {}).get('message', '')", source)
        self.assertIn('+ liaison_message', source)


class AideVolumeMultipleTests(SimpleTestCase):
    @staticmethod
    def facture(idxls, montant, abonne=''):
        return {'idxls': idxls, 'abonne': abonne, 'montant': Decimal(montant), 'date': date(2026, 10, 10)}

    def aide(self, entry, ouvertes):
        with (
            patch.object(R, '_ouvrage_et_mois', return_value=(VOHILENGO, 11, 2026)),
            patch.object(R, '_factures_ouvertes', return_value=ouvertes),
            patch.object(OuvrageAlias.objects, 'filter') as alias,
        ):
            alias.return_value.values_list.return_value = []
            return R.proposer_libelles(entry)

    def test_details_par_idxls_et_liste_qui_tombe_juste(self):
        # ligne de 6000 Ar pour (1;2;3;4) ; l'IDXls 4 n'a plus de facture ouverte ; 1+2+3 = 6000
        ouvertes = [self.facture('1', '1000'), self.facture('2', '2000'), self.facture('3', '3000'),
                    self.facture('9', '8000')]
        aide = self.aide(ecriture('Paiement au volume Vohilengo AEPG 01/11/2026 (1;2;3;4)', montant=6000), ouvertes)
        self.assertTrue(any('IDXls 4 : aucune facture ouverte' in d for d in aide['details']))
        self.assertTrue(any('Somme des factures ouvertes de la liste : 6000' in d for d in aide['details']))
        self.assertEqual(aide['suggestions'][0]['libelle'], 'Paiement au volume Vohilengo AEPG 01/11/2026 (1;2;3)')

    def test_somme_correcte_dit_que_le_probleme_est_ailleurs(self):
        ouvertes = [self.facture('1', '1000'), self.facture('2', '2000')]
        aide = self.aide(ecriture('Paiement au volume Vohilengo AEPG 01/11/2026 (1;2)', montant=3000), ouvertes)
        self.assertTrue(any('le probleme est ailleurs' in d for d in aide['details']))
        self.assertEqual(aide['suggestions'], [])

    def test_sans_idxls_propose_les_idxls_dont_la_somme_tombe_juste(self):
        ouvertes = [self.facture('1', '1000'), self.facture('2', '2000'), self.facture('3', '3000')]
        aide = self.aide(ecriture('Paiement au volume Vohilengo AEPG 01/11/2026', montant=5000), ouvertes)
        self.assertEqual(aide['suggestions'][0]['libelle'], 'Paiement au volume Vohilengo AEPG 01/11/2026 (2;3)')

    def test_sous_ensembles_exacts_seulement(self):
        par = {i: {'montant': Decimal(m), 'idxls': i, 'abonne': ''} for i, m in (('1', '1000'), ('2', '2000'), ('3', '3000'))}
        self.assertEqual(R._sous_ensembles(par, Decimal('4000')), [['1', '3']])
        self.assertEqual(R._sous_ensembles(par, Decimal('777')), [])
