"""Chat Completions transport and local conversations for API players."""
from __future__ import annotations

from collections import deque
from concurrent.futures import CancelledError
from dataclasses import dataclass, field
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
from threading import Condition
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


RETRYABLE_STATUS = {408, 500, 502, 503, 504}
RATE_LIMIT_BACKOFF = 15.0
MAX_RATE_LIMIT_BACKOFF = 60.0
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


class RejectedTool(ApiError):
    """An invalid player action, not an outage of the API."""


class ApiTemporaryError(ApiError):
    pass


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@dataclass(slots=True)
class _TurnBudget:
    started: float
    seconds: float | None
    extended: bool = False

    @property
    def total_seconds(self) -> float | None:
        if self.seconds is None:
            return None
        return self.seconds * (2 if self.extended else 1)

    @property
    def deadline(self) -> float | None:
        total = self.total_seconds
        return None if total is None else self.started + total


@dataclass(slots=True)
class _RequestQueue:
    limit: int
    pending: deque[object] = field(default_factory=deque)
    active: int = 0
    resume_at: float = 0.0
    generation: int = 0
    backoff: float = 0.0
    successes: int = 0


def api_tool_policy(allow_python: bool) -> dict:
    policy = tool_policy(allow_python)
    policy.pop("disabled_features")
    return policy


def _remaining(deadline: float | None) -> float | None:
    if deadline is None:
        return None
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise TimeoutError("Истекло время ожидания хода API.")
    return remaining


def _wait(delay: float, deadline: float | None) -> None:
    remaining = _remaining(deadline)
    if remaining is not None and delay >= remaining:
        raise TimeoutError("Время ожидания API превышает таймаут хода.")
    sleep(delay)


