"""Check unconditional module-level imports and export the local Python dependency graph."""

from __future__ import annotations

import argparse
import ast
import os
import sys
import tempfile
from importlib import import_module
from graphlib import CycleError, TopologicalSorter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGES = ("backend", "question_bank", "integration", "update_tools", "agent_bridge", "handout_tools")
GRADING_BOUNDARY = frozenset({
    "backend.api", "backend.jobs", "backend.repositories", "backend.review",
    "backend.scan_grading", "backend.score_import", "backend.review_lessons",
    "backend.results_center", "backend.reporting", "backend.personal_reports",
    "backend.class_analysis", "backend.session_analysis",
})


def runtime_modules() -> dict[str, Path]:
    modules = {"path_manager": ROOT / "path_manager.py"}
    for package in PACKAGES:
        for path in sorted((ROOT / package).rglob("*.py")):
            parts = path.relative_to(ROOT).with_suffix("").parts
            name = ".".join(parts[:-1] if parts[-1] == "__init__" else parts)
            modules[name] = path
    return modules


def local_targets(node: ast.AST, package: str, modules: dict[str, Path]) -> set[str]:
    if isinstance(node, ast.Import):
        names = [alias.name for alias in node.names]
    elif isinstance(node, ast.ImportFrom):
        if node.level:
            parts = package.split(".")
            prefix = parts[:len(parts) - node.level + 1]
        else:
            prefix = []
        base = ".".join(prefix + ([node.module] if node.module else []))
        # A named submodule is the dependency in "from package import submodule".
        names = []
        for alias in node.names:
            member = f"{base}.{alias.name}"
            names.append(member if member in modules else base)
    else:
        return set()
    return {name for name in names if name in modules}


def dependency_graphs() -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    modules = runtime_modules()
    direct = {}
    full = {}
    for name, path in modules.items():
        package = name if path.stem == "__init__" else name.rpartition(".")[0]
        tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
        direct[name] = set()
        full[name] = set()
        for node in tree.body:
            direct[name].update(local_targets(node, package, modules))
            for nested in ast.walk(node):
                full[name].update(local_targets(nested, package, modules))
    return direct, full



def print_duplicate_functions() -> None:
    """Report equal function bodies across the application packages for human review."""
    occurrences: dict[tuple[str, ...], list[tuple[Path, int, str]]] = {}
    for name, path in runtime_modules().items():
        if name.split(".")[0] not in PACKAGES:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            body = node.body if ast.get_docstring(node, clean=False) is None else node.body[1:]
            if sum(1 for statement in body for _ in ast.walk(statement)) < 32:
                continue
            signature = tuple(ast.dump(statement) for statement in body)
            occurrences.setdefault(signature, []).append((path.relative_to(ROOT), node.lineno, node.name))

    count = 0
    for group in occurrences.values():
        if len({path for path, _, _ in group}) < 2:
            continue
        count += 1
        print(" | ".join(f"{path.as_posix()}:{line} {name}" for path, line, name in sorted(group)))
    print(f"{count} groups of equal function bodies found in different files.")


def check_shared_imports() -> bool:
    """Exercise package initializers and lazy exports in this fresh CLI process."""
    from unittest.mock import patch

    sys.path.insert(0, str(ROOT))
    from tools.run_test_suite import RUN_PARENT, isolated_environment

    RUN_PARENT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=RUN_PARENT, prefix="TEST-imports-") as directory:
        with patch.dict(os.environ, isolated_environment(Path(directory)), clear=True):
            from backend.document_parsing.rubric_auto_cropper import locate_pdf_question_regions, parse_pdf_question_blocks

            sample = ROOT / "tests" / "fixtures" / "pdf_layout" / "compact.pdf"
            regions = locate_pdf_question_regions(sample.read_bytes())
            blocks = parse_pdf_question_blocks(regions, separate_answer_text="参考答案\n1. 【答案】A")
            if not any(block["question_id"] == "Q1" and block["answer_text"] == "A" for block in blocks):
                print("The exam PDF sample did not exercise matching the separate answer to Q1.")
                return False
            if "question_bank.importers.batch_importer" in sys.modules:
                print("Parsing exam PDF questions loads the question-bank batch importer.")
                return False
            for entry in ("backend.files.storage_ledger", "backend.files.storage_housekeeping",
                          "question_bank.services.repair_preview"):
                import_module(entry)
                loaded = sorted(name for name in sys.modules
                                if ".".join(name.split(".")[:2]) in {"backend.jobs", "backend.repositories", "backend.api"})
                if loaded:
                    print(f"Importing {entry} loads application modules: {', '.join(loaded)}")
                    return False
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    report = parser.add_mutually_exclusive_group()
    report.add_argument("--duplicate-functions", action="store_true",
                        help="list equal function bodies of at least 32 syntax nodes across package files")
    report.add_argument("--dot", choices=("top-level", "all"),
                        help="print a Graphviz graph; all includes functions and conditional imports")
    args = parser.parse_args()
    if args.duplicate_functions:
        print_duplicate_functions()
        return 0
    direct, full = dependency_graphs()
    if args.dot:
        print("digraph imports {")
        graph = full if args.dot == "all" else direct
        for source, targets in sorted(graph.items()):
            print(f'  "{source}";')
            for target in sorted(targets):
                print(f'  "{source}" -> "{target}";')
        print("}")
        return 0

    try:
        tuple(TopologicalSorter(direct).static_order())
    except CycleError as error:
        print("Module-level import cycle:", " -> ".join(reversed(error.args[1])))
        return 1
    violations = [
        (source, target)
        for source, targets in full.items() if source.split(".")[0] == "question_bank"
        for target in targets
        if ".".join(target.split(".")[:2]) in GRADING_BOUNDARY
    ]
    if violations:
        for source, target in sorted(violations):
            print(f"Question-bank dependency crosses the application boundary: {source} -> {target}")
        return 1
    for source, target in (
        ("backend.document_parsing.docx", "question_bank.importers.batch_importer"),
        ("question_bank.importers.docx_importer", "question_bank.importers.batch_importer"),
        ("question_bank.parsers.word_rich_content", "question_bank.importers.batch_importer"),
        ("question_bank.importers.mineru_parse", "question_bank.importers.batch_importer"),
        ("question_bank.importers.batch_importer", "backend.document_parsing.question_blocks"),
        ("backend.document_parsing.question_blocks", "question_bank.importers.batch_importer"),
        ("backend.files.storage_housekeeping", "question_bank.services.question_write_service"),
        ("backend.repositories.review", "backend.review.service"),
        ("integration.diagnosis_profile_service", "backend.session_analysis"),
    ):
        if target in full[source]:
            print(f"Unexpected module dependency: {source} -> {target}")
            return 1
    if not check_shared_imports():
        return 1
    print(f"Checked {len(direct)} Python modules and {sum(map(len, direct.values()))} module-level import edges.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
