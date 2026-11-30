from django.urls import path

from . import views

app_name = 'knowledge'

urlpatterns = [
    path('', views.workspace, name='workspace'),
    path('gmail/oauth/start/', views.gmail_oauth_start, name='gmail_oauth_start'),
    path('gmail/oauth/callback/', views.gmail_oauth_callback, name='gmail_oauth_callback'),
    path('gmail/imap/connecter/', views.gmail_imap_connect, name='gmail_imap_connect'),
    path('gmail/synchroniser/<int:connection_id>/', views.gmail_sync, name='gmail_sync'),
    path('gmail/deconnecter/<int:connection_id>/', views.gmail_disconnect, name='gmail_disconnect'),
    path('note/nouvelle/', views.note_create, name='note_create'),
    path('mail/importer/', views.email_import, name='email_import'),
    path('importances/', views.importances, name='importances'),
    path('importances/expediteur/', views.expediteur_save, name='expediteur_create'),
    path('importances/expediteur/<uuid:sender_id>/', views.expediteur_save, name='expediteur_save'),
    path('importances/expediteur/<uuid:sender_id>/supprimer/', views.expediteur_delete, name='expediteur_delete'),
    path('importances/appliquer/', views.expediteurs_apply, name='expediteurs_apply'),
    path('piece-jointe/<uuid:attachment_id>/', views.attachment_download, name='attachment_download'),
    path('<uuid:item_id>/', views.item_detail, name='item_detail'),
    path('<uuid:item_id>/affecter/', views.item_assign, name='item_assign'),
    path('<uuid:item_id>/importance/', views.item_importance, name='item_importance'),
    path('<uuid:item_id>/extrait/', views.excerpt_create, name='excerpt_create'),
    path('<uuid:item_id>/archiver/', views.item_archive, name='item_archive'),
    path('<uuid:item_id>/envoyer/', views.email_send, name='email_send'),
    path('<uuid:item_id>/transferer/', views.email_forward, name='email_forward'),
    path('<uuid:item_id>/corbeille/', views.email_trash, name='email_trash'),
]
