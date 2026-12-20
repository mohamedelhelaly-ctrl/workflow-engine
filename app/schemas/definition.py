"""Process definition schema (CLAUDE.md section 8) and load-time validation.

`validate_definition(raw)` is the single entry point used by the file loader and
POST /definitions, so a broken definition fails at load, never mid-instance.
"""
from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from app.services import conditions
from app.services.durations import parse_duration


class DefinitionError(ValueError):
    """One or more problems with a definition. `.problems` has one line each."""

    def __init__(self, problems: list[str]):
        self.problems = problems
        super().__init__("invalid process definition:\n- " + "\n- ".join(problems))


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _check_duration(v: str) -> str:
    parse_duration(v)  # raises ValueError with a clear message
    return v


# -- node types -------------------------------------------------------------------
# 1. Start Node
class StartNode(_Strict):
    type: Literal["start"]
    next: str

# 2. End Node
class EndNode(_Strict):
    type: Literal["end"]
    outcome: Literal["approved", "rejected"]


class OnTimeout(_Strict):
    escalate_to: str

# 3. Human Task Node
class HumanTaskNode(_Strict):
    type: Literal["human_task"]
    role: str
    timeout: str | None = None
    on_timeout: OnTimeout | None = None
    on_reject: str
    next: str

    @field_validator("timeout")
    @classmethod
    def _timeout_ok(cls, v: str | None) -> str | None:
        return _check_duration(v) if v is not None else v

    @model_validator(mode="after")
    def _timeout_pairs_with_on_timeout(self):
        if (self.timeout is None) != (self.on_timeout is None):
            raise ValueError("'timeout' and 'on_timeout' must be given together")
        return self


class Retry(_Strict):
    max_attempts: int = Field(ge=1)
    backoff: Literal["exponential"]
    initial: str

    @field_validator("initial")
    @classmethod
    def _initial_ok(cls, v: str) -> str:
        return _check_duration(v)


# 4. Service Call Node
class ServiceCallNode(_Strict):
    type: Literal["service_call"]
    url: str
    method: Literal["GET", "POST"] = "POST"
    retry: Retry
    on_failure: str
    next: str


# 5. Parallel Split Node
class ParallelSplitNode(_Strict):
    type: Literal["parallel_split"]
    next: list[str] = Field(min_length=2)


# 6. Join Node
class JoinNode(_Strict):
    type: Literal["join"]
    wait_for: list[str] = Field(min_length=1)
    next: str


class Branch(_Strict):
    when: str
    next: str

    @field_validator("when")
    @classmethod
    def _when_parses(cls, v: str) -> str:
        conditions.parse(v)  # ConditionError is a ValueError
        return v

# 7. Exclusive Gateway Node
class ExclusiveGatewayNode(_Strict):
    type: Literal["exclusive_gateway"]
    branches: list[Branch] = Field(min_length=1)
    default: str


# 8. Timer Node
class TimerNode(_Strict):
    type: Literal["timer"]
    duration: str
    next: str

    @field_validator("duration")
    @classmethod
    def _duration_ok(cls, v: str) -> str:
        return _check_duration(v)


Node = Annotated[
    Union[
        StartNode, EndNode, HumanTaskNode, ServiceCallNode, ParallelSplitNode,
        JoinNode, ExclusiveGatewayNode, TimerNode,
    ],
    Field(discriminator="type"),
]


class Definition(_Strict):
    name: str = Field(min_length=1)
    version: int = Field(ge=1)
    start: str
    nodes: dict[str, Node] = Field(min_length=1)


# ---- graph validation -------------------------------------------------------

# Lists every outgoing link of a node (next, on_reject, branches...), so the
# graph checks below can treat all node types the same way.
def _edges(node) -> list[tuple[str, str]]:
    """(field, target_id) for every outgoing reference of a node."""
    t = node.type
    if t == "end":
        return []
    if t == "human_task":
        return [("next", node.next), ("on_reject", node.on_reject)]
    if t == "service_call":
        return [("next", node.next), ("on_failure", node.on_failure)]
    if t == "parallel_split":
        return [("next", n) for n in node.next]
    if t == "exclusive_gateway":
        return [("branches.next", b.next) for b in node.branches] + [("default", node.default)]
    return [("next", node.next)]  # start, join, timer


# Walks the graph from one node and returns every node it can get to.
# Used for the loop check, the reachable-end check and the join check.
def _reachable_from(start: str, graph: dict[str, list[str]]) -> set[str]:
    """Nodes reachable from `start` by one or more edges (start itself only if on a cycle)."""
    seen: set[str] = set()
    stack = list(graph.get(start, []))
    while stack:
        n = stack.pop()
        if n not in seen:
            seen.add(n)
            stack.extend(graph.get(n, []))
    return seen


# Checks the shape of the whole process (targets exist, no loops, an end is reachable,
# joins can be reached). Returns all problems found, or an empty list if it is fine.
def _graph_problems(d: Definition) -> list[str]:
    problems: list[str] = []
    nodes = d.nodes

    if d.start not in nodes:
        problems.append(f"start node '{d.start}' does not exist")
    elif nodes[d.start].type != "start":
        problems.append(f"start node '{d.start}' must have type 'start', not '{nodes[d.start].type}'")

    graph: dict[str, list[str]] = {}
    for nid, node in nodes.items():
        graph[nid] = []
        for field, target in _edges(node):
            if target not in nodes:
                problems.append(f"node '{nid}': {field} points to unknown node '{target}'")
            else:
                graph[nid].append(target)
        if node.type == "human_task":
            tgt = nodes.get(node.on_reject)
            if tgt is not None and tgt.type != "end":
                problems.append(f"node '{nid}': on_reject '{node.on_reject}' must be an 'end' node")
        if node.type == "service_call":
            tgt = nodes.get(node.on_failure)
            if tgt is not None and tgt.type != "end":
                problems.append(f"node '{nid}': on_failure '{node.on_failure}' must be an 'end' node")
        if node.type == "join":
            for w in node.wait_for:
                if w not in nodes:
                    problems.append(f"node '{nid}': wait_for points to unknown node '{w}'")

    if problems:  # reachability below assumes every reference resolves
        return problems

    for nid in nodes:
        if nid in _reachable_from(nid, graph):
            problems.append(f"node '{nid}' is part of a loop (loops are not supported)")
    if problems:
        return problems

    if d.start in nodes and nodes[d.start].type == "start":
        reach = _reachable_from(d.start, graph) | {d.start}
        if not any(nodes[n].type == "end" for n in reach):
            problems.append("no 'end' node is reachable from the start node")

    for nid, node in nodes.items():
        if node.type == "join":
            for w in node.wait_for:
                if nid not in _reachable_from(w, graph):
                    problems.append(f"node '{nid}': wait_for node '{w}' can never reach this join")
    return problems


# Public entry point: checks each node's fields first, then the graph.
# Raises one DefinitionError listing every problem, so a bad file fails at load.
def validate_definition(raw: dict) -> Definition:
    """Parse and fully validate a raw definition dict. Raises DefinitionError."""
    try:
        d = Definition.model_validate(raw)
    except ValidationError as e:
        problems = []
        for err in e.errors():
            where = ".".join(str(p) for p in err["loc"]) or "definition"
            problems.append(f"{where}: {err['msg'].removeprefix('Value error, ')}")
        raise DefinitionError(problems) from None
    problems = _graph_problems(d)
    if problems:
        raise DefinitionError(problems)
    return d
