"""
Marque comme payés les relevés d'avant 2025 pour lesquels la compta historique
(EcritureHistorique, famille « volume ») contient un paiement EXACT.

Règle de correspondance (stricte) pour un relevé non pointé :
  - même point d'eau (ouvrage + IDXLS « N° pdo » de l'archive), même mois de facture
    (mois suivant le relevé), même montant au centime ;
  - un seul relevé de ce point d'eau pour ce mois (sinon « ambigu », jamais marqué).

Marqueur posé, comme le pointage existant : `numeroDiameX` = n° de pièce de l'archive,
`baseDiameX` = 'HISTORIQUE'. Rien d'autre n'est modifié.

    python manage.py combler_releves_historique                       # ESSAI A BLANC (défaut)
    python manage.py combler_releves_historique --ecrire --sauvegarde sauv.json
    python manage.py combler_releves_historique --annuler sauv.json   # remet les valeurs d'avant
"""
import csv
import json
import os
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

MARQUEUR = 'HISTORIQUE'
LIMITE = date(2025, 1, 1)


def _mois_facture(d):
    """(année, mois) de facture d'un relevé : le mois SUIVANT la date du relevé."""
    d = d.date() if hasattr(d, 'date') else d
    return (d.year + (d.month == 12), 1 if d.month == 12 else d.month + 1)


def _vide(valeur):
    return not (valeur or '').strip()


