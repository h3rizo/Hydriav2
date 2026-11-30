from email import policy
from email.parser import BytesParser
import secrets
from urllib.parse import urlencode

from django.contrib import messages
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.contrib.postgres.search import SearchQuery
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Case, Count, IntegerField, Q, When
from django.db.models.functions import Coalesce, Lower
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.text import slugify
from django.views.decorators.http import require_POST

from apps.employees.permissions import is_directeur_poste

from .gmail import SyncAlreadyRunning, configured, encrypt, exchange_code, imap_trash, oauth_authorize_url, profile, smtp_forward, smtp_send, sync
from .importance import apply_to_existing, mail_counts, match_employe
from .models import ExpediteurImportant, GmailConnection, KnowledgeAttachment, KnowledgeExcerpt, KnowledgeItem, KnowledgeTag
from .search import rebuild_excerpt, rebuild_item
from .tree import build_geo_tree, build_tag_tree
from .search_cache import get_cached_ids, make_key, set_cached_ids
from .search_cache import invalidate_search_cache


def _tags(raw):
    """Mots-clés depuis un texte « a, b, c ». Un mot-clé déjà connu (même écrit sans accent ou en minuscules)
    est repris tel quel : pas de doublon dû à une faute de frappe."""
    from .classification import norm

    known = {norm(tag.name): tag for tag in KnowledgeTag.objects.all()}
    result = []
    for value in [part.strip() for part in (raw or '').split(',') if part.strip()]:
        tag = known.get(norm(value))
        if tag is None:
            tag = KnowledgeTag.objects.create(name=value, color='#0f766e')
            known[norm(value)] = tag
        if tag not in result:
            result.append(tag)
    return result


# Du plus récent au plus ancien ; un mail sans date prend sa date d'import (sinon PostgreSQL le met en tête).
RECENT_FIRST = (Coalesce('source_date', 'created_at').desc(), '-created_at')


def directeur_required(view_func):
    @login_required
    def wrapped(request, *args, **kwargs):
        if not is_directeur_poste(request.user):
            messages.error(request, 'Cet espace est réservé au Directeur.')
            return redirect('core:home')
        return view_func(request, *args, **kwargs)
    return wrapped


def _parse_eml(uploaded):
    message = BytesParser(policy=policy.default).parse(uploaded)
    plain = ''
    html = ''
    if message.is_multipart():
        for part in message.walk():
            if part.get_content_disposition() == 'attachment':
                continue
            if part.get_content_type() == 'text/plain':
                plain += part.get_content()
            elif part.get_content_type() == 'text/html':
                html += part.get_content()
    else:
        plain = message.get_content() if message.get_content_type() == 'text/plain' else ''
    content = (plain or html or '').strip()
    sender = message.get('From', '')
    sender_email = message.get('Reply-To') or message.get('From', '')
    if '<' in sender_email and '>' in sender_email:
        sender_email = sender_email.split('<', 1)[1].split('>', 1)[0].strip()
    source_date = None
    if message.get('Date'):
        try:
            from email.utils import parsedate_to_datetime
            source_date = parsedate_to_datetime(message.get('Date'))
            if timezone.is_naive(source_date):
                source_date = timezone.make_aware(source_date)
        except (TypeError, ValueError, IndexError):
            pass
    return {
        'title': message.get('Subject') or 'Mail sans objet',
        'content': content,
        'sender_name': sender,
        'sender_email': sender_email[:254],
        'recipients': message.get('To', ''),
        'source_date': source_date,
        'source_ref': message.get('Message-ID', ''),
    }


