"""Import du classeur « Récap Mission » (suivi d'un employé) vers ``ActiviteSuivie``.

Colonnes attendues (ligne 1) : Mission, Domaine, Résultats attendus, Livrable, Échéance,
État d'avancement, Suite à donner, Responsable, Difficultés rencontrées.
Une ligne = une activité. Réimport idempotent : clé (nom du fichier, numéro de ligne) ; une
ligne déjà importée n'est jamais écrasée (le suivi saisi dans Hydria prime) sauf ``mettre_a_jour``.

Second format reconnu, la checklist par base : colonnes Rubrique, Sujet, Tâche à effectuer,
Échéance précise et, pour chaque base, « Responsable <base> » et « Date de réalisation <base> ».
Une ligne donne une activité par base (clé : nom du fichier + base, numéro de ligne).
"""
import datetime as dt
import re
import unicodedata

from .models_suivi_activites import ActivitePeriodique, ActiviteSuivie

ENTETES = {
    'mission': 'mission',
    'domaine': 'domaine',
    'resultats attendus': 'resultat_attendu',
    'livrable': 'livrable',
    'echeance': 'echeance',
    "etat d'avancement": 'avancement',
    'suite a donner': 'suite_a_donner',
    'responsable': 'responsable',
    'difficultes rencontrees': 'difficultes',
}


def _norme(texte):
    texte = unicodedata.normalize('NFKD', str(texte or '').replace('\xa0', ' ')).casefold()
    texte = ''.join(c for c in texte if not unicodedata.combining(c))
    return re.sub(r'\s+', ' ', texte.replace('’', "'")).strip()


def _texte(valeur):
    if valeur is None:
        return ''
    return str(valeur).replace('\xa0', ' ').strip()


def _parse_date(valeur):
    """(date | None, texte libre) : datetime natif, JJ/MM/AAAA ou AAAA-MM-JJ, sinon texte libre."""
    if isinstance(valeur, dt.datetime):
        return valeur.date(), ''
    if isinstance(valeur, dt.date):
        return valeur, ''
    texte = _texte(valeur)
    if not texte:
        return None, ''
    for motif, ordre in ((r'^(\d{1,2})/(\d{1,2})/(\d{4})$', 'jma'), (r'^(\d{4})-(\d{2})-(\d{2})$', 'amj')):
        trouve = re.match(motif, texte)
        if trouve:
            a, b, c = (int(x) for x in trouve.groups())
            try:
                return (dt.date(c, b, a) if ordre == 'jma' else dt.date(a, b, c)), ''
            except ValueError:
                break
    return None, texte


def deduire_statut(avancement, suite):
    """Statut déduit de l'état d'avancement et de la suite : « Fait » ; « attente » ; sinon en cours."""
    av, su = _norme(avancement), _norme(suite)
    if av == 'fait':
        return 'fait'
    if 'attente' in su or 'attente' in av:
        return 'en_attente'
    if av or su:
        return 'en_cours'
    return 'a_faire'


class ResolveurEmployes:
    """Rattache un nom du classeur à un employé (surnom, nom ou prénom entier, sans accent)."""

    def __init__(self):
        from apps.employees.models import Employe
        # Le surnom d'un employé en poste prime sur les homonymies (prénoms, anciens employés).
        actifs = {}
        for employe in Employe.objects.filter(date_debauchage__actif=True).only('id', 'surnom'):
            actifs.setdefault(_norme(employe.surnom), []).append(employe)
        self.surnoms_actifs = {cle: liste[0] for cle, liste in actifs.items() if cle and len(liste) == 1}
        self.index = {}
        ambigus = set()
        for employe in Employe.objects.all().only('id', 'surnom', 'nom', 'prenom'):
            for valeur in (employe.surnom, employe.nom, (employe.prenom or '').split(' ')[0]):
                cle = _norme(valeur)
                if not cle:
                    continue
                if cle in self.index and self.index[cle].pk != employe.pk:
                    ambigus.add(cle)
                self.index.setdefault(cle, employe)
        for cle in ambigus:
            self.index.pop(cle, None)

    def trouver(self, nom):
        cle = _norme(nom)
        return self.surnoms_actifs.get(cle) or self.index.get(cle)

    def decouper(self, texte):
        return [n.strip() for n in re.split(r'[,;/]|\bet\b', texte or '') if n.strip()]


