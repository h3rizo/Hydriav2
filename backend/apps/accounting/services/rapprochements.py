"""Rapprochements caisse/banque et pointage des comptes de tiers (00PERS).

Lecture sur la copie Hydria (BaseDiameX, SoldesReels, dernier import) ;
les ecritures (DATA.Match, SoldesReels) partent vers le fichier Access par
l'agent DIAMEX local, puis sont recopiees dans Hydria.
"""
from calendar import monthrange
from collections import OrderedDict
from datetime import date
from decimal import Decimal

from django.db.models import Count, F, FloatField, Q, Sum, Value
from django.db.models.functions import Coalesce

TOLERANCE = Decimal('0.01')
JOURNAUX_EXCLUS_PREFIXES = ('00PERS', '00SPLIT')
MOTS_SENSIBLES = ('salaire', 'irsa', 'cnaps', 'fmfp')
COMPTES_SENSIBLES = ('641', '631', '646')
LIBELLE_MASQUE = 'Ligne de paie (libellé masqué)'
Q_TIERS = Q(compte_code__startswith='00PERS') | Q(journal_code__startswith='00PERS')


def dec(valeur):
    """Montants BaseDiameX stockes en float : ramenes au centime."""
    return Decimal(str(valeur if valeur is not None else 0)).quantize(Decimal('0.01'))


def norm_pers(valeur):
    return ' '.join(str(valeur or '').split()).upper()


def premier_du_mois(valeur):
    """'2026-10' ou '2026-10-15' -> date(2026, 10, 1) ; None si invalide."""
    texte = str(valeur or '').strip()[:7]
    try:
        annee, mois = int(texte[:4]), int(texte[5:7])
        if texte[4] != '-' or not 2000 <= annee <= 2100:
            return None
        return date(annee, mois, 1)
    except (ValueError, IndexError):
        return None


def mois_precedent(d):
    return date(d.year - 1, 12, 1) if d.month == 1 else date(d.year, d.month - 1, 1)


def fin_du_mois(d):
    return d.replace(day=monthrange(d.year, d.month)[1])


def bases_utilisateur(user):
    """Fichiers Access de l'utilisateur (EmployeBaseDiameX) ; tous pour le superutilisateur,
    un par nom de fichier. Seuls les fichiers presents dans la copie Hydria (BaseDiameX)
    sont proposes : un fichier renomme ou abandonne n'a plus de lignes importees."""
    from apps.accounting.models import BaseDiameX
    from apps.employees.models import EmployeBaseDiameX

    importes = set(BaseDiameX.objects.values_list('fichier_source', flat=True).distinct())

    qs = EmployeBaseDiameX.objects.select_related('employe').order_by('base_diamex', 'employe__surnom')
    if not getattr(user, 'is_superuser', False):
        employe = getattr(user, 'employe', None) if hasattr(user, 'employe') else None
        if employe is None:
            return []
        qs = qs.filter(employe=employe)
    vus, bases = set(), []
    for base in qs:
        if base.base_diamex in importes and base.base_diamex not in vus:
            vus.add(base.base_diamex)
            bases.append(base)
    return bases


def base_choisie(user, base_id):
    bases = bases_utilisateur(user)
    return next((b for b in bases if str(b.id) == str(base_id or '')), None), bases


def est_sensible(ligne):
    compte = str(getattr(ligne, 'compte_code', '') or '')
    if compte.startswith(COMPTES_SENSIBLES):
        return True
    texte = ' '.join(str(getattr(ligne, champ, '') or '') for champ in ('description', 'info', 'detail')).lower()
    return any(mot in texte for mot in MOTS_SENSIBLES)


def libelle(ligne, voir_sensibles):
    if not voir_sensibles and est_sensible(ligne):
        return LIBELLE_MASQUE
    return ligne.description or ''


# ---------------------------------------------------------------- caisse / banque

def journaux_du_fichier(fichier):
    from apps.accounting.models import BaseDiameX, SoldesReels

    codes = set(BaseDiameX.objects.filter(fichier_source=fichier).values_list('journal_code', flat=True).distinct())
    codes |= set(SoldesReels.objects.filter(fichier_source=fichier).values_list('journal', flat=True).distinct())
    return sorted(c for c in codes if c and not c.startswith(JOURNAUX_EXCLUS_PREFIXES))


