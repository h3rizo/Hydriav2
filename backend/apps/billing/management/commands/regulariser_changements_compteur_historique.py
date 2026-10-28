"""Regularise les anciens changements de compteur (index qui repart plus bas) par de vrais
changements de compteur : compteurs, ChangementCompteurAbonne et segments de consommation.

Source : la feuille « A » du fichier Excel de regularisation (colonnes remplies a la main).

Securite :
- essai a blanc par defaut (rien n'est ecrit) ;
- --ecrire exige --sauvegarde <fichier.json> (liste de ce qui est cree + valeurs d'origine) ;
- --annuler <fichier.json> defait l'operation ;
- ne modifie NI le volume facture, NI le montant, NI la consommation stockee des releves
  (lignes deja en comptabilite) : seuls compteur_abonne et origine_calcul changent.
- le compteur actuel du point d'eau (PointEau.compteur_abonne_actuel) n'est pas modifie :
  le workflow de saisie futur reste inchange.

Second temps, --aligner-volumes (sans Excel) : pour les releves regularises par cette commande
(compteurs HIST-...), remplace les volumes stockes faux par le total des segments :
consommation = volume physique, volume non facture (ancienne rustine negative) = 0,
volume facture = consommation - cartes sociales. Le MONTANT n'est pas modifie (il a deja ete
calcule sur le bon volume). Valeurs d'origine sauvegardees dans le JSON pour --annuler.
"""
import json
from datetime import date, datetime
from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.billing.models import (
    ChangementCompteurAbonne,
    CompteurAbonne,
    Releve,
    SegmentConsommationReleve,
)

EXPLICATION = "Regularisation historique (ancien workflow de changement de compteur)"
COLONNES = {
    'releve': 'id releve',
    'ancien_numero': 'numero ancien compteur',
    'retrait': "index de retrait de l'ancien",
    'date_changement': 'date du changement',
    'nouveau_numero': 'numero nouveau compteur',
    'initial': 'index initial du nouveau',
    'motif': 'motif',
}


def _dec(valeur):
    return Decimal(str(round(float(valeur), 2)))


def _date(valeur):
    if isinstance(valeur, datetime):
        return valeur.date()
    if isinstance(valeur, date):
        return valeur
    return datetime.strptime(str(valeur).strip()[:10], '%Y-%m-%d').date()


def lire_feuille(chemin):
    from openpyxl import load_workbook

    classeur = load_workbook(chemin, data_only=True)
    feuille = classeur.worksheets[0]
    lignes = list(feuille.iter_rows(values_only=True))
    entetes = [str(c or '').strip().lower() for c in lignes[0]]
    index = {}
    for cle, nom in COLONNES.items():
        if nom not in entetes:
            raise CommandError(f"Colonne manquante dans le fichier : {nom!r}")
        index[cle] = entetes.index(nom)
    resultat = []
    for ligne in lignes[1:]:
        if not ligne[index['releve']]:
            continue
        resultat.append({cle: ligne[i] for cle, i in index.items()})
    return resultat


