"""
Supprime les copies en double de la compta historique (EcritureHistorique).

Cause : la cle d'idempotence de l'import est (fichier_source, ligne_source). Le meme classeur
importe sous un autre nom de fichier recree TOUTES ses lignes ; les pages additionnent alors
les copies (recettes x2, x3...) et une correction faite sur une copie n'a aucun effet sur les autres.

On GARDE une source (--garder) et on supprime, dans les autres sources, les lignes qui sont la
meme ecriture (meme n° de ligne ET meme date, compte, piece, debit, credit). Une ligne d'une autre
source sans equivalent dans la source gardee n'est jamais supprimee.

Avant de supprimer : si la ligne gardee n'a pas d'ouvrage rattache et qu'une copie en a un, il est
repris ; une ligne CORRIGEE (modifie_le) n'est jamais modifiee.

    python manage.py dedoublonner_compta_historique --garder "<fichier_source>"                  # essai a blanc
    python manage.py dedoublonner_compta_historique --garder "<fichier_source>" --ecrire --sauvegarde copies.jsonl.gz
    python manage.py dedoublonner_compta_historique --restaurer copies.jsonl.gz                  # remet les copies
"""
import gzip
import json
import os
from collections import Counter, defaultdict
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

CLE_IDENTITE = ('date_ecriture', 'compte', 'numero_piece', 'debit', 'credit')


def _serialiser(valeur):
    if isinstance(valeur, (Decimal, UUID)):
        return str(valeur)
    if isinstance(valeur, (date, datetime)):
        return valeur.isoformat()
    return valeur


class Command(BaseCommand):
    help = "Supprime les copies en double de la compta historique (essai a blanc par defaut)."

    def add_arguments(self, parser):
        parser.add_argument('--garder', help="fichier_source a conserver.")
        parser.add_argument('--ecrire', action='store_true', help="Supprime reellement (sinon essai a blanc).")
        parser.add_argument('--sauvegarde', help="Fichier .jsonl.gz des lignes supprimees (obligatoire avec --ecrire).")
        parser.add_argument('--restaurer', metavar='SAUVEGARDE', help="Remet les lignes d'un fichier de sauvegarde.")

    def handle(self, *args, **opts):
        if opts['restaurer']:
            return self._restaurer(opts['restaurer'])
        if not opts['garder']:
            raise CommandError("--garder <fichier_source> est obligatoire.")
        if opts['ecrire'] and not opts['sauvegarde']:
            raise CommandError("--ecrire exige --sauvegarde <fichier.jsonl.gz> (lignes supprimees, pour restaurer).")
        if opts['ecrire'] and os.path.exists(opts['sauvegarde']):
            raise CommandError(f"{opts['sauvegarde']} existe deja : choisir un nouveau nom (rien n'est ecrase).")
        self._dedoublonner(opts['garder'], opts['ecrire'], opts['sauvegarde'])

    # ------------------------------------------------------------------ analyse
    def _dedoublonner(self, garder, ecrire, sauvegarde):
        from apps.accounting.models import EcritureHistorique as E
        sources = sorted(E.objects.order_by().values_list('fichier_source', flat=True).distinct())
        if garder not in sources:
            raise CommandError(f"Source inconnue. Sources presentes : {sources}")

        def identite(r):
            return tuple(r[c] for c in CLE_IDENTITE)

        champs = ('id', 'ligne_source', 'fichier_source', 'ouvrage_id', 'modifie_le') + CLE_IDENTITE
        gardees = {r['ligne_source']: r for r in E.objects.filter(fichier_source=garder).order_by().values(*champs)}
        a_supprimer, orphelines, differentes = [], Counter(), Counter()
        ouvrage_a_reprendre = {}
        for r in E.objects.exclude(fichier_source=garder).order_by().values(*champs):
            g = gardees.get(r['ligne_source'])
            if g is None:
                orphelines[r['fichier_source']] += 1
            elif identite(g) != identite(r):
                differentes[r['fichier_source']] += 1
            else:
                a_supprimer.append(r['id'])
                if g['ouvrage_id'] is None and r['ouvrage_id'] is not None and g['modifie_le'] is None:
                    ouvrage_a_reprendre.setdefault(g['id'], r['ouvrage_id'])

        w = self.stdout.write
        w(f"\n=== DEDOUBLONNAGE : on garde '{garder}' ({len(gardees)} lignes) ===")
        w(f"  copies identiques a supprimer          : {len(a_supprimer)}")
        w(f"  ouvrages repris depuis une copie       : {len(ouvrage_a_reprendre)}")
        w(f"  lignes d'autres sources SANS equivalent (conservees) : {sum(orphelines.values())} {dict(orphelines) or ''}")
        w(f"  meme n° de ligne mais ecriture differente (conservees): {sum(differentes.values())} {dict(differentes) or ''}")
        w(f"  lignes corrigees dans la source gardee : {E.objects.filter(fichier_source=garder, modifie_le__isnull=False).count()}")
        if not ecrire:
            w(self.style.WARNING("[ESSAI A BLANC] Rien n'a ete modifie. Relancer avec --ecrire --sauvegarde <fichier.jsonl.gz>."))
            return

        # 1) sauvegarde complete des lignes qui vont disparaitre
        noms = [f.attname for f in E._meta.concrete_fields]
        n = 0
        with gzip.open(sauvegarde, 'wt', encoding='utf-8') as f:
            for lot in range(0, len(a_supprimer), 2000):
                for ligne in E.objects.filter(id__in=a_supprimer[lot:lot + 2000]).order_by().values(*noms):
                    f.write(json.dumps({k: _serialiser(v) for k, v in ligne.items()}) + '\n')
                    n += 1
        if n != len(a_supprimer):
            os.remove(sauvegarde)
            raise CommandError(f"Sauvegarde incomplete ({n}/{len(a_supprimer)}) : rien n'a ete supprime.")
        w(f"[SAVE] {n} lignes sauvegardees dans {sauvegarde}")

        # 2) reprise des ouvrages puis suppression, en une transaction
        with transaction.atomic():
            for id_garde, ouvrage_id in ouvrage_a_reprendre.items():
                E.objects.filter(id=id_garde, ouvrage__isnull=True).update(ouvrage_id=ouvrage_id)
            supprimees = 0
            for lot in range(0, len(a_supprimer), 2000):
                supprimees += E.objects.filter(id__in=a_supprimer[lot:lot + 2000]).delete()[0]
        w(self.style.SUCCESS(f"[OK] {supprimees} copies supprimees, {len(ouvrage_a_reprendre)} ouvrage(s) repris. "
                             f"Restauration : --restaurer {sauvegarde}"))

    # ------------------------------------------------------------------ restauration
    def _restaurer(self, chemin):
        from apps.accounting.models import EcritureHistorique as E
        champs = {f.attname: f for f in E._meta.concrete_fields}
        objets = []
        with gzip.open(chemin, 'rt', encoding='utf-8') as f:
            for ligne in f:
                brut = json.loads(ligne)
                valeurs = {}
                for nom, valeur in brut.items():
                    champ = champs[nom]
                    cible = champ.target_field if champ.is_relation else champ
                    valeurs[nom] = None if valeur is None else cible.to_python(valeur)
                objets.append(E(**valeurs))
        with transaction.atomic():
            E.objects.bulk_create(objets, batch_size=1000, ignore_conflicts=True)
        self.stdout.write(self.style.SUCCESS(f"[OK] {len(objets)} lignes remises (celles deja presentes sont ignorees)."))
