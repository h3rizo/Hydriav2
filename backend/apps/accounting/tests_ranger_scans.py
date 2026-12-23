import os
import tempfile
from decimal import Decimal

from django.test import SimpleTestCase

import ranger_scans_diamex as outil

PROG = 'EHA-Soakoja-Vavatenina'


def ligne(id_access, rec, cat='601011', scan=None, prog=PROG):
    return {'id': id_access, 'rec': outil.rec_access(rec), 'prog': prog, 'cat': cat,
            'pers': None, 'description': f'Ligne {rec}', 'scan': scan}


def plan(lignes, fichiers, **options):
    """fichiers : {numero: contenu}."""
    scans = {outil.lire_rec(n): f'C:\\scans\\{n}.pdf' for n in fichiers}
    empreintes = {outil.lire_rec(n): contenu for n, contenu in fichiers.items()}
    return outil.construire_plan(lignes, scans, empreintes, 2026, 12, **options)


class NumeroRecTests(SimpleTestCase):
    def test_lecture(self):
        self.assertEqual(outil.lire_rec('149'), Decimal('149.00'))
        self.assertEqual(outil.lire_rec('207,01'), Decimal('207.01'))
        self.assertIsNone(outil.lire_rec('facture 12'))
        self.assertIsNone(outil.lire_rec(''))

    def test_rec_flottant_access(self):
        self.assertEqual(outil.rec_access(150.1), Decimal('150.10'))
        self.assertEqual(outil.rec_access(150.01), Decimal('150.01'))

    def test_exclusions(self):
        self.assertEqual(outil.lire_exclus('142,218; 207.01'),
                         {Decimal('142.00'), Decimal('218.00'), Decimal('207.01')})
        with self.assertRaises(ValueError):
            outil.lire_exclus('abc')


class PlanTests(SimpleTestCase):
    def test_lien_au_format_diamex(self):
        p = plan([ligne(1, 3)], {'3': 'a'})
        self.assertEqual(
            p['rattacher'][0]['lien'],
            '.\\EHA-Soakoja-Vavatenina.Scan\\2026-12\\EHA-Soakoja-Vavatenina.2026-12.3.pdf')

    def test_transfert_et_split_partagent_le_scan(self):
        lignes = [ligne(1, 10, '00BOOK'), ligne(2, 10, '00BOOK'), ligne(3, 150), ligne(4, 150.01), ligne(5, 150.1)]
        p = plan(lignes, {'10': 'a', '150': 'b'})
        self.assertEqual([(e['ligne']['id'], e['rec_scan']) for e in p['rattacher']],
                         [(1, 10), (2, 10), (3, 150), (4, 150), (5, 150)])

    def test_fichiers_identiques_laisses_de_cote(self):
        lignes = [ligne(1, 141), ligne(2, 142), ligne(3, 143)]
        fichiers = {'141': 'x', '142': 'x', '143': 'y'}
        p = plan(lignes, fichiers)
        self.assertEqual([e['ligne']['id'] for e in p['rattacher']], [3])
        self.assertEqual(p['identiques'], [[141, 142]])
        p = plan(lignes, fichiers, exclus={Decimal('142')})
        self.assertEqual([e['ligne']['id'] for e in p['rattacher']], [1, 3])
        self.assertEqual([x['id'] for x in p['sans_scan']], [2])

    def test_lien_existant_jamais_remplace(self):
        bon = outil.chemin_relatif(PROG, 2026, 12, Decimal('4'), '.pdf')
        p = plan([ligne(1, 4, scan='#' + bon + '#'), ligne(2, 5, scan='.\\autre.tiff')], {'4': 'a', '5': 'b'})
        self.assertEqual(p['rattacher'], [])
        self.assertEqual([e['ligne']['id'] for e in p['deja']], [1])
        self.assertEqual([e['ligne']['id'] for e in p['autre_lien']], [2])

    def test_scan_sans_ligne_et_ligne_sans_scan(self):
        p = plan([ligne(1, 6), ligne(2, 18, '00PERS')], {'99': 'a'})
        self.assertEqual(p['sans_ligne'], [99])
        self.assertEqual([x['id'] for x in p['sans_scan']], [1])


class CopieTests(SimpleTestCase):
    def test_copie_verifiee_sans_ecrasement(self):
        with tempfile.TemporaryDirectory() as d:
            source, cible = os.path.join(d, '3.pdf'), os.path.join(d, '2026-12', 'x.3.pdf')
            with open(source, 'wb') as f:
                f.write(b'%PDF-1.4 un')
            h = outil.empreinte(source)
            self.assertTrue(outil.copier(source, cible, h))
            self.assertFalse(outil.copier(source, cible, h))
            with open(cible, 'wb') as f:
                f.write(b'%PDF-1.4 autre')
            with self.assertRaises(FileExistsError):
                outil.copier(source, cible, h)

    def test_mauvaise_base_detectee(self):
        with tempfile.TemporaryDirectory() as d:
            base, source = os.path.join(d, 'base.accde'), os.path.join(d, '4.pdf')
            lien = outil.chemin_relatif(PROG, 2026, 12, Decimal('4'), '.pdf')
            cible = outil.chemin_absolu(base, lien)
            os.makedirs(os.path.dirname(cible))
            for chemin in (source, cible):
                with open(chemin, 'wb') as f:
                    f.write(b'%PDF-1.4 un')
            rec = Decimal('4.00')
            p = outil.construire_plan([ligne(1, 4, scan=lien)], {rec: source}, {rec: 'a'}, 2026, 12)
            self.assertEqual(outil.scans_differents(base, p), [])
            with open(cible, 'wb') as f:
                f.write(b'%PDF-1.4 un tout autre recu')
            self.assertEqual(outil.scans_differents(base, p), [rec])

    def test_liste_des_scans(self):
        with tempfile.TemporaryDirectory() as d:
            for nom, contenu in (('3.pdf', b'%PDF-1.4'), ('4.pdf', b'pas un pdf'), ('5.pdf', b''),
                                 ('facture.pdf', b'%PDF-1.4'), ('notes.txt', b'x')):
                with open(os.path.join(d, nom), 'wb') as f:
                    f.write(contenu)
            scans, problemes = outil.lister_scans(d)
        self.assertEqual(list(scans), [Decimal('3.00')])
        self.assertEqual(len(problemes), 3)