def planifier(lignes):
    """Valide chaque ligne et calcule le plan, sans rien ecrire."""
    plan, erreurs = [], []
    releves = {
        str(r.id): r for r in Releve.objects.select_related('point_eau').filter(
            id__in=[str(l['releve']) for l in lignes]
        )
    }
    lignes = sorted(
        lignes,
        key=lambda l: (str(releves[str(l['releve'])].point_eau_id) if str(l['releve']) in releves else '',
                       _date(l['date_changement'])),
    )
    numeros_pris = set()
    dernier_nouveau_par_pe = {}  # numero du dernier compteur « nouveau » prevu, par point d'eau
    for l in lignes:
        rid = str(l['releve'])
        releve = releves.get(rid)
        if releve is None:
            erreurs.append(f"{rid} : releve introuvable")
            continue
        etiquette = f"PE {releve.point_eau.idxls} {releve.datereleve}"
        if releve.origine_calcul != 'legacy':
            erreurs.append(f"{etiquette} : deja regularise ou gere (origine {releve.origine_calcul}), ignore")
            continue
        if ChangementCompteurAbonne.objects.filter(releve_facture=releve).exists():
            erreurs.append(f"{etiquette} : un changement est deja rattache a ce releve, ignore")
            continue
        try:
            ref = _dec(releve.ancienindex)
            retrait = _dec(l['retrait'])
            initial = _dec(l['initial'])
            nouvel = _dec(releve.nouvelindex)
            date_chg = _date(l['date_changement'])
        except (TypeError, ValueError):
            erreurs.append(f"{etiquette} : valeurs manquantes ou illisibles")
            continue
        if retrait < ref:
            erreurs.append(f"{etiquette} : index de retrait {retrait} < ancien index {ref}")
            continue
        if initial < 0 or nouvel < initial:
            erreurs.append(f"{etiquette} : index initial {initial} incoherent avec le nouvel index {nouvel}")
            continue
        if date_chg > releve.datereleve:
            erreurs.append(f"{etiquette} : date du changement posterieure au releve")
            continue

        suffixe = date_chg.strftime('%Y%m%d')
        pe_id = str(releve.point_eau_id)
        numero_av = (str(l['ancien_numero']).strip() if l['ancien_numero'] else '') or f"HIST-{releve.point_eau.idxls}-{suffixe}-AV"
        numero_ap = (str(l['nouveau_numero']).strip() if l['nouveau_numero'] else '') or f"HIST-{releve.point_eau.idxls}-{suffixe}-AP"
        reutilise = dernier_nouveau_par_pe.get(pe_id)  # chaine : le « nouveau » precedent devient l'ancien
        if reutilise:
            numero_av = reutilise
        deja = [n for n in (numero_ap,) + (() if reutilise else (numero_av,))
                if n in numeros_pris or CompteurAbonne.objects.filter(numero=n).exists()]
        if deja:
            erreurs.append(f"{etiquette} : numero de compteur deja utilise {deja}")
            continue
        numeros_pris.update({numero_ap, numero_av})
        dernier_nouveau_par_pe[pe_id] = numero_ap
        precedent = (Releve.objects.filter(point_eau=releve.point_eau, datereleve__lt=releve.datereleve)
                     .order_by('-datereleve').first())
        plan.append({
            'releve': releve, 'etiquette': etiquette, 'ref': ref, 'retrait': retrait, 'initial': initial,
            'nouvel': nouvel, 'date_changement': date_chg, 'numero_av': numero_av, 'numero_ap': numero_ap,
            'reutilise': bool(reutilise), 'precedent': precedent,
            'motif': (str(l['motif']).strip() if l['motif'] else '') or 'autre',
            'volume_avant': retrait - ref, 'volume_apres': nouvel - initial,
            'ancien_volume_physique': releve.volume_physique,
        })
    return plan, erreurs


