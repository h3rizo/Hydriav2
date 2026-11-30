"""Importance automatique des mails venant de personnes importantes (expéditeurs suivis).

Règles : on ne touche jamais une importance déjà choisie à la main (seuls les mails « non évalués »
sont remplis). Aucune de ces fonctions ne lève d'exception dans le chemin d'import.
"""
import logging
import re

from django.db.models import Count
from django.db.models.functions import Lower

from .classification import apply_classification, norm
from .models import ExpediteurImportant, KnowledgeItem
from .search_cache import invalidate_search_cache

logger = logging.getLogger(__name__)


def match_employe(email, display_name=''):
    """Rapproche une adresse d'un employé : d'abord par mail exact, sinon par nom (nom + surnom présents
    dans le nom d'affichage). Retourne l'employé s'il est unique, sinon None."""
    from apps.employees.models import Employe

    email = (email or '').strip().lower()
    if email:
        found = list(Employe.objects.filter(mail__iexact=email)[:2])
        if len(found) == 1:
            return found[0]
    text = norm(f"{display_name} {email.split('@')[0].replace('.', ' ')}")
    if not text:
        return None
    candidates = []
    for employe in Employe.objects.exclude(nom='').only('id', 'nom', 'surnom'):
        nom, surnom = norm(employe.nom), norm(employe.surnom or '')
        if len(nom) < 3 or len(surnom) < 3:
            continue
        if re.search(rf'\b{re.escape(nom)}\b', text) and re.search(rf'\b{re.escape(surnom)}\b', text):
            candidates.append(employe)
    return candidates[0] if len(candidates) == 1 else None


def sender_levels():
    """{adresse en minuscules: niveau d'importance} des expéditeurs actifs."""
    return dict(ExpediteurImportant.objects.filter(is_active=True).values_list('email', 'importance'))


def apply_sender_importance(item):
    """Donne au mail l'importance de son expéditeur important, s'il n'en a pas encore. Ne lève jamais."""
    try:
        email = (item.sender_email or '').strip().lower()
        if item.kind != KnowledgeItem.EMAIL or item.importance is not None or not email:
            return None
        level = sender_levels().get(email)
        if not level:
            return None
        KnowledgeItem.objects.filter(pk=item.pk, importance__isnull=True).update(importance=level)
        item.importance = level
        invalidate_search_cache()
        return level
    except Exception:
        logger.exception('[ERROR] Importance automatique du mail %s impossible', getattr(item, 'pk', None))
        return None


def post_create(item):
    """À appeler une fois par nouveau mail, après l'extraction des pièces jointes."""
    apply_classification(item)
    apply_sender_importance(item)


def apply_to_existing(sender=None, dry_run=False):
    """Remplit l'importance des mails existants non évalués. Retourne {adresse: nombre de mails}."""
    senders = ExpediteurImportant.objects.filter(is_active=True)
    if sender is not None:
        senders = senders.filter(pk=sender.pk)
    result = {}
    for expediteur in senders:
        queryset = KnowledgeItem.objects.filter(kind=KnowledgeItem.EMAIL, importance__isnull=True,
                                                sender_email__iexact=expediteur.email)
        result[expediteur.email] = queryset.count() if dry_run else queryset.update(importance=expediteur.importance)
    if not dry_run and any(result.values()):
        invalidate_search_cache()
    return result


def mail_counts(emails):
    """{adresse: nombre de mails non archivés} pour une liste d'adresses."""
    rows = (KnowledgeItem.objects.filter(is_archived=False).annotate(se=Lower('sender_email'))
            .filter(se__in=list(emails)).values_list('se').order_by().annotate(n=Count('id')))
    return {email: n for email, n in rows}
