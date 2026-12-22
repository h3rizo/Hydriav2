"""Synchronisation des fournisseurs dans une base Access DiameX.

Ce module ne depend pas de Django : il est utilise par l'agent local Windows et
par l'export Django. Si la table Tiers existe, elle est utilisee pour les
fournisseurs ; sinon, l'ancienne detection dynamique Code/Nom reste disponible.
"""

import unicodedata
from decimal import Decimal


def normaliser_texte(value):
    """Normalise un nom pour les comparaisons, sans modifier la valeur Access."""
    normalized = unicodedata.normalize('NFKD', str(value or ''))
    normalized = ''.join(char for char in normalized if not unicodedata.combining(char))
    return ''.join(char for char in normalized.casefold() if char.isalnum())


def _cle_code(value):
    """Compare les codes numeriques meme avec des zeros non significatifs."""
    if value is None:
        return ''
    if isinstance(value, bool):
        return normaliser_texte(value)
    if isinstance(value, (int, float, Decimal)):
        try:
            if float(value).is_integer():
                return str(int(value))
        except (ValueError, TypeError, OverflowError):
            pass
    text = str(value).strip()
    if not text:
        return ''
    if text.isdigit():
        return str(int(text))
    return normaliser_texte(text)


def _quote_identifier(value):
    return '[' + str(value).replace(']', ']]') + ']'


def _sql_table(value):
    # Access retourne parfois un nom qualifie par un schema.
    return '.'.join(_quote_identifier(part) for part in str(value).split('.'))


def _est_table_tiers(value):
    return normaliser_texte(str(value).split('.')[-1]) == 'tiers'


def _row_value(row, attribute, index, default=None):
    if isinstance(row, dict):
        return row.get(attribute, row.get(attribute.upper(), default))
    if hasattr(row, attribute):
        return getattr(row, attribute)
    try:
        return row[index]
    except (IndexError, KeyError, TypeError):
        return default


def _table_names(cursor):
    # Pas de filtre tableType='TABLE' : dans une base DiameX .accde, Tiers peut
    # etre une table liee (type LINK / SYNONYM) que ce filtre masque.
    try:
        rows = list(cursor.tables())
    except Exception:
        rows = []
    names = []
    for row in rows:
        table_type = str(_row_value(row, 'table_type', 3, '') or '').upper()
        if 'SYSTEM' in table_type:
            continue
        name = _row_value(row, 'table_name', 2)
        if not name:
            name = _row_value(row, 'TABLE_NAME', 2)
        if name:
            names.append(str(name))
    return names


def _type_depuis_description(type_code):
    """Type pyodbc (int, float, Decimal, str...) -> nom de type ODBC approximatif."""
    if type_code in (int, bool):
        return 'INTEGER'
    if type_code in (float, Decimal):
        return 'DOUBLE'
    return 'VARCHAR'


def _candidat_tiers_direct(cursor):
    """Lit les colonnes de [Tiers] par une requete vide, sans le catalogue ODBC
    (qui peut ne pas lister une table liee)."""
    try:
        cursor.execute("SELECT * FROM [Tiers] WHERE 1=0")
        description = getattr(cursor, 'description', None)
        try:
            cursor.fetchall()
        except Exception:
            pass
    except Exception:
        return None
    if not description:
        return None
    columns = [{'name': str(d[0]), 'type_name': _type_depuis_description(d[1])} for d in description]
    code = _choisir_colonne(columns, ('code', 'codefournisseur', 'idxls', 'id'))
    nom = _choisir_colonne(columns, ('description',))
    if not code or not nom:
        return None
    return {'table': 'Tiers', 'code': code, 'nom': nom, 'columns': columns, 'rank': -1}