def journaux_fermes(fichier, aujourd_hui=None):
    """Journaux fermes :
    - dernier solde reel d'un mois termine = 0, sans operation apres ce mois. Le mois en cours
      est ignore (un 0 saisi en debut de mois n'est pas un solde de cloture), et un journal qui
      a encore des operations apres son solde a 0 reste ouvert (caisse videe chaque fin de mois) ;
    - ou journal sans aucune operation depuis 12 mois (compte abandonne sans solde a 0)."""
    from django.db.models import Max
    from django.utils import timezone
    from apps.accounting.models import BaseDiameX, SoldesReels

    debut_mois = (aujourd_hui or timezone.localdate()).replace(day=1)
    derniers = {}
    for journal, mois, ccy in (SoldesReels.objects.filter(fichier_source=fichier, date_m__lt=debut_mois)
                               .order_by('journal', '-date_m', '-date_input', '-id')
                               .values_list('journal', 'date_m', 'ccy')):
        derniers.setdefault(journal, (mois, ccy))
    derniere_op = dict(BaseDiameX.objects.filter(fichier_source=fichier).values('journal_code')
                       .annotate(m=Max('date_m')).values_list('journal_code', 'm'))
    fermes = {
        j for j, (mois, ccy) in derniers.items()
        if ccy is not None and dec(ccy) == 0 and (derniere_op.get(j) is None or derniere_op[j] <= mois)
    }
    limite = date(debut_mois.year - 1, debut_mois.month, 1)
    fermes |= {j for j, m in derniere_op.items() if j and m is not None and m < limite}
    return fermes


def _mois_suivant(d):
    return date(d.year + 1, 1, 1) if d.month == 12 else date(d.year, d.month + 1, 1)


def etats_rapprochement(fichier, journaux, aujourd_hui=None):
    """Etat du rapprochement de chaque journal pour chaque mois (agregats SQL) :
    {journal: {mois: {'cloture', 'reel', 'ecart', 'etat'}}}, etat parmi
    'ok' (solde theorique = solde reel), 'ecart', 'sans_reel' (mois termine sans solde
    reel) et 'en_cours' (mois en cours sans solde reel). Meme regle que la page :
    une ligne avec BankRec compte dans le mois de BankRec."""
    from django.db.models import Sum
    from django.utils import timezone
    from apps.accounting.models import BaseDiameX, SoldesReels

    debut_mois = (aujourd_hui or timezone.localdate()).replace(day=1)
    base = BaseDiameX.objects.filter(fichier_source=fichier, journal_code__in=journaux)
    nets = {}
    for row in (base.filter(bank_rec__isnull=True, date_m__isnull=False)
                .values('journal_code', 'date_m').annotate(i=Sum('montant_in'), o=Sum('montant_out'))):
        cle = (row['journal_code'], row['date_m'].replace(day=1))
        nets[cle] = nets.get(cle, Decimal('0')) + dec(row['i']) - dec(row['o'])
    for row in (base.filter(bank_rec__isnull=False)
                .values('journal_code', 'bank_rec').annotate(i=Sum('montant_in'), o=Sum('montant_out'))):
        cle = (row['journal_code'], row['bank_rec'].replace(day=1))
        nets[cle] = nets.get(cle, Decimal('0')) + dec(row['i']) - dec(row['o'])
    reels = {}
    for journal, mois, ccy in (SoldesReels.objects.filter(fichier_source=fichier, journal__in=journaux,
                                                           date_m__isnull=False)
                               .order_by('journal', 'date_m', '-date_input', '-id')
                               .values_list('journal', 'date_m', 'ccy')):
        reels.setdefault((journal, mois.replace(day=1)), ccy)

    etats = {}
    for journal in journaux:
        mois_connus = [m for (j, m) in list(nets) + list(reels) if j == journal]
        if not mois_connus:
            continue
        m, fin, cumul, suivi = min(mois_connus), max(max(mois_connus), debut_mois), Decimal('0'), {}
        while m <= fin:
            cumul += nets.get((journal, m), Decimal('0'))
            reel = reels.get((journal, m))
            reel = dec(reel) if reel is not None else None
            if reel is None:
                etat, ecart = ('en_cours' if m >= debut_mois else 'sans_reel'), None
            else:
                ecart = reel - cumul
                etat = 'ok' if abs(ecart) < TOLERANCE else 'ecart'
            suivi[m] = {'cloture': cumul, 'reel': reel, 'ecart': ecart, 'etat': etat}
            m = _mois_suivant(m)
        etats[journal] = suivi
    return etats