def _retry_after(header: str | None) -> float | None:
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
    return None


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
    """Queue requests across games and recover gradually from rate limits."""

    def __init__(self, players: tuple[PlayerConfig, ...], max_in_flight: int):
        self._condition = Condition()
        self._max_in_flight = max_in_flight
        self._active = 0
        self._cancelled = False
        self._opener = build_opener(_NoRedirect())
        self._endpoints = {}
        queues = {}
        for player in players:
            base = player.api_base_url.rstrip("/")
            url = base if base.endswith("/chat/completions") else base + "/chat/completions"
            headers = {"Content-Type": "application/json", "Accept": "application/json"}
            if player.api_key_env:
                key = _api_key(player.api_key_env)
                if not key or "\r" in key or "\n" in key:
                    raise ApiError(f"Задайте ключ API {player.api_key_env} в .env или в переменной среды.")
                headers["Authorization"] = f"Bearer {key}"
            bucket = (urlsplit(url).netloc, player.api_key_env)
            queue = queues.setdefault(bucket, _RequestQueue(max_in_flight))
            self._endpoints[player] = (url, headers, queue)

    def cancel_pending(self) -> None:
        with self._condition:
            self._cancelled = True
            self._condition.notify_all()

    def _acquire(self, queue: _RequestQueue, deadline: float | None) -> int:
        ticket = object()
        with self._condition:
            queue.pending.append(ticket)
            try:
                while True:
                    if self._cancelled:
                        raise CancelledError()
                    remaining = _remaining(deadline)
                    delay = queue.resume_at - monotonic()
                    if queue.pending[0] is ticket:
                        if delay > 0:
                            if remaining is not None and delay >= remaining:
                                raise TimeoutError("Пауза после HTTP 429 превышает оставшееся время хода.")
                            remaining = delay
                        elif self._active < self._max_in_flight and queue.active < queue.limit:
                            break
                    self._condition.wait(timeout=remaining)
            except BaseException:
                queue.pending.remove(ticket)
                self._condition.notify_all()
                raise
            queue.pending.popleft()
            queue.active += 1
            self._active += 1
            self._condition.notify_all()
            return queue.generation

    def _rate_limited(self, queue: _RequestQueue, generation: int, retry_after: float | None) -> float:
        with self._condition:
            # Rejections from one burst share the same cooldown rather than multiplying it.
            if generation == queue.generation:
                queue.generation += 1
                queue.limit = 1
                queue.successes = 0
                queue.backoff = min(MAX_RATE_LIMIT_BACKOFF, max(RATE_LIMIT_BACKOFF, queue.backoff * 2))
            delay = queue.backoff if retry_after is None else max(1.0, retry_after)
            now = monotonic()
            queue.resume_at = max(queue.resume_at, now + delay)
            self._condition.notify_all()
            return queue.resume_at - now

    def _release(self, queue: _RequestQueue, generation: int, *, successful: bool) -> None:
        with self._condition:
            queue.active -= 1
            self._active -= 1
            if successful and generation == queue.generation:
                if queue.limit < self._max_in_flight:
                    queue.successes += 1
                    if queue.successes >= queue.limit:
                        queue.limit += 1
                        queue.successes = 0
                if queue.limit == self._max_in_flight:
                    queue.backoff = 0.0
            self._condition.notify_all()

    def complete(self, player: PlayerConfig, payload: dict, budget: _TurnBudget, emit) -> dict:
        url, headers, queue = self._endpoints[player]
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        timeout_retried = False
        attempt = rate_limit_retries = 0
        while True:
            status, delay = None, float(2 ** attempt)
            generation = self._acquire(queue, budget.deadline)
            timeout = None
            successful = False
            try:
                timeout = _remaining(budget.deadline)
                request = Request(url, data=body, headers=headers, method="POST")
                with self._opener.open(request, timeout=timeout) as response:
                    answer = json.load(response)
                if not isinstance(answer, dict):
                    raise ApiError("API вернул JSON не в виде объекта.")
                successful = True
                return answer
            except HTTPError as exc:
                status = exc.code
                retry_after = _retry_after(exc.headers.get("Retry-After"))
                exc.close()
                if status == 429:
                    delay = self._rate_limited(queue, generation, retry_after)
                    rate_limit_retries += 1
                    emit("api.retry", attempt=rate_limit_retries, http_status=status, delay_seconds=delay)
                    continue
                if status not in RETRYABLE_STATUS:
                    raise ApiError(f"API вернул HTTP {status} для модели {player.model}.") from None
                if retry_after is not None:
                    delay = retry_after
                failure = ApiTemporaryError(f"API вернул HTTP {status} для модели {player.model}.")
            except (URLError, OSError, HTTPException) as exc:
                if isinstance(exc, TimeoutError) or isinstance(getattr(exc, "reason", None), TimeoutError):
                    if budget.seconds is None:
                        raise ApiTemporaryError(f"Сетевой таймаут при запросе к API модели {player.model}.") from None
                    failure = TimeoutError("Истекло время HTTP-запроса к API.")
                    if timeout is None or timeout_retried or attempt == 2:
                        raise failure from None
                    # Extend the turn once, after a real HTTP timeout, including after a tool call.
                    budget.extended = True
                    deadline = budget.deadline
                    if deadline is not None and deadline - monotonic() <= delay:
                        raise failure from None
                    timeout_retried = True
                else:
                    failure = ApiTemporaryError(f"Не удалось соединиться с API модели {player.model}.")
            except (json.JSONDecodeError, UnicodeDecodeError):
                raise ApiError("API вернул некорректный JSON.") from None
            finally:
                self._release(queue, generation, successful=successful)
            if attempt == 2:
                raise failure
            attempt += 1
            details = {"reason": "timeout"} if isinstance(failure, TimeoutError) else {}
            emit("api.retry", attempt=attempt, http_status=status, delay_seconds=delay, **details)
            _wait(delay, budget.deadline)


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

    def _execute_tool(self, call: dict, directory: Path, emit, deadline: float | None) -> dict:
        if not isinstance(call, dict) or call.get("type", "function") != "function" or not isinstance(call.get("id"), str):
            raise ApiError("API вернул некорректный tool call.")
        function = call.get("function")
        if not self.settings.allow_python or not isinstance(function, dict) or function.get("name") != "python":
            emit("tool.observed", tool="api.unknown", allowed=False, status="rejected")
            raise RejectedTool("Модель запросила недоступный инструмент.")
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
        if self.settings.api_json_mode and schema is not None and not fork:
            payload["response_format"] = {"type": "json_object"}
            metadata["response_format"] = "json_object"
        if self.settings.api_provider is not None:
            payload["provider"] = {"only": [self.settings.api_provider], "allow_fallbacks": False}
        if self.settings.allow_python:
            payload["tools"] = [PYTHON_TOOL]
        if self.settings.reasoning_effort is not None:
            payload["reasoning_effort"] = self.settings.reasoning_effort
        budget = _TurnBudget(monotonic(), self.settings.timeout_seconds)
        outcome, index = "error", 0

        def emit(kind, **extra):
            self.log.events.emit(kind, **metadata, **extra)

        emit("model.started")
        try:
            while True:
                index += 1
                response = self.transport.complete(self.settings, payload, budget, emit)
                (directory / f"response-{index}.json").write_text(json.dumps(response, ensure_ascii=False), encoding="utf-8")
                emit("api.response", request=index, resolved_model=response.get("model"), usage=response.get("usage"))
                message = _assistant_message(response)
                messages.append(message)
                if not message.get("tool_calls"):
                    break
                rejected = False
                for call in message["tool_calls"]:
                    try:
                        result = self._execute_tool(call, directory, emit, budget.deadline)
                    except RejectedTool as exc:
                        if not self.settings.api_json_mode or schema is None or fork:
                            raise
                        rejected = True
                        # Close the tool call for the diagnostic history only. No replacement move.
                        result = {"role": "tool", "tool_call_id": call["id"], "content": str(exc)}
                    messages.append(result)
                if rejected:
                    break
            reply = "[Недоступный инструмент]" if message.get("tool_calls") else message["content"]
            (directory / "reply.txt").write_text(reply, encoding="utf-8")
            if self.persistent and not fork:
                self.history = messages
            if schema is not None:
                reply = calculation_action(reply, schema, self.log, {**fields, "round": position},
                                           allow_empty=self.config.universal_prompt)
            outcome = "completed"
            return reply
        except (TimeoutError, subprocess.TimeoutExpired) as exc:
            raise subprocess.TimeoutExpired(f"API {self.role}", budget.total_seconds) from exc
        except ApiError as exc:
            emit("model.error", error=type(exc).__name__, message=str(exc))
            raise
        finally:
            emit("model.finished", elapsed_seconds=monotonic() - budget.started, outcome=outcome)