@directeur_required
def workspace(request):
    query = request.GET.get('q', '').strip()
    kind = request.GET.get('kind', '').strip()
    direction = request.GET.get('direction', '').strip()
    with_attachments = request.GET.get('pj') == '1'
    workflow = request.GET.get('workflow', '').strip()
    tag = request.GET.get('tag', '').strip()
    show_archived = request.GET.get('archived') == '1'
    geo = {field: request.GET.get(field, '').strip() for field in ('region', 'commune', 'ouvrage')}
    # Importance : cases à cocher multiples. Sans choix explicite, les mails de moins de 3 étoiles sont masqués.
    valid_levels = {str(v) for v, _ in KnowledgeItem.IMPORTANCE_CHOICES} | {'none'}
    explicit_levels = [v for v in request.GET.getlist('importance') if v in valid_levels]
    importance_default = not explicit_levels
    importance_selected = set(explicit_levels) if explicit_levels else {'5', '4', '3', 'none'}
    vip = request.GET.get('vip') == '1'
    sender_filter = None
    if request.GET.get('exp'):
        try:
            sender_filter = ExpediteurImportant.objects.filter(pk=request.GET['exp']).first()
        except (ValueError, ValidationError):
            sender_filter = None
    items =KnowledgeItem.objects.select_related('correspondent', 'organisation', 'ouvrage', 'commune', 'region').prefetch_related('tags', 'excerpts', 'attachments').order_by(*RECENT_FIRST)
    if not show_archived:
        items = items.filter(is_archived=False)
    if kind:
        items = items.filter(kind=kind)
    if direction:
        items = items.filter(direction=direction)
    if with_attachments:
        items = items.filter(attachments__isnull=False).distinct()
    if workflow:
        items = items.filter(workflow=workflow)
    if tag:
        items = items.filter(tags__name__iexact=tag)
    if importance_selected != valid_levels:  # les 6 cases cochées = aucun filtre
        level_filter = Q(importance__in=[int(v) for v in importance_selected if v != 'none'])
        if 'none' in importance_selected:
            level_filter |= Q(importance__isnull=True)
        items = items.filter(level_filter)
    active_senders = list(ExpediteurImportant.objects.filter(is_active=True).select_related('employe'))
    if sender_filter:
        items = items.filter(sender_email__iexact=sender_filter.email)
    elif vip:
        items = items.annotate(sender_lower=Lower('sender_email')).filter(sender_lower__in=[s.email for s in active_senders])
    for field, value in geo.items():
        if value:
            try:
                items = items.filter(**{f'{field}_id': value})
            except (ValueError, ValidationError):
                geo[field] = ''
    if query:
        search_query = SearchQuery(query, config='french', search_type='websearch')
        search_filters = items.filter(
            Q(search_vector=search_query) |
            Q(excerpts__search_vector=search_query) |
            Q(tags__name__icontains=query)
        ).distinct().order_by(*RECENT_FIRST)
        cache_key = make_key(tri='recent', query=query, kind=kind, direction=direction, pj=with_attachments, workflow=workflow, tag=tag, archived=show_archived, page=0, per_page=0, importance=sorted(importance_selected), vip=vip, exp=str(sender_filter.pk) if sender_filter else '', **geo)
        cached_ids = get_cached_ids(cache_key)
        if cached_ids is None:
            cached_ids = list(search_filters.values_list('pk', flat=True)[:5000])
            if len(cached_ids) <= 5000:
                set_cached_ids(cache_key, cached_ids)
        if cached_ids:
            rank_order = Case(
                *[When(pk=pk, then=position) for position, pk in enumerate(cached_ids)],
                output_field=IntegerField(),
            )
            items = items.filter(pk__in=cached_ids).order_by(rank_order)
        else:
            items = items.filter(pk__in=[])
    paginator = Paginator(items, 24)
    page_obj = paginator.get_page(request.GET.get('page'))
    stats = KnowledgeItem.objects.aggregate(
        total=Count('id'), emails=Count('id', filter=Q(kind='email')),
        documents=Count('id', filter=Q(kind='document')), notes=Count('id', filter=Q(kind='note')),
        recus=Count('id', filter=Q(kind='email', direction='recu')),
        envoyes=Count('id', filter=Q(kind='email', direction='envoye')),
        brouillons=Count('id', filter=Q(kind='email', direction='brouillon')),
    )
    tag_rows = (KnowledgeTag.objects.annotate(n=Count('items', filter=Q(items__is_archived=False)))
                .values_list('name', 'n'))
    geo_rows = (KnowledgeItem.objects.filter(is_archived=False)
                .filter(Q(region__isnull=False) | Q(commune__isnull=False) | Q(ouvrage__isnull=False))
                .values_list('region_id', 'region__nom_region', 'commune_id', 'commune__nom_commune',
                             'ouvrage_id', 'ouvrage__nom_ouvrage')
                .annotate(n=Count('id')).order_by())
    stats['masques'] = KnowledgeItem.objects.filter(is_archived=False, importance__lte=2).count()
    counts = mail_counts([s.email for s in active_senders])
    sender_chips = [{'sender': s, 'count': counts.get(s.email, 0),
                     'name': (s.employe.surnom if s.employe_id and s.employe.surnom else s.label or s.email)}
                    for s in active_senders]
    sender_chips.sort(key=lambda chip: chip['name'].lower())
    stats['excerpts'] = KnowledgeExcerpt.objects.count()
    stats['attachments'] = KnowledgeAttachment.objects.count()
    context = {
        'page_obj': page_obj, 'items': page_obj.object_list, 'query': query,
        'kind': kind, 'direction': direction, 'with_attachments': with_attachments, 'workflow': workflow, 'tag': tag, 'show_archived': show_archived,
        'stats': stats, 'tags': KnowledgeTag.objects.order_by('name'),
        'tag_tree': build_tag_tree(tag_rows, tag),
        'tag_tree_all': build_tag_tree(tag_rows, keep_empty=True),
        'geo_tree': build_geo_tree(geo_rows, geo['region'], geo['commune'], geo['ouvrage']),
        'geo': geo, 'active_geo': any(geo.values()),
        'importance_selected': importance_selected, 'importance_default': importance_default,
        'importance_choices': KnowledgeItem.IMPORTANCE_CHOICES,
        'sender_chips': sender_chips, 'vip': vip, 'sender_filter': sender_filter,
        'vip_total': sum(chip['count'] for chip in sender_chips),
        'workflow_choices': KnowledgeItem.WORKFLOW_CHOICES,
        'gmail_connections': GmailConnection.objects.filter(user=request.user).order_by('email'),
        'gmail_oauth_configured': configured(),
        'gmail_imap_configured': bool(settings.GMAIL_IMAP_USER and settings.GMAIL_IMAP_APP_PASSWORD),
        'pagination_query': urlencode([(key, value) for key, value in {
            'q': query, 'kind': kind, 'direction': direction, 'pj': '1' if with_attachments else '', 'workflow': workflow, 'tag': tag,
            'archived': '1' if show_archived else '', 'vip': '1' if vip else '',
            'exp': str(sender_filter.pk) if sender_filter else '', **geo,
        }.items() if value] + [('importance', v) for v in explicit_levels]),
        'show_all_levels_query': urlencode([('importance', v) for v in ('5', '4', '3', '2', '1', 'none')]),
    }
    return render(request, 'knowledge/workspace.html', context)


