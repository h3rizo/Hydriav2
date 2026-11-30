import base64
import logging
from datetime import datetime
import hashlib
import html
import imaplib
import re
import smtplib
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import parseaddr, parsedate_to_datetime

import requests
from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.db import IntegrityError, connection as db_connection, transaction
from django.db.models import Q
from django.utils import timezone

from .models import GmailConnection, KnowledgeItem
from .search import rebuild_item

logger = logging.getLogger('knowledge.gmail_sync')

GOOGLE_AUTHORIZE_URL = 'https://accounts.google.com/o/oauth2/v2/auth'
GOOGLE_TOKEN_URL = 'https://oauth2.googleapis.com/token'
GMAIL_API_URL = 'https://gmail.googleapis.com/gmail/v1/users/me'


def configured():
    return bool(settings.GMAIL_OAUTH_CLIENT_ID and settings.GMAIL_OAUTH_CLIENT_SECRET)


def _fernet():
    key = base64.urlsafe_b64encode(hashlib.sha256(('knowledge-gmail|' + settings.SECRET_KEY).encode()).digest())
    return Fernet(key)


def encrypt(value):
    return _fernet().encrypt(value.encode()).decode() if value else ''


def decrypt(value):
    if not value:
        return ''
    try:
        return _fernet().decrypt(value.encode()).decode()
    except (InvalidToken, ValueError):
        return ''


def oauth_authorize_url(state):
    from urllib.parse import urlencode
    params = {
        'client_id': settings.GMAIL_OAUTH_CLIENT_ID,
        'redirect_uri': settings.GMAIL_OAUTH_REDIRECT_URI,
        'response_type': 'code',
        'scope': settings.GMAIL_OAUTH_SCOPES,
        'access_type': 'offline',
        'prompt': 'consent',
        'state': state,
    }
    return f'{GOOGLE_AUTHORIZE_URL}?{urlencode(params)}'


def exchange_code(code):
    response = requests.post(GOOGLE_TOKEN_URL, data={
        'code': code,
        'client_id': settings.GMAIL_OAUTH_CLIENT_ID,
        'client_secret': settings.GMAIL_OAUTH_CLIENT_SECRET,
        'redirect_uri': settings.GMAIL_OAUTH_REDIRECT_URI,
        'grant_type': 'authorization_code',
    }, timeout=30)
    response.raise_for_status()
    return response.json()


def profile(access_token_value):
    response = requests.get(
        f'{GMAIL_API_URL}/profile',
        headers={'Authorization': f'Bearer {access_token_value}'},
        timeout=30,
    )
    response.raise_for_status()
    return response.json()


def _refresh(connection):
    refresh_token = decrypt(connection.refresh_token_encrypted)
    if not refresh_token:
        raise RuntimeError('Le jeton Gmail est illisible. Reconnectez le compte.')
    response = requests.post(GOOGLE_TOKEN_URL, data={
        'client_id': settings.GMAIL_OAUTH_CLIENT_ID,
        'client_secret': settings.GMAIL_OAUTH_CLIENT_SECRET,
        'refresh_token': refresh_token,
        'grant_type': 'refresh_token',
    }, timeout=30)
    response.raise_for_status()
    data = response.json()
    connection.access_token = encrypt(data['access_token'])
    connection.token_expires_at = timezone.now() + timezone.timedelta(seconds=int(data.get('expires_in', 3600)) - 60)
    connection.save(update_fields=['access_token', 'token_expires_at', 'updated_at'])
    return connection.access_token


def access_token(connection):
    current = decrypt(connection.access_token)
    if current and connection.token_expires_at and connection.token_expires_at > timezone.now():
        return current
    return _refresh(connection)


def _headers(message):
    return {item.get('name', '').lower(): item.get('value', '') for item in message.get('payload', {}).get('headers', [])}


def _recipients(headers):
    values = []
    if headers.get('to', '').strip():
        values.append(f"À: {headers['to'].strip()}")
    if headers.get('cc', '').strip():
        values.append(f"Cc: {headers['cc'].strip()}")
    return ' · '.join(values)


def _decode(data):
    if not data:
        return ''
    return base64.urlsafe_b64decode(data + '=' * (-len(data) % 4)).decode('utf-8', errors='replace')


