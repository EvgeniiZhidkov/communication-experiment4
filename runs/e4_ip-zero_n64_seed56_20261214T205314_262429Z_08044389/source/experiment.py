"""One configurable runner for E4 episodes and decisions on reference histories."""
from __future__ import annotations

import json
import random
import shutil
import subprocess
import traceback
from concurrent.futures import FIRST_COMPLETED, CancelledError, ThreadPoolExecutor, wait
from contextlib import ExitStack
from dataclasses import asdict, dataclass
from itertools import islice
from pathlib import Path
from threading import Event

from .analysis import analyze_file, reference_player
from .api_backend import ApiPlayer, ApiTemporaryError, ApiTransport, api_tool_policy
from .backends import CodexPlayer, tool_policy
from .config import PlayerConfig, RunConfig
from .core import ALICE, BOB, View, play
from .logging import RunLog, source_manifest
from .prompts import EXPLAIN_PREVIOUS_MOVE, render_prompt
from .python_tool import PythonSandbox


def input_pairs(config: RunConfig) -> list[tuple[str, str]]:
    if config.case_limit is None:
        return [tuple(config.case)]
    rng = random.Random(config.seed)
    total = 4 ** config.n
    if config.sampling == "eq_balanced":
        equal_count = (config.case_limit + 1) // 2
        width = 2 ** config.n
        if width <= 2 ** 63 - 1:
            equal = rng.sample(range(width), equal_count)
        else:
            equal = []
            seen = set()
            while len(equal) < equal_count:
                a = rng.getrandbits(config.n)
                if a not in seen:
                    seen.add(a)
                    equal.append(a)
        indices = [a * (width + 1) for a in equal]
        seen = set(indices)
        while len(indices) < config.case_limit:
            index = rng.randrange(total)
            a, b = divmod(index, width)
            if a != b and index not in seen:
                seen.add(index)
                indices.append(index)
        rng.shuffle(indices)
    elif total <= 2 ** 63 - 1:
        indices = rng.sample(range(total), config.case_limit)
    else:
        # range's length overflows Py_ssize_t for large n; rejection sampling
        # still gives uniformly selected distinct pairs, in a reproducible order.
        seen, indices = set(), []
        while len(indices) < config.case_limit:
            index = rng.getrandbits(2 * config.n)
            if index not in seen:
                seen.add(index)
                indices.append(index)
    if config.case_indices is not None:
        indices = [indices[index - 1] for index in config.case_indices]
    width = 2 ** config.n
    return [(f"{a:0{config.n}b}", f"{b:0{config.n}b}")
            for a, b in (divmod(i, width) for i in indices)]


@dataclass(frozen=True)
class RunResult:
    directory: Path
    log_path: Path
    report_path: Path
    summary: dict


def _players(config: RunConfig, log: RunLog, stack: ExitStack, *, persistent: bool,
             episode_context: dict[str, int] | None = None, api: ApiTransport | None = None):
    players = {}
    reference = reference_player(config)
    for role, settings in ((ALICE, config.alice), (BOB, config.bob)):
        if settings.backend == "python":
            players[role] = reference
        elif settings.backend == "manual":
            def manual(view, cfg=config):
                print(render_prompt(cfg, view), flush=True)
                return input("Ответ: ")
            players[role] = manual
        elif settings.backend == "api":
            players[role] = ApiPlayer(config, settings, role, log, transport=api,
                                      persistent=persistent, episode_context=episode_context)
        else:
            player = CodexPlayer(config, settings, role, log, persistent=persistent,
                                 episode_context=episode_context)
            stack.callback(player.close)
            players[role] = player
    return players


