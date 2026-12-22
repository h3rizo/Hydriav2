# -*- coding: utf-8 -*-
"""Ecritures de rapprochement dans un fichier DiameX (Access), pour l'agent local.

- pointer_tiers : renseigne DATA.Match (lettrage d'un compte de tiers 00PERS) ;
- depointer_tiers : vide DATA.Match d'un lettrage ;
- enregistrer_solde_reel : cree ou met a jour la ligne SoldesReels (journal, mois).

Chaque fonction recoit un curseur pyodbc ouvert et ne fait pas le commit :
l'agent valide ou annule la transaction. Les controles sont refaits ici sur
les donnees d'Access, la copie Hydria pouvant dater du dernier import.
"""
from calendar import monthrange
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

TOLERANCE = Decimal('0.01')


def _dec(value):
    try:
        return Decimal(str(value if value is not None else 0))
    except (InvalidOperation, ValueError):
        return Decimal('0')


def _norm(value):
    return ' '.join(str(value or '').split()).upper()


def impact_tiers(journal, cat, montant_in, montant_out):
    """Effet d'une ligne sur le compte du tiers (meme regle que Hydria) :
    compte 00PERS = Out - In ; journal 00PERS = In - Out."""
    if '00PERS' in str(cat or ''):
        return _dec(montant_out) - _dec(montant_in)
    if '00PERS' in str(journal or ''):
        return _dec(montant_in) - _dec(montant_out)
    return Decimal('0')


def _ids(valeurs):
    ids = []
    for v in valeurs or []:
        try:
            ids.append(int(v))
        except (TypeError, ValueError):
            raise ValueError(f'ID Access invalide : {v!r}')
    if len(set(ids)) != len(ids):
        raise ValueError('ID Access en double dans la selection')
    return ids


def pointer_tiers(cursor, ids, match):
    """Pointe les lignes ``ids`` avec Match = ``match`` (ID de la premiere ligne cochee)."""
    ids = _ids(ids)
    if len(ids) < 2:
        raise ValueError('Il faut au moins deux lignes pour un pointage')
    match = int(match)
    if match not in ids:
        raise ValueError('Le Match doit etre l\'ID d\'une des lignes pointees')
    marques = ','.join('?' * len(ids))
    cursor.execute(
        f'SELECT [ID], [Journal], [Cat], [PERS], [In], [Out], [Match] FROM [DATA] WHERE [ID] IN ({marques})',
        tuple(ids),
    )
    lignes = cursor.fetchall()
    trouves = {int(r[0]) for r in lignes}
    manquants = [i for i in ids if i not in trouves]
    if manquants:
        raise ValueError('Lignes absentes du fichier Access : ' + ', '.join(map(str, manquants)))
    deja = [int(r[0]) for r in lignes if r[6] not in (None, '')]
    if deja:
        raise ValueError('Lignes deja pointees dans Access : ' + ', '.join(map(str, deja)))
    tiers = {_norm(r[3]) for r in lignes}
    if len(tiers) != 1:
        raise ValueError('Le pointage doit concerner un seul PERS (Access : ' + ', '.join(sorted(tiers)) + ')')
    hors = [int(r[0]) for r in lignes if '00PERS' not in str(r[1] or '') and '00PERS' not in str(r[2] or '')]
    if hors:
        raise ValueError('Lignes hors compte de tiers 00PERS : ' + ', '.join(map(str, hors)))
    solde = sum((impact_tiers(r[1], r[2], r[4], r[5]) for r in lignes), Decimal('0'))
    if abs(solde) >= TOLERANCE:
        raise ValueError(f'Total non nul dans Access : {solde}')
    cursor.execute(
        f'UPDATE [DATA] SET [Match] = ? WHERE [Match] IS NULL AND [ID] IN ({marques})',
        (match, *ids),
    )
    if cursor.rowcount is not None and cursor.rowcount >= 0 and cursor.rowcount != len(ids):
        raise ValueError(f'{cursor.rowcount} ligne(s) modifiee(s) sur {len(ids)} : pointage annule')
    return {'match': match, 'ids': ids, 'updated': len(ids)}