def _body(payload):
    plain, rich = [], []
    parts = payload.get('parts') or [payload]
    for part in parts:
        if part.get('parts'):
            child_plain, child_rich = _body(part)
            plain.append(child_plain)
            rich.append(child_rich)
            continue
        value = _decode(part.get('body', {}).get('data'))
        if part.get('mimeType') == 'text/plain':
            plain.append(value)
        elif part.get('mimeType') == 'text/html':
            rich.append(value)
    text = '\n'.join(value for value in plain if value).strip()
    if text:
        return text, '\n'.join(rich)
    cleaned = re.sub(r'(?is)<(script|style).*?</\\1>', '', '\n'.join(rich))
    cleaned = re.sub(r'<br\\s*/?>|</p>|</div>', '\n', cleaned, flags=re.I)
    return html.unescape(re.sub(r'<[^>]+>', '', cleaned)).strip(), '\n'.join(rich)


def _date(value):
    if not value:
        return None
    try:
        parsed = parsedate_to_datetime(value)
        return timezone.make_aware(parsed) if timezone.is_naive(parsed) else parsed
    except (TypeError, ValueError, IndexError):
        return None


def _message_to_item(connection, message, user):
    headers = _headers(message)
    sender_name, sender_email = parseaddr(headers.get('from', ''))
    content, _ = _body(message.get('payload', {}))
    gmail_id = message.get('id', '')
    message_id = headers.get('message-id', '')
    existing = KnowledgeItem.objects.filter(kind=KnowledgeItem.EMAIL).filter(
        models_q(gmail_id, message_id)
    ).first()
    created = not existing
    if not existing:
        existing = KnowledgeItem(kind=KnowledgeItem.EMAIL, created_by=user)
    existing.title = headers.get('subject') or 'Mail sans objet'
    existing.content = content
    existing.sender_name = sender_name
    existing.sender_email = sender_email[:254]
    existing.recipients = _recipients(headers)
    existing.source_date = _date(headers.get('date'))
    existing.source_ref = message_id or gmail_id
    existing.gmail_message_id = gmail_id
    existing.gmail_thread_id = message.get('threadId', '')
    existing.gmail_account = connection.email
    labels = message.get('labelIds') or []
    existing.gmail_labels = ' '.join(labels)
    existing.direction = 'brouillon' if 'DRAFT' in labels else 'envoye' if 'SENT' in labels else 'recu'
    try:
        existing.gm_msgid = str(int(gmail_id, 16))  # l'ID de l'API Gmail = X-GM-MSGID en hexadécimal
    except ValueError:
        pass
    existing.save()
    if created:
        from .importance import post_create
        post_create(existing)
    rebuild_item(existing.id)
    return existing


def models_q(gmail_id, message_id):
    from django.db.models import Q
    return Q(gmail_message_id=gmail_id) | Q(source_ref=message_id) if message_id else Q(gmail_message_id=gmail_id)


def sync(connection, user, limit=100):
    if connection.auth_mode == 'imap':
        return imap_sync(connection, user, limit)
    token = access_token(connection)
    headers = {'Authorization': f'Bearer {token}'}
    query = '-in:trash -in:spam'
    if connection.last_synced_at:
        query += f' after:{int(connection.last_synced_at.timestamp())}'
    params = {'maxResults': min(max(limit, 1), 500), 'q': query, 'includeSpamTrash': 'false'}
    response = requests.get(f'{GMAIL_API_URL}/messages', headers=headers, params=params, timeout=30)
    response.raise_for_status()
    messages = response.json().get('messages', [])
    imported = 0
    for summary in messages:
        detail = requests.get(f'{GMAIL_API_URL}/messages/{summary["id"]}', headers=headers, params={'format': 'full'}, timeout=30)
        detail.raise_for_status()
        _message_to_item(connection, detail.json(), user)
        imported += 1
    connection.last_synced_at = timezone.now()
    connection.last_sync_count = imported
    connection.last_error = ''
    connection.save(update_fields=['last_synced_at', 'last_sync_count', 'last_error', 'updated_at'])
    return imported