def resume_mois(etats, mois):
    """Compte, pour un mois, les journaux rapproches, en ecart et sans solde reel."""
    res = {'ok': 0, 'ecart': 0, 'sans_reel': 0, 'en_cours': 0}
    for suivi in etats.values():
        e = suivi.get(mois)
        if e:
            res[e['etat']] += 1
    return res


def mois_du_journal(fichier, journal):
    from apps.accounting.models import BaseDiameX

    return list(
        BaseDiameX.objects.filter(fichier_source=fichier, journal_code=journal, date_m__isnull=False)
        .values_list('date_m', flat=True).distinct().order_by('-date_m')
    )


def q_avant(avant):
    """Lignes rapprochees avant le mois ``avant`` : BankRec s'il est renseigne (cheque
    emis en octobre, encaisse en novembre), sinon le mois de la ligne (DateM)."""
    return Q(bank_rec__isnull=False, bank_rec__lt=avant) | Q(bank_rec__isnull=True, date_m__lt=avant)


def q_du_mois(mois):
    fin = fin_du_mois(mois)
    return Q(bank_rec__isnull=False, bank_rec__gte=mois, bank_rec__lte=fin) | Q(bank_rec__isnull=True, date_m=mois)


def _solde_theorique(fichier, journal, avant):
    """Solde du journal (In - Out) des lignes rapprochees avant le mois ``avant``."""
    from apps.accounting.models import BaseDiameX

    zero = Value(0.0, output_field=FloatField())   # montants BaseDiameX en FloatField
    agg = BaseDiameX.objects.filter(q_avant(avant), fichier_source=fichier, journal_code=journal).aggregate(
        i=Coalesce(Sum('montant_in'), zero), o=Coalesce(Sum('montant_out'), zero))
    return dec(agg['i']) - dec(agg['o'])


def solde_reel(fichier, journal, mois):
    from apps.accounting.models import SoldesReels

    return (SoldesReels.objects.filter(fichier_source=fichier, journal=journal, date_m=mois)
            .order_by('-date_input', '-id').first())