def depointer_tiers(cursor, match):
    match = int(match)
    cursor.execute('SELECT [ID] FROM [DATA] WHERE [Match] = ?', (match,))
    ids = [int(r[0]) for r in cursor.fetchall()]
    if not ids:
        raise ValueError(f'Aucune ligne avec Match = {match} dans Access')
    cursor.execute('UPDATE [DATA] SET [Match] = NULL WHERE [Match] = ?', (match,))
    return {'match': match, 'ids': ids, 'updated': len(ids)}


VALIDATIONS_FIGEES = ('1.RP', '2.RAF')


def verifier_modification(cursor, id_access, champs):
    """Regle commune a tout Hydria, verifiee sur Access : montants (In/Out) figes sur une
    ligne pointee (Match) ou validee (Validation 1.RP / 2.RAF). Leve ValueError."""
    if not {'In', 'Out'} & set(champs):
        return
    cursor.execute('SELECT [Match], [Validation] FROM [DATA] WHERE [ID] = ?', (int(id_access),))
    row = cursor.fetchone()
    if row is None:
        raise ValueError(f'Ligne {id_access} absente du fichier Access')
    if row[0] not in (None, '', 0):
        raise ValueError(f'Montant non modifiable : ligne pointee (Match {row[0]})')
    if str(row[1] or '').strip().upper() in VALIDATIONS_FIGEES:
        raise ValueError(f'Montant non modifiable : ligne validee ({str(row[1]).strip()})')


def verifier_suppression(cursor, id_access):
    cursor.execute('SELECT [Match] FROM [DATA] WHERE [ID] = ?', (int(id_access),))
    row = cursor.fetchone()
    if row is not None and row[0] not in (None, '', 0):
        raise ValueError(f'Suppression interdite : ligne pointee (Match {row[0]})')


def _premier_du_mois(valeur):
    if isinstance(valeur, datetime):
        valeur = valeur.date()
    if isinstance(valeur, date):
        return valeur.replace(day=1)
    return datetime.strptime(str(valeur)[:7] + '-01', '%Y-%m-%d').date()


def enregistrer_solde_reel(cursor, journal, mois, montant, description=None):
    """Cree ou met a jour SoldesReels pour (journal, mois). DateRec = dernier jour du mois."""
    journal = str(journal or '').strip()
    if not journal:
        raise ValueError('Journal manquant')
    debut = _premier_du_mois(mois)
    if not 2000 <= debut.year <= 2100:
        raise ValueError(f'Mois invalide : {debut:%Y-%m}')
    fin = debut.replace(day=monthrange(debut.year, debut.month)[1])
    montant = _dec(montant).quantize(Decimal('0.01'))
    date_m = datetime(debut.year, debut.month, 1)
    maintenant = datetime.now().replace(microsecond=0)
    cursor.execute(
        'SELECT [Id] FROM [SoldesReels] WHERE [Journal] = ? AND [DateM] = ? ORDER BY [Id] DESC',
        (journal, date_m),
    )
    existants = [int(r[0]) for r in cursor.fetchall()]
    if existants:
        sets, params = ['[CCY] = ?', '[DateInput] = ?'], [montant, maintenant]
        if description is not None:
            sets.append('[Description] = ?')
            params.append(description or None)
        cursor.execute(f'UPDATE [SoldesReels] SET {", ".join(sets)} WHERE [Id] = ?', (*params, existants[0]))
        return {'id': existants[0], 'created': False, 'journal': journal, 'mois': f'{debut:%Y-%m}',
                'montant': str(montant), 'doublons': existants[1:]}
    cursor.execute(
        'INSERT INTO [SoldesReels] ([Journal], [DateM], [Rec], [DateRec], [Description], [CCY], [DateInput]) '
        'VALUES (?, ?, ?, ?, ?, ?, ?)',
        (journal, date_m, 0, datetime(fin.year, fin.month, fin.day), description or None, montant, maintenant),
    )
    cursor.execute('SELECT @@IDENTITY')
    row = cursor.fetchone()
    return {'id': int(row[0]) if row and row[0] is not None else None, 'created': True, 'journal': journal,
            'mois': f'{debut:%Y-%m}', 'montant': str(montant), 'doublons': []}