class Command(BaseCommand):
    help = "Comble les relevés d'avant 2025 non pointés avec les paiements exacts de la compta historique."

    def add_arguments(self, parser):
        parser.add_argument('--ecrire', action='store_true', help="Écrit réellement (sinon essai à blanc).")
        parser.add_argument('--sauvegarde', help="JSON des valeurs d'avant (obligatoire avec --ecrire).")
        parser.add_argument('--annuler', metavar='SAUVEGARDE', help="Restaure les valeurs d'un JSON de sauvegarde.")
        parser.add_argument('--sortie-dir', default='.', help="Dossier des CSV de contrôle.")

    def handle(self, *args, **opts):
        if opts['annuler']:
            return self._annuler(opts['annuler'])
        if opts['ecrire'] and not opts['sauvegarde']:
            raise CommandError("--ecrire exige --sauvegarde <fichier.json> (valeurs d'avant, pour annuler).")
        if opts['ecrire'] and os.path.exists(opts['sauvegarde']):
            raise CommandError(f"{opts['sauvegarde']} existe déjà : choisir un nouveau nom (rien n'est écrasé).")

        cibles, rapport = self._analyser()
        self._afficher(rapport)
        self._csv(opts['sortie_dir'], rapport)

        if not opts['ecrire']:
            self.stdout.write(self.style.WARNING(
                "[ESSAI A BLANC] Rien n'a été écrit. Relancer avec --ecrire --sauvegarde <fichier.json>."))
            return
        self._ecrire(cibles, opts['sauvegarde'])

    # ------------------------------------------------------------------ analyse
    def _analyser(self):
        from apps.accounting.models import EcritureHistorique as E
        from apps.billing.models import PointEau, Releve

        par_idxls = defaultdict(list)
        for p in PointEau.objects.values('id', 'ouvrage_id', 'idxls'):
            par_idxls[(p['ouvrage_id'], str(p['idxls']).strip())].append(p['id'])

        hist = {}  # (point_eau, année, mois) -> {'montant', 'pieces', 'lignes'}
        for e in E.objects.filter(famille=E.FAMILLE_VOLUME, ouvrage__isnull=False, ancien_numero_pdo__isnull=False):
            ids = par_idxls.get((e.ouvrage_id, str(e.ancien_numero_pdo)), [])
            if len(ids) != 1:
                continue
            periode = e.mois_facture or e.date_ecriture
            h = hist.setdefault((ids[0], periode.year, periode.month),
                                {'montant': Decimal('0'), 'pieces': set(), 'lignes': 0})
            h['montant'] += e.credit - e.debit
            h['pieces'].add(str(e.numero_piece) if e.numero_piece is not None else 'H')
            h['lignes'] += 1

        releves = [
            r for r in Releve.objects.filter(montant__gt=0, datereleve__lt=LIMITE)
            .values('id', 'point_eau_id', 'datereleve', 'montant', 'numeroDiameX')
            if _mois_facture(r['datereleve'])[0] < 2025
        ]
        par_cle = Counter((r['point_eau_id'],) + _mois_facture(r['datereleve']) for r in releves)

        cibles, differents, ambigus = [], [], []
        stats = Counter()
        par_annee = Counter()
        for r in releves:
            if not _vide(r['numeroDiameX']):
                stats['deja_payes'] += 1
                continue
            an, mo = _mois_facture(r['datereleve'])
            cle = (r['point_eau_id'], an, mo)
            h = hist.get(cle)
            if h is None:
                stats['sans_ligne_archive'] += 1
                continue
            montant = Decimal(r['montant']).quantize(Decimal('0.01'))
            ligne = {
                'releve_id': str(r['id']), 'point_eau_id': str(r['point_eau_id']), 'facture': f'{mo:02d}/{an}',
                'montant_releve': montant, 'montant_archive': h['montant'], 'pieces': '+'.join(sorted(h['pieces'])),
            }
            if par_cle[cle] != 1:
                stats['ambigus'] += 1
                ambigus.append(ligne)
            elif h['montant'] == montant:
                stats['exacts'] += 1
                par_annee[an] += 1
                cibles.append(ligne)
            else:
                stats['montant_different'] += 1
                differents.append(dict(ligne, ecart=h['montant'] - montant))

        noms = {str(p['id']): p for p in PointEau.objects.filter(
            id__in={l['point_eau_id'] for l in cibles + differents + ambigus}
        ).values('id', 'idxls', 'nomabonne', 'ouvrage__nom_ouvrage')}
        for l in cibles + differents + ambigus:
            p = noms.get(l['point_eau_id'], {})
            l.update(ouvrage=p.get('ouvrage__nom_ouvrage', ''), idxls=p.get('idxls', ''), abonne=p.get('nomabonne', ''))
        return cibles, {'stats': stats, 'par_annee': par_annee, 'cibles': cibles,
                        'differents': differents, 'ambigus': ambigus}

    def _afficher(self, rap):
        w = self.stdout.write
        s = rap['stats']
        w("\n=== RELEVES D'AVANT 2025 vs COMPTA HISTORIQUE (volume) ===")
        w(f"  deja payes (numero DiameX renseigne)  : {s['deja_payes']}")
        w(f"  A COMBLER (paiement exact, 1 releve)   : {s['exacts']}")
        w(f"  montant different (non touches)        : {s['montant_different']}")
        w(f"  ambigus : plusieurs releves ce mois-la : {s['ambigus']}")
        w(f"  sans ligne dans l'archive              : {s['sans_ligne_archive']}")
        w("  a combler par annee de facture : " + ", ".join(f"{a}: {n}" for a, n in sorted(rap['par_annee'].items())))
        total = sum((l['montant_releve'] for l in rap['cibles']), Decimal('0'))
        w(f"  montant total a combler                : {total:,.0f} Ar")
        w("  echantillon :")
        for l in rap['cibles'][:5]:
            w(f"    {l['facture']} {l['ouvrage'][:28]:28} pdo {l['idxls']:>4} {l['abonne'][:22]:22} {l['montant_releve']:>10,.0f} Ar  piece {l['pieces']}")

    def _csv(self, dossier, rap):
        os.makedirs(dossier, exist_ok=True)
        colonnes = ['releve_id', 'ouvrage', 'idxls', 'abonne', 'facture', 'montant_releve', 'montant_archive', 'ecart', 'pieces']
        for nom, lignes in (('releves_a_combler.csv', rap['cibles']),
                            ('releves_montants_differents.csv', rap['differents']),
                            ('releves_ambigus.csv', rap['ambigus'])):
            chemin = os.path.join(dossier, nom)
            with open(chemin, 'w', newline='', encoding='utf-8-sig') as f:
                wr = csv.DictWriter(f, fieldnames=colonnes, delimiter=';', extrasaction='ignore')
                wr.writeheader()
                wr.writerows(lignes)
            self.stdout.write(f"[SAVE] {chemin} ({len(lignes)} lignes)")

    # ------------------------------------------------------------------ écriture
    def _ecrire(self, cibles, sauvegarde):
        from apps.billing.models import Releve
        ids = [c['releve_id'] for c in cibles]
        actuels = {str(r.id): r for r in Releve.objects.filter(id__in=ids)}
        # sauvegarde AVANT toute écriture : valeurs d'avant de chaque relevé
        avant = [{'id': i, 'numeroDiameX': actuels[i].numeroDiameX, 'baseDiameX': actuels[i].baseDiameX}
                 for i in ids if i in actuels]
        with open(sauvegarde, 'x', encoding='utf-8') as f:
            json.dump({'marqueur': MARQUEUR, 'releves': avant}, f)
        self.stdout.write(f"[SAVE] sauvegarde des valeurs d'avant : {sauvegarde} ({len(avant)} releves)")

        a_maj = []
        for c in cibles:
            r = actuels.get(c['releve_id'])
            if r is None or not _vide(r.numeroDiameX):  # re-controle : jamais ecraser un pointage
                continue
            r.numeroDiameX = c['pieces'][:50]
            r.baseDiameX = MARQUEUR
            a_maj.append(r)
        with transaction.atomic():
            Releve.objects.bulk_update(a_maj, ['numeroDiameX', 'baseDiameX'], batch_size=500)
        self.stdout.write(self.style.SUCCESS(f"[OK] {len(a_maj)} releves marques ({MARQUEUR})."))

    def _annuler(self, chemin):
        from apps.billing.models import Releve
        with open(chemin, encoding='utf-8') as f:
            data = json.load(f)
        avant = {x['id']: x for x in data['releves']}
        a_maj = []
        for r in Releve.objects.filter(id__in=list(avant), baseDiameX=MARQUEUR):  # que les marques HISTORIQUE
            r.numeroDiameX, r.baseDiameX = avant[str(r.id)]['numeroDiameX'], avant[str(r.id)]['baseDiameX']
            a_maj.append(r)
        with transaction.atomic():
            Releve.objects.bulk_update(a_maj, ['numeroDiameX', 'baseDiameX'], batch_size=500)
        self.stdout.write(self.style.SUCCESS(f"[OK] {len(a_maj)} releves restaures sur {len(avant)} dans la sauvegarde."))