def donnees_caisse(fichier, journal, mois, voir_sensibles=True):
    from apps.accounting.models import BaseDiameX

    precedent = mois_precedent(mois)
    ouverture = _solde_theorique(fichier, journal, mois)
    reel_prec = solde_reel(fichier, journal, precedent)
    reel = solde_reel(fichier, journal, mois)

    base_qs = BaseDiameX.objects.filter(fichier_source=fichier, journal_code=journal)
    # date de rapprochement = BankRec s'il est renseigne, sinon la date recu
    lignes = sorted(
        base_qs.filter(q_du_mois(mois)),
        key=lambda l: ((l.bank_rec or l.date_rec or date.max), l.rec or 0, l.id_access or 0, l.id),
    )
    reportees = [
        {'id': l.id, 'id_access': l.id_access, 'rec': l.rec, 'date_rec': l.date_rec, 'bank_rec': l.bank_rec,
         'description': libelle(l, voir_sensibles), 'net': dec(l.montant_in) - dec(l.montant_out)}
        for l in base_qs.filter(date_m=mois, bank_rec__gt=fin_du_mois(mois)).order_by('bank_rec', 'id_access')
    ]
    jours = OrderedDict()
    courant = ouverture
    total_in = total_out = Decimal('0')
    for ligne in lignes:
        jour_ligne = ligne.bank_rec or ligne.date_rec
        cle = jour_ligne.isoformat() if jour_ligne else ''
        jour = jours.setdefault(cle, {'date': jour_ligne, 'cle': cle or 'sans-date', 'operations': [],
                                      'total_in': Decimal('0'), 'total_out': Decimal('0')})
        m_in, m_out = dec(ligne.montant_in), dec(ligne.montant_out)
        courant += m_in - m_out
        total_in += m_in
        total_out += m_out
        jour['total_in'] += m_in
        jour['total_out'] += m_out
        jour['solde'] = courant
        jour['operations'].append({
            'id': ligne.id, 'id_access': ligne.id_access, 'rec': ligne.rec,
            'compte': ligne.compte_code or '', 'pers': ligne.pers or '',
            'date_rec': ligne.date_rec, 'bank_rec': ligne.bank_rec,
            'decalee': ligne.bank_rec is not None and ligne.bank_rec != ligne.date_rec,
            **champs_edition(ligne, voir_sensibles),
            'description': libelle(ligne, voir_sensibles),
            'montant_in': m_in, 'montant_out': m_out, 'net': m_in - m_out,
        })
    for jour in jours.values():
        jour['net'] = jour['total_in'] - jour['total_out']

    cloture = ouverture + total_in - total_out
    reel_montant = dec(reel.ccy) if reel is not None and reel.ccy is not None else None
    reel_prec_montant = dec(reel_prec.ccy) if reel_prec is not None and reel_prec.ccy is not None else None
    return {
        'mois': mois, 'precedent': precedent, 'fin_mois': fin_du_mois(mois),
        'ouverture': ouverture,
        'reel_precedent': reel_prec_montant,
        'ecart_precedent': None if reel_prec_montant is None else reel_prec_montant - ouverture,
        'total_in': total_in, 'total_out': total_out, 'cloture': cloture,
        'reel': reel_montant, 'reel_obj': reel,
        'ecart': None if reel_montant is None else reel_montant - cloture,
        'jours': list(jours.values()), 'nb_operations': len(lignes),
        'reportees': reportees,
        'total_reportees': sum((r['net'] for r in reportees), Decimal('0')),
    }


# ---------------------------------------------------------------- comptes de tiers

def _impact_sql():
    from django.db.models import Case, When

    return Case(
        When(compte_code__startswith='00PERS', then=F('montant_out') - F('montant_in')),
        When(journal_code__startswith='00PERS', then=F('montant_in') - F('montant_out')),
        default=Value(0.0),
        output_field=FloatField(),
    )


def impact_tiers(ligne):
    """Compte 00PERS : Out - In ; journal 00PERS : In - Out (regle de l'ancien pointage)."""
    if ligne.compte_code and '00PERS' in ligne.compte_code:
        return dec(ligne.montant_out) - dec(ligne.montant_in)
    if ligne.journal_code and '00PERS' in ligne.journal_code:
        return dec(ligne.montant_in) - dec(ligne.montant_out)
    return Decimal('0')


def tiers_du_fichier(fichier):
    """PERS du fichier avec nombre de lignes non pointees et leur solde (agregats SQL)."""
    from apps.accounting.models import BaseDiameX

    rows = (
        BaseDiameX.objects.filter(Q_TIERS, fichier_source=fichier)
        .values('pers')
        .annotate(
            n=Count('id'),
            non_pointees=Count('id', filter=Q(match__isnull=True)),
            solde_np=Coalesce(Sum(_impact_sql(), filter=Q(match__isnull=True)), Value(0.0, output_field=FloatField())),
        )
    )
    tiers = {}
    for row in rows:
        cle = norm_pers(row['pers'])
        if not cle:
            cle = ''
        t = tiers.setdefault(cle, {'cle': cle, 'label': cle or '(PERS vide)', 'n': 0, 'non_pointees': 0,
                                   'solde_np': Decimal('0')})
        t['n'] += row['n']
        t['non_pointees'] += row['non_pointees']
        t['solde_np'] += dec(row['solde_np'])
    # PERS numerique = IDXLS d'un fournisseur : nom en clair
    from apps.billing.models import Fournisseur
    codes = [int(c) for c in tiers if c.isdigit()]
    noms = dict(Fournisseur.objects.filter(idxls__in=codes).values_list('idxls', 'nom_fournisseur')) if codes else {}
    for cle, t in tiers.items():
        if cle.isdigit() and noms.get(int(cle)):
            t['label'] = f"{noms[int(cle)]} ({cle})"
    return sorted(tiers.values(), key=lambda t: (t['non_pointees'] == 0, t['label'].upper()))


