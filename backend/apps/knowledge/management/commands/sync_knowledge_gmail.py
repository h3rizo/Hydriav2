import logging

from django.core.management.base import BaseCommand
from django.db import close_old_connections
from django.contrib.auth import get_user_model

from apps.knowledge.gmail import SyncAlreadyRunning, sync
from apps.knowledge.models import GmailConnection
from apps.knowledge.search_cache import invalidate_search_cache

logger = logging.getLogger('knowledge.gmail_sync')


class Command(BaseCommand):
    help = 'Synchronise les comptes Gmail IMAP de Mémoire Hydria sans modifier les messages Gmail.'

    def add_arguments(self, parser):
        parser.add_argument('--limit', type=int, default=100, help='Nombre maximal de messages par compte (défaut : 100, maximum : 5000).')

    def handle(self, *args, **options):
        limit = max(1, min(options['limit'], 5000))
        close_old_connections()
        connections = list(GmailConnection.objects.filter(auth_mode='imap').select_related('user').order_by('id'))
        if not connections:
            self.stdout.write('Aucun compte Gmail IMAP configuré.')
            return

        total = 0
        failures = 0
        for connection in connections:
            try:
                imported = sync(connection, connection.user, limit=limit)
                total += imported
                if imported:
                    invalidate_search_cache()
                line = f'{connection.email}: {imported} mail(s) synchronisé(s)'
                self.stdout.write(line)
                logger.info(line)
            except SyncAlreadyRunning as exc:
                self.stdout.write(f'{connection.email}: {exc} (ignoré)')
            except Exception as exc:
                failures += 1
                connection.last_error = str(exc)
                connection.save(update_fields=['last_error', 'updated_at'])
                line = f'{connection.email}: ERREUR - {exc}'
                self.stderr.write(line)
                logger.exception('Synchronisation Gmail échouée pour %s', connection.email)

        summary = f'Synchronisation terminée : {total} mail(s), {failures} erreur(s), {len(connections)} compte(s).'
        self.stdout.write(summary)
        if failures:
            logger.error(summary)
