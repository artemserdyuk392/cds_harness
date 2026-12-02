"""Общий клиент OpenAI-совместимого эндпоинта (/v1/chat/completions): очистка писем (1.4.2), распознавание картинок (1.4.3). Только стандартная библиотека.

Ключ не нужен: локальные прокси принимают любой, поэтому в заголовке уходит заглушка «EMPTY». Ключи модуль не принимает, не читает из окружения и нигде не хранит.
На JSON-режим (response_format) и tool-calling не полагаемся: прокси может их не поддерживать. JSON просим в промпте, а из ответа его достаёт `extract_json`
(ответ может быть с рассуждениями, в блоке ```json и с лишним текстом вокруг).
"""

from __future__ import annotations

import json
import re
import socket
import urllib.error
import urllib.request

from .domain import LbzError

PLACEHOLDER_KEY = "EMPTY"
DEFAULT_TIMEOUT = 90


class LlmError(LbzError):
    """Эндпоинт не ответил или ответил не то: причина для человека (в отчёте письмо сохраняется без обработки моделью)."""


def chat_url(base: str) -> str:
    """Адрес /chat/completions по базовому адресу (…/v1) или по уже полному."""
    b = (base or "").strip().rstrip("/")
    if not b:
        raise LlmError("Не задан адрес модели → укажите --llm-url, например http://localhost:28000/v1.")
    if not re.match(r"(?i)^https?://", b):
        raise LlmError("Адрес модели «%s» должен начинаться с http:// или https:// → укажите --llm-url, например http://localhost:28000/v1." % base)
    return b if b.endswith("/chat/completions") else b + "/chat/completions"


