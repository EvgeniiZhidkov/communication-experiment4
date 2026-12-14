import json
from pathlib import Path
import unittest

from halfduplex.diagnostics import breakdown, format_reason


class DiagnosticsTests(unittest.TestCase):
    def test_strict_format(self):
        for raw, reason in [
            ('{"action":"LISTEN"}</br>', "trailing_content"),
            ('{"calculation":"..."}', "missing_action"),
            ('{"action":"LISTEN because ..."}', "invalid_action"),
            ('[Недоступный инструмент]', "unavailable_tool"),
            ('{', 'invalid_json'),
        ]:
            with self.subTest(raw=raw):
                self.assertEqual(format_reason(raw), reason)

    def test_pilot_and_main_sample(self):
        root = Path(__file__).resolve().parents[2]
        group = json.loads((root / "site/series.json").read_text(encoding="utf-8"))[0]
        seen = set()
        for name, counts in zip(group["runs"], [(1, 1), (15, 6)], strict=True):
            folder = root / "runs" / name
            summary = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
            manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
            indices = manifest["config"]["case_indices"]
            self.assertTrue(seen.isdisjoint(indices))
            seen.update(indices)
            report = breakdown(folder / "journal.jsonl", summary)
            self.assertEqual(report["counts"], dict(zip(("format", "execution"), counts)))
            with (folder / "report.jsonl").open(encoding="utf-8") as source:
                games = [row for row in map(json.loads, source) if row["type"] == "episode"]
            for error in report["first_errors"]:
                game = games[error["game"] - 1]
                self.assertEqual(manifest["pairs"][indices.index(error["case"])], [game["x"], game["y"]])
        self.assertEqual(seen, set(range(1, 101)))