@directeur_required
def gmail_oauth_start(request):
    if not configured():
        messages.error(request, 'OAuth Gmail n’est pas configuré sur ce serveur. Ajoutez GMAIL_OAUTH_CLIENT_ID et GMAIL_OAUTH_CLIENT_SECRET.')
        return redirect('knowledge:workspace')
    state = secrets.token_urlsafe(32)
    request.session['knowledge_gmail_oauth_state'] = state
    request.session.modified = True
    return redirect(oauth_authorize_url(state))


@directeur_required
def gmail_imap_connect(request):
    if not settings.GMAIL_IMAP_USER or not settings.GMAIL_IMAP_APP_PASSWORD:
        messages.error(request, 'Les identifiants IMAP Gmail ne sont pas configurés.')
        return redirect('knowledge:workspace')
    connection, _ = GmailConnection.objects.update_or_create(
        user=request.user,
        email=settings.GMAIL_IMAP_USER,
        defaults={
            'auth_mode': 'imap',
            'imap_password_encrypted': encrypt(settings.GMAIL_IMAP_APP_PASSWORD),
            'last_error': '',
        },
    )
    messages.success(request, f'Compte Gmail {connection.email} connecté par IMAP sécurisé.')
    return redirect('knowledge:workspace')


@directeur_required
def gmail_oauth_callback(request):
    expected_state = request.session.pop('knowledge_gmail_oauth_state', '')
    if not expected_state or not secrets.compare_digest(expected_state, request.GET.get('state', '')):
        messages.error(request, 'La validation OAuth Gmail a échoué. Relancez la connexion.')
        return redirect('knowledge:workspace')
    if request.GET.get('error'):
        messages.error(request, f"Google a refusé l’accès Gmail : {request.GET.get('error')}.")
        return redirect('knowledge:workspace')
    try:
        token_data = exchange_code(request.GET.get('code', ''))
        access_token = token_data['access_token']
        account = profile(access_token).get('emailAddress', '')
        connection, _ = GmailConnection.objects.get_or_create(user=request.user, email=account)
        refresh_token = token_data.get('refresh_token') or decrypt_existing(connection)
        if not refresh_token:
            raise RuntimeError('Google n’a pas fourni de jeton de rafraîchissement. Relancez avec le consentement Gmail.')
        connection.email = account or connection.email
        connection.access_token = encrypt(access_token)
        connection.refresh_token_encrypted = encrypt(refresh_token)
        connection.token_expires_at = timezone.now() + timezone.timedelta(seconds=int(token_data.get('expires_in', 3600)) - 60)
        connection.last_error = ''
        connection.save()
        messages.success(request, f'Gmail connecté : {connection.email}. Vous pouvez lancer la première synchronisation.')
    except Exception as exc:
        messages.error(request, f'Connexion Gmail impossible : {exc}')
    return redirect('knowledge:workspace')


