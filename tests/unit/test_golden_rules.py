"""CLAUDE.md golden rules that can be checked mechanically, enforced on every test run.

Rules that need a running database (row locks, SKIP LOCKED behaviour, idempotent completion,
late results, crash recovery) are covered by the integration and crash tests instead.
"""
import ast
import inspect
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[2] / "app"
FILES = sorted(p for p in APP.rglob("*.py") if "__pycache__" not in p.parts)


def tree(path):
    return ast.parse(path.read_text(), filename=str(path))


def rel(path):
    return str(path.relative_to(APP))


def calls(path):
    """(dotted name, line) of every call in a file, e.g. ('datetime.now', 12)."""
    out = []
    for node in ast.walk(tree(path)):
        if isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Name):
                out.append((f.id, node.lineno))
            elif isinstance(f, ast.Attribute):
                base = f.value.id if isinstance(f.value, ast.Name) else (f.value.attr if isinstance(f.value, ast.Attribute) else "?")
                out.append((f"{base}.{f.attr}", node.lineno))
    return out


def test_rule9_no_eval_or_exec_anywhere():
    bad = [(rel(p), n, l) for p in FILES for n, l in calls(p) if n in {"eval", "exec", "compile", "__import__"}]
    assert bad == []


def test_rule3_and_4_no_python_clock_and_no_in_memory_timers_in_the_app():
    banned = {"datetime.now", "datetime.utcnow", "datetime.today", "time.time", "time.sleep", "time.monotonic",
              "threading.Timer", "asyncio.sleep", "date.today"}
    bad = [(rel(p), n, l) for p in FILES for n, l in calls(p) if n in banned]
    # app/wait_for_db.py is a startup helper: it measures its own timeout, it schedules no business time.
    bad = [b for b in bad if b[0] != "wait_for_db.py"]
    assert bad == []


def test_transactions_are_only_opened_and_ended_in_database_py():
    bad = [(rel(p), n, l) for p in FILES if p.name != "database.py"
           for n, l in calls(p) if n.split(".")[-1] in {"commit", "rollback", "begin", "begin_nested", "close"}
           and not n.startswith("conn.") and not n.startswith("session.close")]
    assert bad == []


@pytest.mark.parametrize("layer,forbidden", [
    ("crud", ("fastapi", "app.routers", "app.services", "app.handlers", "app.database")),
    ("handlers", ("fastapi", "app.routers", "app.services.engine_service")),  # may read the DB clock: app.database.now
    ("services", ("fastapi", "app.routers")),
    ("models", ("fastapi", "app.routers", "app.services", "app.handlers", "app.crud")),
])
def test_layering_imports(layer, forbidden):
    problems = []
    for p in FILES:
        if p.relative_to(APP).parts[0] != layer:
            continue
        for node in ast.walk(tree(p)):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module] + [f"{node.module}.{a.name}" for a in node.names]
            for n in names:
                if any(n == f or n.startswith(f + ".") for f in forbidden):
                    problems.append((rel(p), n))
    assert problems == []


def test_rule5_node_states_and_variables_are_never_mutated_in_place():
    bad = []
    for p in FILES:
        for node in ast.walk(tree(p)):
            targets = []
            if isinstance(node, ast.Assign):
                targets = node.targets
            elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
                targets = [node.target]
            elif isinstance(node, ast.Delete):
                targets = node.targets
            for t in targets:
                if isinstance(t, ast.Subscript) and isinstance(t.value, ast.Attribute) and t.value.attr in {"node_states", "variables"}:
                    bad.append((rel(p), node.lineno, "subscript assignment"))
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and isinstance(node.func.value, ast.Attribute) and node.func.value.attr in {"node_states", "variables"} \
                    and node.func.attr in {"update", "pop", "popitem", "setdefault", "clear"}:
                bad.append((rel(p), node.lineno, node.func.attr))
    assert bad == []


def test_rule10_definition_rows_are_only_ever_inserted():
    bad = []
    for p in FILES:
        for node in ast.walk(tree(p)):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {"update", "delete"}:
                if any(isinstance(a, ast.Name) and a.id == "ProcessDefinition" for a in node.args):
                    bad.append((rel(p), node.lineno))
            if isinstance(node, ast.Assign):
                for t in node.targets:
                    if isinstance(t, ast.Attribute) and t.attr == "body" and rel(p) != "models/process_definition.py":
                        bad.append((rel(p), node.lineno))
    assert bad == []


def test_rule11_claim_uses_skip_locked_and_picks_expired_leases():
    from app.crud import work_items

    src = inspect.getsource(work_items.claim_due)
    assert "skip_locked=True" in src
    assert 'WorkItem.state == "claimed"' in src and "claimed_until < func.now()" in src


def test_rule1_exactly_the_two_doors_take_the_instance_lock():
    users = []
    for p in FILES:
        for n, l in calls(p):
            if n.endswith("get_for_update") and p.name != "instances.py":
                users.append(rel(p))
    assert sorted(users) == ["services/engine_service.py", "services/engine_service.py"]  # complete_task, _finish_work_item
    src = inspect.getsource(__import__("app.services.engine_service", fromlist=["x"]))
    assert src.count("get_for_update(") == 2