# ---------------------------------------------------------------------------
# Synchronisation IMAP Gmail : dossier « Tous les messages » (reçus, envoyés,
# archivés, brouillons) + suivi des brouillons. Clé anti-doublon : X-GM-MSGID.
# ---------------------------------------------------------------------------

LIST_RE = re.compile(rb'^\((?P<flags>[^)]*)\) (?:"[^"]*"|NIL) (?P<name>.+)$')
META_RES = {
    'msgid': re.compile(rb'X-GM-MSGID (\d+)'),
    'thrid': re.compile(rb'X-GM-THRID (\d+)'),
    'uid': re.compile(rb'\bUID (\d+)'),
    'internaldate': re.compile(rb'INTERNALDATE "([^"]+)"'),
}
LABELS_RE = re.compile(rb'X-GM-LABELS \(((?:[^()"]|"(?:[^"\\]|\\.)*")*)\)')
LABEL_TOKEN_RE = re.compile(r'"((?:[^"\\]|\\.)*)"|(\S+)')
FETCH_BATCH = 25


class SyncAlreadyRunning(RuntimeError):
    pass


def special_folders(list_lines):
    """Associe les attributs spéciaux (\\All, \\Drafts, \\Sent) au nom IMAP du dossier (nom localisé)."""
    folders = {}
    for line in list_lines or []:
        if not isinstance(line, bytes):
            continue
        match = LIST_RE.match(line.strip())
        if not match:
            continue
        flags = {flag.lower() for flag in match.group('flags').decode('ascii', 'replace').split()}
        name = match.group('name').decode('ascii', 'replace').strip()
        for flag in ('\\all', '\\drafts', '\\sent'):
            if flag in flags:
                folders[flag[1:]] = name
    return folders


def parse_labels(meta):
    match = LABELS_RE.search(meta or b'')
    if not match:
        return []
    labels = []
    for quoted, bare in LABEL_TOKEN_RE.findall(match.group(1).decode('utf-8', 'replace')):
        value = quoted if quoted else bare
        labels.append(value.replace('\\\\', '\\').replace('\\"', '"'))
    return labels


def parse_meta(meta):
    result = {}
    for key, regex in META_RES.items():
        found = regex.search(meta or b'')
        result[key] = found.group(1).decode() if found else ''
    result['labels'] = parse_labels(meta)
    return result


def direction_from_labels(labels):
    lowered = {label.lower() for label in labels}
    if '\\draft' in lowered:
        return KnowledgeItem.BROUILLON
    if '\\sent' in lowered:
        return KnowledgeItem.ENVOYE
    return KnowledgeItem.RECU


def iter_fetch_response(data):
    """(métadonnées, corps brut) pour chaque message d'une réponse FETCH imaplib."""
    entries = list(data or [])
    for index, part in enumerate(entries):
        if not isinstance(part, tuple):
            continue
        meta = part[0] or b''
        following = entries[index + 1] if index + 1 < len(entries) else None
        if isinstance(following, bytes):
            meta += b' ' + following  # certaines métadonnées arrivent après le littéral
        yield meta, part[1]


def html_to_text(value):
    cleaned = re.sub(r'(?is)<(script|style).*?</\1>', '', value or '')
    cleaned = re.sub(r'(?i)<br\s*/?>|</p>|</div>|</tr>|</li>', '\n', cleaned)
    cleaned = html.unescape(re.sub(r'<[^>]+>', '', cleaned))
    return re.sub(r'\n{3,}', '\n\n', cleaned).strip()


def message_text(message):
    part = message.get_body(preferencelist=('plain', 'html'))
    if not part:
        return ''
    try:
        content = part.get_content()
    except Exception:
        payload = part.get_payload(decode=True) or b''
        content = payload.decode('utf-8', errors='replace')
    if part.get_content_type() == 'text/html':
        content = html_to_text(content)
    return (content or '').replace('\x00', '').strip()


def _internal_date(value):
    """Date de réception Gmail (INTERNALDATE), utilisée quand le mail n'a pas d'en-tête Date."""
    if not value:
        return None
    try:
        return datetime.strptime(value.strip(), '%d-%b-%Y %H:%M:%S %z')
    except ValueError:
        return None


