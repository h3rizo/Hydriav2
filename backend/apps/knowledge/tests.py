import io
import shutil
import tempfile
from email.message import EmailMessage

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings

from . import gmail
from .attachments import extract_text, iter_attachments
from .models import GmailConnection, KnowledgeAttachment, KnowledgeExcerpt, KnowledgeItem, KnowledgeTag


def raw_mail(message_id='<abc@test>', subject='Réparation forage', attachments=(), sender='Rakoto <rakoto@exemple.mg>'):
    message = EmailMessage()
    message['From'] = sender
    message['To'] = 'hydria@gmail.com'
    message['Subject'] = subject
    message['Date'] = 'Wed, 01 Jan 2025 01:30:00 +0300'
    if message_id:
        message['Message-ID'] = message_id
    message.set_content('Bonjour, la pompe du forage est en panne.')
    for filename, data, maintype, subtype in attachments:
        message.add_attachment(data, maintype=maintype, subtype=subtype, filename=filename)
    return message.as_bytes()


class ParsingTests(TestCase):
    def test_special_folders_localises(self):
        lines = [
            b'(\\HasNoChildren) "/" "INBOX"',
            b'(\\All \\HasNoChildren) "/" "[Gmail]/Tous les messages"',
            b'(\\Drafts \\HasNoChildren) "/" "[Gmail]/Brouillons"',
            b'(\\HasNoChildren \\Sent) "/" "[Gmail]/Messages envoy&AOk-s"',
        ]
        folders = gmail.special_folders(lines)
        self.assertEqual(folders['all'], '"[Gmail]/Tous les messages"')
        self.assertEqual(folders['drafts'], '"[Gmail]/Brouillons"')
        self.assertEqual(folders['sent'], '"[Gmail]/Messages envoy&AOk-s"')

    def test_parse_meta_et_sens(self):
        meta = b'12 (X-GM-THRID 1700000000000000001 X-GM-MSGID 1700000000000000002 X-GM-LABELS ("\\\\Important" "\\\\Sent" Hydria) UID 345 BODY[] {10}'
        parsed = gmail.parse_meta(meta)
        self.assertEqual(parsed['msgid'], '1700000000000000002')
        self.assertEqual(parsed['thrid'], '1700000000000000001')
        self.assertEqual(parsed['uid'], '345')
        self.assertEqual(parsed['labels'], ['\\Important', '\\Sent', 'Hydria'])
        self.assertEqual(gmail.direction_from_labels(parsed['labels']), KnowledgeItem.ENVOYE)
        self.assertEqual(gmail.direction_from_labels(['\\Draft']), KnowledgeItem.BROUILLON)
        self.assertEqual(gmail.direction_from_labels(['\\Inbox']), KnowledgeItem.RECU)

    def test_metadonnees_apres_le_litteral(self):
        data = [(b'1 (UID 7 BODY[] {3}', b'abc'), b' X-GM-MSGID 99 X-GM-LABELS (\\Inbox))']
        meta, raw = next(gmail.iter_fetch_response(data))
        self.assertEqual(raw, b'abc')
        self.assertEqual(gmail.parse_meta(meta)['msgid'], '99')

    def test_extraction_texte(self):
        self.assertEqual(extract_text('note.txt', 'Débit 2 m3/h'.encode('utf-8')), ('ok', 'Débit 2 m3/h'))
        self.assertEqual(extract_text('photo.jpg', b'\xff\xd8')[0], 'non_supporte')
        import docx
        buffer = io.BytesIO()
        document = docx.Document()
        document.add_paragraph('Convention commune Ambohimanga')
        document.save(buffer)
        status, text = extract_text('convention.docx', buffer.getvalue())
        self.assertEqual(status, 'ok')
        self.assertIn('Ambohimanga', text)

    def test_logo_inline_ignore(self):
        message = EmailMessage()
        message.set_content('x')
        message.add_related(b'\x89PNG' + b'0' * 100, maintype='image', subtype='png', cid='<logo>', disposition='inline')
        self.assertEqual(list(iter_attachments(message)), [])


