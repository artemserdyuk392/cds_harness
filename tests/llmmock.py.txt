"""Мок OpenAI-совместимого эндпоинта для тестов очистки писем: http.server в потоке, записывает запросы, ответ задаёт функция."""

from __future__ import annotations

import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def chat_body(content) -> str:
    return json.dumps({"id": "x", "object": "chat.completion", "choices": [{"index": 0, "message": {"role": "assistant", "content": content}}]}, ensure_ascii=False)


def prompt_blocks(payload: dict) -> dict:
    """{номер: текст} из последнего сообщения пользователя («[3] текст»)."""
    user = [m for m in payload["messages"] if m["role"] == "user"][-1]["content"]
    return {int(n): t for n, t in re.findall(r"^\[(\d+)\] (.*)$", user, re.M)}


def removing(*needles, **kw):
    """Ответчик: называет блоки, в тексте которых есть любая из подстрок; ответ чистым JSON (kw wrap='fence'|'think'|'chatter')."""
    wrap = kw.get("wrap", "")

    def answer(payload):
        nums = [n for n, t in prompt_blocks(payload).items() if any(s.lower() in t.lower() for s in needles)]
        js = json.dumps({"remove": nums, "reasons": {str(n): "мусор" for n in nums}}, ensure_ascii=False)
        if wrap == "fence":
            return "Вот результат:\n```json\n%s\n```\nГотово." % js
        if wrap == "think":
            return "<think>Подумаем: {\"remove\": [1]} – это пример.</think>\n" + js
        if wrap == "chatter":
            return "Я нашёл мусор. Ответ: " + js + " Надеюсь, это помогло."
        return js
    return answer


class MockLlm:
    """with MockLlm(answer) as m: m.url, m.requests. answer(payload) -> текст ответа ассистента | (status, body) | исключение не нужно.
    delay – секунд до ответа (проверка таймаута)."""

    def __init__(self, answer=None, delay: float = 0.0, status: int = 200):
        self.answer = answer or (lambda payload: '{"remove": []}')
        self.delay = delay
        self.status = status
        self.requests = []                       # [(path, headers, payload)]
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                payload = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
                outer.requests.append((self.path, dict(self.headers), payload))
                if outer.delay:
                    time.sleep(outer.delay)
                if outer.status != 200:
                    self.send_response(outer.status)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                res = outer.answer(payload)
                code, text = res if isinstance(res, tuple) else (200, chat_body(res))
                body = text.encode("utf-8")
                try:
                    self.send_response(code)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except OSError:
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return "http://127.0.0.1:%d/v1" % self.server.server_address[1]

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *a):
        self.server.shutdown()
        self.server.server_close()
