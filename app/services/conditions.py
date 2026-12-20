"""A tiny safe condition language. NEVER eval/exec (golden rule 9).

Grammar (lowest to highest precedence):
    or_expr  := and_expr ("or" and_expr)*
    and_expr := not_expr ("and" not_expr)*
    not_expr := "not" not_expr | compare
    compare  := atom (("=="|"!="|"<"|"<="|">"|">=") atom)?
    atom     := NUMBER | "-" NUMBER | STRING | "true" | "false" | NAME | "(" or_expr ")"

NAME is looked up in the instance variables. Parsing is separate from evaluating so
definitions can be checked at load time without any variables.
"""
import re
from typing import Any

_KEYWORDS = {"and", "or", "not", "true", "false"}
_COMPARE_OPS = {"==", "!=", "<", "<=", ">", ">="}

_TOKEN = re.compile(
    r"""(?P<num>\d+(?:\.\d+)?)
      | (?P<str>'[^']*'|"[^"]*")
      | (?P<op>==|!=|<=|>=|<|>|\(|\)|-)
      | (?P<name>[A-Za-z_][A-Za-z0-9_]*)""",
    re.VERBOSE,
)


class ConditionError(ValueError):
    """Bad syntax (at parse time) or bad data (at evaluation time)."""


def _tokenize(text: str) -> list[tuple[str, Any]]:
    tokens: list[tuple[str, Any]] = []
    pos = 0
    while True:
        while pos < len(text) and text[pos].isspace():
            pos += 1
        if pos >= len(text):
            return tokens
        m = _TOKEN.match(text, pos)
        if m is None:
            raise ConditionError(f"unexpected character {text[pos]!r} at position {pos} in {text!r}")
        pos = m.end()
        if m.group("num") is not None:
            raw = m.group("num")
            tokens.append(("lit", float(raw) if "." in raw else int(raw)))
        elif m.group("str") is not None:
            tokens.append(("lit", m.group("str")[1:-1]))
        elif m.group("op") is not None:
            tokens.append(("op", m.group("op")))
        else:
            name = m.group("name")
            if name in _KEYWORDS:
                tokens.append(("kw", name))
            else:
                tokens.append(("name", name))


class _Parser:
    def __init__(self, text: str):
        self.text = text
        self.tokens = _tokenize(text)
        self.i = 0

    def _peek(self) -> tuple[str, Any] | None:
        return self.tokens[self.i] if self.i < len(self.tokens) else None

    def _take(self) -> tuple[str, Any]:
        tok = self._peek()
        if tok is None:
            raise ConditionError(f"unexpected end of condition {self.text!r}")
        self.i += 1
        return tok

    def _is(self, kind: str, value: Any) -> bool:
        tok = self._peek()
        return tok is not None and tok == (kind, value)

    def parse(self):
        if not self.tokens:
            raise ConditionError("condition is empty")
        node = self._or()
        if self._peek() is not None:
            raise ConditionError(f"unexpected {self._peek()[1]!r} in {self.text!r}")
        return node

    def _or(self):
        node = self._and()
        while self._is("kw", "or"):
            self._take()
            node = ("or", node, self._and())
        return node

    def _and(self):
        node = self._not()
        while self._is("kw", "and"):
            self._take()
            node = ("and", node, self._not())
        return node

    def _not(self):
        if self._is("kw", "not"):
            self._take()
            return ("not", self._not())
        return self._compare()

    def _compare(self):
        left = self._atom()
        tok = self._peek()
        if tok is not None and tok[0] == "op" and tok[1] in _COMPARE_OPS:
            self._take()
            return ("cmp", tok[1], left, self._atom())
        return left

    def _atom(self):
        kind, value = self._take()
        if kind == "lit":
            return ("lit", value)
        if kind == "name":
            return ("var", value)
        if kind == "kw" and value in ("true", "false"):
            return ("lit", value == "true")
        if (kind, value) == ("op", "-"):
            k2, v2 = self._take()
            if k2 != "lit" or isinstance(v2, str):
                raise ConditionError(f"'-' must be followed by a number in {self.text!r}")
            return ("lit", -v2)
        if (kind, value) == ("op", "("):
            node = self._or()
            if self._take() != ("op", ")"):
                raise ConditionError(f"missing ')' in {self.text!r}")
            return node
        raise ConditionError(f"unexpected {value!r} in {self.text!r}")


def parse(text: str):
    """Parse to a nested-tuple AST. Raises ConditionError. Needs no variables."""
    if not isinstance(text, str):
        raise ConditionError(f"condition must be a string, got {text!r}")
    return _Parser(text).parse()


def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _eval(node, variables: dict) -> Any:
    kind = node[0]
    if kind == "lit":
        return node[1]
    if kind == "var":
        if node[1] not in variables:
            raise ConditionError(f"unknown variable {node[1]!r}")
        return variables[node[1]]
    if kind == "not":
        return not _eval(node[1], variables)
    if kind == "and":
        return bool(_eval(node[1], variables)) and bool(_eval(node[2], variables))
    if kind == "or":
        return bool(_eval(node[1], variables)) or bool(_eval(node[2], variables))
    # comparison
    op, left, right = node[1], _eval(node[2], variables), _eval(node[3], variables)
    if op in ("==", "!="):
        # A bool never equals a non-bool (Python would say True == 1).
        equal = isinstance(left, bool) == isinstance(right, bool) and left == right
        return equal if op == "==" else not equal
    both_numbers = _is_number(left) and _is_number(right)
    both_strings = isinstance(left, str) and isinstance(right, str)
    if not (both_numbers or both_strings):
        raise ConditionError(f"cannot compare {left!r} {op} {right!r}: need two numbers or two strings")
    return {"<": left < right, "<=": left <= right, ">": left > right, ">=": left >= right}[op]


def evaluate(text: str, variables: dict) -> bool:
    """Evaluate a condition against the instance variables. Always returns a bool."""
    return bool(_eval(parse(text), variables))