class SyncUpsertTests(TestCase):
    def setUp(self):
        self.media = tempfile.mkdtemp()
        self.override = override_settings(MEDIA_ROOT=self.media)
        self.override.enable()
        self.user = get_user_model().objects.create_user('directeur', password='x')
        self.connection = GmailConnection.objects.create(user=self.user, email='hydria@gmail.com', auth_mode='imap')

    def tearDown(self):
        self.override.disable()
        shutil.rmtree(self.media, ignore_errors=True)

    def upsert(self, raw, msgid='1001', labels=('\\Inbox',), uid='1'):
        return gmail.upsert_imap_message(self.connection, self.user, raw, {'msgid': msgid, 'thrid': '55', 'uid': uid, 'labels': list(labels)})

    def test_meme_message_deux_fois_une_seule_ligne(self):
        self.upsert(raw_mail())
        item, created = self.upsert(raw_mail(), uid='2')
        self.assertFalse(created)
        self.assertEqual(KnowledgeItem.objects.count(), 1)
        self.assertEqual(item.direction, KnowledgeItem.RECU)
        from datetime import datetime, timezone as dt_tz
        self.assertEqual(item.source_date, datetime(2024, 12, 31, 22, 30, tzinfo=dt_tz.utc))

    def test_mail_importe_avant_lot1_est_repris(self):
        legacy = KnowledgeItem.objects.create(kind='email', title='ancien', source_ref='<abc@test>', gmail_account='hydria@gmail.com')
        item, created = self.upsert(raw_mail(), labels=('\\Sent',))
        self.assertFalse(created)
        self.assertEqual(item.pk, legacy.pk)
        self.assertEqual(item.gm_msgid, '1001')
        self.assertEqual(item.direction, KnowledgeItem.ENVOYE)

    def test_pieces_jointes_stockees_une_fois(self):
        pj = [('releve.txt', 'Index compteur 1234'.encode('utf-8'), 'text', 'plain')]
        first, _ = self.upsert(raw_mail('<m1@test>', attachments=pj), msgid='1')
        second, _ = self.upsert(raw_mail('<m2@test>', attachments=pj), msgid='2')
        self.upsert(raw_mail('<m1@test>', attachments=pj), msgid='1')  # resynchro : pas de doublon de PJ
        self.assertEqual(KnowledgeAttachment.objects.count(), 2)
        a1, a2 = first.attachments.get(), second.attachments.get()
        self.assertEqual(a1.file.name, a2.file.name)
        self.assertEqual(a1.extraction_status, 'ok')
        self.assertIn('1234', a1.extracted_text)
        self.assertTrue(KnowledgeItem.objects.filter(pk=first.pk, search_vector__isnull=False).exists())

    def test_brouillon_supprime_dans_gmail_archive_jamais_efface(self):
        draft, _ = self.upsert(raw_mail('<d@test>'), msgid='77', labels=('\\Draft',))

        class FakeImap:
            def uid(self, command, *args):
                return 'OK', [b'']  # introuvable dans « Tous les messages »

        stats = gmail._refresh_stale_drafts(FakeImap(), self.connection, current_drafts=set())
        draft.refresh_from_db()
        self.assertTrue(draft.is_archived)
        self.assertEqual(stats['supprimes'], 1)
        self.assertEqual(KnowledgeItem.objects.count(), 1)


class DedoublonnageTests(TestCase):
    def test_rapport_puis_fusion(self):
        tag = KnowledgeTag.objects.create(name='forage')
        a = KnowledgeItem.objects.create(kind='email', title='T', source_ref='<x@test>', gmail_account='h@gmail.com')
        b = KnowledgeItem.objects.create(kind='email', title='T', source_ref='<x@test>', gmail_account='h@gmail.com', workflow='reparation')
        b.tags.add(tag)
        KnowledgeExcerpt.objects.create(item=a, text='passage')
        KnowledgeItem.objects.create(kind='email', title='T', source_ref='<x@test>', gmail_account='autre@gmail.com')

        out = io.StringIO()
        call_command('dedoublonner_memoire', stdout=out)
        self.assertEqual(KnowledgeItem.objects.count(), 3)
        self.assertIn('1 ligne(s) seraient fusionnées', out.getvalue())

        call_command('dedoublonner_memoire', '--appliquer', stdout=io.StringIO())
        self.assertEqual(KnowledgeItem.objects.count(), 2)
        kept = KnowledgeItem.objects.get(gmail_account='h@gmail.com')
        self.assertEqual(kept.pk, a.pk)  # l'extrait pèse plus que le workflow
        self.assertEqual(kept.workflow, 'reparation')
        self.assertEqual(list(kept.tags.values_list('name', flat=True)), ['forage'])
        self.assertEqual(kept.excerpts.count(), 1)


