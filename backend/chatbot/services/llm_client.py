"""
Client LLM de l'assistant Hydria.

Le fournisseur se choisit dans .env (HYDRIA_BOT_PROVIDER) :
  - gemini    : API Gemini de Google (palier gratuit possible, GEMINI_API_KEY)
  - anthropic : API Claude (ANTHROPIC_API_KEY, deja presente dans settings)
  - none      : pas de LLM, l'ancien assistant a mots-cles repond seul

Chaque client expose la meme methode :
    run(system_prompt, history, user_message, tools, executor) -> LLMResult

`tools` est une liste de dicts {name, description, parameters (JSON Schema)}.
`executor(name, args)` execute l'outil cote serveur et renvoie un dict
serialisable en JSON. La boucle s'arrete quand le modele repond en texte,
ou apres HYDRIA_BOT_MAX_STEPS appels d'outils.

Pas de SDK Google : simple appel HTTP avec `requests` (deja installe).
"""
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

import requests
from django.conf import settings

logger = logging.getLogger(__name__)

GEMINI_ENDPOINT = 'https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent'


class LLMError(Exception):
    """Erreur du fournisseur LLM (cle absente, quota depasse, reseau...)."""

    def __init__(self, message, quota=False):
        super().__init__(message)
        self.quota = quota


@dataclass
class LLMResult:
    text: str
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)
    steps: int = 0


Executor = Callable[[str, Dict[str, Any]], Dict[str, Any]]


def _max_steps():
    return int(getattr(settings, 'HYDRIA_BOT_MAX_STEPS', 6) or 6)


def _timeout():
    return int(getattr(settings, 'HYDRIA_BOT_TIMEOUT', 40) or 40)


def _to_json_safe(value):
    """Convertit Decimal, UUID, dates... pour l'envoi au modele."""
    return json.loads(json.dumps(value, default=str))


# =============================================================================
# Gemini
# =============================================================================

class GeminiClient:
    provider = 'gemini'

    def __init__(self, api_key=None, model=None, session=None):
        self.api_key = api_key or getattr(settings, 'GEMINI_API_KEY', '')
        self.model = model or getattr(settings, 'GEMINI_MODEL', 'gemini-flash-latest')
        self.http = session or requests
        if not self.api_key:
            raise LLMError("GEMINI_API_KEY absente du fichier .env")

    @staticmethod
    def _schema(parameters):
        """Gemini accepte un sous-ensemble d'OpenAPI : on retire ce qu'il refuse."""
        if isinstance(parameters, dict):
            return {
                k: GeminiClient._schema(v)
                for k, v in parameters.items()
                if k not in ('additionalProperties', '$schema', 'default')
            }
        if isinstance(parameters, list):
            return [GeminiClient._schema(v) for v in parameters]
        return parameters

    def _modeles(self):
        """Modele principal puis modeles de secours (GEMINI_FALLBACK_MODELS)."""
        secours = getattr(settings, 'GEMINI_FALLBACK_MODELS', ['gemini-flash-lite-latest'])
        return [self.model] + [m for m in secours if m and m != self.model]

    def _call(self, body):
        """
        Appelle Gemini. Si le modele est surcharge (503/500) : 2 nouvelles tentatives
        rapprochees, puis bascule sur le modele de secours suivant.
        """
        derniere_erreur = None
        for modele in self._modeles():
            for tentative in range(3):
                if tentative:
                    time.sleep(tentative * 1.5)
                try:
                    resp = self.http.post(
                        GEMINI_ENDPOINT.format(model=modele),
                        headers={'x-goog-api-key': self.api_key, 'Content-Type': 'application/json'},
                        data=json.dumps(body),
                        timeout=_timeout(),
                    )
                except requests.RequestException as exc:
                    raise LLMError(f"Gemini injoignable : {exc}") from exc
                if resp.status_code in (500, 503):
                    derniere_erreur = f"{modele} surcharge ({resp.status_code})"
                    continue
                if resp.status_code == 429:
                    # Quota de ce modele epuise : essayer le modele de secours
                    derniere_erreur = f"quota {modele}"
                    break
                if resp.status_code == 404:
                    derniere_erreur = f"modele inconnu : {modele}"
                    break
                if resp.status_code >= 400:
                    raise LLMError(f"Erreur Gemini {resp.status_code} : {resp.text[:300]}")
                self.model = modele  # garder le modele qui repond pour la suite de la conversation
                return resp.json()
        raise LLMError(
            f"Gemini indisponible pour le moment ({derniere_erreur}). Reessayez dans quelques minutes.",
            quota=True,
        )

    def run(self, system_prompt, history, user_message, tools, executor: Executor) -> LLMResult:
        contents = []
        for msg in history:
            role = 'model' if msg['role'] == 'assistant' else 'user'
            if msg.get('content'):
                contents.append({'role': role, 'parts': [{'text': msg['content']}]})
        contents.append({'role': 'user', 'parts': [{'text': user_message}]})

        body_base = {
            'systemInstruction': {'parts': [{'text': system_prompt}]},
            'tools': [{'functionDeclarations': [
                {'name': t['name'], 'description': t['description'], 'parameters': self._schema(t['parameters'])}
                for t in tools
            ]}],
            'generationConfig': {'temperature': 0.2},
        }

        calls_log = []
        for step in range(_max_steps() + 1):
            data = self._call({**body_base, 'contents': contents})
            candidates = data.get('candidates') or []
            if not candidates:
                raise LLMError(f"Reponse Gemini vide : {json.dumps(data)[:300]}")
            content = candidates[0].get('content') or {}
            parts = content.get('parts') or []
            function_calls = [p['functionCall'] for p in parts if 'functionCall' in p]

            if not function_calls or step == _max_steps():
                text = ''.join(p.get('text', '') for p in parts if not p.get('thought')).strip()
                return LLMResult(text=text, tool_calls=calls_log, steps=step)

            # On renvoie le contenu du modele tel quel (il porte les signatures de pensee)
            contents.append({'role': 'model', 'parts': parts})
            responses = []
            for fc in function_calls:
                name, args = fc.get('name'), fc.get('args') or {}
                result = executor(name, args)
                calls_log.append({'name': name, 'args': args, 'result': result})
                responses.append({'functionResponse': {'name': name, 'response': {'result': _to_json_safe(result)}}})
            contents.append({'role': 'user', 'parts': responses})

        return LLMResult(text='', tool_calls=calls_log, steps=_max_steps())


