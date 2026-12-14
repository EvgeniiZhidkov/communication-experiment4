"""Render per-game classifications and combine explicitly paired sample partitions."""
from collections import Counter
from html import escape
import json
from urllib.parse import quote

REASONS = {
    "trailing_content": "Лишний текст после JSON",
    "missing_action": "Нет поля action",
    "invalid_action": "Недопустимое значение action",
    "unavailable_tool": "Недоступный инструмент",
    "invalid_json": "Некорректный JSON",
    "invalid_format": "Неверный формат ответа",
    "wrong_action": "Неверный ход",
    "wrong_answer": "Неверный ответ",
    "wrong_phase": "Неверный момент ответа",
    "invalid_history": "Некорректная история",
}


def combine(runs):
    seen, pairs = set(), set()
    counts = Counter()
    baseline = None
    for run in runs:
        settings = run.header["config"]
        shared = {k: v for k, v in settings.items() if k not in ("case_indices", "jobs", "api_max_in_flight")}
        if baseline is not None and shared != baseline:
            raise ValueError("Incompatible series settings")
        baseline = shared
        indices = settings["case_indices"]
        manifest = json.loads(run.journal.with_name("manifest.json").read_text(encoding="utf-8"))
        inputs = manifest["pairs"]
        summary = run.summary
        if not summary["run_complete"] or len(inputs) != len(indices) or len(inputs) != summary["joint_accuracy"]["total"]:
            raise ValueError("Incomplete sample")
        seen.update(indices)
        pairs.update(map(tuple, inputs))
        counts.update(run.diagnostics["counts"])
        for key in ("joint_accuracy", "exact_execution"):
            counts[key] += summary[key]["count"]
        counts["total"] += len(inputs)
    if seen != set(range(1, baseline["case_limit"] + 1)) or len(pairs) != counts["total"] or len(seen) != counts["total"]:
        raise ValueError("Missing or repeated pairs in sample")
    return dict(counts)


def render_series(run, root):
    if not run.series:
        return ""
    totals, members, note = run.series
    total = totals["total"]
    links = []
    for item in members:
        indices = item.header["config"]["case_indices"]
        label = f'Пары {indices[0]}–{indices[-1]}'
        if item is run:
            links.append(f'<strong>{label}</strong>')
        else:
            links.append(f'<a href="{root}runs/{quote(item.folder.as_posix())}/index.html">{label}</a>')
    return f"""<section class="sample">
      <h2>Вся выборка · {total} пар</h2>
      <p>Оба ответа верны в {totals['joint_accuracy']} из {total} игр, точное исполнение — в {totals['exact_execution']} из {total}.
      Первые ошибки по типу — формат и инструменты ({totals.get('format', 0)}), исполнение ({totals.get('execution', 0)}).</p>
      <p>{' · '.join(links)}</p>
      <p class="subtitle">{escape(note)}</p>
    </section>"""


def render_errors(report):
    if not report or not report["first_errors"]:
        return ""
    rows = []
    for category, label in (("format", "Формат и инструменты"), ("execution", "Исполнение"), ("other", "Прочее")):
        items = [e for e in report["first_errors"] if e["category"] == category]
        if not items:
            continue
        reasons = Counter(REASONS.get(e["reason"], e["reason"]) for e in items)
        details = " · ".join(f"{escape(name)} — {number}" for name, number in reasons.most_common())
        entries = []
        for e in sorted(items, key=lambda x: (x["case"] or x["game"], x["repeat"])):
            role = "Алиса" if e["role"] == "Alice" else "Боб"
            text = escape(REASONS.get(e["reason"], e["reason"]))
            if e["actual"]:
                text += f' · {escape(e["actual"])} вместо {escape(e["expected"] or "—")}'
            case = f'Пара {e["case"]}' if e["case"] else f'Игра {e["game"]}'
            if e["repeat"] > 1:
                case += f' · повтор {e["repeat"]}'
            entries.append(f'<li><a href="rounds/index.html?game={e["game"]}">{case}</a>'
                           f'<span>{role} · раунд {e["round"]}</span><span>{text}</span></li>')
        rows.append(f'<details><summary>{label} · {len(items)} из {report["total"]}</summary>'
                    f'<p>{details}</p><ul>{"".join(entries)}</ul></details>')
    return '<section class="errors"><h2>Первая ошибка в каждой игре</h2>' + "".join(rows) + '</section>'
