import json
from pathlib import Path

import pytest

from app.schemas.definition import validate_definition

DEFINITIONS = Path(__file__).resolve().parents[2] / "definitions"


@pytest.mark.parametrize("path", sorted(DEFINITIONS.glob("*.json")), ids=lambda p: p.name)
def test_shipped_definition_is_valid(path):
    validate_definition(json.loads(path.read_text()))
