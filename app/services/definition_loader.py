"""Load process definitions into process_definitions. Rows are immutable (golden rule 10)."""
import json
from pathlib import Path

from app.crud import definitions as crud
from app.database import SessionLocal
from app.schemas.definition import DefinitionError, validate_definition


class DefinitionConflict(Exception):
    """Same (name, version) already stored with different content."""


def _store(session, raw: dict) -> bool:
    """Validate and insert one definition inside the caller's transaction.

    Returns True if newly inserted, False if an identical one already exists.
    """
    d = validate_definition(raw)
    if crud.insert_if_absent(session, d.name, d.version, raw):
        return True
    existing = crud.get(session, d.name, d.version)
    if existing.body != raw:
        raise DefinitionConflict(
            f"definition {d.name} v{d.version} already exists with different content; "
            f"bump the version instead of editing it"
        )
    return False


def register_definition(raw: dict) -> bool:
    """One definition, one transaction (used by POST /definitions). True if created."""
    with SessionLocal() as session, session.begin():
        return _store(session, raw)


def load_definitions(directory: str | Path) -> list[tuple[str, int, bool]]:
    """Load every *.json in `directory`, all-or-nothing.

    Every file is parsed and validated BEFORE the database is touched, then all
    inserts happen in ONE transaction. Any bad file or conflict -> nothing is
    stored and the exception propagates (the app refuses to start).
    Returns [(name, version, created)].
    """
    files = sorted(Path(directory).glob("*.json"))
    raws: list[tuple[Path, dict]] = []
    for path in files:
        try:
            raw = json.loads(path.read_text())
        except json.JSONDecodeError as e:
            raise DefinitionError([f"{path.name}: not valid JSON ({e})"]) from None
        try:
            validate_definition(raw)
        except DefinitionError as e:
            raise DefinitionError([f"{path.name}: {p}" for p in e.problems]) from None
        raws.append((path, raw))

    results = []
    with SessionLocal() as session, session.begin():
        for path, raw in raws:
            try:
                created = _store(session, raw)
            except DefinitionConflict as e:
                raise DefinitionConflict(f"{path.name}: {e}") from None
            results.append((raw["name"], raw["version"], created))
    return results
