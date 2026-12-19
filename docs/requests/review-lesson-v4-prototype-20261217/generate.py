"""Build a classroom deck in a dedicated offline process. No application startup."""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
DATA = ROOT / "user_data"
OUT = ROOT / ".audit/TEST-review-lesson-v4-20261217"
GRADING = DATA / "databases/grading_system.db"
BANK = DATA / "databases/question_bank.db"


def install_guard():
    """Confine even connections opened by nested repository/metadata readers."""
    real_connect = sqlite3.connect
    connections = []

    def guard(event, args):
        if event == "sqlite3.connect" and not str(args[0]).endswith("?mode=ro"):
            raise PermissionError("non-readonly database")
        if event in {"socket.connect", "socket.getaddrinfo", "subprocess.Popen", "os.system"}:
            raise PermissionError("offline process")
        if (
            event == "open"
            and args[2] & (os.O_CREAT | os.O_RDWR | os.O_WRONLY | os.O_TRUNC)
            and not Path(args[0]).resolve().is_relative_to(OUT)
        ):
            raise PermissionError("write outside export directory")
        if event in {"os.mkdir", "os.remove", "os.rename"}:
            for path in args[: 2 if event == "os.rename" else 1]:
                if not Path(path).resolve().is_relative_to(OUT):
                    raise PermissionError("unexpected filesystem change")

    class Reader(sqlite3.Connection):
        closed = False

        def check(self):
            if not self.closed:
                assert self.total_changes == 0
                assert self.execute("PRAGMA query_only").fetchone()[0] == 1

        def close(self):
            self.check()
            self.closed = True
            super().close()

    def connect(database, *args, **kwargs):
        path = str(database)
        if path.startswith("file:"):
            path = unquote(urlsplit(path).path)
            if os.name == "nt":
                path = re.sub(r"^/([A-Za-z]:)", r"\1", path)
        target = Path(path).resolve()
        if not target.is_relative_to(DATA):
            raise PermissionError("unexpected database location")
        kwargs.update(uri=True, factory=Reader)
        conn = real_connect(target.as_uri() + "?mode=ro", *args, **kwargs)
        conn.execute("PRAGMA query_only=ON")
        connections.append(conn)
        return conn

    sys.addaudithook(guard)
    sqlite3.connect = connect
    return connections


def audit_groups(deck):
    audience = deck["audience"]
    roster = audience["roster"]
    assert len(roster) == len(audience["profiles"])
    for q in deck["questions"]:
        losses = audience["losses"].get(q["id"], {})
        assert set(losses) == set(deck["groups"][q["lost"]]["people"])
        for loss in losses.values():
            assert loss["partial"] == (0 < loss["score"] < loss["max"])
    for group in deck["groups"]:
        people = group["people"]
        assert len(people) == len(set(people)) == group["count"]
        assert all(0 <= i < len(roster) and roster[i] for i in people)


def export(deck, stem, secrets):
    from backend.reporting.analysis_report_exporter import _report_math_assets

    def source(name):
        return (HERE / name).read_text(encoding="utf-8-sig")

    shell = source("shell.html").replace("<!--math-->", _report_math_assets())
    script = "\n".join(source(name) for name in ("scenes.js", "player.js", "controls.js"))
    shell = shell.replace("/*stage*/", source("stage.css"))
    audit_groups(deck)
    for private in (False, True):
        payload = dict(deck, private=private)
        if not private:
            del payload["audience"]
            payload["groups"] = [{"count": group["count"]} for group in deck["groups"]]
        data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        names = source("audience.js") if private else ""
        page = shell.replace("/*player*/", names + "\n" + script)
        page = page.replace("<!--payload-->", data.replace("<", r"\u003c"))
        version = "classroom" if private else "share"
        if not private:
            if any(token in page for token in secrets):
                raise ValueError("privacy scan failed")
            assert not re.search(
                r'"(?:people|roster|audience|profiles|losses|topicCases|total|score|partial|topHalf|cls)":',
                data,
            )
        target = OUT / f"{stem}-{version}.html"
        temp = target.with_suffix(".tmp")
        if temp.resolve() != temp or target.resolve() != target:
            raise PermissionError("redirected output file")
        temp.write_text(page, encoding="utf-8")
        temp.replace(target)
    print(
        f"{stem}  classroom + share  groups={len(deck['groups'])}  images={len(deck['images'])}"
        f"  questions={len(deck['questions'])}  topics={len(deck['topics'])}  privacy=ok",
        flush=True,
    )


def build(args):
    sys.dont_write_bytecode = True
    sys.path[:0] = [str(HERE), str(ROOT)]
    if OUT.resolve() != OUT or OUT.parent.is_symlink():
        raise PermissionError("audit path redirected")
    OUT.mkdir(exist_ok=True)
    readers = install_guard()
    from lesson import assemble

    from backend.cause_scope import read_data
    from backend.repositories.access import as_grading_repositories
    from backend.repositories.db_manager import DBManager

    grading, bank = (sqlite3.connect(path) for path in (GRADING, BANK))
    for connection in (grading, bank):
        connection.row_factory = sqlite3.Row
        connection.execute("BEGIN")
    db = as_grading_repositories(DBManager(GRADING, external_connection=grading))
    identity = list(grading.execute("SELECT name,student_code FROM students"))
    secrets = {str(value).strip() for row in identity for value in row if value and str(value).strip()}
    active = list(
        grading.execute("""
        SELECT s.id FROM grading_sessions s WHERE COALESCE(s.is_deleted,0)=0
        AND EXISTS (SELECT 1 FROM session_results r WHERE r.session_id=s.id)
        ORDER BY s.created_at DESC, s.id DESC""")
    )
    ids = [row[0] for row in active]
    selected = args.session or [next(sid for sid in ids if read_data(db, DATA, sid).session_kind == "scan")]
    for sid in selected:
        if sid not in ids:
            raise ValueError("no active results")
        classes = sorted({s.class_name for s in read_data(db, DATA, sid).students})
        group = args.class_name
        if args.class_index is not None:
            if not 1 <= args.class_index <= len(classes):
                raise ValueError("invalid class index")
            group = classes[args.class_index - 1]
        if group is not None and (not group or group not in classes):
            raise ValueError("invalid class")
        label = f"c{classes.index(group) + 1}" if group else "all"
        deck = assemble(db, grading, bank, DATA, BANK, sid, group, identity)
        for reader in readers:
            reader.check()
        export(deck, f"S{sid}-{label}", secrets)
    for reader in readers:
        reader.check()
    assert grading.total_changes == bank.total_changes == 0
    print(f"grading_system=0  question_bank=0  readonly_connections={len(readers)}")
    for reader in readers:
        if not reader.closed:
            reader.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="离线课堂讲评，默认最新扫描场次、所有班级、两种版本")
    parser.add_argument("--session", type=int, nargs="+")
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--class-name")
    scope.add_argument("--class-index", type=int, help="按班号文本排序，从 1 开始")
    try:
        build(parser.parse_args())
    except (
        ArithmeticError,
        AssertionError,
        AttributeError,
        ImportError,
        LookupError,
        OSError,
        RuntimeError,
        TypeError,
        ValueError,
        sqlite3.Error,
    ) as error:
        # No raw database values, file names from scans or source text in console output.
        import traceback

        frames = traceback.extract_tb(error.__traceback__)
        print(type(error).__name__, " > ".join(f"{Path(f.filename).name}:{f.lineno}" for f in frames[-6:]))
        sys.exit(1)
