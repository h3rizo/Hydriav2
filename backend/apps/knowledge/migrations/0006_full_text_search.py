from django.contrib.postgres.indexes import GinIndex
from django.contrib.postgres.search import SearchVectorField
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('knowledge', '0005_imap_uid')]

    operations = [
        migrations.AddField(
            model_name='knowledgeitem',
            name='search_vector',
            field=SearchVectorField(editable=False, null=True),
        ),
        migrations.AddField(
            model_name='knowledgeexcerpt',
            name='search_vector',
            field=SearchVectorField(editable=False, null=True),
        ),
        migrations.AddIndex(
            model_name='knowledgeitem',
            index=GinIndex(fields=['search_vector'], name='knowledge_item_search_gin'),
        ),
        migrations.AddIndex(
            model_name='knowledgeexcerpt',
            index=GinIndex(fields=['search_vector'], name='knowledge_excerpt_search_gin'),
        ),
    ]