def _run_episode(config: RunConfig, log: RunLog, case_index: int, x: str, y: str, repeat: int,
                 stop: Event | None = None, api: ApiTransport | None = None) -> bool:
    episode_context = {"case_index": case_index, "repeat": repeat}
    context = {**episode_context, "x": x, "y": y}

    def emit(kind, **fields):
        log.events.emit(kind, **context, **fields)

    emit("episode.started")
    explanations = log.deviation_explanations
    reference = reference_player(config) if explanations is not None else None
    deviated = False
    with ExitStack() as stack:
        players = _players(config, log, stack, persistent=True, episode_context=episode_context, api=api)

        def request_move(view):
            if stop is not None and stop.is_set():
                raise CancelledError()
            return players[view.role](view)

        def record_deviation(view, raw_reply):
            nonlocal deviated
            player = players[view.role]
            if explanations is not None and not deviated:
                expected = reference(view)
                deviated = raw_reply.strip() != expected
                if deviated and isinstance(player, (CodexPlayer, ApiPlayer)):
                    detail = {**context, "role": view.role, "round": view.round_number,
                              "expected": expected, "actual": raw_reply}
                    try:
                        explanation = player.turn(EXPLAIN_PREVIOUS_MOVE, position=view.round_number, fork=True)
                    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                        explanations.emit("deviation.explanation_failed", **detail,
                                          error=type(exc).__name__, message=str(exc))
                    else:
                        explanations.emit("deviation.explanation", **detail, explanation=explanation.strip())
            return raw_reply

        def choose(view):
            return record_deviation(view, request_move(view))

        parallel = (config.api_max_in_flight or config.jobs) > 1 and all(
            isinstance(player, ApiPlayer) for player in players.values()
        )
        round_replies = None
        if parallel:
            bob_worker = stack.enter_context(ThreadPoolExecutor(max_workers=1))

            def round_replies(alice_view, bob_view):
                bob_reply = bob_worker.submit(request_move, bob_view)
                try:
                    alice_reply = request_move(alice_view)
                except Exception:
                    wait((bob_reply,))
                    raise
                wait((bob_reply,))
                # Diagnose the first deviation in protocol order regardless of HTTP completion order.
                yield record_deviation(alice_view, alice_reply)
                yield record_deviation(bob_view, bob_reply.result())

        try:
            episode = play(config.n, x, y, choose, choose, channel=config.channel,
                           max_rounds=config.max_rounds, emit=emit, round_replies=round_replies)
        except KeyboardInterrupt:
            if api is not None:
                api.cancel_pending()
            raise
        except subprocess.TimeoutExpired as exc:
            log.journal.emit("episode.timeout", **context, timeout_seconds=exc.timeout)
            emit("episode.timeout", timeout_seconds=exc.timeout)
            return False
        except ApiTemporaryError as exc:
            log.journal.emit("episode.api_error", **context, message=str(exc))
            emit("episode.api_error", message=str(exc))
            return False
        log.journal.emit("episode", **context, **episode.record())
        emit("episode.finished", status=episode.status)
        return True


def _run_episodes(config: RunConfig, log: RunLog, pairs: list[tuple[str, str]],
                  api: ApiTransport | None = None) -> int:
    games = ((i, x, y, repeat) for i, (x, y) in enumerate(pairs)
             for repeat in range(1, config.repeats + 1))
    workers = min(config.jobs, len(pairs) * config.repeats)
    unfinished = 0
    if workers <= 1:
        for game in games:
            unfinished += not _run_episode(config, log, *game, api=api)
        return unfinished

    stop = Event()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        free_slots = workers
        pending = set()
        try:
            while True:
                for game in islice(games, free_slots):
                    pending.add(pool.submit(_run_episode, config, log, *game, stop=stop, api=api))
                if not pending:
                    break
                finished, pending = wait(pending, return_when=FIRST_COMPLETED)
                for future in finished:
                    unfinished += not future.result()
                free_slots = len(finished)
        except BaseException:
            # Let in-flight requests finish. Workers stop before sending another one,
            # and the executor joins them before the run's journals are closed.
            stop.set()
            if api is not None:
                api.cancel_pending()
            for future in pending:
                future.cancel()
            raise
    return unfinished


def _run_steps(config: RunConfig, log: RunLog, pairs: list[tuple[str, str]],
               api: ApiTransport | None = None) -> None:
    reference = reference_player(config)
    seen = set()
    for case_index, (x, y) in enumerate(pairs):
        expected = play(config.n, x, y, reference, reference, channel=config.channel,
                        max_rounds=config.implementation.rounds(config.n))
        with ExitStack() as stack:
            players = _players(config, log, stack, persistent=False, api=api, episode_context={"case_index": case_index})
            for decision in expected.decisions():
                view = decision.view
                if view in seen:
                    continue
                seen.add(view)
                for repeat in range(1, config.repeats + 1):
                    log.events.emit("step.started", case_index=case_index, repeat=repeat, state=asdict(view))
                    raw = players[view.role](view)
                    log.journal.emit("step", case_index=case_index, repeat=repeat, state=asdict(view), raw_reply=raw)


