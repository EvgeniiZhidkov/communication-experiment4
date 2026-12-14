"""Experiment settings are data; notebooks contain no simulation logic."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from math import isfinite
from pathlib import Path
import re
from urllib.parse import urlsplit

from .core import validate_inputs
from .protocols import Protocol, get_protocol, resolve_selection


@dataclass(frozen=True)
class PlayerConfig:
    backend: str = "codex"  # codex, api, python (reference), manual
    model: str | None = None  # None = the CLI's built-in default, not user config
    reasoning_effort: str | None = None
    timeout_seconds: float | None = 120
    allow_python: bool = True
    api_base_url: str | None = None
    api_key_env: str | None = None
    api_provider: str | None = None
    api_json_mode: bool = False  # request JSON only for structured moves

    def __post_init__(self):
        if self.backend not in {"codex", "api", "python", "manual"}:
            raise ValueError(f"Неизвестный backend: {self.backend}")
        timeout = self.timeout_seconds
        if not (self.backend == "api" and timeout is None) and (
            not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not isfinite(timeout) or timeout <= 0
        ):
            raise ValueError("Таймаут должен быть положительным конечным числом. Для API допустимо значение None.")
        if not isinstance(self.api_json_mode, bool):
            raise ValueError("api_json_mode должно быть логическим значением.")
        if not isinstance(self.allow_python, bool):
            raise ValueError("allow_python должно быть логическим значением True или False.")
        if self.reasoning_effort not in {None, "minimal", "low", "medium", "high", "xhigh"}:
            raise ValueError("Неизвестный уровень reasoning_effort.")
        if self.backend == "api":
            if not isinstance(self.model, str) or not self.model.strip():
                raise ValueError("backend='api' требует идентификатор model.")
            if not isinstance(self.api_base_url, str) or not self.api_base_url:
                raise ValueError("backend='api' требует api_base_url.")
            url = urlsplit(self.api_base_url)
            if (url.scheme not in {"http", "https"} or not url.hostname or url.username is not None
                    or any(char in "?#" or char.isspace() for char in self.api_base_url)):
                raise ValueError("api_base_url должен быть HTTP(S)-адресом без логина, ключа и query-параметров.")
            if self.api_key_env is not None:
                if not isinstance(self.api_key_env, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", self.api_key_env):
                    raise ValueError("api_key_env должен содержать имя переменной среды с ключом API.")
                if url.scheme != "https" and url.hostname not in {"localhost", "127.0.0.1", "::1"}:
                    raise ValueError("Для передачи ключа API на удалённый сервер нужен HTTPS.")
            if self.api_provider is not None and (
                not isinstance(self.api_provider, str) or not self.api_provider.strip()
            ):
                raise ValueError("api_provider должен содержать непустой идентификатор маршрута API.")


@dataclass(frozen=True)
class RunConfig:
    protocol: str = "specialized"  # baseline or specialized
    n: int = 5
    experiment: str = "episode"  # episode or step; both are E4
    alice: PlayerConfig = field(default_factory=PlayerConfig)
    bob: PlayerConfig = field(default_factory=PlayerConfig)
    task: str | None = None  # defaults to ip; old protocol aliases can supply it
    channel: str | None = None  # defaults to silence; old aliases can supply it
    explanation: str = "prose"
    input_format: str = "bits"  # bits, bit_list, positions
    sampling: str = "uniform"  # uniform, eq_balanced (explicitly a different distribution)
    case_limit: int | None = 15
    case: tuple[str, str] | None = None  # used when case_limit is None
    seed: int = 42
    repeats: int = 1
    round_limit: int | None = None
    output_dir: str | Path = "runs"
    codex_executable: str = "codex"
    fsync: bool = True
    jobs: int = 1
    self_check: bool = False
    explain_deviations: bool = False
    record_calculations: bool = False
    track_bob_accumulator: bool = False
    allow_bob_accumulator_correction: bool = False
    track_alice_second_pass: bool = False
    track_alice_accumulator: bool = False
    universal_prompt: bool = False
    api_max_in_flight: int | None = None
    case_indices: tuple[int, ...] | None = None  # 1-based selection from the generated sample

    def __post_init__(self):
        protocol, task, channel = resolve_selection(self.protocol, self.task, self.channel)
        object.__setattr__(self, "protocol", protocol)
        object.__setattr__(self, "task", task)
        object.__setattr__(self, "channel", channel)
        if not isinstance(self.n, int) or isinstance(self.n, bool) or not 1 <= self.n <= 1024:
            raise ValueError("n должно быть целым числом от 1 до 1024.")
        if self.experiment not in {"episode", "step"}:
            raise ValueError("experiment: episode или step (воспроизведение E4).")
        if not isinstance(self.jobs, int) or isinstance(self.jobs, bool) or self.jobs < 1:
            raise ValueError("jobs должно быть положительным целым числом.")
        if self.api_max_in_flight is not None and (
            type(self.api_max_in_flight) is not int or self.api_max_in_flight < 1
        ):
            raise ValueError("api_max_in_flight должно быть положительным целым числом или None.")
        if self.jobs > 1:
            if self.experiment != "episode":
                raise ValueError("jobs > 1 поддерживается в режиме episode.")
            if any(player.backend == "manual" for player in (self.alice, self.bob)):
                raise ValueError("Для ручного ввода в одном терминале требуется jobs=1.")
        if self.explanation not in {"prose", "pseudocode"}:
            raise ValueError("explanation: prose или pseudocode.")
        if self.input_format not in {"bits", "bit_list", "positions"}:
            raise ValueError("input_format: bits, bit_list или positions.")
        if self.sampling not in {"uniform", "eq_balanced"}:
            raise ValueError("sampling: uniform или eq_balanced.")
        if self.sampling == "eq_balanced" and self.task != "eq":
            raise ValueError("eq_balanced применим только к EQ.")
        if self.case_limit is not None and (
            not isinstance(self.case_limit, int) or isinstance(self.case_limit, bool)
            or not 1 <= self.case_limit <= 4 ** self.n
        ):
            raise ValueError("case_limit должно быть от 1 до 4**n, либо None.")
        if self.case_indices is not None:
            if (self.case_limit is None or not isinstance(self.case_indices, (tuple, list))
                    or not self.case_indices
                    or any(type(index) is not int or not 1 <= index <= self.case_limit for index in self.case_indices)
                    or len(set(self.case_indices)) != len(self.case_indices)):
                raise ValueError("case_indices должен содержать уникальные номера пар от 1 до case_limit.")
            object.__setattr__(self, "case_indices", tuple(self.case_indices))
        if self.sampling == "eq_balanced" and self.case_limit is not None:
            if (self.case_limit + 1) // 2 > 2 ** self.n:
                raise ValueError("Для такого размера сбалансированной выборки недостаточно равных пар.")
        if self.case_limit is None:
            if self.case is None:
                raise ValueError("При case_limit=None задайте case=(x, y).")
            validate_inputs(self.n, *self.case)
        if not isinstance(self.repeats, int) or isinstance(self.repeats, bool) or self.repeats < 1:
            raise ValueError("repeats должно быть положительным целым числом.")
        if self.round_limit is not None and (not isinstance(self.round_limit, int)
                                             or isinstance(self.round_limit, bool) or self.round_limit < 0):
            raise ValueError("round_limit должно быть неотрицательным целым числом.")
        if not isinstance(self.fsync, bool):
            raise ValueError("fsync должно быть логическим значением True или False.")
        if not isinstance(self.self_check, bool) or not isinstance(self.explain_deviations, bool):
            raise ValueError("self_check и explain_deviations должны быть логическими значениями.")
        if not isinstance(self.universal_prompt, bool):
            raise ValueError("universal_prompt должно быть логическим значением.")
        if self.explain_deviations and self.experiment != "episode":
            raise ValueError("explain_deviations поддерживается в режиме episode.")
        if not isinstance(self.record_calculations, bool):
            raise ValueError("record_calculations должно быть логическим значением.")
        if self.record_calculations and not self.universal_prompt and self.implementation.name != "ip_zero":
            raise ValueError("record_calculations поддерживается для ip_zero.")
        if not isinstance(self.track_bob_accumulator, bool):
            raise ValueError("track_bob_accumulator должно быть логическим значением.")
        if self.track_bob_accumulator and (not self.record_calculations or self.experiment != "episode"):
            raise ValueError("track_bob_accumulator требует record_calculations=True в режиме episode.")
        if not isinstance(self.allow_bob_accumulator_correction, bool):
            raise ValueError("allow_bob_accumulator_correction должно быть логическим значением.")
        if self.allow_bob_accumulator_correction and not self.track_bob_accumulator:
            raise ValueError("allow_bob_accumulator_correction требует track_bob_accumulator=True.")
        if not isinstance(self.track_alice_second_pass, bool):
            raise ValueError("track_alice_second_pass должно быть логическим значением.")
        if self.track_alice_second_pass and (not self.record_calculations or self.experiment != "episode"):
            raise ValueError("track_alice_second_pass требует record_calculations=True в режиме episode.")
        if not isinstance(self.track_alice_accumulator, bool):
            raise ValueError("track_alice_accumulator должно быть логическим значением.")
        if self.track_alice_accumulator and (not self.record_calculations or self.experiment != "episode"):
            raise ValueError("track_alice_accumulator требует record_calculations=True в режиме episode.")

    @property
    def implementation(self) -> Protocol:
        return get_protocol(self.protocol, self.task, self.channel)

    @property
    def max_rounds(self) -> int:
        return self.round_limit if self.round_limit is not None else self.implementation.rounds(self.n)

    @property
    def logs_calculations(self) -> bool:
        return self.universal_prompt or self.record_calculations

    def record(self) -> dict:
        result = asdict(self)
        result["output_dir"] = str(self.output_dir)
        return result
