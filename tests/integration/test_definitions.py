import copy
import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.database import engine
from app.schemas.definition import DefinitionError
from app.services.definition_loader import DefinitionConflict, load_definitions

TINY = {
    "name": "tiny", "version": 1, "start": "s",
    "nodes": {"s": {"type": "start", "next": "e"}, "e": {"type": "end", "outcome": "approved"}},
}


def write(dir_, name, body):
    (dir_ / name).write_text(body if isinstance(body, str) else json.dumps(body))


def count():
    with engine.connect() as c:
        return c.execute(text("SELECT count(*) FROM process_definitions")).scalar()


def test_loads_then_skips_identical(tmp_path):
    write(tmp_path, "tiny.json", TINY)
    assert load_definitions(tmp_path) == [("tiny", 1, True)]
    assert load_definitions(tmp_path) == [("tiny", 1, False)]
    assert count() == 1


def test_same_version_different_content_fails(tmp_path):
    write(tmp_path, "tiny.json", TINY)
    load_definitions(tmp_path)
    changed = copy.deepcopy(TINY)
    changed["nodes"]["e"]["outcome"] = "rejected"
    write(tmp_path, "tiny.json", changed)
    with pytest.raises(DefinitionConflict, match="tiny.json.*tiny v1.*bump the version"):
        load_definitions(tmp_path)


def test_new_version_is_added_alongside(tmp_path):
    write(tmp_path, "tiny.json", TINY)
    load_definitions(tmp_path)
    v2 = copy.deepcopy(TINY)
    v2["version"] = 2
    write(tmp_path, "tiny_v2.json", v2)
    assert load_definitions(tmp_path) == [("tiny", 1, False), ("tiny", 2, True)]


def test_invalid_file_stores_nothing(tmp_path):
    write(tmp_path, "a_good.json", TINY)
    bad = copy.deepcopy(TINY)
    bad["name"] = "bad"
    bad["nodes"]["s"]["next"] = "ghost"
    write(tmp_path, "b_bad.json", bad)
    with pytest.raises(DefinitionError, match="b_bad.json.*ghost"):
        load_definitions(tmp_path)
    assert count() == 0  # the good file was not stored either: all-or-nothing


def test_conflict_rolls_back_whole_batch(tmp_path):
    write(tmp_path, "tiny.json", TINY)
    load_definitions(tmp_path)
    other = copy.deepcopy(TINY)
    other["name"] = "other"
    write(tmp_path, "a_other.json", other)
    changed = copy.deepcopy(TINY)
    changed["nodes"]["e"]["outcome"] = "rejected"
    write(tmp_path, "tiny.json", changed)
    with pytest.raises(DefinitionConflict):
        load_definitions(tmp_path)
    assert count() == 1  # 'other' (sorted first) was rolled back


def test_broken_json(tmp_path):
    write(tmp_path, "x.json", "{not json")
    with pytest.raises(DefinitionError, match="x.json: not valid JSON"):
        load_definitions(tmp_path)


def test_shipped_loan_process_loads_on_startup():
    from app.main import app
    with TestClient(app):
        pass
    with engine.connect() as c:
        row = c.execute(text("SELECT name, version FROM process_definitions")).all()
    assert ("loan_request", 1) in [tuple(r) for r in row]


def test_post_definitions():
    from app.main import app
    with TestClient(app) as client:
        assert client.post("/definitions", json=TINY).status_code == 201
        assert client.post("/definitions", json=TINY).status_code == 200
        changed = copy.deepcopy(TINY)
        changed["nodes"]["e"]["outcome"] = "rejected"
        r = client.post("/definitions", json=changed)
        assert r.status_code == 409 and "bump the version" in r.json()["detail"]
        broken = copy.deepcopy(TINY)
        broken["nodes"]["s"]["next"] = "ghost"
        r = client.post("/definitions", json=broken)
        assert r.status_code == 422 and any("ghost" in p for p in r.json()["detail"])
