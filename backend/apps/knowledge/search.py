from django.contrib.postgres.search import SearchVector
from django.db import connection

from .models import KnowledgeExcerpt, KnowledgeItem


def item_vector():
    return (
        SearchVector('title', weight='A', config='french')
        + SearchVector('content', weight='A', config='french')
        + SearchVector('sender_name', weight='B', config='french')
        + SearchVector('sender_email', weight='B', config='simple')
        + SearchVector('recipients', weight='C', config='simple')
        + SearchVector('source_ref', weight='D', config='simple')
    )


def excerpt_vector():
    return (
        SearchVector('label', weight='B', config='french')
        + SearchVector('text', weight='A', config='french')
        + SearchVector('topic', weight='A', config='french')
        + SearchVector('workflow', weight='C', config='simple')
    )


ATTACHMENTS_SQL = '''
UPDATE knowledge_knowledgeitem SET search_vector = coalesce(search_vector, ''::tsvector) || setweight(
    to_tsvector('french', left(coalesce((
        SELECT string_agg(a.filename || ' ' || left(a.extracted_text, 150000), ' ')
        FROM knowledge_knowledgeattachment a WHERE a.item_id = knowledge_knowledgeitem.id
    ), ''), 400000)), 'C')
WHERE id = %s AND EXISTS (SELECT 1 FROM knowledge_knowledgeattachment a WHERE a.item_id = knowledge_knowledgeitem.id)
'''


def rebuild_item(item_id):
    KnowledgeItem.objects.filter(pk=item_id).update(search_vector=item_vector())
    # Le texte des pièces jointes devient recherchable (poids C, sous le titre et le corps).
    with connection.cursor() as cursor:
        cursor.execute(ATTACHMENTS_SQL, [str(item_id)])


def rebuild_excerpt(excerpt_id):
    KnowledgeExcerpt.objects.filter(pk=excerpt_id).update(search_vector=excerpt_vector())