def decrypt_existing(connection):
    from .gmail import decrypt
    return decrypt(connection.refresh_token_encrypted)


@directeur_required
@require_POST
def gmail_sync(request, connection_id):
    connection = get_object_or_404(GmailConnection, user=request.user, id=connection_id)
    try:
        # Petit lot pour rester sous le délai du serveur web ; le rattrapage complet passe par la commande.
        imported = sync(connection, request.user, limit=40)
        if imported:
            invalidate_search_cache()
        messages.success(request, f'Synchronisation : {imported} mail(s) traité(s) (reçus, envoyés, brouillons, pièces jointes), sans doublon. Relancez pour continuer.')
    except SyncAlreadyRunning as exc:
        messages.info(request, str(exc))
    except Exception as exc:
        connection.last_error = str(exc)
        connection.save(update_fields=['last_error', 'updated_at'])
        messages.error(request, f'Synchronisation Gmail impossible : {exc}')
    return redirect('knowledge:workspace')


@directeur_required
@require_POST
def gmail_disconnect(request, connection_id):
    connection = get_object_or_404(GmailConnection, user=request.user, id=connection_id)
    account = connection.email
    connection.delete()
    messages.success(request, f'Compte Gmail {account} déconnecté. Les mails déjà archivés sont conservés.')
    return redirect('knowledge:workspace')


@directeur_required
def note_create(request):
    if request.method == 'POST':
        title = (request.POST.get('title') or '').strip() or 'Note sans titre'
        item = KnowledgeItem.objects.create(
            kind=KnowledgeItem.NOTE, title=title, content=request.POST.get('content', '').strip(),
            workflow=request.POST.get('workflow', '').strip(), created_by=request.user,
            source_date=timezone.now(), source_ref='note-hydria',
        )
        rebuild_item(item.id)
        invalidate_search_cache()
        item.tags.set(_tags(request.POST.get('tags')))
        messages.success(request, 'Note ajoutée à la mémoire Hydria.')
        return redirect('knowledge:item_detail', item_id=item.id)
    return render(request, 'knowledge/note_form.html', {'workflow_choices': KnowledgeItem.WORKFLOW_CHOICES})


