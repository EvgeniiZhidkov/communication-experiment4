"""Build the E4 dashboard and protocol viewers from the experiment archive."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from html import escape
import json
import os
from pathlib import Path
import re
import shutil
import sys
from urllib.parse import quote
from zoneinfo import ZoneInfo


MOSCOW = ZoneInfo("Europe/Moscow")
SITE = Path(__file__).resolve().parent
ROOT = SITE.parent
RUNS = ROOT / "runs"
PUBLIC_FILES = ("manifest.json", "report.jsonl", "calculations.jsonl", "deviation_explanations.jsonl")
PLAYER_LABELS = {"Alice": "Алиса", "Bob": "Боб"}
MODEL_LABELS = {
    "deepseek-flash": "DeepSeek-V4.1-Flash-1017",
    "deepseek-v4.1-flash-1017": "DeepSeek-V4.1-Flash-1017",
}
OLD_LINKS = {
    "e4_ip-silence_n4_seed42_20261117T152217_079029Z_7144d9f1": "ip-n4",
    "e4_eq-silence_n4_seed42_20261117T163132_834171Z_ab15fbd6": "eq-n4",
}
sys.path.insert(0, str(ROOT))

from halfduplex import analyze_run, export_protocols


@dataclass
class Run:
    journal: Path
    folder: Path
    header: dict
    summary: dict
    started: datetime
    plot: Path | None

    @property
    def slug(self):
        return "--".join(self.folder.parts)

    @property
    def has_viewer(self):
        return self.summary.get("joint_accuracy", {}).get("total", 0) > 0


def run_start(header, journal):
    if header.get("time_utc"):
        return datetime.fromisoformat(header["time_utc"].replace("Z", "+00:00"))
    stamp = re.search(r"\d{8}T\d{6}", journal.as_posix())
    if stamp:
        return datetime.strptime(stamp[0] + "Z", "%Y%m%dT%H%M%S%z")
    raise ValueError(f"No timestamp in {journal}")


def collect_runs(root):
    journals = []
    for directory, children, files in os.walk(root):
        children[:] = [child for child in children if not child.startswith(".")
                       and child not in {"calls", "sessions", "protocols", "source"}]
        folder = Path(directory)
        if "journal.jsonl" in files:
            journals.append(folder / "journal.jsonl")
        else:
            journals.extend(folder / name for name in files if name.startswith("experiment4_episode_")
                            and name.endswith(".jsonl") and "_analysis_" not in name)

    runs, seen = [], set()
    for journal in sorted(journals, key=lambda path: (len(path.relative_to(root).parts), path)):
        raw = journal.read_bytes()
        if not raw.strip():
            continue
        digest = sha256(raw).digest()
        if digest in seen:
            continue
        seen.add(digest)
        with journal.open(encoding="utf-8", errors="surrogateescape") as source:
            header = json.loads(source.readline())
            summary_file = journal.with_name("summary.json")
            if summary_file.is_file():
                summary = json.loads(summary_file.read_text(encoding="utf-8"))
            else:
                source.seek(0)
                summary = analyze_run(source)
        folder = journal.parent.relative_to(root)
        plot = journal.with_name("plots.png")
        if not plot.is_file() and journal.name != "journal.jsonl":
            plot = journal.with_name(f"{journal.stem}_plots.png")
        runs.append(Run(journal, folder, header, summary, run_start(header, journal),
                        plot if plot.is_file() else None))
    return sorted(runs, key=lambda run: (run.started, run.slug), reverse=True)


def write_viewer(journal, target, back, report):
    export_protocols(journal, output_dir=target, formats=("svg",), results_url=back, report_path=report,
                     model_labels=MODEL_LABELS)


def publish_run(output, run):
    relative = Path("runs") / run.folder
    target = output / relative
    target.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(run.journal, target / "journal.jsonl")
    (target / "summary.json").write_text(json.dumps(run.summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    available = []
    for name in PUBLIC_FILES:
        source = run.journal.with_name(name)
        if source.is_file() and source.stat().st_size:
            shutil.copyfile(source, target / name)
            available.append(name)
    if run.plot:
        shutil.copyfile(run.plot, target / "plots.png")
    return quote(relative.as_posix(), safe="/") + "/", available


def ratio(metric):
    return f"{metric['count']}/{metric['total']}" if metric["total"] else "—"


def render_rate(metric):
    if not metric or not metric["total"]:
        return '<td class="numeric missing" data-value="">—</td>'
    value = metric["count"] / metric["total"]
    return f'<td class="numeric" data-value="{value}">{ratio(metric)}</td>'


def run_statuses(run):
    statuses = []
    summary = run.summary
    if not summary.get("run_complete", True):
        statuses.append(("Прерван", "Прерван"))
    if count := summary.get("timed_out_episodes"):
        statuses.append(("Таймауты", f"Таймауты · {count}"))
    if count := summary.get("api_failed_episodes"):
        statuses.append(("Ошибки API", f"Ошибки API · {count}"))
    if "joint_accuracy" in summary and not run.has_viewer:
        statuses.append(("Нет игр", "Нет игр"))
    return statuses or [("Завершён", "Завершён")]


def render_files(run, url, available, settings):
    downloads = [("journal.jsonl", "Журнал JSONL"), ("summary.json", "Сводка JSON")]
    if "calculations.jsonl" in available:
        downloads.append(("calculations.jsonl", "Расчёты"))
    if "deviation_explanations.jsonl" in available:
        downloads.append(("deviation_explanations.jsonl", "Разбор ошибок"))
    links = "".join(f'<a href="{url}{name}" download>{label}</a>' for name, label in downloads)
    if run.plot:
        links += f'<a href="{url}plots.png" data-preview="plot">График PNG</a>'
    facts = []
    if selected := settings.get("case_indices"):
        facts.append(("Пары из выборки", ", ".join(map(str, selected))))
    if run.header.get("mode") == "step":
        for key, label in (("next_action_accuracy", "Правильные ходы"),
                           ("output_accuracy", "Правильные ответы"), ("decision_accuracy", "Все решения")):
            facts.append((label, ratio(run.summary[key])))
    metadata = "".join(f'<div><dt>{key}</dt><dd>{escape(value)}</dd></div>' for key, value in facts)
    facts_list = f'<dl class="file-facts">{metadata}</dl>' if metadata else ""
    return f'<details class="run-files"><summary>Открыть</summary><div class="file-links">{links}</div>{facts_list}</details>'


def publish_prompts(run, output):
    source = run.journal.with_name("prompts.json")
    if not source.is_file():
        return ""
    prompts = json.loads(source.read_text(encoding="utf-8"))
    if not prompts:
        return ""
    entries, plain = [], []
    for prompt in prompts:
        role = PLAYER_LABELS[prompt["role"]]
        context = f'Пара {prompt["case"]} · повтор {prompt["repeat"]} · раунд {prompt["round"]}'
        prompt_text = prompt["text"]
        entries.append(f'<div data-role="{role}" data-context="{escape(context)}">{escape(prompt_text)}</div>')
        plain.append(f"{role} — {context}\n\n{prompt_text}")
    target = output / "runs" / run.folder / "prompts.txt"
    target.write_text("\n\n".join(plain), encoding="utf-8")
    return '<template class="prompt-data">' + "".join(entries) + "</template>"


def render_run_row(run, url, available, prompt_data):
    settings = run.header.get("config", run.header)
    experiment = escape(run.header.get("experiment") or "E4 · Исполнение полудуплексных протоколов")
    scenario = run.header["function"].upper()
    length = run.header["n"]
    channel = run.header["channel"]
    seed = settings.get("seed")
    models = {}
    for role, name in (("alice", "Алиса"), ("bob", "Боб")):
        if isinstance(player := settings.get(role), dict):
            if model := player.get("model") or player.get("backend"):
                models[name] = model
    requested_models = list(dict.fromkeys(models.values()))
    models = {role: MODEL_LABELS.get(model, model) for role, model in models.items()}
    model_names = list(dict.fromkeys(models.values()))
    if len(model_names) > 1:
        model_cell = "".join(f'<span><small>{role}</small> {escape(model)}</span>' for role, model in models.items())
    else:
        model_cell = escape(model_names[0]) if model_names else "—"
    model_data = escape(json.dumps(model_names, ensure_ascii=False))
    requested_model_data = escape(json.dumps(requested_models, ensure_ascii=False))

    protocol = run.header.get("protocol")
    notes = []
    if protocol and protocol != "specialized":
        notes.append(f'<span class="run-note">{escape(protocol)}</span>')
    if run.header.get("mode") == "step":
        notes.append('<span class="run-note">Отдельные ходы</span>')
    actions = []
    if run.has_viewer:
        actions.append(f'<a class="rounds-link" href="{url}rounds/index.html">Раунды</a>')
    if prompt_data:
        actions.append(f'<a href="{url}prompts.txt" data-preview="prompt">Промпт</a>')
    else:
        actions.append('<span class="run-note">Промпт не сохранён</span>')
    notes.append(f'<div class="run-actions">{"".join(actions)}</div>{prompt_data}')

    started = run.started.astimezone(MOSCOW)
    alias = OLD_LINKS.get(run.slug)
    alias_attribute = f' data-alias="{alias}"' if alias else ""
    statuses = run_statuses(run)
    status_text = "".join(f'<span data-status="{label}">{value}</span>' for label, value in statuses)
    status_class = "run-status" if statuses[0][0] == "Завершён" else "run-status run-issue"
    mean = run.summary.get("mean_rounds")
    rounds = f"{mean:.2f}".rstrip("0").rstrip(".").replace(".", ",") if mean is not None else "—"
    run_label = f"{scenario} · n={length} · {started:%d.%m.%Y %H:%M} МСК"
    if model_names:
        run_label += " · " + " / ".join(model_names)
    files = render_files(run, url, available, settings)
    return f'''<tr id="{escape(run.slug)}" data-models="{model_data}" data-date="{started.date()}"
      data-requested-models="{requested_model_data}"
      data-run-label="{escape(run_label)}"{alias_attribute}>
      <th scope="row" data-value="{scenario}" tabindex="-1"><span class="scenario">{scenario}</span>{"".join(notes)}</th>
      <td class="experiment" data-value="{experiment}">{experiment}</td>
      <td class="numeric" data-value="{length}">{length}</td>
      <td class="channel" data-value="{escape(channel)}">{escape(channel)}</td>
      <td class="models" data-value="{escape(" / ".join(model_names))}">{model_cell}</td>
      <td class="numeric" data-value="{seed if seed is not None else ""}">{seed if seed is not None else "—"}</td>
      <td class="run-time" data-value="{started.timestamp()}"><time datetime="{started.isoformat()}">{started:%d.%m.%Y} <span>{started:%H:%M}</span></time></td>
      {render_rate(run.summary.get("joint_accuracy"))}
      {render_rate(run.summary.get("exact_execution"))}
      <td class="numeric" data-value="{mean if mean is not None else ""}">{rounds}</td>
      <td class="{status_class}" data-value="{statuses[0][0]}">{status_text}</td>
      <td>{files}</td>
    </tr>'''


def old_redirect(output, slug, url):
    target = output / "protocols" / slug
    target.mkdir(parents=True, exist_ok=True)
    address = f"../../{url}rounds/index.html"
    (target / "index.html").write_text(
        f'<!doctype html><html lang="ru"><meta charset="utf-8"><title>Протокол обмена</title>'
        f'<meta http-equiv="refresh" content="0; url={address}">'
        f'<a href="{address}">Открыть разбор раундов</a></html>', encoding="utf-8")


def write_project(output):
    source = (ROOT / "communication_complexity_final (1).html").read_text(encoding="utf-8")
    style = """<style>
      html { scroll-padding-top: 3.75rem; }
      .project-nav { position: sticky; top: 0; z-index: 5; margin: 0; padding: 0 1.5rem;
        background: #f3f7f8; border-bottom: 1px solid #9dafae; min-height: 3.5rem; align-items: center; }
      .project-nav a { color: #145449; font-weight: 600; }
      @media print { .project-nav { display: none; } }
    </style>"""
    nav = '<nav class="project-nav" aria-label="Навигация сайта"><a href="index.html#results">← К прогонам</a></nav>'
    html = source.replace("</head>", f"{style}\n</head>", 1).replace("<body>", f"<body>\n{nav}", 1)
    (output / "project.html").write_text(html, encoding="utf-8")


def build(output):
    output.mkdir(parents=True, exist_ok=True)
    rows, viewers = [], []
    for run in collect_runs(RUNS):
        url, available = publish_run(output, run)
        rows.append(render_run_row(run, url, available, publish_prompts(run, output)))
        if run.has_viewer:
            target = output / "runs" / run.folder / "rounds"
            back = Path(os.path.relpath(output / "index.html", target)).as_posix() + f"#{quote(run.slug)}"
            settings = run.header.get("config", run.header)
            players = settings.get("alice"), settings.get("bob")
            api_run = any(isinstance(player, dict) and player.get("backend") == "api" for player in players)
            report = run.journal.with_name("report.jsonl") if api_run and "report.jsonl" in available else None
            viewers.append((run.journal, target, back, report))
            if alias := OLD_LINKS.get(run.slug):
                old_redirect(output, alias, url)

    template = (SITE / "index.html").read_text(encoding="utf-8")
    for asset in ("style.css", "app.js"):
        version = sha256((SITE / asset).read_bytes()).hexdigest()[:12]
        template = template.replace(f'"{asset}"', f'"{asset}?v={version}"')
    html = template.replace("<!-- RUN_ROWS -->", "\n".join(rows) or
                            '<tr><td colspan="12">В архиве пока нет прогонов.</td></tr>')
    (output / "index.html").write_text(html, encoding="utf-8")
    for name in ("style.css", "app.js"):
        shutil.copyfile(SITE / name, output / name)
    write_project(output)
    (output / ".nojekyll").touch()
    print(f"Обновляю разбор раундов для {len(viewers)} прогонов", flush=True)
    if viewers:
        with ProcessPoolExecutor(max_workers=min(4, len(viewers))) as pool:
            futures = [pool.submit(write_viewer, *viewer) for viewer in viewers]
            for result in futures:
                result.result()
    print(f"Готово: {len(rows)} прогонов в {output}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=SITE / "dist")
    output = parser.parse_args().output.resolve()
    if SITE.is_relative_to(output) or RUNS.is_relative_to(output) or output.is_relative_to(RUNS):
        parser.error("--output must be outside the site source and run archive")
    build(output)


if __name__ == "__main__":
    main()