def find_existing_item(account, gm_msgid, message_id):
    if gm_msgid:
        item = KnowledgeItem.objects.filter(gmail_account=account, gm_msgid=gm_msgid).first()
        if item:
            return item
    if message_id:
        # Mails importés avant le lot 1 (sans X-GM-MSGID) : on les reprend au lieu d'en créer un double.
        return (KnowledgeItem.objects.filter(kind=KnowledgeItem.EMAIL, source_ref=message_id, gm_msgid='')
                .filter(Q(gmail_account=account) | Q(gmail_account=''))
                .order_by('created_at').first())
    return None


def upsert_imap_message(connection, user, raw, meta):
    """Crée ou met à jour le mail ; retourne (item, créé)."""
    from .attachments import store_message_attachments

    message = BytesParser(policy=policy.default).parsebytes(raw)
    headers = {}
    for key in ('from', 'to', 'cc', 'subject', 'date', 'message-id'):
        try:
            headers[key] = str(message.get(key, '') or '')
        except Exception:
            headers[key] = ''
    message_id = headers['message-id'].strip()
    gm_msgid = meta.get('msgid', '')
    labels = meta.get('labels', [])
    item = find_existing_item(connection.email, gm_msgid, message_id)
    created = item is None
    if created:
        item = KnowledgeItem(kind=KnowledgeItem.EMAIL, created_by=user)
    sender_name, sender_email = parseaddr(headers['from'])
    item.title = (headers['subject'] or 'Mail sans objet')[:500]
    item.content = message_text(message)
    item.sender_name = sender_name[:255]
    item.sender_email = sender_email[:254]
    item.recipients = _recipients(headers)
    item.source_date = _date(headers['date']) or _internal_date(meta.get('internaldate'))
    item.source_ref = (message_id or f'gmail:{connection.email}:{gm_msgid or meta.get("uid")}')[:500]
    item.imap_uid = meta.get('uid', '')
    item.gm_msgid = gm_msgid
    item.gmail_thread_id = meta.get('thrid', '') or item.gmail_thread_id
    item.gmail_labels = ' '.join(labels)
    item.direction = direction_from_labels(labels)
    item.gmail_account = connection.email
    with transaction.atomic():
        item.save()
    store_message_attachments(item, message)
    if created:
        # Après l'extraction du texte des pièces jointes ; ne bloque jamais l'import (erreur loguée).
        from .importance import post_create
        post_create(item)
    rebuild_item(item.id)
    return item, created


def _lock_key(connection):
    return int(hashlib.sha256(f'knowledge-sync-{connection.pk}'.encode()).hexdigest()[:15], 16)


def _acquire_lock(connection):
    with db_connection.cursor() as cursor:
        cursor.execute('SELECT pg_try_advisory_lock(%s)', [_lock_key(connection)])
        if not cursor.fetchone()[0]:
            raise SyncAlreadyRunning(f'Une synchronisation de {connection.email} est déjà en cours.')


def _release_lock(connection):
    with db_connection.cursor() as cursor:
        cursor.execute('SELECT pg_advisory_unlock(%s)', [_lock_key(connection)])


def _select(imap, folder):
    status, _ = imap.select(folder, readonly=True)
    if status != 'OK':
        raise RuntimeError(f'Dossier IMAP inaccessible : {folder}')
    validity = imap.response('UIDVALIDITY')[1]
    return int(validity[0]) if validity and validity[0] else 0


def _search_uids(imap, *criteria):
    status, data = imap.uid('SEARCH', None, *criteria)
    if status != 'OK':
        raise RuntimeError('Recherche IMAP impossible.')
    return [int(uid) for uid in (data[0].split() if data and data[0] else []) if uid.isdigit()]


def _uid_msgids(imap, floor):
    """{UID: X-GM-MSGID} des messages au-dessus du plancher (métadonnées seules, rapide)."""
    status, data = imap.uid('FETCH', f'{floor + 1}:*', '(UID X-GM-MSGID)')
    if status != 'OK':
        return {}
    result = {}
    for line in data or []:
        meta = parse_meta(line if isinstance(line, bytes) else line[0])
        if meta['uid'].isdigit() and meta['msgid'] and int(meta['uid']) > floor:
            result[int(meta['uid'])] = meta['msgid']
    return result