@directeur_required
def email_import(request):
    if request.method == 'POST':
        uploaded = request.FILES.get('eml_file')
        if not uploaded or not uploaded.name.lower().endswith(('.eml', '.msg')):
            messages.error(request, 'Sélectionnez un fichier .eml exporté depuis votre messagerie.')
            return redirect('knowledge:workspace')
        try:
            data = _parse_eml(uploaded)
            if data['source_ref']:
                existing = KnowledgeItem.objects.filter(kind=KnowledgeItem.EMAIL, source_ref=data['source_ref']).first()
                if existing:
                    messages.info(request, f'Ce mail est déjà dans la mémoire : « {existing.title} ». Aucun doublon créé.')
                    return redirect('knowledge:item_detail', item_id=existing.id)
            item = KnowledgeItem.objects.create(kind=KnowledgeItem.EMAIL, direction=KnowledgeItem.RECU, created_by=request.user, original_file=uploaded, **data)
            from .attachments import store_message_attachments
            uploaded.seek(0)
            store_message_attachments(item, BytesParser(policy=policy.default).parse(uploaded))
            rebuild_item(item.id)
            invalidate_search_cache()
            item.tags.set(_tags(', '.join(request.POST.getlist('tag')) or request.POST.get('tags')))
            # Classement automatique (sans effet si des mots-clés ont été saisis) ; n'échoue jamais.
            from .importance import post_create
            post_create(item)
            messages.success(request, f'« {item.title} » a été archivé et devient recherchable.')
            return redirect('knowledge:item_detail', item_id=item.id)
        except Exception as exc:
            messages.error(request, f'Import impossible : {exc}')
    return redirect('knowledge:workspace')


@directeur_required
def item_detail(request, item_id):
    item = get_object_or_404(KnowledgeItem.objects.prefetch_related('tags', 'excerpts__tags', 'attachments'), id=item_id)
    from .assignment import assignment_options, item_assignment_values
    return render(request, 'knowledge/item_detail.html', {
        'item': item,
        'workflow_choices': KnowledgeItem.WORKFLOW_CHOICES,
        'assign_options': assignment_options(),
        'item_assign_values': item_assignment_values(item),
    })


@directeur_required
@require_POST
def item_assign(request, item_id):
    item = get_object_or_404(KnowledgeItem, id=item_id)
    from apps.employees.models import Employe
    from apps.geography.models import Commune, Region
    from apps.organization.models import Organisation, Ouvrage

    def selected(model, field):
        value = request.POST.get(field, '').strip()
        return model.objects.filter(pk=value).first() if value else None

    item.correspondent = selected(Employe, 'correspondent')
    item.organisation = selected(Organisation, 'organisation')
    item.ouvrage = selected(Ouvrage, 'ouvrage')
    item.commune = selected(Commune, 'commune')
    item.region = selected(Region, 'region')
    item.workflow = request.POST.get('workflow', '').strip()
    item.save(update_fields=['correspondent', 'organisation', 'ouvrage', 'commune', 'region', 'workflow', 'updated_at'])
    item.tags.set(_tags(request.POST.get('tags')))
    rebuild_item(item.id)
    invalidate_search_cache()
    messages.success(request, 'Mail affecté aux références Hydria sélectionnées.')
    return redirect('knowledge:item_detail', item_id=item.id)


@directeur_required
@require_POST
def item_importance(request, item_id):
    """Change l'importance d'un mail (1 à 5 étoiles ; valeur vide = effacer). Répond toujours en JSON."""
    item = get_object_or_404(KnowledgeItem, id=item_id)
    raw = request.POST.get('importance', '').strip()
    valid = {value for value, _ in KnowledgeItem.IMPORTANCE_CHOICES}
    if raw == '':
        value = None
    else:
        try:
            value = int(raw)
        except ValueError:
            value = -1
        if value not in valid:
            return JsonResponse({'error': 'Importance invalide (1 à 5).'}, status=400)
    item.importance = value
    item.save(update_fields=['importance', 'updated_at'])
    invalidate_search_cache()
    return JsonResponse({'importance': value, 'label': item.get_importance_display() if value else ''})


def _clean_level(raw, default=5):
    valid = {value for value, _ in KnowledgeItem.IMPORTANCE_CHOICES}
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return default
    return value if value in valid else default


