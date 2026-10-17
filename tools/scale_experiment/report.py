"""TEST scale experiment: compare replay rounds across scale roots.

Usage: report.py ROOT/RUN [ROOT/RUN ...]  (each a ``runs/<label>`` directory)
Prints round totals, failed requests, the slowest requests side by side and
scale-sensitive counts read from saved warm-round bodies.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

COUNT_FIELDS = {
    "/api/question-bank/skill-index?curriculum_volume_id=bnu24-math-g8-upper": ("question_count",),
    "/api/question-bank/chapter-exam-profile?curriculum_volume_id=bnu24-math-g8-upper":
        ("counted_question_count", "merged_groups"),
    "/api/question-bank/repair-preview?": ("scanned_count", "question_count", "repairable_count"),
    "/api/question-bank/papers?include_analysis=false": ("total",),
    "/api/question-bank/questions?page=1&page_size=20&compact=true&difficulty_min=1": ("total",),
    "/api/question-assembly/assistant/candidates": ("candidate_total",),
}


def load(run: Path, name: str) -> dict | None:
    path = run / f"round_{name}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def main() -> None:
    runs = [Path(arg) for arg in sys.argv[1:]]
    labels = [f"{run.parents[1].name}/{run.name}" for run in runs]
    print("label".ljust(26), "round".ljust(8), "wall_s".rjust(8), "ok/n".rjust(8),
          "peak_priv_MB".rjust(13), "min_avail_MB".rjust(13))
    rounds = {}
    for label, run in zip(labels, runs):
        for name in ("cold", "warm", "restart"):
            data = load(run, name)
            if data is None:
                continue
            rounds[(label, name)] = data
            ok = sum(r.get("status") == 200 for r in data["results"])
            mem = data["memory"]
            print(label.ljust(26), name.ljust(8), f"{data['wall_ms'] / 1000:8.1f}",
                  f"{ok}/{data['planned']}".rjust(8), str(mem["max_private_mb"]).rjust(13),
                  str(mem["min_system_available_mb"]).rjust(13), mem["aborted"] or "")
    for (label, name), data in rounds.items():
        for row in data["results"]:
            if row.get("status") != 200:
                print("  FAIL", label, name, row["index"], row.get("status"),
                      row.get("error", "")[:80], row["path"][:80])
    for name in ("cold", "restart"):
        present = [(label, rounds[(label, name)]) for label in labels if (label, name) in rounds]
        if not present:
            continue
        print(f"\n== slowest in {name} (fresh ms) ==")
        first = present[0][1]["results"]
        order = sorted(range(len(first)), key=lambda i: -max(
            (d["results"][i]["fresh_ms"] for _, d in present if i < len(d["results"])), default=0))
        print("  " + "".join(label.split("/")[0].rjust(10) for label, _ in present))
        for i in order[:14]:
            cells = "".join(
                str(d["results"][i]["fresh_ms"] if i < len(d["results"]) else "-").rjust(10)
                for _, d in present)
            row = first[i]
            print(f"  {cells}  #{i} {row['method']} {row['path'][:88]}")
    print("\n== scale-sensitive counts (warm bodies) ==")
    specs = rounds[(labels[0], "warm")]["results"] if (labels[0], "warm") in rounds else []
    for i, row in enumerate(specs):
        fields = next((f for prefix, f in COUNT_FIELDS.items() if row["path"].startswith(prefix)), None)
        if not fields:
            continue
        values = []
        for run in runs:
            body = run / "bodies_warm" / f"{i:03d}.json"
            data = json.loads(body.read_bytes()) if body.is_file() else {}
            values.append({f: data.get(f) for f in fields} if isinstance(data, dict) else None)
        print(f"  #{i} {row['path'][:70]}  {values}")


if __name__ == "__main__":
    main()
