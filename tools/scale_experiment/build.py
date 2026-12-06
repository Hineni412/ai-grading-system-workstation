"""TEST scale experiment: isolated, amplified copies of the question bank.

Reads real ``user_data`` only (SQLite backup API, file copies). Writes only
below ``--out``. ``base`` is a 1x copy whose absolute paths point into the
copy; ``--scale N`` clones every paper and question N-1 times with remapped
identifiers so the application treats every clone as a distinct question.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
from question_bank.stored_json import encode_stored_json, stored_json_text
import os
import re
import shutil
import sqlite3
import time
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2]
REAL = PROJECT / "user_data"
TAXONOMY_SRC = Path(os.environ.get("LOCALAPPDATA", "")) / "AIGradingSystem" / "config"
DEFAULT_OUT = PROJECT / ".test-runs" / "TEST-scale-20261016"
Q_OFF = 10_000
P_OFF = 1_000
EXCLUDE_TOP = {"cache", "logs", "backups", "outputs", "ui_optimization_review",
               "runtime_state", "previews", "snapshots", "workspaces", "archives",
               "temp", "databases"}
EXCLUDE_REL = {("reports", ".training_diagnosis")}
SECRET_PREFIXES = ("api_profiles", "model_task_bindings")
TEXT_SUFFIXES = {".json", ".yaml", ".yml", ".txt", ".md", ".csv", ".jsonl"}
HARDLINK_DIRS = ("exams", "templates", "question_bank/raw_papers",
                 "question_bank/extracted_images", "question_bank/personalized_papers",
                 "question_bank/import_staging")


def log(*parts: object) -> None:
    print(time.strftime("%H:%M:%S"), *parts, flush=True)


def needles(src: Path, dst: Path) -> list[tuple[str, str]]:
    a, b = str(src), str(dst)
    return [(a, b), (a.replace("\\", "\\\\"), b.replace("\\", "\\\\")),
            (a.replace("\\", "/"), b.replace("\\", "/"))]


def skip_file(rel: Path) -> bool:
    parts = rel.parts
    if not parts or parts[0] in EXCLUDE_TOP:
        return True
    if len(parts) >= 2 and (parts[0], parts[1]) in EXCLUDE_REL:
        return True
    name = parts[-1].lower()
    return name.startswith(SECRET_PREFIXES) or name.endswith(".lock")


def rewrite_text_files(root: Path, pairs: list[tuple[str, str]]) -> int:
    changed = 0
    for path in root.rglob("*"):
        packed = path.name.lower().endswith(".json.gz")
        if not path.is_file() or (path.suffix.lower() not in TEXT_SUFFIXES and not packed):
            continue
        info = path.stat()
        if info.st_size > 64 * 1024 * 1024 or info.st_nlink > 1:
            continue
        try:
            raw = path.read_bytes()
            text = (gzip.decompress(raw) if packed else raw).decode("utf-8")
        except (UnicodeError, OSError, EOFError):
            continue
        new = text
        for old, rep in pairs:
            new = new.replace(old, rep)
        if new != text:
            encoded = new.encode("utf-8")
            path.write_bytes(gzip.compress(encoded, compresslevel=6, mtime=0) if packed else encoded)
            os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
            changed += 1
    return changed


def rewrite_db_paths(db: Path, pairs: list[tuple[str, str]], *, preserve_versions: bool = False) -> dict[str, int]:
    conn = sqlite3.connect(db)
    counts: dict[str, int] = {}
    try:
        if preserve_versions:
            # Relocating files in a measurement copy does not publish new business data.
            conn.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_TRIGGER, False)
            conn.execute("PRAGMA cache_size=-65536")
        tables = [r[0] for r in conn.execute(
            "select name from sqlite_master where type='table' and name not like 'sqlite_%'")]
        for table in tables:
            for col in [r[1] for r in conn.execute(f'pragma table_info("{table}")')]:
                for old, rep in pairs:
                    cur = conn.execute(
                        f'update "{table}" set "{col}" = replace("{col}", ?, ?) '
                        f"where typeof(\"{col}\")='text' and instr(\"{col}\", ?) > 0",
                        (old, rep, old))
                    if cur.rowcount:
                        key = f"{table}.{col}"
                        counts[key] = counts.get(key, 0) + cur.rowcount
        conn.commit()
        conn.execute("pragma wal_checkpoint(TRUNCATE)")
    finally:
        conn.close()
    return counts


def sqlite_backup(src: Path, dst: Path, *, immutable: bool = False) -> None:
    uri = src.resolve().as_uri() + "?mode=ro" + ("&immutable=1" if immutable else "")
    source = sqlite3.connect(uri, uri=True)
    try:
        source.execute("PRAGMA query_only=ON")
        target = sqlite3.connect(dst)
        try:
            source.backup(target)
            target.execute("pragma wal_checkpoint(TRUNCATE)")
        finally:
            target.close()
    finally:
        source.close()


def build_base(out: Path) -> None:
    data = out / "base" / "data"
    if data.exists():
        raise SystemExit(f"base already exists: {data}")
    log("copy files from", REAL)
    copied = 0
    for path in REAL.rglob("*"):
        rel = path.relative_to(REAL)
        if path.is_dir() or skip_file(rel):
            continue
        target = data / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        copied += 1
    (data / "databases").mkdir(parents=True, exist_ok=True)
    for name in ("grading_system.db", "question_bank.db"):
        log("sqlite backup", name)
        sqlite_backup(REAL / "databases" / name, data / "databases" / name)
    taxonomy = out / "base" / "taxonomy"
    taxonomy.mkdir(parents=True, exist_ok=True)
    for path in TAXONOMY_SRC.glob("taxonomy_state_v2*"):
        if path.is_file() and not path.name.endswith(".lock"):
            shutil.copy2(path, taxonomy / path.name)
    pairs = needles(REAL, data) + needles(TAXONOMY_SRC, taxonomy)
    log("rewrite absolute paths in databases")
    report: dict[str, object] = {
        name: rewrite_db_paths(data / "databases" / name, pairs)
        for name in ("grading_system.db", "question_bank.db")}
    log("rewrite absolute paths in text files")
    report["text_files_changed"] = rewrite_text_files(data, pairs)
    report["taxonomy_files_changed"] = rewrite_text_files(taxonomy, pairs)
    report["files_copied"] = copied
    (out / "base" / "build_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    log("base done", json.dumps(report, ensure_ascii=False)[:800])


def tid(value: object, k: int) -> object:
    if value is None:
        return None
    return hashlib.sha256(f"{value}|TEST-scale-{k}".encode()).hexdigest()


_IMAGE_MARKER = re.compile(r"(\[\[IMAGE:.*?\]\])", re.S | re.I)
_SWAPS: dict[tuple[str, int], str] = {}


def _swap(ch: str, k: int) -> str:
    """Replace about half of the CJK characters, consistently per clone k."""
    code = ord(ch)
    if not 0x4E00 <= code <= 0x9FFF:
        return ch
    key = (ch, k)
    found = _SWAPS.get(key)
    if found is None:
        value = int.from_bytes(hashlib.blake2b(f"{code}:{k}".encode(), digest_size=4).digest(), "big")
        found = ch if value & 1 else chr(0x4E00 + (value >> 1) % 0x5200)
        _SWAPS[key] = found
    return found


def scramble(text: object, k: int) -> object:
    """Make clone text distinct (no near-duplicates) while keeping length and markers."""
    if not isinstance(text, str) or not text:
        return text
    parts = _IMAGE_MARKER.split(text)
    return "".join(part if i % 2 else "".join(_swap(c, k) for c in part)
                   for i, part in enumerate(parts))


def clone_key(key: object, k: int) -> object:
    if not isinstance(key, str):
        return key
    i = key.find("{")
    if i < 0:
        return f"{key}|TEST-scale-{k}"
    return f'{key[:i + 1]}"TEST_scale_clone":{k},{key[i + 1:]}'


_FORMATS = (
    lambda o: json.dumps(o, ensure_ascii=False, separators=(",", ":")),
    lambda o: json.dumps(o, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
    lambda o: json.dumps(o, ensure_ascii=False),
    lambda o: json.dumps(o, ensure_ascii=False, sort_keys=True),
    lambda o: json.dumps(o, separators=(",", ":")),
    lambda o: json.dumps(o, sort_keys=True, separators=(",", ":")),
    lambda o: json.dumps(o),
    lambda o: json.dumps(o, sort_keys=True),
)


class JsonRewriter:
    """Move embedded question ids and known version ids to clone k."""

    def __init__(self, version_ids: set[str]) -> None:
        self.ids = version_ids
        self.unmatched_format = 0

    def _walk(self, value: object, k: int) -> object:
        if isinstance(value, dict):
            out = {}
            for key, item in value.items():
                if key == "question_id" and isinstance(item, int) and not isinstance(item, bool) \
                        and 0 < item < Q_OFF:
                    out[key] = item + k * Q_OFF
                elif key == "question_id" and isinstance(item, str) and item.isdigit() \
                        and 0 < int(item) < Q_OFF:
                    out[key] = str(int(item) + k * Q_OFF)
                else:
                    out[key] = self._walk(item, k)
            return out
        if isinstance(value, list):
            return [self._walk(item, k) for item in value]
        if isinstance(value, str) and value in self.ids:
            return tid(value, k)
        return value

    def __call__(self, text: object, k: int) -> object:
        blob = isinstance(text, (bytes, memoryview))
        if blob:
            text = stored_json_text(text)
        if not isinstance(text, str):
            return text
        try:
            obj = json.loads(text)
        except ValueError:
            return text
        new = self._walk(obj, k)
        for fmt in _FORMATS:
            if fmt(obj) == text:
                return encode_stored_json(fmt(new)) if blob else fmt(new)
        self.unmatched_format += 1
        out = _FORMATS[0](new)
        return encode_stored_json(out) if blob else out


QID = "question_id + :off"
CLONE_SPECS: tuple[tuple[str, str, dict[str, str], tuple[str, ...]], ...] = (
    ("papers", "id < 1000", {
        "id": "id + :poff",
        "title": "title || ' [TEST-scale ' || :k || ']'",
        "content_fingerprint": "CASE WHEN content_fingerprint IS NULL THEN NULL "
                               "ELSE content_fingerprint || ':TEST-scale-' || :k END"}, ()),
    ("questions", "id < 10000", {
        "id": "id + :off",
        "paper_id": "CASE WHEN paper_id IS NULL THEN NULL ELSE paper_id + :poff END",
        "question_text": "sc(question_text, :k)", "answer_text": "sc(answer_text, :k)"}, ()),
    ("question_tags", "question_id < 10000", {"question_id": QID}, ("id",)),
    ("question_analysis_items", "question_id < 10000", {
        "question_id": QID, "criteria_payload_json": "rj(criteria_payload_json, :k)"}, ()),
    ("question_content_index", "question_id < 10000", {
        "question_id": QID, "content_key": "ck(content_key, :k)"}, ()),
    ("question_error_patterns", "question_id < 10000", {"question_id": QID}, ("id",)),
    ("question_fingerprints", "question_id < 10000", {"question_id": QID}, ()),
    ("question_frequency_cache", "question_id < 10000", {"question_id": QID}, ()),
    ("question_part_difficulty_features", "question_id < 10000", {"question_id": QID}, ("id",)),
    ("question_solution_evidence_versions", "question_id < 10000", {
        "evidence_version_id": "tid(evidence_version_id, :k)", "question_id": QID,
        "evidence_json": "rj(evidence_json, :k)"}, ()),
    ("question_scope_summary", "question_id < 10000", {
        "question_id": QID, "evidence_version_id": "tid(evidence_version_id, :k)"}, ()),
    ("evidence_point_knowledge_links", "question_id < 10000", {
        "evidence_version_id": "tid(evidence_version_id, :k)", "question_id": QID}, ()),
    ("training_criterion_versions", "question_id < 10000", {
        "version_id": "tid(version_id, :k)", "question_id": QID,
        "parent_version_id": "tid(parent_version_id, :k)",
        "criteria_json": "rj(criteria_json, :k)"}, ()),
    ("training_criterion_heads", "question_id < 10000", {
        "question_id": QID, "current_version_id": "tid(current_version_id, :k)",
        "approved_version_id": "tid(approved_version_id, :k)"}, ()),
    ("training_criterion_events", "question_id < 10000", {
        "question_id": QID, "version_id": "tid(version_id, :k)"}, ("event_id",)),
    ("question_duplicate_links", "question_id < 10000", {
        "question_id": QID, "duplicate_of_question_id": "duplicate_of_question_id + :off"}, ()),
)


def clone_table(conn: sqlite3.Connection, table: str, where: str,
                overrides: dict[str, str], omit: tuple[str, ...], k: int) -> int:
    cols = [r[1] for r in conn.execute(f'pragma table_info("{table}")') if r[1] not in omit]
    params = {"k": k, "off": k * Q_OFF, "poff": k * P_OFF}
    if table == "evidence_point_knowledge_links" and "group_id" in cols:
        conn.execute(
            "INSERT INTO evidence_link_groups(evidence_version_id,graph_release_id) "
            "SELECT DISTINCT tid(evidence_version_id,:k), graph_release_id "
            f"FROM own_evidence_point_knowledge_links WHERE {where}", params,
        )
        physical_fields = [col for col in cols if col not in {"link_order", "group_id"}]
        targets = ", ".join(f'"{col}"' for col in physical_fields)
        values = ", ".join(QID if col == "question_id" else f'original."{col}"' for col in physical_fields)
        return conn.execute(
            f"INSERT INTO evidence_point_knowledge_links(group_id, {targets}) "
            f"SELECT clone.group_id, {values} FROM own_evidence_point_knowledge_links original "
            "JOIN evidence_link_groups clone ON clone.evidence_version_id=tid(original.evidence_version_id,:k) "
            f"AND clone.graph_release_id=original.graph_release_id WHERE {where} ORDER BY original.link_order",
            params,
        ).rowcount
    unknown = set(overrides) - set(cols)
    if unknown:
        raise SystemExit(f"{table}: unknown override columns {sorted(unknown)}")
    names = ", ".join(f'"{c}"' for c in cols)
    select = ", ".join(overrides.get(c, f'"{c}"') for c in cols)
    cur = conn.execute(
        f'insert into "{table}" ({names}) select {select} from "{table}" '
        f"where {where} order by rowid",
        params)
    return cur.rowcount


def link_or_copy_tree(src: Path, dst: Path) -> tuple[int, int]:
    linked = copied = 0
    for path in src.rglob("*"):
        if path.is_dir():
            continue
        rel = path.relative_to(src)
        posix = rel.as_posix()
        if rel.parts[0] == "databases" or posix.startswith("question_bank/rich_content/"):
            continue
        target = dst / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        textual = path.suffix.lower() in TEXT_SUFFIXES or path.name.lower().endswith(".json.gz")
        if not textual and any(posix.startswith(d + "/") for d in HARDLINK_DIRS):
            os.link(path, target)
            linked += 1
        else:
            shutil.copy2(path, target)
            copied += 1
    return linked, copied


def build_scaled(out: Path, scale: int) -> None:
    """Scale 1 is the measured baseline; ``base`` itself stays a pristine seed."""
    if scale < 1:
        raise SystemExit("--scale must be at least 1")
    base = out / "base" / "data"
    root = out / f"x{scale:03d}"
    data = root / "data"
    if root.exists():
        raise SystemExit(f"already exists: {root}")
    started = time.monotonic()
    linked, copied = link_or_copy_tree(base, data)
    shutil.copytree(out / "base" / "taxonomy", root / "taxonomy")
    (data / "databases").mkdir(parents=True, exist_ok=True)
    for name in ("grading_system.db", "question_bank.db"):
        shutil.copy2(base / "databases" / name, data / "databases" / name)
    pairs = needles(base, data) + needles(out / "base" / "taxonomy", root / "taxonomy")
    path_report = {name: rewrite_db_paths(data / "databases" / name, pairs)
                   for name in ("grading_system.db", "question_bank.db")}
    text_files_changed = rewrite_text_files(data, pairs)
    qb = data / "databases" / "question_bank.db"
    conn = sqlite3.connect(qb)
    rewriter = JsonRewriter({r[0] for r in conn.execute(
        "select evidence_version_id from question_solution_evidence_versions "
        "union select version_id from training_criterion_versions")})
    conn.create_function("tid", 2, tid, deterministic=True)
    conn.create_function("ck", 2, clone_key, deterministic=True)
    conn.create_function("rj", 2, rewriter, deterministic=True)
    conn.create_function("sc", 2, scramble, deterministic=True)
    conn.execute("pragma foreign_keys=ON")
    conn.execute("pragma synchronous=OFF")
    rows: dict[str, int] = {}
    for k in range(1, scale):
        with conn:
            for table, where, overrides, omit in CLONE_SPECS:
                rows[table] = rows.get(table, 0) + clone_table(conn, table, where, overrides, omit, k)
        log(f"clone {k}/{scale - 1} done")
    fk_problems = conn.execute("pragma foreign_key_check").fetchmany(20)
    conn.execute("pragma wal_checkpoint(TRUNCATE)")
    counts = {t: conn.execute(f'select count(*) from "{t}"').fetchone()[0]
              for t in ("papers", "questions", "question_versions", "evidence_point_knowledge_links")}
    conn.close()
    src_rc = base / "question_bank" / "rich_content"
    dst_rc = data / "question_bank" / "rich_content"
    dst_rc.mkdir(parents=True, exist_ok=True)
    rich = 0
    for path in src_rc.iterdir():
        if not path.is_file():
            continue
        target = dst_rc / path.name
        match = re.fullmatch(r"question_(\d+)\.json(\.gz)?", path.name)
        if match is None:
            shutil.copy2(path, target)
            continue
        compressed = match.group(2) == ".gz"
        raw = path.read_bytes()
        payload = json.loads(
            (gzip.decompress(raw) if compressed else raw).decode("utf-8-sig")
        )
        payload.pop("question_id", None)
        text = json.dumps(payload, ensure_ascii=False, indent=2)
        for old, rep in pairs:
            text = text.replace(old, rep)
        if compressed:
            target.write_bytes(
                gzip.compress(text.encode("utf-8"), compresslevel=6, mtime=0)
            )
        else:
            target.write_text(text, encoding="utf-8")
        info = path.stat()
        os.utime(target, ns=(info.st_atime_ns, info.st_mtime_ns))
        qid = int(match.group(1))
        for k in range(1, scale):
            os.link(target, dst_rc / f"question_{qid + k * Q_OFF}.json{'.gz' if compressed else ''}")
        rich += 1
    report = {"scale": scale, "seconds": round(time.monotonic() - started, 1),
              "files_hardlinked": linked, "files_copied": copied, "rich_content_sources": rich,
              "paths_rewritten": path_report, "text_files_rewritten": text_files_changed,
              "cloned_rows": rows, "counts": counts, "fk_problems": [list(r) for r in fk_problems],
              "json_format_fallbacks": rewriter.unmatched_format,
              "question_bank_db_mb": round(qb.stat().st_size / 1048576, 1)}
    (root / "build_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1),
                                            encoding="utf-8")
    log("scaled done", json.dumps(report, ensure_ascii=False))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--base", action="store_true")
    group.add_argument("--scale", type=int)
    args = parser.parse_args()
    out = args.out.resolve()
    if out == REAL.resolve() or REAL.resolve() in out.parents:
        raise SystemExit("refusing to write inside real user_data")
    if args.base:
        build_base(out)
    else:
        build_scaled(out, args.scale)


if __name__ == "__main__":
    main()
