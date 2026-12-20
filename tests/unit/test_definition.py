import copy

import pytest

from app.schemas.definition import DefinitionError, validate_definition

GOOD = {
    "name": "t", "version": 1, "start": "start",
    "nodes": {
        "start": {"type": "start", "next": "mgr"},
        "mgr": {"type": "human_task", "role": "manager", "timeout": "24h",
                "on_timeout": {"escalate_to": "senior_manager"}, "on_reject": "rejected", "next": "split"},
        "split": {"type": "parallel_split", "next": ["credit", "docs"]},
        "credit": {"type": "service_call", "url": "http://x/score",
                   "retry": {"max_attempts": 3, "backoff": "exponential", "initial": "2s"},
                   "on_failure": "rejected", "next": "join"},
        "docs": {"type": "human_task", "role": "reviewer", "on_reject": "rejected", "next": "join"},
        "join": {"type": "join", "wait_for": ["credit", "docs"], "next": "gw"},
        "gw": {"type": "exclusive_gateway",
               "branches": [{"when": "amount > 1000000", "next": "wait"}], "default": "approved"},
        "wait": {"type": "timer", "duration": "5s", "next": "approved"},
        "approved": {"type": "end", "outcome": "approved"},
        "rejected": {"type": "end", "outcome": "rejected"},
    },
}


def make(mutate=None):
    d = copy.deepcopy(GOOD)
    if mutate:
        mutate(d)
    return d


def problems(mutate) -> str:
    with pytest.raises(DefinitionError) as ei:
        validate_definition(make(mutate))
    return "\n".join(ei.value.problems)


def test_good_definition_is_valid():
    d = validate_definition(make())
    assert d.name == "t" and d.nodes["credit"].method == "POST"


def test_unknown_node_type():
    assert "nodes.mgr" in problems(lambda d: d["nodes"]["mgr"].update(type="magic"))


def test_unknown_extra_field_rejected():
    assert "typo" in problems(lambda d: d["nodes"]["wait"].update(typo=1))


def test_missing_start_node():
    assert "start node 'nope' does not exist" in problems(lambda d: d.update(start="nope"))


def test_start_must_be_start_type():
    assert "must have type 'start'" in problems(lambda d: d.update(start="mgr"))


@pytest.mark.parametrize("node,field,value,needle", [
    ("start", "next", "ghost", "next points to unknown node 'ghost'"),
    ("mgr", "on_reject", "ghost", "on_reject points to unknown node 'ghost'"),
    ("credit", "on_failure", "ghost", "on_failure points to unknown node 'ghost'"),
    ("split", "next", ["credit", "ghost"], "unknown node 'ghost'"),
    ("join", "wait_for", ["credit", "ghost"], "wait_for points to unknown node 'ghost'"),
    ("gw", "default", "ghost", "default points to unknown node 'ghost'"),
    ("wait", "next", "ghost", "unknown node 'ghost'"),
])
def test_unknown_targets(node, field, value, needle):
    assert needle in problems(lambda d: d["nodes"][node].update({field: value}))


def test_unknown_gateway_branch_target():
    assert "unknown node 'ghost'" in problems(lambda d: d["nodes"]["gw"]["branches"][0].update(next="ghost"))


def test_on_reject_must_be_end():
    assert "on_reject 'docs' must be an 'end' node" in problems(lambda d: d["nodes"]["mgr"].update(on_reject="docs"))


def test_on_failure_must_be_end():
    assert "on_failure 'docs' must be an 'end' node" in problems(lambda d: d["nodes"]["credit"].update(on_failure="docs"))


def test_cycle_without_any_end_is_reported_as_loop():
    # With loops banned, every path ends at an end node, so "no reachable end" only
    # occurs together with a loop; the loop is what gets reported.
    def m(d):
        d["nodes"] = {
            "start": {"type": "start", "next": "t1"},
            "t1": {"type": "timer", "duration": "1s", "next": "t2"},
            "t2": {"type": "timer", "duration": "1s", "next": "t1"},
        }
    assert "loop" in problems(m)


def test_loop_back_edge_rejected():
    assert "loop" in problems(lambda d: d["nodes"]["wait"].update(next="mgr"))


def test_join_waiting_for_node_that_cannot_reach_it():
    def m(d):
        d["nodes"]["join"]["wait_for"] = ["credit", "docs", "wait"]  # 'wait' is downstream of the join
    assert "wait_for node 'wait' can never reach this join" in problems(m)


@pytest.mark.parametrize("duration", ["", "24", "1d", "0s", "abc"])
def test_bad_timer_duration(duration):
    assert "duration" in problems(lambda d: d["nodes"]["wait"].update(duration=duration))


def test_bad_human_task_timeout():
    assert "timeout" in problems(lambda d: d["nodes"]["mgr"].update(timeout="soon"))


def test_timeout_without_on_timeout():
    assert "must be given together" in problems(lambda d: d["nodes"]["mgr"].pop("on_timeout"))


def test_bad_retry_initial_and_attempts():
    text = problems(lambda d: d["nodes"]["credit"]["retry"].update(initial="x", max_attempts=0))
    assert "retry.initial" in text and "retry.max_attempts" in text


def test_unparsable_condition():
    assert "when" in problems(lambda d: d["nodes"]["gw"]["branches"][0].update(when="amount >"))


def test_split_needs_two_targets():
    assert "next" in problems(lambda d: d["nodes"]["split"].update(next=["credit"]))


def test_bad_end_outcome_and_version():
    text = problems(lambda d: (d["nodes"]["approved"].update(outcome="maybe"), d.update(version=0)))
    assert "outcome" in text and "version" in text


def test_missing_nodes_key():
    with pytest.raises(DefinitionError):
        validate_definition({"name": "x", "version": 1, "start": "s"})


def test_not_a_dict():
    with pytest.raises(DefinitionError):
        validate_definition([])
