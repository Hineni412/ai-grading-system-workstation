import sqlite3, os, gzip, sys
from pathlib import Path
root = Path(sys.argv[1]).resolve()
data = root / "data"
others = [os.path.abspath("user_data"), str(Path(".test-runs/TEST-scale-20261016/base/data").resolve())]
needles = [v for o in others for v in (o, o.replace("\\", "\\\\"), o.replace("\\", "/"))]
for db in ["grading_system.db", "question_bank.db"]:
    c = sqlite3.connect(f"file:{(data / 'databases' / db).as_posix()}?mode=ro", uri=True)
    for (t,) in c.execute("select name from sqlite_master where type='table'"):
        for col in [r[1] for r in c.execute(f'pragma table_info("{t}")')]:
            for nd in needles:
                n = c.execute(f'select count(*) from "{t}" where typeof("{col}")=\'text\' and instr("{col}", ?) > 0', (nd,)).fetchone()[0]
                if n: print("DB foreign path:", db, t, col, n)
    c.close()
hits = 0
for p in data.rglob("*"):
    name = p.name.lower()
    if not p.is_file() or not name.endswith((".json", ".json.gz", ".yaml", ".yml", ".txt", ".md", ".csv", ".jsonl")): continue
    raw = p.read_bytes()
    if name.endswith(".gz"):
        try: raw = gzip.decompress(raw)
        except Exception: continue
    if any(nd in raw.decode("utf-8", "ignore") for nd in needles):
        hits += 1
        if hits <= 5: print("file foreign path:", p.relative_to(data))
print("files with foreign path:", hits)
