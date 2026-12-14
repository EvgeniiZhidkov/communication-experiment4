"""Classify the first local error of each game without changing its score."""
from collections import Counter
import json


def format_reason(raw):
    if raw == "[Недоступный инструмент]":
        return "unavailable_tool"
    if not isinstance(raw, str):
        return "invalid_format"
    text = raw.strip()
    try:
        obj, end = json.JSONDecoder().raw_decode(text)
    except ValueError:
        return "invalid_json"
    if end != len(text):
        return "trailing_content"
    if not isinstance(obj, dict):
        return "invalid_format"
    if "action" not in obj:
        return "missing_action"
    if obj["action"] not in ("SEND_0", "SEND_1", "LISTEN", "ANSWER_0", "ANSWER_1"):
        return "invalid_action"
    return "invalid_format"


def records(path, kind):
    with path.open(encoding="utf-8") as source:
        for line in source:
            row = json.loads(line)
            if row["type"] == kind:
                yield row


def breakdown(journal, summary):
    report = journal.with_name("report.jsonl")
    if not report.exists() or not summary.get("joint_accuracy", {}).get("total"):
        return None
    with journal.open(encoding="utf-8") as source:
        header = json.loads(next(source))
    indices = header.get("config", {}).get("case_indices")
    raw = {}
    calculations = journal.with_name("calculations.jsonl")
    if calculations.exists() and summary.get("first_errors", {}).get("invalid_format"):
        for item in records(calculations, "decision.calculation_invalid"):
            key = (item.get("case_index"), item.get("repeat"), item["round"], item["role"])
            raw[key] = item.get("raw_reply")
    errors = []
    games = records(journal, "episode")
    scores = records(report, "episode")
    total = 0
    for total, (game, score) in enumerate(zip(games, scores, strict=True), 1):
        if any(game.get(k) != score.get(k) for k in ("x", "y", "repeat")):
            raise ValueError(f"Journal and report disagree at game {total} in {journal}")
        error = score.get("first_local_error")
        if not error:
            continue
        index = game.get("case_index")
        case = indices[index] if indices and index is not None else index + 1 if index is not None else None
        reason = error["error"]
        if reason == "invalid_format":
            category = "format"
            reason = format_reason(raw.get((index, game.get("repeat"), error["round"], error["role"])))
        elif reason in ("wrong_action", "wrong_phase", "wrong_answer"):
            category = "execution"
        else:
            category = "other"
        errors.append(dict(game=total, case=case, repeat=game.get("repeat", 1), role=error["role"],
                           round=error["round"], category=category, reason=reason,
                           expected=error.get("expected_from_actual_history") or error.get("expected"),
                           actual=error.get("actual") if category == "execution" else None,
                           joint_correct=score["joint_correct"]))
    if total != summary["joint_accuracy"]["total"] or len(errors) != sum(summary["first_errors"].values()):
        raise ValueError(f"Error counts disagree with summary in {journal}")
    return dict(total=total, counts=dict(Counter(e["category"] for e in errors)),
                reasons=dict(Counter(e["reason"] for e in errors)), first_errors=errors)