def appliquer(plan):
    """Cree les objets ; retourne le journal pour l'annulation."""
    journal = {'compteurs': [], 'changements': [], 'segments': [], 'releves': []}
    comptes = {}
    for p in plan:
        releve = p['releve']
        pe = releve.point_eau
        if p['reutilise']:
            ancien = comptes[p['numero_av']]
            ancien.date_retrait = p['date_changement']
            ancien.index_retrait = p['retrait']
            ancien.statut = 'hors_service'
            ancien.save(update_fields=['date_retrait', 'index_retrait', 'statut', 'updated_at'])
        else:
            installation = min(p['precedent'].datereleve if p['precedent'] else p['date_changement'], p['date_changement'])
            ancien = CompteurAbonne(
                point_eau=pe, numero=p['numero_av'], date_installation=installation, date_retrait=p['date_changement'],
                index_initial=Decimal('0'), index_retrait=p['retrait'], statut='hors_service',
            )
            ancien.full_clean(exclude=['point_eau'])
            ancien.save()
            journal['compteurs'].append(str(ancien.id))
        nouveau = CompteurAbonne(
            point_eau=pe, numero=p['numero_ap'], date_installation=p['date_changement'],
            index_initial=p['initial'], statut='operationnel',
        )
        nouveau.full_clean(exclude=['point_eau'])
        nouveau.save()
        journal['compteurs'].append(str(nouveau.id))
        comptes[p['numero_ap']] = nouveau
        comptes.setdefault(p['numero_av'], ancien)

        changement = ChangementCompteurAbonne(
            point_eau=pe, ancien_compteur=ancien, nouveau_compteur=nouveau,
            releve_precedent=p['precedent'], releve_facture=releve, date_changement=p['date_changement'],
            index_reference_ancien=p['ref'], index_retrait=p['retrait'], index_initial_nouveau=p['initial'],
            motif=p['motif'], explication=EXPLICATION,
        )
        changement.full_clean()
        changement.save()
        journal['changements'].append(str(changement.id))

        for ordre, (compteur, type_segment, debut, fin, i_debut, i_fin) in enumerate([
            (ancien, 'avant_changement', p['precedent'].datereleve if p['precedent'] else None,
             p['date_changement'], p['ref'], p['retrait']),
            (nouveau, 'apres_changement', p['date_changement'], releve.datereleve, p['initial'], p['nouvel']),
        ], start=1):
            segment = SegmentConsommationReleve.objects.create(
                releve=releve, compteur=compteur, ordre=ordre, type_segment=type_segment, date_debut=debut,
                date_fin=fin, index_debut=i_debut, index_fin=i_fin, volume=i_fin - i_debut,
            )
            journal['segments'].append(str(segment.id))

        journal['releves'].append({
            'id': str(releve.id), 'compteur_abonne_id': str(releve.compteur_abonne_id) if releve.compteur_abonne_id else None,
            'origine_calcul': releve.origine_calcul,
        })
        # update() : aucun effet de bord de save() ; volume facture / montant / consommation intacts
        Releve.objects.filter(pk=releve.pk).update(compteur_abonne=nouveau, origine_calcul='multi_compteur')
    return journal


def planifier_alignement():
    """Releves regularises (compteurs HIST-...) dont les volumes stockes different du total des segments."""
    plan = []
    releves = (Releve.objects.filter(
        origine_calcul='multi_compteur', segments_consommation__compteur__numero__startswith='HIST-',
    ).distinct().select_related('point_eau').order_by('point_eau__idxls', 'datereleve'))
    for releve in releves:
        physique = round(releve.volume_physique, 2)
        facture = round(max(physique - (releve.volume_carte_sociale or 0), 0), 2)
        avant = (round(releve.consommation, 2), round(releve.volume_non_facture or 0, 2), round(releve.volume_facture or 0, 2))
        apres = (physique, 0.0, facture)
        if avant != apres:
            plan.append({'releve': releve, 'avant': avant, 'apres': apres})
    return plan


def appliquer_alignement(plan):
    journal = {'volumes': []}
    for item in plan:
        releve = item['releve']
        journal['volumes'].append({
            'id': str(releve.id), 'consommation': releve.consommation,
            'volume_non_facture': releve.volume_non_facture, 'volume_facture': releve.volume_facture,
        })
        # update() : montant, statut, DiameX et le reste du releve restent intacts
        Releve.objects.filter(pk=releve.pk).update(
            consommation=item['apres'][0], volume_non_facture=item['apres'][1], volume_facture=item['apres'][2],
        )
    return journal


def annuler_alignement(journal):
    for item in journal['volumes']:
        Releve.objects.filter(pk=item['id']).update(
            consommation=item['consommation'], volume_non_facture=item['volume_non_facture'],
            volume_facture=item['volume_facture'],
        )


