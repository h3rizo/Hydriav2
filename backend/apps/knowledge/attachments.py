"""Pièces jointes des mails de la Mémoire : stockage dédoublonné et extraction du texte."""
import hashlib
import io
import logging
import re

from django.conf import settings
from django.core.files.base import ContentFile

from .models import KnowledgeAttachment

logger = logging.getLogger('knowledge.attachments')

MAX_TEXT_CHARS = 200_000
# Petites images inline (logos de signature) : bruit, on les ignore.
INLINE_IMAGE_MAX_BYTES = 60_000


def max_bytes():
    return int(getattr(settings, 'KNOWLEDGE_ATTACHMENT_MAX_MB', 25)) * 1024 * 1024


def _clean_filename(name):
    name = (name or '').replace('\\', '/').rsplit('/', 1)[-1].strip()
    name = re.sub(r'[\x00-\x1f<>:"|?*]', '_', name)
    return name[:200] or 'piece-jointe'


def iter_attachments(message):
    """Parties d'un email.message.EmailMessage (policy.default) à conserver comme pièces jointes."""
    for part in message.walk():
        if part.is_multipart():
            continue
        disposition = part.get_content_disposition()
        filename = part.get_filename()
        content_type = part.get_content_type()
        if disposition != 'attachment' and not filename:
            continue
        if content_type in ('text/plain', 'text/html') and disposition != 'attachment':
            continue
        try:
            data = part.get_payload(decode=True) or b''
        except Exception:
            continue
        if disposition == 'inline' and content_type.startswith('image/') and len(data) < INLINE_IMAGE_MAX_BYTES:
            continue
        if not data:
            continue
        yield _clean_filename(filename or f'piece-jointe.{content_type.split("/")[-1]}'), content_type, data


def _pdf_text(data):
    import fitz  # pymupdf
    with fitz.open(stream=data, filetype='pdf') as doc:
        return '\n'.join(page.get_text() for page in doc)


def _docx_text(data):
    import docx
    document = docx.Document(io.BytesIO(data))
    lines = [p.text for p in document.paragraphs]
    for table in document.tables:
        for row in table.rows:
            lines.append(' | '.join(cell.text.strip() for cell in row.cells))
    return '\n'.join(lines)


def _xlsx_text(data):
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    lines = []
    try:
        for ws in wb.worksheets:
            lines.append(f'## {ws.title}')
            for row in ws.iter_rows(values_only=True):
                values = [str(v) for v in row if v not in (None, '')]
                if values:
                    lines.append(' | '.join(values))
                if sum(len(line) for line in lines) > MAX_TEXT_CHARS:
                    return '\n'.join(lines)
    finally:
        wb.close()
    return '\n'.join(lines)


def _plain_text(data):
    for encoding in ('utf-8', 'cp1252', 'latin-1'):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return ''


EXTRACTORS = {
    'pdf': _pdf_text,
    'docx': _docx_text,
    'xlsx': _xlsx_text,
    'xlsm': _xlsx_text,
    'txt': _plain_text,
    'csv': _plain_text,
    'md': _plain_text,
}


def extract_text(filename, data):
    """Retourne (statut, texte). Ne lève jamais d'exception."""
    extension = filename.rsplit('.', 1)[-1].lower() if '.' in filename else ''
    extractor = EXTRACTORS.get(extension)
    if not extractor:
        return 'non_supporte', ''
    try:
        text = extractor(data) or ''
    except ImportError as exc:
        logger.warning('[WARNING] Bibliothèque absente pour %s : %s', extension, exc)
        return 'non_supporte', ''
    except Exception as exc:
        logger.warning('[WARNING] Lecture impossible de %s : %s', filename, exc)
        return 'erreur', ''
    text = re.sub(r'[ \t]+\n', '\n', text.replace('\x00', '')).strip()
    if not text:
        return 'vide', ''
    return 'ok', text[:MAX_TEXT_CHARS]


def store_attachment(item, filename, content_type, data):
    """Crée la pièce jointe si elle n'existe pas déjà pour ce mail. Un même fichier n'est stocké qu'une fois sur disque."""
    sha = hashlib.sha256(data).hexdigest()
    existing = KnowledgeAttachment.objects.filter(item=item, sha256=sha, filename=filename).first()
    if existing:
        return existing, False
    attachment = KnowledgeAttachment(
        item=item, filename=filename, content_type=content_type[:120], size=len(data), sha256=sha,
    )
    if len(data) > max_bytes():
        attachment.extraction_status = 'trop_volumineux'
        attachment.save()
        return attachment, True
    twin = KnowledgeAttachment.objects.filter(sha256=sha).exclude(file='').first()
    if twin:
        attachment.file.name = twin.file.name
        attachment.extraction_status = twin.extraction_status
        attachment.extracted_text = twin.extracted_text
        attachment.save()
        return attachment, True
    attachment.extraction_status, attachment.extracted_text = extract_text(filename, data)
    attachment.file.save(filename, ContentFile(data), save=False)
    attachment.save()
    return attachment, True


def store_message_attachments(item, message):
    count = 0
    for filename, content_type, data in iter_attachments(message):
        try:
            _, created = store_attachment(item, filename, content_type, data)
            count += int(created)
        except Exception:
            logger.exception('[ERROR] Pièce jointe %s non enregistrée (mail %s)', filename, item.pk)
    return count