def _colonnes_checklist(entete):
    """Colonnes d'une checklist par base, ou ``None`` si la feuille n'est pas à ce format."""
    titres = [(_norme(t), _texte(t)) for t in entete]

    def position(debut):
        return next((i for i, (norme, _) in enumerate(titres) if norme.startswith(debut)), None)

    colonnes = {
        'domaine': position('rubrique'), 'mission': position('sujet'), 'periode': position('periode'),
        'tache': position('tache'), 'validation': position('validation'),
        'echeance': position('echeance'), 'observations': position('observations'),
    }
    bases = []
    for i, (norme, brut) in enumerate(titres):
        if norme.startswith('responsable '):
            nom = brut.split(None, 1)[1].strip()
            bases.append((nom, i, position('date de realisation ' + _norme(nom))))
    if colonnes['mission'] is None or colonnes['tache'] is None or not bases:
        return None
    colonnes['bases'] = bases
    return colonnes


def _importer_checklist(feuille, colonnes, source, mettre_a_jour, simuler):
    """Une activité par ligne et par base ; le responsable de la base est aussi l'employé suivi."""
    resolveur = ResolveurEmployes()
    compte = {'crees': 0, 'mises_a_jour': 0, 'ignorees': 0, 'vides': 0}
    non_rattaches = set()
    for numero, ligne in enumerate(feuille.iter_rows(min_row=2, values_only=True), start=2):
        def val(cle_ou_position):
            position = colonnes.get(cle_ou_position) if isinstance(cle_ou_position, str) else cle_ou_position
            return ligne[position] if position is not None and position < len(ligne) else None

        if not _texte(val('mission')) and not _texte(val('tache')):
            compte['vides'] += 1
            continue
        echeance, echeance_libelle = _parse_date(val('echeance'))
        complements = '\n'.join(
            f'{titre} : {_texte(val(cle))}'
            for titre, cle in (('Période', 'periode'), ('Validation / destinataire', 'validation'))
            if _texte(val(cle)))
        description = '\n\n'.join(p for p in (_texte(val('tache')), complements) if p)
        for base, col_responsable, col_realisation in colonnes['bases']:
            nom = _texte(val(col_responsable))
            responsable = resolveur.trouver(nom) if nom else None
            if nom and not responsable:
                non_rattaches.add(nom)
            realisation, remarque = _parse_date(val(col_realisation))
            donnees = {
                'mission': _texte(val('mission'))[:255],
                'domaine': _texte(val('domaine'))[:120],
                'base': base[:60],
                'resultat_attendu': description,
                'livrable': _texte(val('observations')),
                'echeance': echeance,
                'echeance_libelle': echeance_libelle[:120],
                'date_realisation': realisation,
                'avancement': remarque,
                'statut': 'fait' if realisation else ('en_cours' if remarque else 'a_faire'),
                'responsable': responsable,
                'responsable_libelle': nom[:255],
                'employe_suivi': responsable,
                'employe_suivi_libelle': nom[:120],
            }
            cle_source = f'{source[:150 - len(base)]} [{base}]'
            existante = ActiviteSuivie.objects.filter(source_import=cle_source, source_ligne=numero).first()
            if existante and not mettre_a_jour:
                compte['ignorees'] += 1
                continue
            compte['mises_a_jour' if existante else 'crees'] += 1
            if simuler:
                continue
            if existante:
                for champ, valeur in donnees.items():
                    setattr(existante, champ, valeur)
                existante.save()
            else:
                ActiviteSuivie.objects.create(source_import=cle_source, source_ligne=numero, **donnees)
    compte['employe_suivi_trouve'] = True
    compte['noms_non_rattaches'] = sorted(non_rattaches)
    return compte


