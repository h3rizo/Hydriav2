"""Provenance des fichiers listés dans la Gestion des fichiers.

Une pièce jointe de la Mémoire Hydria (media/knowledge/pj/...) est rattachée à son ou ses mails :
ses affectations sont celles de ces mails, et les modifier ici modifie les mails.
Les autres fichiers indiquent seulement d'où ils viennent (dossier du VPS ou ajout manuel).
"""
from django.urls import reverse

KNOWLEDGE_PREFIX = 'knowledge/'

# Dossier de premier niveau sous media/ -> provenance lisible.
FOLDER_ORIGINS = {
    'knowledge': 'Mémoire Hydria (mail)',
    'photos': 'Photos terrain',
    'diamex_scans': 'Scans DiameX',
    'documents_rh': 'Documents RH',
    'designations': 'Désignations (stock)',
    'stocks': 'Stock',
    'evaluations': 'Évaluations',
    'extracted_documents': 'Documents extraits',
    'factures_cnaps_fmfp': 'Factures CNaPS / FMFP',
    'factures_iri': 'Factures IRI',
    'factures_irsa': 'Factures IRSA',
    'logos': 'Logos',
    'messages': 'Messagerie interne',
    'ouvrages': 'Ouvrages',
    'partner_report_archives': 'Rapports partenaires',
    'recrutement': 'Recrutement',
    'reunions': 'Réunions',
    'signatures': 'Signatures',
    'temp_exports': 'Exports temporaires',
    'vehicules': 'Véhicules',
    'media': 'Racine media',
}

ASSIGNMENT_FIELDS = (
    ('region', 'Région', 'fa-map'),
    ('commune', 'Commune', 'fa-map-marker-alt'),
    ('ouvrage', 'Ouvrage', 'fa-tint'),
    ('organisation', 'Organisme', 'fa-building'),
    ('correspondent', 'Correspondant', 'fa-user'),
)


def is_knowledge_path(relative_path):
    return relative_path.startswith(KNOWLEDGE_PREFIX)


def _employe_label(employe):
    if employe is None:
        return ''
    return employe.surnom or employe.nom or ''


def _assignment_label(field, value):
    if value is None:
        return ''
    if field == 'correspondent':
        return _employe_label(value)
    for attr in ('nom_region', 'nom_commune', 'nom_ouvrage', 'nom_organisation'):
        if hasattr(value, attr):
            return getattr(value, attr) or str(value)
    return str(value)


def assignments_of(items):
    """Union des affectations des mails, sans doublon, dans l'ordre géographique puis tiers."""
    result = []
    seen = set()
    for field, label, icon in ASSIGNMENT_FIELDS:
        for item in items:
            value = getattr(item, field)
            if value is None or (field, value.pk) in seen:
                continue
            seen.add((field, value.pk))
            result.append({'field': field, 'kind': label, 'icon': icon, 'label': _assignment_label(field, value)})
    return result


def annotate_origins(files, can_see_mail):
    """Ajoute à chaque fichier de la page : origin_label, origin_mails, assignments, assign_ids."""
    from apps.knowledge.models import KnowledgeAttachment

    knowledge_paths = [f.relative_path for f in files if getattr(f, 'is_local', False) and is_knowledge_path(f.relative_path)]
    by_path = {}
    if knowledge_paths and can_see_mail:
        attachments = (KnowledgeAttachment.objects.filter(file__in=knowledge_paths)
                       .select_related('item__region', 'item__commune', 'item__ouvrage',
                                       'item__organisation', 'item__correspondent')
                       .prefetch_related('item__tags')
                       .order_by('item__source_date'))
        for attachment in attachments:
            by_path.setdefault(attachment.file.name, []).append(attachment)

    for f in files:
        f.origin_mails = []
        f.assignments = []
        f.assign_ids = {}
        if not getattr(f, 'is_local', False):
            who = getattr(f.uploaded_by, 'username', '') or str(f.uploaded_by or '')
            f.origin_label = 'Ajout manuel%s' % (' par %s' % who if who else '')
            continue
        f.origin_label = FOLDER_ORIGINS.get(f.folder, 'Dossier VPS : %s' % f.folder)
        if not is_knowledge_path(f.relative_path):
            continue
        attachments = by_path.get(f.relative_path, [])
        items = []
        for attachment in attachments:
            if attachment.item.pk not in {i.pk for i in items}:
                items.append(attachment.item)
        if not items:
            f.origin_label = 'Mémoire Hydria (mail introuvable)'
            continue
        # Téléchargement via la vue protégée de la Mémoire plutôt que /media/ en direct.
        f.local_url = reverse('knowledge:attachment_download', args=[attachments[0].pk])
        f.origin_mails = [{
            'title': item.title or '(sans objet)',
            'sender': item.sender_name or item.sender_email,
            'date': item.source_date or item.created_at,
            'direction': item.direction,
            'url': reverse('knowledge:item_detail', args=[item.pk]),
        } for item in items]
        f.assignments = assignments_of(items)
        # Valeurs pré-remplies du formulaire : celles du premier mail qui en a une.
        for field, _label, _icon in ASSIGNMENT_FIELDS:
            f.assign_ids[field] = str(next((getattr(i, field + '_id') for i in items if getattr(i, field + '_id')), ''))
        f.assign_ids['workflow'] = next((i.workflow for i in items if i.workflow), '')
        tag_names = []
        for i in items:
            tag_names += [t.name for t in i.tags.all() if t.name not in tag_names]
        f.assign_ids['tags'] = ', '.join(tag_names)
    return files