def _known_msgids(connection, msgids):
    msgids = list(set(msgids))
    known = set()
    for start in range(0, len(msgids), 5000):
        known.update(KnowledgeItem.objects.filter(
            gmail_account=connection.email, gm_msgid__in=msgids[start:start + 5000],
        ).values_list('gm_msgid', flat=True))
    return known


def _current_draft_msgids(imap, drafts_folder):
    if not drafts_folder:
        return None
    _select(imap, drafts_folder)
    if not _search_uids(imap, 'ALL'):
        return set()
    status, data = imap.uid('FETCH', '1:*', '(X-GM-MSGID)')
    if status != 'OK':
        return None
    msgids = set()
    for line in data or []:
        found = META_RES['msgid'].search(line if isinstance(line, bytes) else line[0])
        if found:
            msgids.add(found.group(1).decode())
    return msgids


def _refresh_stale_drafts(imap, connection, current_drafts):
    """Brouillons connus mais absents du dossier Brouillons : envoyés (libellés mis à jour) ou supprimés dans Gmail (archivés, jamais effacés)."""
    stats = {'envoyes': 0, 'supprimes': 0}
    if current_drafts is None:
        return stats
    stale = (KnowledgeItem.objects.filter(gmail_account=connection.email, direction=KnowledgeItem.BROUILLON, is_archived=False)
             .exclude(gm_msgid='').exclude(gm_msgid__in=current_drafts))
    for item in stale[:500]:
        uids = _search_uids(imap, 'X-GM-MSGID', item.gm_msgid)
        if uids:
            status, data = imap.uid('FETCH', str(uids[0]), '(X-GM-LABELS)')
            labels = parse_labels(b' '.join(x if isinstance(x, bytes) else x[0] for x in data or [])) if status == 'OK' else []
            item.gmail_labels = ' '.join(labels)
            item.direction = direction_from_labels(labels)
            item.imap_uid = str(uids[0])
            item.save(update_fields=['gmail_labels', 'direction', 'imap_uid', 'updated_at'])
            stats['envoyes'] += int(item.direction != KnowledgeItem.BROUILLON)
        else:
            # Règle : une suppression dans Gmail ne supprime jamais rien dans Hydria, on archive seulement.
            stats['supprimes'] += 1
            item.is_archived = True
            item.gmail_labels = (item.gmail_labels + ' [brouillon supprimé dans Gmail]').strip()
            item.save(update_fields=['is_archived', 'gmail_labels', 'updated_at'])
    return stats


