"""Export the first recorded model request per player for selected archived runs."""
import argparse
import json
from pathlib import Path
import re


def first_prompts(directory):
    events = directory / "events.jsonl"
    if not events.is_file():
        return []
    first = {}
    with events.open(encoding="utf-8") as source:
        for line in source:
            event = json.loads(line)
            if event.get("type") != "model.started" or event.get("purpose"):
                continue
            role = event.get("role")
            position = event.get("position", 0)
            call_id = event.get("call_id", "")
            if role not in {"Alice", "Bob"} or not position or not re.fullmatch(r"[a-z0-9_]+", call_id):
                continue
            case = event.get("case_index", 0)
            repeat = event.get("repeat", 1)
            order = (case, repeat, position)
            path = directory / "calls" / call_id / "prompt.txt"
            if (role not in first or order < first[role][0]) and path.is_file():
                first[role] = (order, path)
    return [
        {"role": role, "case": case + 1, "repeat": repeat, "round": position,
         "text": path.read_text(encoding="utf-8")}
        for role, ((case, repeat, position), path) in sorted(first.items())
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", type=Path, nargs="+")
    for directory in parser.parse_args().runs:
        prompts = first_prompts(directory)
        if prompts:
            output = directory / "prompts.json"
            output.write_text(json.dumps(prompts, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(output)


if __name__ == "__main__":
    main()