@directeur_required
def importances(request):
    """Gestion des personnes importantes : niveau automatique de leurs mails, lien avec les employés."""
    from apps.employees.models import Employe

    senders = list(ExpediteurImportant.objects.select_related('employe'))
    counts = mail_counts([s.email for s in senders])
    pending = dict(KnowledgeItem.objects.filter(kind=KnowledgeItem.EMAIL, importance__isnull=True)
                   .annotate(se=Lower('sender_email')).filter(se__in=[s.email for s in senders])
                   .values_list('se').order_by().annotate(n=Count('id')))
    rows = [{'sender': s, 'mails': counts.get(s.email, 0), 'pending': pending.get(s.email, 0)} for s in senders]
    levels = dict(KnowledgeItem.objects.filter(is_archived=False).values_list('importance').order_by()
                  .annotate(n=Count('id')))
    summary = [{'value': value, 'label': label, 'count': levels.get(value, 0)} for value, label in KnowledgeItem.IMPORTANCE_CHOICES]
    summary.append({'value': 'none', 'label': 'Non évalué', 'count': levels.get(None, 0)})
    return render(request, 'knowledge/importances.html', {
        'rows': rows, 'summary': summary, 'choices': KnowledgeItem.IMPORTANCE_CHOICES,
        'employes': Employe.objects.order_by('nom').only('id', 'nom', 'surnom'),
        'total_pending': sum(r['pending'] for r in rows if r['sender'].is_active),
    })


@directeur_required
@require_POST
def expediteur_save(request, sender_id=None):
    """Crée ou modifie une personne importante. À la création, l'employé est rapproché automatiquement."""
    email = request.POST.get('email', '').strip().lower()
    if sender_id:
        sender = get_object_or_404(ExpediteurImportant, id=sender_id)
        email = email or sender.email
    else:
        sender = ExpediteurImportant()
    if '@' not in email:
        messages.error(request, 'Adresse e-mail invalide.')
        return redirect('knowledge:importances')
    if ExpediteurImportant.objects.filter(email=email).exclude(pk=sender.pk).exists():
        messages.error(request, f'{email} est déjà dans la liste.')
        return redirect('knowledge:importances')
    sender.email = email
    sender.label = request.POST.get('label', sender.label).strip()[:255]
    sender.importance = _clean_level(request.POST.get('importance'), sender.importance or 5)
    if sender_id:
        sender.is_active = request.POST.get('is_active') == 'on'
    employe_id = request.POST.get('employe', '').strip()
    if sender_id and 'employe' in request.POST:
        from apps.employees.models import Employe
        try:
            sender.employe = Employe.objects.filter(pk=employe_id).first() if employe_id else None
        except (ValueError, ValidationError):
            sender.employe = None
    elif not sender_id:
        last_name = (KnowledgeItem.objects.filter(sender_email__iexact=email).exclude(sender_name='')
                     .order_by('-source_date').values_list('sender_name', flat=True).first() or '')
        sender.label = sender.label or last_name
        sender.employe = match_employe(email, sender.label)
    sender.save()
    messages.success(request, f'« {sender} » enregistré.' + ('' if sender.employe_id or sender_id else ' Aucun employé correspondant trouvé.'))
    return redirect('knowledge:importances')


@directeur_required
@require_POST
def expediteur_delete(request, sender_id):
    sender = get_object_or_404(ExpediteurImportant, id=sender_id)
    sender.delete()  # les importances déjà posées sur les mails restent
    messages.success(request, f'« {sender} » retiré de la liste. Les étoiles déjà posées sur ses mails sont conservées.')
    return redirect('knowledge:importances')


@directeur_required
@require_POST
def expediteurs_apply(request):
    """Applique le niveau des personnes importantes aux mails existants encore non évalués."""
    sender = None
    if request.POST.get('sender'):
        sender = get_object_or_404(ExpediteurImportant, id=request.POST['sender'])
    result = apply_to_existing(sender)
    total = sum(result.values())
    messages.success(request, f'{total} mail{"s" if total > 1 else ""} marqué{"s" if total > 1 else ""} (seuls les mails non évalués sont modifiés).')
    return redirect('knowledge:importances')


