"""Chat Completions transport and local conversations for API players."""
from __future__ import annotations

from datetime import datetime
from email.utils import parsedate_to_datetime
from http.client import HTTPException
import json
from math import isfinite
import os
from pathlib import Path
import shlex
import subprocess
import sys
from threading import BoundedSemaphore, Lock
from time import monotonic, sleep, time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import uuid4

from .backends import calculation_action, calculation_schema, tool_policy
from .config import PlayerConfig, RunConfig
from .core import View
from .logging import RunLog
from .prompts import render_followup, render_prompt


RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}
PYTHON_TOOL = {
    "type": "function",
    "function": {
        "name": "python",
        "description": "Выполни локальный Python для вычислений. Каждый вызов независим. "
                       "Результат выведи через print(). Сеть и файлы проекта недоступны.",
        "parameters": {"type": "object", "properties": {"code": {"type": "string"}},
                       "required": ["code"], "additionalProperties": False},
    },
}


class ApiError(RuntimeError):
    pass


class ApiTemporaryError(ApiError):
    pass


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def api_tool_policy(allow_python: bool) -> dict:
    policy = tool_policy(allow_python)
    policy.pop("disabled_features")
    return policy


def _remaining(deadline: float) -> float:
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise TimeoutError("Истекло время ожидания хода API.")
    return remaining


def _wait(delay: float, deadline: float) -> None:
    if delay >= _remaining(deadline):
        raise TimeoutError("Время ожидания API превышает таймаут хода.")
    sleep(delay)


def _retry_delay(header: str | None, attempt: int) -> float:
    if header:
        try:
            delay = float(header)
        except ValueError:
            try:
                stamp = parsedate_to_datetime(header)
                delay = (stamp.timestamp() - time() if isinstance(stamp, datetime) and stamp.tzinfo
                         else float("nan"))
            except (TypeError, ValueError, OverflowError, OSError):
                delay = float("nan")
        if isfinite(delay):
            return max(0, delay)
    return float(2 ** attempt)