def importer_classeur(chemin, employe_suivi_nom='', mettre_a_jour=False, simuler=False):
    """Importe la checklist par base si une feuille a ce format, sinon la première feuille.
    Retourne un dict de compteurs et la liste des noms non rattachés."""
    import openpyxl
    classeur = openpyxl.load_workbook(chemin, data_only=True)
    feuille = classeur.worksheets[0]
    source = str(chemin).replace('\\', '/').rsplit('/', 1)[-1][:160]
    for candidate in classeur.worksheets:
        colonnes_checklist = _colonnes_checklist(next(candidate.iter_rows(max_row=1, values_only=True), ()))
        if colonnes_checklist:
            return _importer_checklist(candidate, colonnes_checklist, source, mettre_a_jour, simuler)
    resolveur = ResolveurEmployes()
    suivi = resolveur.trouver(employe_suivi_nom) if employe_suivi_nom else None

    lignes = feuille.iter_rows(values_only=True)
    entete = next(lignes, None) or ()
    colonnes = {}
    for position, titre in enumerate(entete):
        champ = ENTETES.get(_norme(titre))
        if champ:
            colonnes[champ] = position
    if 'mission' not in colonnes and 'domaine' not in colonnes:
        raise ValueError("En-têtes introuvables : attendu au moins « Mission » ou « Domaine ».")

    compte = {'crees': 0, 'mises_a_jour': 0, 'ignorees': 0, 'vides': 0}
    non_rattaches = set()
    for numero, ligne in enumerate(lignes, start=2):
        def val(champ):
            position = colonnes.get(champ)
            return ligne[position] if position is not None and position < len(ligne) else None

        if not any(_texte(c) for c in ligne):
            compte['vides'] += 1
            continue
        echeance, echeance_libelle = _parse_date(val('echeance'))
        responsable_texte = _texte(val('responsable'))
        noms = resolveur.decouper(responsable_texte)
        responsable = resolveur.trouver(noms[0]) if len(noms) == 1 else None
        for nom in noms:
            if not resolveur.trouver(nom):
                non_rattaches.add(nom)
        donnees = {
            'mission': _texte(val('mission'))[:255],
            'domaine': _texte(val('domaine'))[:120],
            'resultat_attendu': _texte(val('resultat_attendu')),
            'livrable': _texte(val('livrable')),
            'echeance': echeance,
            'echeance_libelle': echeance_libelle[:120],
            'avancement': _texte(val('avancement')),
            'suite_a_donner': _texte(val('suite_a_donner')),
            'difficultes': _texte(val('difficultes')),
            'responsable': responsable,
            'responsable_libelle': responsable_texte[:255],
            'employe_suivi': suivi,
            'employe_suivi_libelle': (employe_suivi_nom or '')[:120],
        }
        donnees['statut'] = deduire_statut(donnees['avancement'], donnees['suite_a_donner'])
        existante = ActiviteSuivie.objects.filter(source_import=source, source_ligne=numero).first()
        if existante and not mettre_a_jour:
            compte['ignorees'] += 1
            continue
        if simuler:
            compte['mises_a_jour' if existante else 'crees'] += 1
            continue
        if existante:
            for champ, valeur in donnees.items():
                setattr(existante, champ, valeur)
            existante.save()
            compte['mises_a_jour'] += 1
        else:
            ActiviteSuivie.objects.create(source_import=source, source_ligne=numero, **donnees)
            compte['crees'] += 1
    compte['employe_suivi_trouve'] = bool(suivi)
    compte['noms_non_rattaches'] = sorted(non_rattaches)
    return compte


# ---------------------------------------------------------------- activités périodiques

def creer_occurrence(periodique, periode_debut):
    """Crée l'occurrence d'une période (copie des champs descriptifs, statut « À faire »)."""
    return ActiviteSuivie.objects.create(
        activite_periodique=periodique, periode_debut=periode_debut,
        echeance=periodique.echeance_pour(periode_debut),
        **{champ: getattr(periodique, champ) for champ in ActivitePeriodique.CHAMPS_COPIES})


def generer_occurrences(periodiques=None, aujourdhui=None):
    """Crée les occurrences manquantes des activités périodiques actives (idempotent).

    Une occurrence supprimée à la main est recréée : pour ne plus suivre une période,
    la passer en « Abandonné » plutôt que la supprimer. Retourne le nombre créé.
    """
    if periodiques is None:
        periodiques = ActivitePeriodique.objects.filter(active=True)
    periodiques = list(periodiques)
    if not periodiques:
        return 0
    existantes = set(ActiviteSuivie.objects.filter(activite_periodique__in=periodiques)
                     .values_list('activite_periodique_id', 'periode_debut'))
    crees = 0
    for periodique in periodiques:
        if not periodique.active:
            continue
        for debut in periodique.periodes_dues(aujourdhui):
            if (periodique.pk, debut) not in existantes:
                creer_occurrence(periodique, debut)
                crees += 1
    return crees


def propager_aux_occurrences_a_venir(periodique, aujourdhui=None):
    """Recopie les champs descriptifs et l'échéance sur les occurrences pas encore commencées
    (statut « À faire ») des périodes en cours ou futures. Retourne le nombre mis à jour."""
    aujourdhui = aujourdhui or dt.date.today()
    debut_courant = periodique.debut_periode(aujourdhui)
    nb = 0
    for occurrence in periodique.occurrences.filter(statut='a_faire', periode_debut__gte=debut_courant):
        for champ in ActivitePeriodique.CHAMPS_COPIES:
            setattr(occurrence, champ, getattr(periodique, champ))
        occurrence.echeance = periodique.echeance_pour(occurrence.periode_debut)
        occurrence.save()
        nb += 1
    return nb


def rattacher_activite(activite, periodique):
    """Rattache une activité existante à une activité périodique, comme occurrence de la période
    qui contient son échéance (ou aujourd'hui). Retourne False si cette période a déjà la sienne."""
    periode = periodique.debut_periode(activite.echeance or dt.date.today())
    if periodique.occurrences.filter(periode_debut=periode).exclude(pk=activite.pk).exists():
        return False
    activite.activite_periodique = periodique
    activite.periode_debut = periode
    activite.save(update_fields=['activite_periodique', 'periode_debut', 'updated_at'])
    return True
