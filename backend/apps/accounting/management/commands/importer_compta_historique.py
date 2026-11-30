"""
Import de la compta d'avant 2025 (grand journal en partie double) dans EcritureHistorique.

SIMULATION par défaut : rien n'est écrit en base. `--ecrire` est nécessaire pour importer.
La commande ne touche JAMAIS à BaseDiameX.

    python manage.py importer_compta_historique "<fichier.xlsm>" [--sortie correspondance.csv]
"""
import csv
import os
from collections import Counter, defaultdict
from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.accounting.historique_compta import (
    cle_ouvrage, indices_colonnes, lire_ligne,
)

FEUILLE_JOURNAL = 'GrandJournal'
FEUILLE_JOURNAL_ANCIEN = 'Saisie compta'
FEUILLE_OUVRAGES = 'Ouvrages'


class Command(BaseCommand):
    help = "Importe le grand journal d'avant 2025 (simulation par défaut)."

    def add_arguments(self, parser):
        parser.add_argument('fichier', help="Classeur Excel (.xlsx/.xlsm) de l'archive")
        parser.add_argument('--ecrire', action='store_true',
                            help="Écrit réellement en base (sinon simulation).")
        parser.add_argument('--nom-source', default='',
                            help="Nom original du classeur à enregistrer avec les lignes importées.")
        parser.add_argument('--source-alias', action='append', default=[],
                            help="Ancien nom de source équivalent (répétable) pour éviter les doublons.")
        parser.add_argument('--sortie', default='correspondance_ouvrages_historique.csv',
                            help="CSV de correspondance ancien n° d'ouvrage -> ouvrage Hydria.")

    def handle(self, *args, **opts):
        import openpyxl

        chemin = opts['fichier']
        if not os.path.isfile(chemin):
            raise CommandError(f"Fichier introuvable : {chemin}")
        nom_fichier = os.path.basename(opts.get('nom_source') or chemin)

        self.stdout.write(f"[READ] {nom_fichier}")
        wb = openpyxl.load_workbook(
            chemin, read_only=True, data_only=True,
            keep_vba=os.path.splitext(chemin)[1].lower() == '.xlsm',
        )
        feuille_journal = next(
            (nom for nom in (FEUILLE_JOURNAL, FEUILLE_JOURNAL_ANCIEN) if nom in wb.sheetnames),
            None,
        )
        if feuille_journal is None:
            raise CommandError(f"Feuille « {FEUILLE_JOURNAL} » ou « {FEUILLE_JOURNAL_ANCIEN} » absente : {wb.sheetnames}")

        anciens_ouvrages = self._lire_ouvrages(wb)
        lignes, rejets, pieces = self._lire_journal(wb[feuille_journal])

        correspondance = self._rapprocher_ouvrages(anciens_ouvrages)
        for l in lignes:
            l['_ouvrage_id'] = correspondance.get(l['ancien_numero_ouvrage'])

        self._rapport(lignes, rejets, pieces, anciens_ouvrages, correspondance)
        self._ecrire_csv(opts['sortie'], anciens_ouvrages, correspondance, lignes)

        if not opts['ecrire']:
            self.stdout.write(self.style.WARNING(
                "[SIMULATION] Rien n'a été écrit en base. Relancer avec --ecrire pour importer."))
            return
        self._importer(nom_fichier, lignes, opts.get('source_alias') or [])

    # ------------------------------------------------------------------ lecture
    def _lire_ouvrages(self, wb):
        """{ancien n°: nom d'ouvrage} d'après la feuille Ouvrages."""
        if FEUILLE_OUVRAGES not in wb.sheetnames:
            return {}
        res = {}
        lignes = wb[FEUILLE_OUVRAGES].iter_rows(values_only=True)
        entetes = [str(h or '').strip().lower() for h in next(lignes)]
        try:
            i_id, i_nom = entetes.index('id_ouvrage'), entetes.index('ouvrage')
        except ValueError:
            return {}
        for r in lignes:
            if r[i_id] is not None and r[i_nom]:
                res[int(r[i_id])] = str(r[i_nom]).strip()
        return res

    def _lire_journal(self, ws):
        it = ws.iter_rows(values_only=True)
        indices = indices_colonnes(next(it))
        lignes, rejets, pieces = [], Counter(), defaultdict(lambda: Decimal('0'))
        for n, valeurs in enumerate(it, start=2):
            if all(v is None for v in valeurs[:12]):
                continue
            ligne, motif = lire_ligne(valeurs, indices, n)
            if ligne is None:
                rejets[motif] += 1
                continue
            lignes.append(ligne)
            pieces[(ligne['date_ecriture'], ligne['numero_piece'])] += ligne['debit'] - ligne['credit']
        return lignes, rejets, pieces

    def _rapprocher_ouvrages(self, anciens):
        """{ancien n°: id Ouvrage Hydria} (lecture seule de la base).

        1) par IDXLS : le « N° ouvrage » de l'archive est l'IDXLS de l'ouvrage (`Ouvrage.idxlsx`) ;
        2) à défaut, par nom normalisé. Un résultat ambigu ou absent n'est jamais rattaché.
        """
        from apps.organization.models import Ouvrage
        par_cle = defaultdict(list)
        par_idxls = defaultdict(list)
        for oid, nom, idxls in Ouvrage.objects.values_list('id', 'nom_ouvrage', 'idxlsx'):
            par_cle[cle_ouvrage(nom)].append(oid)
            if idxls is not None and str(idxls).strip():
                par_idxls[str(idxls).strip()].append(oid)
        res = {}
        for numero, nom in anciens.items():
            candidats = par_idxls.get(str(numero), []) or par_cle.get(cle_ouvrage(nom), [])
            if len(candidats) == 1:
                res[numero] = candidats[0]
        return res

    # ------------------------------------------------------------------ rapport
    def _rapport(self, lignes, rejets, pieces, anciens, correspondance):
        w = self.stdout.write
        w(f"\n=== SIMULATION : {len(lignes)} écritures retenues ===")
        for motif, n in rejets.most_common():
            w(f"  rejetées ({motif}) : {n}")
        desequilibre = {k: v for k, v in pieces.items() if v != 0}
        w(f"  pièces déséquilibrées : {len(desequilibre)} sur {len(pieces)}")
        for (d, p), ecart in sorted(desequilibre.items(), key=lambda kv: -abs(kv[1]))[:5]:
            w(f"    pièce {p} du {d} : débit - crédit = {ecart}")

        w("\n--- Recettes retenues (crédit - débit) ---")
        for famille in ('volume', 'bp'):
            ls = [l for l in lignes if l['famille'] == famille]
            total = sum((l['credit'] - l['debit'] for l in ls), Decimal('0'))
            w(f"  {famille:7} : {len(ls):6} lignes, {total:>16,.0f} Ar")
            par_an = defaultdict(lambda: Decimal('0'))
            for l in ls:
                par_an[l['exercice']] += l['credit'] - l['debit']
            w("           " + ", ".join(f"{a}: {m:,.0f}" for a, m in sorted(par_an.items())))

        w("\n--- Rattachement aux ouvrages Hydria (lignes volume + BP) ---")
        cibles = [l for l in lignes if l['famille'] in ('volume', 'bp')]
        avec_num = [l for l in cibles if l['ancien_numero_ouvrage']]
        ok = [l for l in avec_num if l['_ouvrage_id']]
        montant = lambda ls: sum((l['credit'] - l['debit'] for l in ls), Decimal('0'))
        w(f"  avec n° d'ouvrage : {len(avec_num)}/{len(cibles)} lignes ({montant(avec_num):,.0f} Ar)")
        w(f"  rattachées        : {len(ok)}/{len(avec_num)} lignes ({montant(ok):,.0f} Ar)")
        w(f"  anciens ouvrages rattachés : {len(correspondance)}/{len(anciens)}")
        manquants = Counter()
        for l in avec_num:
            if not l['_ouvrage_id']:
                manquants[l['ancien_numero_ouvrage']] += l['credit'] - l['debit']
        w("  plus gros non rattachés :")
        for num, m in manquants.most_common(8):
            w(f"    n°{num} {anciens.get(num, '?')} : {m:,.0f} Ar")
        avec_mois = [l for l in cibles if l['mois_facture']]
        w(f"\n  mois de facture connu : {len(avec_mois)}/{len(cibles)} lignes")

    def _ecrire_csv(self, sortie, anciens, correspondance, lignes):
        montants = defaultdict(lambda: Decimal('0'))
        for l in lignes:
            if l['famille'] in ('volume', 'bp') and l['ancien_numero_ouvrage']:
                montants[l['ancien_numero_ouvrage']] += l['credit'] - l['debit']
        with open(sortie, 'w', newline='', encoding='utf-8-sig') as f:
            wr = csv.writer(f, delimiter=';')
            wr.writerow(['ancien_numero', 'ancien_nom', 'ouvrage_hydria_id', 'recettes_volume_bp_Ar'])
            for num, nom in sorted(anciens.items()):
                wr.writerow([num, nom, correspondance.get(num, ''), int(montants.get(num, 0))])
        self.stdout.write(f"[SAVE] Correspondance à valider : {sortie}")

    # ------------------------------------------------------------------ écriture
    def _importer(self, nom_fichier, lignes, source_aliases=None):
        from apps.accounting.models import EcritureHistorique
        sources = [nom_fichier] + [s for s in (source_aliases or []) if s and s != nom_fichier]
        existantes = {}
        for source, ligne in EcritureHistorique.objects.filter(fichier_source__in=sources).order_by(
                'fichier_source').values_list('fichier_source', 'ligne_source'):
            existantes.setdefault(ligne, source)
        objets = []
        for l in lignes:
            d = {k: v for k, v in l.items() if not k.startswith('_')}
            objets.append(EcritureHistorique(
                fichier_source=existantes.get(l['ligne_source'], nom_fichier),
                ouvrage_id=l['_ouvrage_id'], **d))
        champs = [
            'exercice', 'numero_piece', 'date_ecriture', 'compte', 'nom_compte', 'famille',
            'site', 'libelle', 'reste_libelle', 'debit', 'credit', 'client',
            'ancien_numero_ouvrage', 'ancien_numero_pdo', 'ouvrage', 'mois_facture',
            'annee_paiement_usagers', 'pointe',
        ]
        with transaction.atomic():
            EcritureHistorique.objects.bulk_create(
                objets, batch_size=1000, update_conflicts=True,
                update_fields=champs, unique_fields=['fichier_source', 'ligne_source'],
            )
        self.stdout.write(self.style.SUCCESS(f"[OK] {len(objets)} écritures ajoutées ou actualisées."))