def lignes_du_tiers(fichier, cle):
    from apps.accounting.models import BaseDiameX

    qs = BaseDiameX.objects.filter(Q_TIERS, fichier_source=fichier)
    if cle:
        mots = cle.split()
        qs = qs.filter(pers__icontains=mots[0]) if mots else qs
    else:
        qs = qs.filter(Q(pers__isnull=True) | Q(pers=''))
    return [l for l in qs.order_by(F('date_rec').asc(nulls_last=True), 'id_access', 'id') if norm_pers(l.pers) == cle]


def donnees_tiers(fichier, cle, voir_sensibles=True):
    non_pointees, groupes = [], OrderedDict()
    for ligne in lignes_du_tiers(fichier, cle):
        item = {
            'id': ligne.id, 'id_access': ligne.id_access, 'date_rec': ligne.date_rec, 'date_m': ligne.date_m,
            'journal': ligne.journal_code or '', 'compte': ligne.compte_code or '',
            'description': libelle(ligne, voir_sensibles),
            'montant_in': dec(ligne.montant_in), 'montant_out': dec(ligne.montant_out),
            'impact': impact_tiers(ligne), 'match': ligne.match,
            **champs_edition(ligne, voir_sensibles),
        }
        if ligne.match is None:
            non_pointees.append(item)
            continue
        g = groupes.setdefault(ligne.match, {'match': ligne.match, 'lignes': [], 'total': Decimal('0')})
        g['lignes'].append(item)
        g['total'] += item['impact']
    pointes = sorted(groupes.values(), key=lambda g: -g['match'])
    for g in pointes:
        g['equilibre'] = abs(g['total']) < TOLERANCE
        g['date'] = max((l['date_rec'] for l in g['lignes'] if l['date_rec']), default=None)
    return {
        'non_pointees': non_pointees,
        'solde_non_pointees': sum((l['impact'] for l in non_pointees), Decimal('0')),
        'pointes': pointes,
    }


def verifier_pointage(fichier, ids_hydria):
    """Controle d'une selection (ordre des clics conserve). Renvoie (lignes, match) ou leve ValueError."""
    from apps.accounting.models import BaseDiameX

    try:
        ids = [int(i) for i in ids_hydria]
    except (TypeError, ValueError):
        raise ValueError('Sélection invalide.')
    if len(ids) < 2 or len(set(ids)) != len(ids):
        raise ValueError('Cochez au moins deux lignes différentes.')
    par_id = {l.id: l for l in BaseDiameX.objects.filter(Q_TIERS, fichier_source=fichier, id__in=ids)}
    if len(par_id) != len(ids):
        raise ValueError("Certaines lignes n'appartiennent pas à ce fichier ou ne sont pas des lignes de tiers.")
    lignes = [par_id[i] for i in ids]
    if any(l.match is not None for l in lignes):
        raise ValueError('Une ou plusieurs lignes sont déjà pointées.')
    if any(l.id_access is None for l in lignes):
        raise ValueError("Une ligne n'a pas d'ID Access : réimportez le fichier.")
    if len({norm_pers(l.pers) for l in lignes}) != 1:
        raise ValueError('Le pointage doit concerner un seul PERS.')
    total = sum((impact_tiers(l) for l in lignes), Decimal('0'))
    if abs(total) >= TOLERANCE:
        raise ValueError(f'Total de la sélection non nul ({total:,.2f}) : le pointage exige un total de 0.'
                         .replace(',', ' '))
    return lignes, int(lignes[0].id_access)


# ---------------------------------------------------------------- modification d'une ligne

# champ Hydria -> colonne Access
CHAMPS_MODIFIABLES = {
    'description': 'Description', 'detail': 'Detail', 'info': 'Info',
    'bank_rec': 'BankRec', 'montant_in': 'In', 'montant_out': 'Out',
}


