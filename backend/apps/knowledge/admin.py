from django.contrib import admin

from .models import KnowledgeAttachment, KnowledgeExcerpt, KnowledgeItem, KnowledgeTag


@admin.register(KnowledgeTag)
class KnowledgeTagAdmin(admin.ModelAdmin):
    search_fields = ('name',)
    list_display = ('name', 'color')


class KnowledgeExcerptInline(admin.TabularInline):
    model = KnowledgeExcerpt
    extra = 0


@admin.register(KnowledgeItem)
class KnowledgeItemAdmin(admin.ModelAdmin):
    list_display = ('title', 'kind', 'sender_email', 'workflow', 'source_date', 'is_archived')
    list_filter = ('kind', 'direction', 'workflow', 'is_archived', 'is_favorite')
    search_fields = ('title', 'content', 'sender_name', 'sender_email', 'recipients')
    filter_horizontal = ('tags',)
    inlines = [KnowledgeExcerptInline]


@admin.register(KnowledgeAttachment)
class KnowledgeAttachmentAdmin(admin.ModelAdmin):
    list_display = ('filename', 'item', 'size', 'extraction_status', 'created_at')
    list_filter = ('extraction_status',)
    search_fields = ('filename', 'item__title')
    raw_id_fields = ('item',)


@admin.register(KnowledgeExcerpt)
class KnowledgeExcerptAdmin(admin.ModelAdmin):
    list_display = ('label', 'item', 'topic', 'workflow', 'created_at')
    search_fields = ('label', 'text', 'topic', 'item__title')
    list_filter = ('workflow',)