def _diagnostic_tables(cursor):
    """Texte court pour l'erreur : tables vues et colonnes de Tiers."""
    noms = [n for n in _table_names(cursor) if not normaliser_texte(n).startswith('msys')]
    texte = 'tables vues : ' + (', '.join(noms[:20]) if noms else 'aucune')
    try:
        cursor.execute("SELECT * FROM [Tiers] WHERE 1=0")
        description = getattr(cursor, 'description', None) or []
        texte += ' ; colonnes de Tiers : ' + (', '.join(str(d[0]) for d in description) or 'aucune')
    except Exception as exc:
        texte += f' ; Tiers illisible ({exc})'
    return texte


def _columns(cursor, table):
    columns = []
    for column in cursor.columns(table=table):
        name = _row_value(column, 'column_name', 3)
        if not name:
            name = _row_value(column, 'COLUMN_NAME', 3)
        if not name:
            continue
        type_name = _row_value(column, 'type_name', 5, '') or ''
        columns.append({'name': str(name), 'type_name': str(type_name)})
    return columns


def _choisir_colonne(columns, candidates):
    normalized = {normaliser_texte(column['name']): column for column in columns}
    for candidate in candidates:
        normalized_candidate = normaliser_texte(candidate)
        if normalized_candidate in normalized:
            return normalized[normalized_candidate]
    return None


def _candidats_fournisseurs(cursor):
    """Retourne les tables ayant un code et un libelle (Description ou Nom)."""
    candidates = []
    for table in _table_names(cursor):
        normalized_table = normaliser_texte(table)
        if not normalized_table or normalized_table.startswith('msys') or table.startswith('~'):
            continue
        try:
            columns = _columns(cursor, table)
        except Exception:
            # Certaines tables systeme ou verrouillees ne sont pas lisibles.
            continue
        code = _choisir_colonne(columns, ('code', 'codefournisseur', 'idxls', 'id'))
        if _est_table_tiers(table):
            # Dans les bases DiameX, le libelle du tiers est Description.
            nom = _choisir_colonne(columns, ('description',))
        else:
            nom = _choisir_colonne(
                columns,
                ('nom', 'name', 'nomfournisseur', 'nomabonne', 'libelle', 'designation'),
            )
        if not code or not nom:
            continue
        if _est_table_tiers(table):
            rank = -1
        elif normalized_table in {
            'fournisseur', 'fournisseurs', 'tier', 'abonne', 'abonnes',
        }:
            rank = 0
        elif any(token in normalized_table for token in ('fourn', 'tier', 'abonn')):
            rank = 1
        else:
            rank = 2
        candidates.append({
            'table': table,
            'code': code,
            'nom': nom,
            'columns': columns,
            'rank': rank,
        })
    if not any(_est_table_tiers(c['table']) for c in candidates):
        direct = _candidat_tiers_direct(cursor)
        if direct is not None:
            candidates.append(direct)
    return sorted(candidates, key=lambda item: (item['rank'], normaliser_texte(item['table'])))


def _lire_fournisseurs(cursor, candidate):
    sql = (
        f"SELECT {_quote_identifier(candidate['code']['name'])}, "
        f"{_quote_identifier(candidate['nom']['name'])} "
        f"FROM {_sql_table(candidate['table'])}"
    )
    cursor.execute(sql)
    return cursor.fetchall()


def _code_pour_insertion(code, type_name):
    """Convertit en nombre uniquement si la colonne Access est numerique."""
    text = str(code).strip()
    numeric_type = any(
        token in str(type_name).upper()
        for token in ('INT', 'NUM', 'DEC', 'FLOAT', 'DOUBLE', 'CURRENCY', 'MONEY')
    )
    if numeric_type and text.isdigit():
        return int(text)
    return text


