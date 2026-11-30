import hashlib
import json

from django.conf import settings
from django.core.cache import cache

VERSION_KEY = 'knowledge:search:version'
KEY_PREFIX = 'knowledge:search:results:'


def current_version():
    try:
        version = cache.get(VERSION_KEY)
    except Exception:
        return 1
    if version is None:
        try:
            cache.add(VERSION_KEY, 1, timeout=None)
            version = cache.get(VERSION_KEY) or 1
        except Exception:
            return 1
    return version


def invalidate_search_cache():
    try:
        cache.incr(VERSION_KEY)
    except Exception:
        try:
            cache.set(VERSION_KEY, 2, timeout=None)
        except Exception:
            pass


def make_key(*, query, kind, workflow, tag, archived, page, per_page, **filters):
    payload = {
        'v': current_version(),
        'q': query,
        'kind': kind,
        'workflow': workflow,
        'tag': tag,
        'archived': archived,
        'page': page,
        'per_page': per_page,
        **filters,
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return f'{KEY_PREFIX}{digest}'


def get_cached_ids(key):
    try:
        return cache.get(key)
    except Exception:
        return None


def set_cached_ids(key, ids):
    try:
        cache.set(key, ids, timeout=settings.KNOWLEDGE_SEARCH_CACHE_TTL)
    except Exception:
        pass
