"""Handler logic with a fake session: no database needed."""
import uuid
from types import SimpleNamespace

import pytest

from app.handlers.base import Context
from app.handlers.exclusive_gateway import ExclusiveGatewayHandler
from app.handlers.join import JoinHandler
from app.handlers.parallel_split import ParallelSplitHandler
from app.schemas.definition import validate_definition
from app.services.conditions import ConditionError


class FakeSession:
    def __init__(self):
        self.added = []

    def add(self, obj):
        self.added.append(obj)


def ctx(node, node_id="n", variables=None, node_states=None):
    inst = SimpleNamespace(id=uuid.uuid4(), variables=variables or {}, node_states=node_states or {})
    return Context(session=FakeSession(), instance=inst, node_id=node_id, node=node)


DEF = validate_definition({
    "name": "t", "version": 1, "start": "s",
    "nodes": {
        "s": {"type": "start", "next": "split"},
        "split": {"type": "parallel_split", "next": ["a", "b"]},
        "a": {"type": "timer", "duration": "1s", "next": "join"},
        "b": {"type": "timer", "duration": "1s", "next": "join"},
        "join": {"type": "join", "wait_for": ["a", "b"], "next": "gw"},
        "gw": {"type": "exclusive_gateway",
               "branches": [{"when": "amount > 1000000", "next": "big"}, {"when": "amount > 10", "next": "mid"}],
               "default": "small"},
        "big": {"type": "end", "outcome": "approved"},
        "mid": {"type": "end", "outcome": "approved"},
        "small": {"type": "end", "outcome": "approved"},
    },
})


def test_split_activates_all_targets():
    r = ParallelSplitHandler().run(ctx(DEF.nodes["split"]))
    assert r.next == ["a", "b"] and r.state == "done"


@pytest.mark.parametrize("states,ready", [
    ({}, False), ({"a": "done"}, False), ({"b": "done"}, False), ({"a": "waiting", "b": "done"}, False),
    ({"a": "done", "b": "done"}, True),
])
def test_join_ready_only_when_all_done(states, ready):
    c = ctx(DEF.nodes["join"], node_states=states)
    r = JoinHandler().run(c)
    if ready:
        assert r.state == "done" and r.next == ["gw"]
        assert c.session.added[0].event_type == "join_ready"
    else:
        assert r.state == "pending" and r.next == []
        missing = c.session.added[0].details["waiting_for"]
        assert missing == [n for n in ("a", "b") if states.get(n) != "done"]


@pytest.mark.parametrize("amount,target,chosen", [
    (1_000_001, "big", "amount > 1000000"),
    (1_000_000, "mid", "amount > 10"),   # boundary: not above 1,000,000
    (11, "mid", "amount > 10"),
    (10, "small", "default"),
    (0, "small", "default"),
])
def test_gateway_first_matching_branch_else_default(amount, target, chosen):
    c = ctx(DEF.nodes["gw"], node_id="gw", variables={"amount": amount})
    r = ExclusiveGatewayHandler().run(c)
    assert r.next == [target]
    d = c.session.added[0].details
    assert c.session.added[0].event_type == "gateway_chose"
    assert d["chosen"] == chosen and d["next"] == target
    # evaluation stops at the first match, and every evaluated condition is recorded
    assert d["evaluated"][-1]["result"] is (chosen != "default")


def test_gateway_missing_variable_names_the_gateway():
    with pytest.raises(ConditionError, match="gateway 'gw': unknown variable 'amount'"):
        ExclusiveGatewayHandler().run(ctx(DEF.nodes["gw"], node_id="gw", variables={}))