def assurer_fournisseur(
    cursor, code=None, nom=None, conn=None, adresse=None, ville=None,
    pays=None, type_valeur='Type2',
):
    """Verifie ou cree un fournisseur dans la table Access destinee.

    ``code`` correspond a l'IDXLS Hydria. Si la table ``Tiers`` existe, elle
    est utilisee et, lors d'une creation, les colonnes ``Code``,
    ``Description``, ``type``, ``AdresseFournisseur``, ``VilleFournisseur``
    et ``PaysFournisseur`` sont renseignees. La valeur de ``type`` est
    ``Type2`` ; les autres valeurs sont transmitees par l'appelant. Sans
    table ``Tiers``, l'ancien fallback Code/Nom est conserve.

    Si le code existe deja dans Access, aucune ecriture n'est faite. Un nom
    sans code est refuse : le code Access ne doit jamais etre invente et doit
    correspondre a l'IDXLS du fournisseur Hydria. ``conn`` valide immediatement
    la creation du fournisseur, independamment de l INSERT de la transaction.
    """
    code = '' if code is None else str(code).strip()
    nom = '' if nom is None else str(nom).strip()
    if not code and not nom:
        return None
    if not code:
        raise ValueError(
            "L'IDXLS du fournisseur Hydria est obligatoire pour l'export Access."
        )

    candidates = _candidats_fournisseurs(cursor)
    if not candidates:
        raise ValueError(
            "Table des fournisseurs Access introuvable (Tiers avec Code et Description) - "
            + _diagnostic_tables(cursor)
        )
    # Si Tiers existe, ne pas reutiliser un code present dans une autre table :
    # l'export doit toujours référencer le tiers de la base destination.
    tiers_candidates = [c for c in candidates if _est_table_tiers(c['table'])]
    if tiers_candidates:
        candidates = tiers_candidates

    loaded = []
    errors = []
    for candidate in candidates:
        try:
            rows = _lire_fournisseurs(cursor, candidate)
        except Exception as exc:  # une table peut etre verrouillee
            errors.append(f"{candidate['table']}: {exc}")
            continue
        loaded.append((candidate, rows))

        for row in rows:
            if _cle_code(row[0]) == _cle_code(code):
                return {
                    'code': row[0],
                    'nom': row[1] or nom,
                    'created': False,
                    'table': candidate['table'],
                }

    if not loaded:
        detail = errors[0] if errors else 'aucune table lisible'
        raise ValueError(f"Impossible de lire la table des fournisseurs Access : {detail}")

    # Si le code est absent de toutes les tables candidates, la table la plus
    # probable (Fournisseur/Tiers/Abonne, puis les autres) recoit la nouvelle ligne.
    candidate, rows = loaded[0]
    if not nom:
        raise ValueError(
            f"Le fournisseur {code or ''} n'existe pas dans Access et son nom est requis pour le creer."
        )

    inserted_code = _code_pour_insertion(code, candidate['code']['type_name'])
    fields = [candidate['code'], candidate['nom']]
    values = [inserted_code, nom]

    if _est_table_tiers(candidate['table']):
        optional_fields = [
            (('type', 'type2'), type_valeur or 'Type2', 'Type'),
            (('adresse_fournisseur', 'adresse'), adresse or '', 'AdresseFournisseur'),
            (('ville_fournisseur', 'nom_ville', 'ville'), ville or '', 'VilleFournisseur'),
            (('pays_fournisseur', 'nom_pays', 'pays'), pays or 'Madagascar', 'PaysFournisseur'),
        ]
        for candidates, value, label in optional_fields:
            column = _choisir_colonne(candidate.get('columns', []), candidates)
            if column is None:
                raise ValueError(f"Colonne {label} introuvable dans la table Tiers.")
            fields.append(column)
            values.append(value)

    sql = (
        f"INSERT INTO {_sql_table(candidate['table'])} ("
        + ', '.join(_quote_identifier(field['name']) for field in fields)
        + ") VALUES ("
        + ', '.join('?' for _ in values)
        + ")"
    )
    cursor.execute(sql, tuple(values))
    if conn is not None:
        # Le fournisseur doit rester present meme si l INSERT DATA echoue ensuite.
        conn.commit()

    return {
        'code': inserted_code,
        'nom': nom,
        'created': True,
        'table': candidate['table'],
    }