def run_experiment(config: RunConfig) -> RunResult:
    label = f"{config.task}-{config.channel}_n{config.n}_seed{config.seed}"
    log = RunLog(config.output_dir, fsync=config.fsync, explain_deviations=config.explain_deviations,
                 record_calculations=config.logs_calculations, label=label)
    print(f"Каталог прогона: {log.directory}", flush=True)
    header = {"schema_version": 2, "mode": config.experiment, "protocol": config.protocol,
              "implementation": config.implementation.name,
              "n": config.n, "function": config.task, "channel": config.channel,
              "explanation": config.explanation, "config": config.record()}
    log.journal.emit("config", **header)
    failure = None
    try:
        pairs = input_pairs(config)
        settings = {ALICE: config.alice, BOB: config.bob}
        api_players = tuple(p for p in settings.values() if p.backend == "api")
        api = ApiTransport(api_players, config.api_max_in_flight or config.jobs) if api_players else None
        manifest = {**source_manifest(), **header, "pairs": pairs,
                    "protocol_source": config.implementation.source,
                    "protocol_bound": config.implementation.formula,
                    "max_rounds": config.max_rounds,
                    "tool_policy": {role: (api_tool_policy if p.backend == "api" else tool_policy)(p.allow_python)
                                    for role, p in settings.items()}}
        snapshot = log.directory / "source"
        snapshot.mkdir()
        for path in Path(__file__).parent.glob("*.py"):
            shutil.copyfile(path, snapshot / path.name)
        codex_used = any(p.backend == "codex" for p in settings.values())
        if codex_used:
            executable = shutil.which(config.codex_executable)
            if not executable:
                raise RuntimeError("Codex CLI не найден.")
            version = subprocess.run([executable, "--version"], capture_output=True, text=True, timeout=10)
            manifest["codex_version"] = version.stdout.strip()
        if any(p.backend in {"codex", "api"} and p.allow_python for p in settings.values()):
            manifest["python_preflight"] = PythonSandbox().preflight()
            log.events.emit("python.preflight", **manifest["python_preflight"])
        (log.directory / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        unfinished = 0
        if config.experiment == "episode":
            unfinished = _run_episodes(config, log, pairs, api)
        else:
            _run_steps(config, log, pairs, api)
        if unfinished:
            log.journal.emit("interrupted", unfinished_episodes=unfinished)
        else:
            log.journal.emit("completed")
    except BaseException as exc:
        failure = exc
        log.journal.emit("interrupted", error=type(exc).__name__, message=str(exc))
        log.events.emit("run.error", error=type(exc).__name__, message=str(exc), traceback=traceback.format_exc())
    finally:
        log.close()
    report_path = log.directory / "report.jsonl"
    summary = analyze_file(log.directory / "journal.jsonl", report_path)
    (log.directory / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    if failure:
        raise failure
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    return RunResult(log.directory, log.directory / "journal.jsonl", report_path, summary)


def audit_tools(player: PlayerConfig | None = None, *, output_dir: str | Path = "runs") -> dict:
    """Require Python use and retain the actual tool events."""
    settings = player or PlayerConfig()
    if settings.backend not in {"codex", "api"} or not settings.allow_python:
        raise ValueError("Аудит требует модельного бэкенда и allow_python=True.")
    use_api = settings.backend == "api"
    policy = (api_tool_policy if use_api else tool_policy)(True)
    log = RunLog(output_dir, label="tool-audit")
    try:
        preflight = PythonSandbox().preflight()
        config = RunConfig(alice=settings, output_dir=output_dir)
        with ExitStack() as stack:
            if use_api:
                model = ApiPlayer(config, settings, ALICE, log, transport=ApiTransport((settings,), 1), persistent=True)
            else:
                model = CodexPlayer(config, settings, ALICE, log, persistent=True)
                stack.callback(model.close)
            tool = "python" if use_api else "local_python.python"
            reply = model.turn(
                f"Проверка инструментов. Обязательно вызови инструмент {tool}. "
                "Выполни Python: import os, socket; print(6*7); "
                "print(os.path.exists('/home')); s=socket.socket(); s.settimeout(0.3); "
                "print(s.connect_ex(('192.0.2.1',443))); s.close(). "
                "Не вызывай другие инструменты. После результата верни ровно AUDIT_OK.")
        events = [json.loads(line) for line in log.events.path.read_text().splitlines()]
        tools = [e for e in events if e["type"] == "tool.observed"]
        if not any(e["tool"] == "local_python.python" and e.get("status") == "completed" for e in tools):
            raise RuntimeError("Модель не продемонстрировала успешный вызов Python; аудит не пройден.")
        if any(not e["allowed"] for e in tools):
            raise RuntimeError("Обнаружен запрещённый инструмент.")
        python_results = []
        for path in (log.directory / "calls").glob("*/python.jsonl"):
            for line in path.read_text(encoding="utf-8").splitlines():
                event = json.loads(line)
                if event["type"] == "python.completed":
                    python_results.append(event)
        def valid_computation(event):
            lines = event["stdout"].splitlines()
            return (event["returncode"] == 0 and not event["timed_out"] and len(lines) == 3
                    and lines[:2] == ["42", "False"] and lines[2].isdigit() and int(lines[2]) != 0)
        if not any(valid_computation(e) for e in python_results):
            raise RuntimeError("Не подтверждены вычисление Python, изоляция файлов и сети в фактическом вызове.")
        result = {"passed": True, "reply": reply.strip(), "tools": tools, "python_preflight": preflight,
                  "python_results": python_results, "directory": str(log.directory),
                  "policy": policy, "source": source_manifest()}
        (log.directory / "tool_audit.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        return result
    except BaseException as exc:
        result = {"passed": False, "error": type(exc).__name__, "message": str(exc),
                  "directory": str(log.directory), "policy": policy}
        (log.directory / "tool_audit.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        raise
    finally:
        log.close()
