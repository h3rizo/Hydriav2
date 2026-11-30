"""Classe automatiquement les mails de la Mémoire encore non affectés.

    python manage.py classer_memoire --dry-run --limit 200
    python manage.py classer_memoire --since 2026-01-01

Mêmes règles et mêmes garde-fous que l'import : un mail qui a déjà des mots-clés, un workflow ou une
géographie n'est jamais modifié. Le dry-run n'écrit rien.
"""
from collections import Counter
from datetime import datetime

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from apps.knowledge.classification import apply_classification, classify, get_references
from apps.knowledge.models import KnowledgeItem


class Command(BaseCommand):
    help = "Classe les mails de la Mémoire non affectés (mots-clés, workflow, région, commune, ouvrage, employé)."

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help="Ne rien écrire, afficher seulement le bilan.")
        parser.add_argument('--limit', type=int, default=0, help="Nombre maximum de mails à traiter.")
        parser.add_argument('--since', help="Ne traiter que les mails datés à partir de YYYY-MM-DD.")

    def handle(self, *args, **options):
        dry_run = options['dry_run']
        queryset = (KnowledgeItem.objects.filter(kind=KnowledgeItem.EMAIL, workflow='', region__isnull=True,
                                                 commune__isnull=True, ouvrage__isnull=True, tags__isnull=True)
                    .order_by('-source_date', '-created_at'))
        if options['since']:
            try:
                since = timezone.make_aware(datetime.strptime(options['since'], '%Y-%m-%d'))
            except ValueError:
                raise CommandError('--since attend une date au format YYYY-MM-DD.')
            queryset = queryset.filter(source_date__gte=since)
        if options['limit']:
            queryset = queryset[:options['limit']]

        refs = get_references(refresh=True)
        by_theme, by_method = Counter(), Counter()
        applied = skipped = 0
        for item in queryset.iterator(chunk_size=200):
            try:
                result = classify(item, refs)
            except Exception as exc:
                self.stderr.write(f'[ERROR] {item.pk} : {exc}')
                skipped += 1
                continue
            if not dry_run and apply_classification(item, result, refs) is None:
                skipped += 1
                continue
            applied += 1
            by_theme[result['tags']] += 1
            by_method[result['method']] += 1

        self.stdout.write(f"[INFO] {'Simulation' if dry_run else 'Classement'} : {applied} mail(s) traité(s), {skipped} ignoré(s).")
        self.stdout.write('[INFO] Par thème :')
        for theme, count in by_theme.most_common():
            self.stdout.write(f'  {count:6d}  {theme}')
        self.stdout.write('[INFO] Par méthode :')
        for method, count in by_method.most_common():
            self.stdout.write(f'  {count:6d}  {method}')
