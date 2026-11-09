"""Dump per-card stage counts (before=formal mirror, after=proto) for audit."""
import json
import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))

DATA = ROOT / "user_data"
GRADING = DATA / "databases" / "grading_system.db"
BANK = DATA / "databases" / "question_bank.db"
OUT = ROOT / ".audit" / "TEST-review-lesson-v3-20261109"

from backend.media.service import ReviewMediaService  # noqa: E402
from backend.repositories.grading_database import open_grading_repositories  # noqa: E402

import improve  # noqa: E402

gc = sqlite3.connect(GRADING.resolve().as_uri() + "?mode=ro", uri=True)
gc.row_factory = sqlite3.Row
gc.execute("PRAGMA query_only=ON")
bc = sqlite3.connect(BANK.resolve().as_uri() + "?mode=ro", uri=True)
bc.row_factory = sqlite3.Row
bc.execute("PRAGMA query_only=ON")
db = open_grading_repositories(GRADING, external_connection=gc)
media = ReviewMediaService(db, data_root=DATA, exams_dir=DATA / "exams",
                           templates_dir=DATA / "templates", enable_crop_cache=False)
improve.configure(db, bc, gc, media)

result = {}
for sid in (int(x) for x in sys.argv[1:] or ("11",)):
    res = improve.prepare(sid)
    before = {cid: improve._formal_stage_count(c)
              for cid, c in res["before"]["cards"].items()}
    after = {cid: (c.get("proto") or {}).get("stage_count", 0)
             for cid, c in res["after"]["cards"].items()}
    result[str(sid)] = {"before": before, "after": after, "stats": res["stats"]}
    print(sid, "before cards", len(before), "after cards", len(after),
          "stages", res["stats"]["stages_before"], "->", res["stats"]["stages_after"])

OUT.mkdir(parents=True, exist_ok=True)
(OUT / "stage_counts.json").write_text(
    json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
print("wrote", OUT / "stage_counts.json")
gc.close()
bc.close()