@directeur_required
@require_POST
def excerpt_create(request, item_id):
    item = get_object_or_404(KnowledgeItem, id=item_id)
    excerpt = KnowledgeExcerpt.objects.create(
        item=item, label=request.POST.get('label', '').strip(), text=request.POST.get('text', '').strip(),
        topic=request.POST.get('topic', '').strip(), workflow=request.POST.get('workflow', '').strip(),
        created_by=request.user,
    )
    rebuild_excerpt(excerpt.id)
    invalidate_search_cache()
    excerpt.tags.set(_tags(request.POST.get('tags')))
    messages.success(request, 'Extrait classé avec son origine.')
    return redirect('knowledge:item_detail', item_id=item.id)


@directeur_required
@require_POST
def item_archive(request, item_id):
    item = get_object_or_404(KnowledgeItem, id=item_id)
    item.is_archived = not item.is_archived
    item.save(update_fields=['is_archived', 'updated_at'])
    return redirect(request.POST.get('next') or 'knowledge:workspace')


def _gmail_connection_for_item(request, item):
    if item.kind != KnowledgeItem.EMAIL or not item.gmail_account:
        raise RuntimeError('Ce document n’est pas un mail Gmail synchronisé.')
    connection = GmailConnection.objects.filter(user=request.user, email=item.gmail_account).first()
    if not connection:
        raise RuntimeError('Le compte Gmail d’origine n’est plus connecté.')
    return connection


@directeur_required
@require_POST
def email_send(request, item_id):
    item = get_object_or_404(KnowledgeItem, id=item_id)
    try:
        connection = _gmail_connection_for_item(request, item)
        recipient = (request.POST.get('recipient') or '').strip()
        subject = (request.POST.get('subject') or item.title).strip()
        content = request.POST.get('content', '').strip()
        if not recipient or not content:
            raise RuntimeError('Destinataire et message sont obligatoires.')
        smtp_send(connection, recipient, subject, content)
        messages.success(request, f'Mail envoyé depuis {connection.email}.')
    except Exception as exc:
        messages.error(request, f'Envoi impossible : {exc}')
    return redirect('knowledge:item_detail', item_id=item.id)


@directeur_required
@require_POST
def email_forward(request, item_id):
    item = get_object_or_404(KnowledgeItem, id=item_id)
    try:
        connection = _gmail_connection_for_item(request, item)
        recipient = (request.POST.get('recipient') or '').strip()
        if not recipient:
            raise RuntimeError('Le destinataire du transfert est obligatoire.')
        smtp_forward(connection, item, recipient, request.POST.get('note', ''))
        messages.success(request, f'Mail transféré depuis {connection.email}.')
    except Exception as exc:
        messages.error(request, f'Transfert impossible : {exc}')
    return redirect('knowledge:item_detail', item_id=item.id)


@directeur_required
@require_POST
def email_trash(request, item_id):
    item = get_object_or_404(KnowledgeItem, id=item_id)
    try:
        connection = _gmail_connection_for_item(request, item)
        if connection.auth_mode != 'imap':
            raise RuntimeError('La corbeille est disponible pour les comptes IMAP.')
        imap_trash(connection, item)
        item.is_archived = True
        item.save(update_fields=['is_archived', 'updated_at'])
        messages.success(request, 'Le mail a été déplacé vers la corbeille Gmail. Il reste conservé dans Mémoire Hydria.')
    except Exception as exc:
        messages.error(request, f'Suppression impossible : {exc}')
    return redirect('knowledge:item_detail', item_id=item.id)


@directeur_required
def attachment_download(request, attachment_id):
    attachment = get_object_or_404(KnowledgeAttachment, id=attachment_id)
    if not attachment.file:
        raise Http404('Fichier non stocké.')
    inline = request.GET.get('voir') == '1' and attachment.extension in ('pdf', 'png', 'jpg', 'jpeg', 'gif', 'txt')
    return FileResponse(attachment.file.open('rb'), as_attachment=not inline, filename=attachment.filename,
                        content_type=attachment.content_type or None)