def _api_key(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if value:
        return value

    try:
        with Path(".env").open(encoding="utf-8-sig") as source:
            for line in source:
                variable, separator, raw = line.lstrip().removeprefix("export ").partition("=")
                if not separator or variable.strip() != name:
                    continue
                try:
                    fields = shlex.split(raw, comments=True)
                except ValueError:
                    raise ApiError(f"Некорректная запись {name} в .env.") from None
                if len(fields) > 1:
                    raise ApiError(f"Некорректная запись {name} в .env.")
                value = fields[0] if fields else ""
    except FileNotFoundError:
        pass
    except (OSError, UnicodeError):
        raise ApiError("Не удалось прочитать .env в рабочем каталоге.") from None
    return value


class ApiTransport:
    """Share in-flight slots and 429 cooldowns across the games in one run."""

    def __init__(self, players: tuple[PlayerConfig, ...], max_in_flight: int):
        self._slots = BoundedSemaphore(max_in_flight)
        self._lock = Lock()
        self._cooldowns: dict[tuple[str, str | None], float] = {}
        self._opener = build_opener(_NoRedirect())
        self._endpoints = {}
        for player in players:
            base = player.api_base_url.rstrip("/")
            url = base if base.endswith("/chat/completions") else base + "/chat/completions"
            headers = {"Content-Type": "application/json", "Accept": "application/json"}
            if player.api_key_env:
                key = _api_key(player.api_key_env)
                if not key or "\r" in key or "\n" in key:
                    raise ApiError(f"Задайте ключ API {player.api_key_env} в .env или в переменной среды.")
                headers["Authorization"] = f"Bearer {key}"
            self._endpoints[player] = (url, headers, (urlsplit(url).netloc, player.api_key_env))

    def _acquire(self, bucket, deadline):
        while True:
            with self._lock:
                delay = self._cooldowns.get(bucket, 0) - monotonic()
            if delay > 0:
                _wait(delay, deadline)
            if not self._slots.acquire(timeout=_remaining(deadline)):
                raise TimeoutError("API-запрос не дождался свободного слота.")
            with self._lock:
                if self._cooldowns.get(bucket, 0) <= monotonic():
                    return
            self._slots.release()

    def complete(self, player: PlayerConfig, payload: dict, deadline: float, emit) -> dict:
        url, headers, bucket = self._endpoints[player]
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        timeout_retried = False
        for attempt in range(3):
            status, delay = None, float(2 ** attempt)
            self._acquire(bucket, deadline)
            can_retry_timeout = False
            try:
                remaining = _remaining(deadline)
                can_retry_timeout = not timeout_retried and attempt < 2 and remaining > 2 * delay
                # Leave time for the same request to run again within the turn deadline.
                timeout = (remaining - delay) / 2 if can_retry_timeout else remaining
                request = Request(url, data=body, headers=headers, method="POST")
                with self._opener.open(request, timeout=timeout) as response:
                    answer = json.load(response)
                if not isinstance(answer, dict):
                    raise ApiError("API вернул JSON не в виде объекта.")
                return answer
            except HTTPError as exc:
                status = exc.code
                delay = _retry_delay(exc.headers.get("Retry-After"), attempt)
                exc.close()
                if status not in RETRYABLE_STATUS:
                    raise ApiError(f"API вернул HTTP {status} для модели {player.model}.") from None
                if status == 429:
                    with self._lock:
                        self._cooldowns[bucket] = max(self._cooldowns.get(bucket, 0), monotonic() + delay)
                failure = ApiTemporaryError(f"API вернул HTTP {status} для модели {player.model}.")
            except (URLError, OSError, HTTPException) as exc:
                if isinstance(exc, TimeoutError) or isinstance(getattr(exc, "reason", None), TimeoutError):
                    failure = TimeoutError("Истекло время HTTP-запроса к API.")
                    if not can_retry_timeout or deadline - monotonic() <= delay:
                        raise failure from None
                    timeout_retried = True
                else:
                    failure = ApiTemporaryError(f"Не удалось соединиться с API модели {player.model}.")
            except (json.JSONDecodeError, UnicodeDecodeError):
                raise ApiError("API вернул некорректный JSON.") from None
            finally:
                self._slots.release()
            if attempt == 2:
                raise failure
            details = {"reason": "timeout"} if isinstance(failure, TimeoutError) else {}
            emit("api.retry", attempt=attempt + 1, http_status=status, delay_seconds=delay, **details)
            if status != 429:
                _wait(delay, deadline)
        raise AssertionError("API retry loop exhausted")


def _assistant_message(data: dict) -> dict:
    try:
        message = data["choices"][0]["message"]
        content, tools = message.get("content"), message.get("tool_calls")
    except (AttributeError, IndexError, KeyError, TypeError):
        raise ApiError("API не вернул choices[0].message.") from None
    if content is not None and not isinstance(content, str):
        raise ApiError("API вернул неподдерживаемый формат assistant.content.")
    if tools is not None and not isinstance(tools, list):
        raise ApiError("API вернул неподдерживаемый формат tool_calls.")
    if not tools:
        content = content or message.get("refusal") or ""
        if not isinstance(content, str):
            raise ApiError("API вернул неподдерживаемый формат отказа модели.")
    return {"role": "assistant", "content": content,
            **{name: message[name] for name in ("tool_calls", "reasoning_content", "reasoning_details")
               if message.get(name)}}


class ApiPlayer:
    def __init__(self, config: RunConfig, settings: PlayerConfig, role: str, log: RunLog, *,
                 transport: ApiTransport, persistent: bool, episode_context: dict[str, int] | None = None):
        self.config, self.settings, self.role, self.log = config, settings, role, log
        self.transport, self.persistent = transport, persistent
        self.context = dict(episode_context or {})
        self.history: list[dict] = []
        self.log.events.emit("player.created", **self.context, role=role, config=settings.__dict__,
                             policy=api_tool_policy(settings.allow_python))

    def __call__(self, view: View) -> str:
        if view.role != self.role:
            raise ValueError("Игрок получил чужую роль.")
        prompt = render_followup(self.config, view) if self.history else render_prompt(
            self.config, view, persistent=self.persistent)
        schema = calculation_schema(self.config, view)
        return self.turn(prompt, position=view.round_number, schema=schema)

    def _execute_tool(self, call: dict, directory: Path, emit, deadline: float) -> dict:
        if not isinstance(call, dict) or call.get("type", "function") != "function" or not isinstance(call.get("id"), str):
            raise ApiError("API вернул некорректный tool call.")
        function = call.get("function")
        if not self.settings.allow_python or not isinstance(function, dict) or function.get("name") != "python":
            emit("tool.observed", tool="api.unknown", allowed=False, status="rejected")
            raise ApiError("Модель запросила недоступный инструмент.")
        try:
            arguments = json.loads(function.get("arguments", ""))
            if not isinstance(arguments, dict) or arguments.keys() != {"code"} or not isinstance(arguments["code"], str):
                raise ValueError
        except (TypeError, ValueError):
            result = "Передайте один аргумент code со строкой Python."
        else:
            emit("tool.observed", tool="local_python.python", allowed=True, status="in_progress")
            request = {"id": call["id"], "method": "tools/call", "params": {"name": "python", "arguments": arguments}}
            # Keep the sandbox launcher (including preexec limits) outside the threaded runner.
            process = subprocess.run([sys.executable, str(Path(__file__).with_name("python_tool.py")),
                                      "--log", str(directory / "python.jsonl")],
                                     input=json.dumps(request) + "\n", capture_output=True, text=True,
                                     env={"PATH": os.environ.get("PATH", os.defpath)}, timeout=_remaining(deadline))
            try:
                response = json.loads(process.stdout)
                if process.returncode:
                    raise ValueError
                if "error" in response:
                    result = response["error"]["message"]
                else:
                    result = response["result"]["content"][0]["text"]
            except (TypeError, ValueError, KeyError, IndexError):
                raise ApiError("Не удалось получить ответ от локальной изоляции Python.") from None
            emit("tool.observed", tool="local_python.python", allowed=True, status="completed")
        return {"role": "tool", "tool_call_id": call["id"], "content": result}

    def turn(self, prompt: str, *, position: int = 0, fork: bool = False, schema: dict | None = None) -> str:
        if fork and not self.history:
            raise ApiError("Для разбора прошлого хода нужна сохранённая история API.")
        call_id = f"{self.role.lower()}_{uuid4().hex}"
        directory = self.log.directory / "calls" / call_id
        directory.mkdir()
        (directory / "prompt.txt").write_text(prompt, encoding="utf-8")
        fields = {**self.context, "call_id": call_id, "role": self.role}
        metadata = {**fields, "position": position, "backend": "api", "requested_model": self.settings.model}
        if fork:
            metadata["purpose"] = "deviation_explanation"
        messages = [*self.history, {"role": "user", "content": prompt}]
        payload = {"model": self.settings.model, "messages": messages}
        if self.settings.allow_python:
            payload["tools"] = [PYTHON_TOOL]
        if self.settings.reasoning_effort is not None:
            payload["reasoning_effort"] = self.settings.reasoning_effort
        started = monotonic()
        deadline, outcome, index = started + self.settings.timeout_seconds, "error", 0

        def emit(kind, **extra):
            self.log.events.emit(kind, **metadata, **extra)

        emit("model.started")
        try:
            while True:
                index += 1
                response = self.transport.complete(self.settings, payload, deadline, emit)
                (directory / f"response-{index}.json").write_text(json.dumps(response, ensure_ascii=False), encoding="utf-8")
                emit("api.response", request=index, resolved_model=response.get("model"), usage=response.get("usage"))
                message = _assistant_message(response)
                messages.append(message)
                if not message.get("tool_calls"):
                    break
                for call in message["tool_calls"]:
                    messages.append(self._execute_tool(call, directory, emit, deadline))
            reply = message["content"]
            (directory / "reply.txt").write_text(reply, encoding="utf-8")
            if self.persistent and not fork:
                self.history = messages
            if schema is not None:
                reply = calculation_action(reply, schema, self.log, {**fields, "round": position},
                                           allow_empty=self.config.universal_prompt)
            outcome = "completed"
            return reply
        except (TimeoutError, subprocess.TimeoutExpired) as exc:
            raise subprocess.TimeoutExpired(f"API {self.role}", self.settings.timeout_seconds) from exc
        except ApiError as exc:
            emit("model.error", error=type(exc).__name__, message=str(exc))
            raise
        finally:
            emit("model.finished", elapsed_seconds=monotonic() - started, outcome=outcome)