def imap_sync(connection, user, limit=100):
    """Retourne le nombre de mails traités (créés ou mis à jour)."""
    password = decrypt(connection.imap_password_encrypted)
    if not password:
        raise RuntimeError('Mot de passe d’application IMAP absent. Reconnectez ce compte.')
    _acquire_lock(connection)
    imap = imaplib.IMAP4_SSL('imap.gmail.com', 993, timeout=120)
    try:
        imap.login(connection.email, password)
        status, list_lines = imap.list()
        folders = special_folders(list_lines if status == 'OK' else [])
        all_folder = folders.get('all') or 'INBOX'
        current_drafts = _current_draft_msgids(imap, folders.get('drafts'))

        validity = _select(imap, all_folder)
        # all_mail_last_uid = plancher : tous les UID inférieurs ou égaux sont déjà traités.
        floor = int(connection.all_mail_last_uid or 0)
        if validity and validity != connection.all_mail_uidvalidity:
            floor = 0  # nouvelle numérotation : on repasse tout, le X-GM-MSGID évite les doublons
        remote = _uid_msgids(imap, floor)
        known = _known_msgids(connection, remote.values())
        # Du plus récent au plus ancien : les nouveaux mails d'abord, puis la remontée de l'historique.
        pending = sorted((uid for uid, msgid in remote.items() if msgid not in known), reverse=True)
        remaining = set(pending)
        todo = pending[:min(max(limit, 1), 5000)]
        imported = created_count = 0
        for start in range(0, len(todo), FETCH_BATCH):
            batch = todo[start:start + FETCH_BATCH]
            status, data = imap.uid('FETCH', ','.join(map(str, batch)), '(UID INTERNALDATE X-GM-MSGID X-GM-THRID X-GM-LABELS BODY.PEEK[])')
            if status != 'OK':
                raise RuntimeError('Lecture IMAP impossible.')
            for meta_bytes, raw in iter_fetch_response(data):
                meta = parse_meta(meta_bytes)
                try:
                    _, created = upsert_imap_message(connection, user, raw, meta)
                except IntegrityError:
                    created = False  # déjà inséré par une autre synchro
                else:
                    imported += 1
                    created_count += int(created)
                if meta['uid'].isdigit():
                    remaining.discard(int(meta['uid']))
            connection.all_mail_last_uid = (min(remaining) - 1) if remaining else max(remote, default=floor)
            connection.all_mail_uidvalidity = validity
            connection.save(update_fields=['all_mail_last_uid', 'all_mail_uidvalidity', 'updated_at'])
        if not todo and remote:
            connection.all_mail_last_uid = max(remote)
            connection.all_mail_uidvalidity = validity
            connection.save(update_fields=['all_mail_last_uid', 'all_mail_uidvalidity', 'updated_at'])

        draft_stats = _refresh_stale_drafts(imap, connection, current_drafts)
        connection.last_synced_at = timezone.now()
        connection.last_sync_count = imported
        connection.last_error = ''
        connection.save(update_fields=['last_synced_at', 'last_sync_count', 'last_error', 'updated_at'])
        logger.info('[OK] %s : %s mail(s) traites, %s nouveau(x), brouillons %s',
                    connection.email, imported, created_count, draft_stats)
        return imported
    finally:
        try:
            imap.logout()
        except Exception:
            pass
        _release_lock(connection)


def imap_trash(connection, item):
    """Place le mail dans la corbeille Gmail (libellé \\Trash) en le retrouvant par son X-GM-MSGID."""
    password = decrypt(connection.imap_password_encrypted)
    if not password:
        raise RuntimeError('Mot de passe d’application IMAP absent.')
    imap = imaplib.IMAP4_SSL('imap.gmail.com', 993, timeout=60)
    try:
        imap.login(connection.email, password)
        status, list_lines = imap.list()
        folder = special_folders(list_lines if status == 'OK' else []).get('all') or 'INBOX'
        status, _ = imap.select(folder, readonly=False)
        if status != 'OK':
            raise RuntimeError('Dossier Gmail inaccessible.')
        if item.gm_msgid:
            uids = _search_uids(imap, 'X-GM-MSGID', item.gm_msgid)
        elif item.source_ref and not item.source_ref.startswith(('gmail:', 'imap:')):
            uids = _search_uids(imap, 'HEADER', 'Message-ID', item.source_ref)
        else:
            uids = []
        if not uids:
            raise RuntimeError('Ce mail est introuvable dans Gmail (déjà supprimé ?).')
        status, _ = imap.uid('STORE', str(uids[0]), '+X-GM-LABELS', '(\\Trash)')
        if status != 'OK':
            raise RuntimeError('Déplacement vers la corbeille impossible.')
    finally:
        try:
            imap.logout()
        except Exception:
            pass


def smtp_send(connection, recipient, subject, content):
    password = decrypt(connection.imap_password_encrypted)
    if not password:
        raise RuntimeError('Mot de passe d’application SMTP absent.')
    message = EmailMessage()
    message['From'] = connection.email
    message['To'] = recipient
    message['Subject'] = subject
    message.set_content(content)
    with smtplib.SMTP_SSL('smtp.gmail.com', 465, timeout=60) as smtp:
        smtp.login(connection.email, password)
        smtp.send_message(message)


def smtp_forward(connection, item, recipient, note=''):
    subject = item.title if item.title.lower().startswith('fwd:') else f'Fwd: {item.title}'
    content = (note.strip() + '\n\n' if note.strip() else '') + (
        f'---------- Message transféré ----------\nDe : {item.sender_email}\n'
        f'Date : {item.display_date}\nObjet : {item.title}\n\n{item.content}'
    )
    smtp_send(connection, recipient, subject, content)
