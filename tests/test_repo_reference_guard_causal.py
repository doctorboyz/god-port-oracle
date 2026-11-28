"""Causal guard: repo references must point at files that exist.

The B1 slim (77ea538) deleted 35 dead research scripts — its own safety
scan walked imports at module top level only and missed a live importer:
``scripts/test_bcd_production.py:182`` imports ``scripts.compare_models``
INSIDE a function (the Job 17 re-check caught it). Two more classes leaked
past the same blind spot: deploy shell scripts exec-ing ``smoke-test-ml.py``
(deleted) and AGENTS.md still telling agents to run ``backtest_mtf.py`` /
``threshold_scan.py`` (the exact disease B2 fixed in CLAUDE.md).

This test encodes the lesson as a mechanical check (agent-environment rule:
deterministic before prose) so the class cannot recur silently:

1. AST walk of EVERY repo .py — every import rooted at a repo package
   (broky/metty/shared/ctrader/scripts/tests), INCLUDING imports inside
   functions/methods, must resolve to an existing file.
2. Every ``scripts/...py`` path referenced in a repo shell script must
   exist (deploy scripts exec them).
3. Every ``python ... scripts/...py`` command in the living top-level
   docs must reference an existing file.

Deliberately NOT scanned: ψ/ (historical vault), data/ (artifacts),
.venv, graphify-out — historical prose may cite deleted files.
Dynamic imports (importlib/__import__) are out of scope by design.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXCLUDE_PARTS = {".venv", "data", "__pycache__", "node_modules", ".git",
                 "graphify-out", "ψ"}

# Repo packages an import can be rooted at. Namespace packages (no
# __init__.py) are fine — resolution only demands the files exist.
TOP_PKGS = {"broky", "metty", "shared", "ctrader", "scripts", "tests"}


def _resolves(module: str) -> bool:
    """True when `module` maps to an existing file/dir under ROOT."""
    cur = ROOT
    for part in module.split("."):
        if (cur / f"{part}.py").exists():
            return True
        nxt = cur / part
        if nxt.is_dir() and any(nxt.glob("*.py")):
            cur = nxt
            continue
        return False
    return True


def _repo_py_files() -> list[Path]:
    return [p for p in ROOT.rglob("*.py")
            if not (EXCLUDE_PARTS & set(p.parts))]


def _dangling_imports() -> list[str]:
    problems: list[str] = []
    for path in _repo_py_files():
        try:
            tree = ast.parse(path.read_text())
        except SyntaxError:
            continue  # syntax health is another test's job (pre-deploy [1])
        rel = str(path.relative_to(ROOT))
        for node in ast.walk(tree):  # walk = nested function imports too
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[0] in TOP_PKGS \
                            and not _resolves(alias.name):
                        problems.append(f"{rel}:{node.lineno} import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if node.level > 0:
                    anchor = path.parent
                    for _ in range(node.level - 1):
                        anchor = anchor.parent
                    full = ".".join(anchor.relative_to(ROOT).parts) \
                        + (f".{mod}" if mod else "")
                    if full and not _resolves(full):
                        problems.append(
                            f"{rel}:{node.lineno} from {'.' * node.level}{mod}")
                elif mod.split(".")[0] in TOP_PKGS and not _resolves(mod):
                    problems.append(f"{rel}:{node.lineno} from {mod} import ...")
    return problems


def _dangling_shell_refs() -> list[str]:
    out: list[str] = []
    rx = re.compile(r"scripts/[\w./-]+\.py")
    for path in ROOT.rglob("*.sh"):
        if EXCLUDE_PARTS & set(path.parts):
            continue
        for m in rx.finditer(path.read_text()):
            if not (ROOT / m.group(0)).exists():
                out.append(f"{path.relative_to(ROOT)} execs missing {m.group(0)}")
    return out


def _dangling_doc_commands() -> list[str]:
    out: list[str] = []
    rx = re.compile(r"python3?\s+(scripts/[\w./-]+\.py)")
    for path in ROOT.glob("*.md"):  # living top-level docs only
        for i, line in enumerate(path.read_text().splitlines(), 1):
            for m in rx.finditer(line):
                if not (ROOT / m.group(1)).exists():
                    out.append(f"{path.name}:{i} tells agents to run missing "
                               f"{m.group(1)}")
    return out


def test_no_dangling_repo_imports():
    problems = _dangling_imports()
    assert problems == [], (
        "imports point at files that do not exist — a slim/cleanup pass "
        "deleted a module that is still imported:\n  " + "\n  ".join(problems)
    )


def test_shell_scripts_exec_existing_files():
    problems = _dangling_shell_refs()
    assert problems == [], (
        "shell scripts reference .py files that do not exist — deploy/"
        "check scripts would fail or lie at run time:\n  " + "\n  ".join(problems)
    )


def test_living_docs_only_command_existing_files():
    problems = _dangling_doc_commands()
    assert problems == [], (
        "living docs command .py files that do not exist — agents following "
        "them hit FileNotFound:\n  " + "\n  ".join(problems)
    )
