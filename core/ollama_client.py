"""core/ollama_client.py — минимальный клиент локального Ollama.

Только loopback-адреса (127.0.0.1 / localhost): слой объяснений
не должен отправлять данные диска во внешние сервисы.
Зависимостей нет — urllib из stdlib.
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.parse
import urllib.request

from core.i18n import _

logger = logging.getLogger(__name__)

DEFAULT_ENDPOINT = "http://127.0.0.1:11434"
DEFAULT_TIMEOUT_S = 45
_CONNECT_TIMEOUT_S = 3

# Рекомендуемые лёгкие модели — подсказка в настройках, если у
# пользователя не установлено ни одной.
RECOMMENDED_MODELS = ("qwen2.5:3b", "llama3.2:3b", "gemma3:4b")


class OllamaError(Exception):
    """Ollama недоступна, ответила ошибкой или вернула битый JSON."""


def _is_loopback(endpoint: str) -> bool:
    host = urllib.parse.urlparse(endpoint or "").hostname or ""
    return host in ("127.0.0.1", "localhost", "::1")


class OllamaClient:
    """HTTP-клиент Ollama: /api/tags (доступность и модели), /api/generate."""

    def __init__(self, endpoint: str = DEFAULT_ENDPOINT,
                 model: str = "", timeout_s: int = DEFAULT_TIMEOUT_S):
        self.endpoint = (endpoint or DEFAULT_ENDPOINT).rstrip("/")
        self.model = model
        self.timeout_s = max(5, min(300, int(timeout_s or DEFAULT_TIMEOUT_S)))
        if not _is_loopback(self.endpoint):
            raise OllamaError(
                _("Адрес {url} не на этом компьютере — внешние адреса запрещены.").format(
                    url=endpoint))

    # ------------------------------------------------------------------

    def _url(self, path: str) -> str:
        return f"{self.endpoint}{path}"

    def list_models(self) -> list[str]:
        """Имена установленных моделей; ошибка → OllamaError."""
        try:
            with urllib.request.urlopen(
                    self._url("/api/tags"), timeout=_CONNECT_TIMEOUT_S) as r:
                data = json.loads(r.read().decode("utf-8", "replace"))
        except Exception as exc:
            raise OllamaError(_("Ollama недоступна: {err}").format(err=exc)) from exc
        models = data.get("models") or []
        return [m.get("name", "") for m in models if m.get("name")]

    def is_available(self) -> bool:
        try:
            self.list_models()
            return True
        except OllamaError:
            return False

    def resolved_model(self) -> str:
        """Явно заданная модель или первая установленная."""
        if self.model:
            return self.model
        models = self.list_models()
        if not models:
            raise OllamaError(_("В Ollama нет установленных моделей."))
        return models[0]

    def generate(self, prompt: str) -> str:
        """Один нестриминговый ответ модели; любые ошибки → OllamaError."""
        model = self.resolved_model()
        body = json.dumps({
            "model": model,
            "prompt": prompt,
            "stream": False,
        }).encode("utf-8")
        req = urllib.request.Request(
            self._url("/api/generate"), data=body,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as r:
                data = json.loads(r.read().decode("utf-8", "replace"))
        except OllamaError:
            raise
        except Exception as exc:
            raise OllamaError(_("Модель не ответила: {err}").format(err=exc)) from exc
        text = (data.get("response") or "").strip()
        if not text:
            raise OllamaError(_("Модель вернула пустой ответ."))
        return text
