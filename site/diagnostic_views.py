"""Render per-game classifications and combine explicitly paired sample partitions."""
from collections import Counter
from html import escape
import json
from urllib.parse import quote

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
    return f"""<aside class="sample" aria-label="Пояснение к выборке">
      <h2>Пояснение к выборке</h2>
      <p>В двух прогонах проверено {total} пар. Консистентность — {totals['joint_accuracy']} из {total},
      согласованность с протоколом — {totals['exact_execution']} из {total}.</p>
      <p>{escape(note)}</p>
      <p>{' · '.join(links)}</p>
    </aside>"""