class TriTests(TestCase):
    def test_date_de_reception_si_pas_d_en_tete_date(self):
        meta = gmail.parse_meta(b'1 (UID 3 INTERNALDATE "31-Dec-2024 22:30:00 +0000" X-GM-MSGID 5 BODY[] {1}')
        self.assertEqual(gmail._internal_date(meta['internaldate']).isoformat(), '2024-12-31T22:30:00+00:00')

    def test_plus_recent_d_abord_sans_date_classe_par_import(self):
        from datetime import datetime, timezone as dt_tz
        from .views import RECENT_FIRST
        KnowledgeItem.objects.create(kind='email', title='ancien', source_date=datetime(2020, 1, 1, tzinfo=dt_tz.utc))
        KnowledgeItem.objects.create(kind='email', title='recent', source_date=datetime(2026, 11, 1, tzinfo=dt_tz.utc))
        sans_date = KnowledgeItem.objects.create(kind='email', title='sans date')
        KnowledgeItem.objects.filter(pk=sans_date.pk).update(created_at=datetime(2023, 6, 1, tzinfo=dt_tz.utc))
        ordre = list(KnowledgeItem.objects.order_by(*RECENT_FIRST).values_list('title', flat=True))
        self.assertEqual(ordre, ['recent', 'sans date', 'ancien'])


class FakeGmailImap:
    """Faux serveur IMAP Gmail : dossier « Tous les messages » en mémoire, {uid: (msgid, raw)}."""
    fetched = []

    def __init__(self, messages):
        self.messages = messages

    def login(self, *args):
        return 'OK', []

    def list(self):
        return 'OK', [b'(\All \HasNoChildren) "/" "[Gmail]/Tous les messages"']

    def select(self, folder, readonly=True):
        return 'OK', [b'1']

    def response(self, name):
        return name, [b'7']

    def logout(self):
        return 'BYE', []

    def uid(self, command, *args):
        if command == 'FETCH':
            spec, items = args
            if spec.endswith(':*'):
                floor = int(spec.split(':')[0]) - 1
                return 'OK', [f'{i} (UID {u} X-GM-MSGID {m})'.encode() for i, (u, (m, _)) in enumerate(sorted(self.messages.items())) if u > floor]
            uids = [int(u) for u in spec.split(',')]
            FakeGmailImap.fetched.extend(uids)
            data = []
            for u in uids:
                msgid, raw = self.messages[u]
                data.append((f'1 (UID {u} X-GM-MSGID {msgid} X-GM-LABELS (\Inbox) BODY[] {{{len(raw)}}}'.encode(), raw))
                data.append(b')')
            return 'OK', data
        return 'OK', [b'']


class PlusRecentsDabordTests(TestCase):
    def setUp(self):
        from unittest import mock
        self.user = get_user_model().objects.create_user('dir2', password='x')
        self.connection = GmailConnection.objects.create(user=self.user, email='hydria@gmail.com', auth_mode='imap', imap_password_encrypted='x')
        self.messages = {u: (str(1000 + u), raw_mail(f'<m{u}@test>', subject=f'mail {u}')) for u in range(1, 8)}
        FakeGmailImap.fetched = []
        self.patches = [
            mock.patch.object(gmail.imaplib, 'IMAP4_SSL', lambda *a, **k: FakeGmailImap(self.messages)),
            mock.patch.object(gmail, 'decrypt', lambda value: 'motdepasse'),
            mock.patch('apps.knowledge.attachments.store_message_attachments', lambda item, message: 0),
        ]
        for patch in self.patches:
            patch.start()

    def tearDown(self):
        for patch in self.patches:
            patch.stop()

    def test_nouveaux_d_abord_puis_remontee_sans_doublon(self):
        self.assertEqual(gmail.imap_sync(self.connection, self.user, limit=3), 3)
        self.assertEqual(FakeGmailImap.fetched, [7, 6, 5])
        self.connection.refresh_from_db()
        self.assertEqual(self.connection.all_mail_last_uid, 0)  # les UID 1 à 4 restent à faire

        self.messages[8] = ('1008', raw_mail('<m8@test>', subject='mail 8'))  # nouveau mail arrivé entre-temps
        gmail.imap_sync(self.connection, self.user, limit=3)
        self.assertEqual(FakeGmailImap.fetched[3:], [8, 4, 3])

        gmail.imap_sync(self.connection, self.user, limit=10)
        self.assertEqual(FakeGmailImap.fetched[6:], [2, 1])
        self.connection.refresh_from_db()
        self.assertEqual(self.connection.all_mail_last_uid, 8)
        self.assertEqual(KnowledgeItem.objects.count(), 8)

        gmail.imap_sync(self.connection, self.user, limit=10)  # rien de neuf : aucun téléchargement
        self.assertEqual(len(FakeGmailImap.fetched), 8)