def annuler(journal):
    SegmentConsommationReleve.objects.filter(id__in=journal['segments']).delete()
    ChangementCompteurAbonne.objects.filter(id__in=journal['changements']).delete()
    for item in journal['releves']:
        Releve.objects.filter(pk=item['id']).update(
            compteur_abonne_id=item['compteur_abonne_id'], origine_calcul=item['origine_calcul'],
        )
    # Les compteurs reutilises en chaine (non crees ici) gardent leur etat : on ne supprime que ce qui a ete cree.
    CompteurAbonne.objects.filter(id__in=journal['compteurs']).delete()


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument('fichier', nargs='?', help="Excel de regularisation (feuille A)")
        parser.add_argument('--ecrire', action='store_true', help="Applique (essai a blanc sinon)")
        parser.add_argument('--sauvegarde', help="Fichier JSON ecrit pour pouvoir annuler (obligatoire avec --ecrire)")
        parser.add_argument('--annuler', metavar='SAUVEGARDE_JSON', help="Defait une regularisation")
        parser.add_argument('--aligner-volumes', action='store_true',
                            help="Aligne consommation / non facture / volume facture sur les segments (sans Excel)")

    def handle(self, *args, **options):
        if options['annuler']:
            with open(options['annuler'], encoding='utf-8') as f:
                journal = json.load(f)
            with transaction.atomic():
                if 'volumes' in journal:
                    annuler_alignement(journal)
                    self.stdout.write(self.style.SUCCESS(
                        f"Annule : {len(journal['volumes'])} releve(s) remis a leurs volumes d'origine."))
                else:
                    annuler(journal)
                    self.stdout.write(self.style.SUCCESS(
                        f"Annule : {len(journal['changements'])} changement(s), {len(journal['compteurs'])} compteur(s)."))
            return
        if options['aligner_volumes']:
            if options['ecrire'] and not options['sauvegarde']:
                raise CommandError("--ecrire exige --sauvegarde <fichier.json>.")
            plan = planifier_alignement()
            for item in plan:
                r = item['releve']
                self.stdout.write(
                    f"PE {r.point_eau.idxls} {r.datereleve}  conso/non facture/facture : {item['avant']} -> {item['apres']}  "
                    f"(montant inchange : {r.montant})")
            self.stdout.write(f"{len(plan)} releve(s) a aligner.")
            if not options['ecrire']:
                self.stdout.write("Essai a blanc : rien n'a ete ecrit. Ajoutez --ecrire --sauvegarde x.json.")
                return
            with transaction.atomic():
                journal = appliquer_alignement(plan)
                with open(options['sauvegarde'], 'w', encoding='utf-8') as f:
                    json.dump(journal, f, indent=1)
            self.stdout.write(self.style.SUCCESS(f"Ecrit : {len(plan)} releve(s). Sauvegarde : {options['sauvegarde']}"))
            return
        if not options['fichier']:
            raise CommandError("Indiquez le fichier Excel (ou --annuler).")
        if options['ecrire'] and not options['sauvegarde']:
            raise CommandError("--ecrire exige --sauvegarde <fichier.json>.")

        plan, erreurs = planifier(lire_feuille(options['fichier']))
        for p in plan:
            self.stdout.write(
                f"{p['etiquette']:24} {p['numero_av']} -> {p['numero_ap']}  "
                f"avant {p['volume_avant']} + apres {p['volume_apres']} = {p['volume_avant'] + p['volume_apres']} m3 "
                f"(volume physique actuel : {round(p['ancien_volume_physique'], 2)})")
        for e in erreurs:
            self.stdout.write(self.style.WARNING(f"A ignorer / corriger : {e}"))
        self.stdout.write(f"{len(plan)} regularisation(s) possible(s), {len(erreurs)} probleme(s).")
        if not options['ecrire']:
            self.stdout.write("Essai a blanc : rien n'a ete ecrit. Ajoutez --ecrire --sauvegarde x.json.")
            return
        if erreurs:
            raise CommandError("Corrigez d'abord les problemes ci-dessus (rien n'a ete ecrit).")
        with transaction.atomic():
            journal = appliquer(plan)
            # Dans la transaction : si la sauvegarde ne peut pas etre ecrite, tout est annule.
            with open(options['sauvegarde'], 'w', encoding='utf-8') as f:
                json.dump(journal, f, indent=1)
        self.stdout.write(self.style.SUCCESS(
            f"Ecrit : {len(journal['changements'])} changement(s). Sauvegarde : {options['sauvegarde']}"))