class LlmClient:
    """Один эндпоинт и одна модель. chat() возвращает текст ответа ассистента; любые сбои – LlmError с понятным текстом."""

    def __init__(self, url: str, model: str, timeout: float = DEFAULT_TIMEOUT, opener=None):
        self.url = chat_url(url)
        self.model = (model or "").strip()
        if not self.model:
            raise LlmError("Не задана модель → укажите --llm-model, например glm-5.2.")
        self.timeout = float(timeout)
        self._open = opener or urllib.request.urlopen

    def chat(self, messages: list, max_tokens: int = 1500, temperature: float = 0.0, timeout=None) -> str:
        payload = {"model": self.model, "messages": messages, "temperature": temperature, "max_tokens": max_tokens, "stream": False}
        req = urllib.request.Request(self.url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"), method="POST",
                                     headers={"Content-Type": "application/json", "Authorization": "Bearer " + PLACEHOLDER_KEY})
        try:
            with self._open(req, timeout=float(timeout if timeout is not None else self.timeout)) as r:
                raw = r.read()
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise LlmError("эндпоинт %s ответил %d: ему нужен ключ, а модуль ключей не принимает и не хранит (ожидается локальный прокси, который берёт любой)"
                               % (self.url, e.code)) from None
            if e.code == 404:
                raise LlmError("эндпоинт ответил 404: проверьте --llm-url (нужен адрес вида http://хост:порт/v1) и --llm-model") from None
            raise LlmError("эндпоинт ответил %d" % e.code) from None
        except (socket.timeout, TimeoutError):
            raise LlmError("таймаут %g с: модель не ответила" % (timeout if timeout is not None else self.timeout)) from None
        except urllib.error.URLError as e:
            if isinstance(getattr(e, "reason", None), (socket.timeout, TimeoutError)):
                raise LlmError("таймаут %g с: модель не ответила" % (timeout if timeout is not None else self.timeout)) from None
            raise LlmError("эндпоинт недоступен (%s)" % getattr(e, "reason", e)) from None
        except OSError as e:
            raise LlmError("ошибка соединения с эндпоинтом (%s)" % type(e).__name__) from None
        try:
            data = json.loads(raw.decode("utf-8", "replace"))
            content = data["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError):
            raise LlmError("эндпоинт ответил не в формате OpenAI (нет choices[0].message.content)") from None
        if isinstance(content, list):                        # части сообщения: [{"type": "text", "text": "…"}]
            content = "".join(str(p.get("text", "")) if isinstance(p, dict) else str(p) for p in content)
        if not isinstance(content, str) or not content.strip():
            raise LlmError("модель вернула пустой ответ")
        return content


# ---------------------------------------------------------------------------------------------------------------------
# Разбор ответа
# ---------------------------------------------------------------------------------------------------------------------
_THINK = re.compile(r"<think(?:ing)?>.*?</think(?:ing)?>", re.S | re.I)
_FENCE = re.compile(r"```[A-Za-z0-9_-]*\s*\n?(.*?)```", re.S)


def _balanced(text: str, start: int):
    """Конец сбалансированного JSON-объекта или массива, начинающегося в позиции start (строки и экранирование учитываются), или None."""
    open_ch = text[start]
    close_ch = "}" if open_ch == "{" else "]"
    depth, in_str, esc = 0, False, False
    for i in range(start, len(text)):
        c = text[i]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            continue
        if c == '"':
            in_str = True
        elif c == open_ch:
            depth += 1
        elif c == close_ch:
            depth -= 1
            if depth == 0:
                return i + 1
    return None


def json_candidates(text: str) -> list:
    """Все разбираемые JSON-значения (объекты и массивы) из текста ответа, в порядке появления: целиком, из блоков ```…```, из любого места текста.
    Рассуждения <think>…</think> отбрасываются."""
    text = _THINK.sub(" ", text or "")
    found = []
    seen = set()

    def take(chunk: str):
        chunk = chunk.strip()
        if not chunk or chunk in seen:
            return
        seen.add(chunk)
        try:
            found.append(json.loads(chunk))
        except ValueError:
            pass

    take(text)
    for m in _FENCE.finditer(text):
        take(m.group(1))
    i = 0
    while i < len(text):
        if text[i] in "{[":
            end = _balanced(text, i)
            if end:
                take(text[i:end])
                i += 1                                   # вложенные значения тоже кандидаты
                continue
        i += 1
    return found


def top_level_candidates(text: str) -> list:
    """JSON-значения, которыми является весь ответ или целый блок ```…``` (без значений, найденных внутри прозы)."""
    text = _THINK.sub(" ", text or "")
    out = []
    for chunk in [text] + [m.group(1) for m in _FENCE.finditer(text)]:
        try:
            out.append(json.loads(chunk.strip()))
        except ValueError:
            pass
    return out


def extract_json(text: str, accept=None):
    """Первое по порядку с конца подходящее JSON-значение (обычно итог идёт после рассуждений и примеров). accept(value) -> bool выбирает подходящее;
    по умолчанию подходит любое. Нет подходящего – LlmError."""
    cands = json_candidates(text)
    for value in reversed(cands):
        if accept is None or accept(value):
            return value
    raise LlmError("ответ модели не содержит ожидаемого JSON")


# ---------------------------------------------------------------------------------------------------------------------
# Настройка из командной строки (общая для lbz.py и lbz_mcp.py)
# ---------------------------------------------------------------------------------------------------------------------
def add_arguments(parser, budget_default: float = 0.0) -> None:
    parser.add_argument("--llm-url", default="", help="OpenAI-совместимый эндпоинт (…/v1), например http://localhost:28000/v1; без него очистки мусора рассылок нет")
    parser.add_argument("--llm-model", default="", help="модель эндпоинта, например glm-5.2 (обязательна вместе с --llm-url)")
    parser.add_argument("--llm-timeout", type=float, default=DEFAULT_TIMEOUT, help="секунд на один ответ модели (по умолчанию %d)" % DEFAULT_TIMEOUT)
    parser.add_argument("--llm-budget", type=float, default=budget_default,
                        help="секунд на очистку писем за один импорт; дальше письма сохраняются без очистки (0 – без ограничения; по умолчанию %g)" % budget_default)
    parser.add_argument("--clean-max-block", type=int, default=120, help="блоки длиннее этого числа символов модели не отдаются на удаление (по умолчанию 120)")
    parser.add_argument("--clean-max-share", type=float, default=15.0, help="если модель просит удалить больше этой доли текста письма, %%, очистка не применяется (по умолчанию 15)")


def config_from_args(a):
    """Словарь настройки очистки для ops.import_mail или None, если --llm-url не задан. Неверные значения – LlmError сразу."""
    if not (getattr(a, "llm_url", "") or "").strip():
        if (getattr(a, "llm_model", "") or "").strip():
            raise LlmError("Задана модель без адреса → укажите ещё --llm-url, например http://localhost:28000/v1.")
        return None
    LlmClient(a.llm_url, a.llm_model, a.llm_timeout)             # проверка значений
    if not 0 < a.clean_max_share <= 100 or a.clean_max_block < 1:
        raise LlmError("--clean-max-share должен быть в (0; 100], --clean-max-block – не меньше 1.")
    return {"url": a.llm_url, "model": a.llm_model, "timeout": a.llm_timeout, "budget": a.llm_budget,
            "max_block": a.clean_max_block, "max_share": a.clean_max_share / 100.0}