def champs_edition(ligne, voir_sensibles=True):
    """Valeurs pour la fenetre de modification + raison du gel des montants."""
    from apps.accounting.verrous_diamex import raison_montants_figes

    sensible = not voir_sensibles and est_sensible(ligne)
    return {
        'edition': {
            'id': ligne.id, 'id_access': ligne.id_access,
            'description': '' if sensible else (ligne.description or ''),
            'detail': '' if sensible else (ligne.detail or ''),
            'info': '' if sensible else (ligne.info or ''),
            'bank_rec': ligne.bank_rec.isoformat() if ligne.bank_rec else '',
            'montant_in': str(dec(ligne.montant_in)), 'montant_out': str(dec(ligne.montant_out)),
            'fige': raison_montants_figes(ligne),
            'sensible': sensible,
            'validation': (ligne.validation or '').strip(),
        },
        'validation': (ligne.validation or '').strip(),
    }


def _montant_saisi(valeur, nom):
    texte = ''.join(str(valeur if valeur is not None else '').split()).replace(',', '.')
    if texte == '':
        return Decimal('0.00')
    try:
        montant = Decimal(texte)
    except Exception:
        raise ValueError(f'{nom} invalide (nombre attendu).')
    if not montant.is_finite() or montant < 0:
        raise ValueError(f'{nom} invalide (nombre positif attendu).')
    return montant.quantize(Decimal('0.01'))


def preparer_modification(fichier, ligne_id, data, voir_sensibles=True):
    """Controle une modification. Renvoie (ligne, changements Hydria, mises a jour Access)."""
    from datetime import datetime
    from apps.accounting.models import BaseDiameX
    from apps.accounting.verrous_diamex import verifier_modification

    try:
        ligne = BaseDiameX.objects.get(id=int(ligne_id), fichier_source=fichier)
    except (BaseDiameX.DoesNotExist, TypeError, ValueError):
        raise ValueError('Ligne introuvable dans ce fichier.')
    if ligne.id_access is None:
        raise ValueError("Ligne sans ID Access : réimportez le fichier.")
    if not voir_sensibles and est_sensible(ligne):
        raise ValueError('Ligne de paie : modification réservée aux postes ayant accès aux salaires.')

    nouveaux = {}
    for champ in ('description', 'detail', 'info'):
        if champ in data:
            nouveaux[champ] = str(data.get(champ) or '').strip()[:500]
    if 'bank_rec' in data:
        brut = str(data.get('bank_rec') or '').strip()
        if brut:
            try:
                d = datetime.strptime(brut[:10], '%Y-%m-%d').date()
            except ValueError:
                raise ValueError('BankRec invalide (date attendue).')
            if not 2000 <= d.year <= 2100:
                raise ValueError('BankRec : année invalide.')
            nouveaux['bank_rec'] = d
        else:
            nouveaux['bank_rec'] = None
    for champ, nom in (('montant_in', 'Entrée'), ('montant_out', 'Sortie')):
        if champ in data:
            nouveaux[champ] = _montant_saisi(data.get(champ), nom)

    changements = {}
    for champ, valeur in nouveaux.items():
        actuel = getattr(ligne, champ)
        if champ in ('montant_in', 'montant_out'):
            if dec(actuel) != valeur:
                changements[champ] = valeur
        elif champ == 'bank_rec':
            if actuel != valeur:
                changements[champ] = valeur
        elif (actuel or '') != valeur:
            changements[champ] = valeur
    if not changements:
        raise ValueError('Aucune modification.')
    verifier_modification(ligne, changements.keys())
    m_in = changements.get('montant_in', dec(ligne.montant_in))
    m_out = changements.get('montant_out', dec(ligne.montant_out))
    if m_in and m_out:
        raise ValueError('Une ligne a une entrée ou une sortie, pas les deux.')
    if not m_in and not m_out:
        raise ValueError('Montant nul : saisissez une entrée ou une sortie.')

    access = {}
    for champ, valeur in changements.items():
        if champ == 'bank_rec':
            access['BankRec'] = valeur.isoformat() if valeur else None
        elif champ in ('montant_in', 'montant_out'):
            access[CHAMPS_MODIFIABLES[champ]] = str(valeur)
        else:
            access[CHAMPS_MODIFIABLES[champ]] = valeur
    return ligne, changements, access


def appliquer_modification(ligne, changements):
    for champ, valeur in changements.items():
        setattr(ligne, champ, float(valeur) if champ in ('montant_in', 'montant_out') else valeur)
    ligne.save(update_fields=list(changements.keys()))
    return ligne