# =============================================================================
# Anthropic (Claude) - pour passer plus tard a l'API payante sans toucher au reste
# =============================================================================

class AnthropicClient:
    provider = 'anthropic'

    def __init__(self, api_key=None, model=None):
        self.api_key = api_key or getattr(settings, 'ANTHROPIC_API_KEY', '')
        self.model = model or getattr(settings, 'HYDRIA_BOT_ANTHROPIC_MODEL', 'claude-haiku-5-5')
        if not self.api_key:
            raise LLMError("ANTHROPIC_API_KEY absente du fichier .env")
        import anthropic  # deja dans requirements.txt
        self.client = anthropic.Anthropic(api_key=self.api_key, timeout=_timeout())

    def run(self, system_prompt, history, user_message, tools, executor: Executor) -> LLMResult:
        import anthropic

        messages = [
            {'role': m['role'], 'content': m['content']}
            for m in history if m.get('content') and m['role'] in ('user', 'assistant')
        ]
        messages.append({'role': 'user', 'content': user_message})
        api_tools = [{'name': t['name'], 'description': t['description'], 'input_schema': t['parameters']} for t in tools]

        calls_log = []
        for step in range(_max_steps() + 1):
            try:
                resp = self.client.messages.create(
                    model=self.model, max_tokens=2000, system=system_prompt,
                    messages=messages, tools=api_tools,
                )
            except anthropic.RateLimitError as exc:
                raise LLMError("Limite de debit de l'API Claude atteinte.", quota=True) from exc
            except anthropic.APIError as exc:
                raise LLMError(f"Erreur API Claude : {exc}") from exc

            tool_uses = [b for b in resp.content if b.type == 'tool_use']
            if not tool_uses or step == _max_steps():
                text = ''.join(b.text for b in resp.content if b.type == 'text').strip()
                return LLMResult(text=text, tool_calls=calls_log, steps=step)

            messages.append({'role': 'assistant', 'content': [b.model_dump() for b in resp.content]})
            results = []
            for tu in tool_uses:
                result = executor(tu.name, tu.input or {})
                calls_log.append({'name': tu.name, 'args': tu.input, 'result': result})
                results.append({'type': 'tool_result', 'tool_use_id': tu.id,
                                'content': json.dumps(_to_json_safe(result), ensure_ascii=False)})
            messages.append({'role': 'user', 'content': results})

        return LLMResult(text='', tool_calls=calls_log, steps=_max_steps())


def get_llm_client() -> Optional[object]:
    """Renvoie le client configure, ou None si HYDRIA_BOT_PROVIDER=none."""
    provider = (getattr(settings, 'HYDRIA_BOT_PROVIDER', 'none') or 'none').strip().lower()
    if provider == 'gemini':
        return GeminiClient()
    if provider == 'anthropic':
        return AnthropicClient()
    return None
