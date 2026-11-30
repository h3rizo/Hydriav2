from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

from apps.knowledge.models import KnowledgeExcerpt, KnowledgeItem
from apps.knowledge.search import excerpt_vector, item_vector


class Command(BaseCommand):
    help = (
        'Reconstruit les colonnes PostgreSQL search_vector de KnowledgeItem et '
        'KnowledgeExcerpt par lots.'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--batch-size',
            type=int,
            default=500,
            help='Nombre d’éléments traités par lot (défaut : 500).',
        )
        parser.add_argument(
            '--model',
            choices=('all', 'items', 'excerpts'),
            default='all',
            help='Modèle à reconstruire (défaut : all).',
        )
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Affiche les volumes à traiter sans modifier la base.',
        )

    def handle(self, *args, **options):
        batch_size = options['batch_size']
        model_choice = options['model']
        dry_run = options['dry_run']

        if batch_size < 1 or batch_size > 10000:
            raise CommandError('--batch-size doit être compris entre 1 et 10000.')

        self._check_postgresql()
        self._check_search_vector_fields(model_choice)

        totals = {'items': 0, 'excerpts': 0, 'errors': 0}

        if model_choice in ('all', 'items'):
            totals['items'] = self._rebuild_items(batch_size, dry_run, totals)

        if model_choice in ('all', 'excerpts'):
            totals['excerpts'] = self._rebuild_excerpts(batch_size, dry_run, totals)

        prefix = '[simulation] ' if dry_run else ''
        self.stdout.write(
            self.style.SUCCESS(
                f'{prefix}Reconstruction terminée : '
                f"{totals['items']} élément(s), "
                f"{totals['excerpts']} extrait(s), "
                f"{totals['errors']} erreur(s)."
            )
        )

        if totals['errors']:
            raise CommandError('La reconstruction est terminée avec des erreurs.')

    def _check_postgresql(self):
        if connection.vendor != 'postgresql':
            raise CommandError(
                'rebuild_knowledge_search nécessite PostgreSQL pour SearchVectorField et GIN.'
            )

    def _check_search_vector_fields(self, model_choice):
        missing = []
        if model_choice in ('all', 'items') and not self._has_field(KnowledgeItem, 'search_vector'):
            missing.append('KnowledgeItem.search_vector')
        if model_choice in ('all', 'excerpts') and not self._has_field(KnowledgeExcerpt, 'search_vector'):
            missing.append('KnowledgeExcerpt.search_vector')

        if missing:
            raise CommandError(
                'Champs manquants : '
                + ', '.join(missing)
                + '. Ajoutez SearchVectorField aux modèles et appliquez la migration FTS avant de lancer cette commande.'
            )

    @staticmethod
    def _has_field(model, name):
        return any(field.name == name for field in model._meta.get_fields())

    def _rebuild_items(self, batch_size, dry_run, totals):
        queryset = KnowledgeItem.objects.order_by('pk')
        total = queryset.count()
        self.stdout.write(f'KnowledgeItem : {total} élément(s) à traiter.')
        if dry_run:
            return total

        processed = 0
        for start in range(0, total, batch_size):
            ids = list(queryset.values_list('pk', flat=True)[start:start + batch_size])
            if not ids:
                break
            try:
                with transaction.atomic():
                    KnowledgeItem.objects.filter(pk__in=ids).update(
                        search_vector=(
                            item_vector()
                        )
                    )
                processed += len(ids)
                self.stdout.write(f'KnowledgeItem : {processed}/{total}')
            except Exception as exc:
                totals['errors'] += 1
                self.stderr.write(self.style.ERROR(
                    f'Erreur KnowledgeItem lot {start + 1}-{start + len(ids)} : {exc}'
                ))
        return processed

    def _rebuild_excerpts(self, batch_size, dry_run, totals):
        queryset = KnowledgeExcerpt.objects.order_by('pk')
        total = queryset.count()
        self.stdout.write(f'KnowledgeExcerpt : {total} extrait(s) à traiter.')
        if dry_run:
            return total

        processed = 0
        for start in range(0, total, batch_size):
            ids = list(queryset.values_list('pk', flat=True)[start:start + batch_size])
            if not ids:
                break
            try:
                with transaction.atomic():
                    KnowledgeExcerpt.objects.filter(pk__in=ids).update(
                        search_vector=(
                            excerpt_vector()
                        )
                    )
                processed += len(ids)
                self.stdout.write(f'KnowledgeExcerpt : {processed}/{total}')
            except Exception as exc:
                totals['errors'] += 1
                self.stderr.write(self.style.ERROR(
                    f'Erreur KnowledgeExcerpt lot {start + 1}-{start + len(ids)} : {exc}'
                ))
        return processed
