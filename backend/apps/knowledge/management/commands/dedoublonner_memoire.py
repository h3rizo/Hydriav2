"""Détecte et fusionne les mails importés plusieurs fois dans la Mémoire Hydria.

Par défaut : rapport seul, rien n'est modifié.
    python manage.py dedoublonner_memoire
    python manage.py dedoublonner_memoire --appliquer

Doublon certain = même compte Gmail + même Message-ID.
On garde la ligne la plus « travaillée » (extraits, affectations, mots-clés), sinon la plus ancienne,
et on y rapatrie extraits, mots-clés, pièces jointes et affectations des autres.
Les quasi-doublons (même objet + expéditeur + date, Message-ID différent) sont seulement signalés.
"""
from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Count, Q

from apps.knowledge.models import KnowledgeAttachment, KnowledgeItem
from apps.knowledge.search import rebuild_item
from apps.knowledge.search_cache import invalidate_search_cache

ASSIGNMENT_FIELDS = ('correspondent_id', 'organisation_id', 'ouvrage_id', 'commune_id', 'region_id')


def work_score(item):
    return (
        item.n_excerpts * 10
        + item.n_tags * 3
        + sum(1 for field in ASSIGNMENT_FIELDS if getattr(item, field)) * 5
        + (2 if item.workflow else 0)
        + (2 if item.is_favorite else 0)
        + (1 if item.gm_msgid else 0)
    )


def duplicate_groups(key_field):
    emails = KnowledgeItem.objects.filter(kind=KnowledgeItem.EMAIL).exclude(**{key_field: ''})
    if key_field == 'source_ref':
        emails = emails.exclude(source_ref__startswith='note-')
    return (emails.values('gmail_account', key_field).annotate(n=Count('id')).filter(n__gt=1).order_by('-n'))


def merge_group(items):
    """items triés : le premier est conservé. Retourne le nombre de lignes supprimées."""
    keeper, others = items[0], items[1:]
    update_fields = set()
    for other in others:
        for field in ASSIGNMENT_FIELDS:
            if not getattr(keeper, field) and getattr(other, field):
                setattr(keeper, field, getattr(other, field))
                update_fields.add(field.removesuffix('_id'))
        for field in ('workflow', 'gm_msgid', 'gmail_labels', 'gmail_thread_id', 'direction', 'imap_uid'):
            if not getattr(keeper, field) and getattr(other, field):
                setattr(keeper, field, getattr(other, field))
                update_fields.add(field)
        if other.is_favorite and not keeper.is_favorite:
            keeper.is_favorite = True
            update_fields.add('is_favorite')
        if not other.is_archived and keeper.is_archived:
            keeper.is_archived = False
            update_fields.add('is_archived')
        if len(other.content or '') > len(keeper.content or ''):
            keeper.content = other.content
            update_fields.add('content')
        other.excerpts.update(item=keeper)
        keeper.tags.add(*other.tags.all())
        known = set(keeper.attachments.values_list('sha256', 'filename'))
        for attachment in other.attachments.all():
            if (attachment.sha256, attachment.filename) not in known:
                KnowledgeAttachment.objects.filter(pk=attachment.pk).update(item=keeper)
                known.add((attachment.sha256, attachment.filename))
    # La contrainte d'unicité porte sur gm_msgid : on libère les doublons avant de le donner au conservé.
    KnowledgeItem.objects.filter(pk__in=[o.pk for o in others]).update(gm_msgid='')
    if update_fields:
        keeper.save(update_fields=sorted(update_fields | {'updated_at'}))
    # Les fichiers des pièces jointes restent sur disque (partagés par empreinte) : seule la ligne est supprimée.
    KnowledgeItem.objects.filter(pk__in=[o.pk for o in others]).delete()
    rebuild_item(keeper.pk)
    return len(others)


class Command(BaseCommand):
    help = 'Rapport (par défaut) ou fusion (--appliquer) des mails importés en double dans la Mémoire.'

    def add_arguments(self, parser):
        parser.add_argument('--appliquer', action='store_true', help='Fusionner réellement les doublons certains.')
        parser.add_argument('--exemples', type=int, default=10, help='Nombre d’exemples affichés dans le rapport.')

    def handle(self, *args, **options):
        apply = options['appliquer']
        emails = KnowledgeItem.objects.filter(kind=KnowledgeItem.EMAIL)
        self.stdout.write('[INFO] Mémoire Hydria : %s élément(s), dont %s mail(s)' % (KnowledgeItem.objects.count(), emails.count()))
        for row in emails.values('gmail_account').annotate(n=Count('id')).order_by('-n'):
            self.stdout.write('       compte %-35s %6s mail(s)' % (row['gmail_account'] or '(import .eml)', row['n']))
        for row in emails.values('direction').annotate(n=Count('id')).order_by('-n'):
            self.stdout.write('       sens   %-35s %6s' % (row['direction'] or '(inconnu)', row['n']))
        threads = emails.exclude(gmail_thread_id='').values('gmail_account', 'gmail_thread_id').distinct().count()
        self.stdout.write('[INFO] Fils de discussion connus (Gmail compte souvent par fil) : %s' % threads)
        self.stdout.write('[INFO] Mails sans Message-ID : %s' % emails.filter(Q(source_ref__startswith='imap:') | Q(source_ref__startswith='gmail:') | Q(source_ref='')).count())

        total_extra = 0
        merged = 0
        # X-GM-MSGID est déjà protégé par une contrainte d'unicité : seul le Message-ID peut être en double.
        for key_field in ('source_ref',):
            groups = list(duplicate_groups(key_field))
            extra = sum(group['n'] - 1 for group in groups)
            total_extra += extra
            self.stdout.write('[INFO] Doublons certains par %s : %s groupe(s), %s ligne(s) en trop' % (key_field, len(groups), extra))
            for group in groups[:options['exemples']]:
                sample = emails.filter(gmail_account=group['gmail_account'], **{key_field: group[key_field]}).first()
                self.stdout.write('       x%s  %s  %s' % (group['n'], sample.display_date.strftime('%Y-%m-%d'), sample.title[:70]))
            if not apply:
                continue
            for group in groups:
                items = list(
                    emails.filter(gmail_account=group['gmail_account'], **{key_field: group[key_field]})
                    .annotate(n_excerpts=Count('excerpts', distinct=True), n_tags=Count('tags', distinct=True))
                )
                if len(items) < 2:
                    continue  # déjà fusionné via l'autre clé
                items.sort(key=lambda item: (-work_score(item), item.created_at))
                with transaction.atomic():
                    merged += merge_group(items)

        near = (emails.exclude(source_date=None).values('gmail_account', 'title', 'sender_email', 'source_date')
                .annotate(n=Count('id'), refs=Count('source_ref', distinct=True)).filter(n__gt=1, refs__gt=1))
        self.stdout.write('[INFO] Quasi-doublons (même objet, expéditeur et date mais Message-ID différent, non fusionnés) : %s groupe(s)' % near.count())

        if apply:
            invalidate_search_cache()
            self.stdout.write(self.style.SUCCESS('[OK] %s ligne(s) en double fusionnée(s) et supprimée(s).' % merged))
        else:
            self.stdout.write('[INFO] Rapport seul : %s ligne(s) seraient fusionnées. Relancer avec --appliquer.' % total_extra)
