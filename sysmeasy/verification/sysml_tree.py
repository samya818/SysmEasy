"""Tolerant element tree for SysML v2 textual notation.

ANTLR (Agent 4) decides whether a text is valid SysML v2. This module only reads the
structure that checks and views need: definitions and usages with their nesting, typing,
multiplicity, specialization, direction and value, plus the relationships written in the
text (connect, interface, flow, bind, succession, transition, message, satisfy).
Statements it does not interpret are kept as expressions, so every view stays derived
from the model text alone.
"""

from __future__ import annotations

import itertools
import re
from dataclasses import dataclass, field
from typing import Iterator

_TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<comment>/\*.*?\*/)
  | (?P<note>//[^\n]*)
  | (?P<string>"(?:\\.|[^"\\])*")
  | (?P<name>'(?:\\.|[^'\\])*')
  | (?P<num>\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)
  | (?P<id>[A-Za-z_$][A-Za-z0-9_$]*)
  | (?P<op>::>|:>>|:>|::|:=|===|!==|==|!=|<=|>=|->|\.\.|=>|[^\s])
    """,
    re.VERBOSE | re.DOTALL,
)

_MODIFIERS = {
    "private", "public", "protected", "abstract", "ref", "readonly", "derived", "end",
    "variation", "individual", "constant", "var", "composite", "portion", "nonunique", "ordered",
}
_DIRECTIONS = {"in", "out", "inout"}
_KINDS = {
    "part", "attribute", "port", "item", "action", "state", "requirement", "constraint", "calc",
    "connection", "interface", "allocation", "occurrence", "enum", "flow", "view", "viewpoint",
    "rendering", "concern", "metadata", "snapshot", "timeslice", "message", "package", "library",
    "send",
}
_FEATURE_KINDS = {"subject", "actor", "objective", "stakeholder", "return", "frame", "verify"}
_CONTROL_NODES = {"merge", "decide", "fork", "join"}
_CLAUSE_WORDS = {
    "def", "defined", "specializes", "subsets", "redefines", "references", "by", "of", "from",
    "to", "via", "then", "if", "do", "connect", "default", "first", "accept",
}
_SKIPPED = {"import", "alias", "filter", "dependency", "language", "comment", "rep"}


@dataclass(frozen=True)
class Token:
    kind: str  # id | name | num | string | op | comment
    text: str
    raw: str


@dataclass
class Relation:
    """A relationship statement (it has no own name in the views)."""

    kind: str  # connect | flow | bind | first | then | if | succession | transition | accept | entry | message | satisfy
    src: str = ""
    dst: str = ""
    label: str = ""  # connection/flow type or item, transition trigger, message item
    guard: str = ""
    name: str = ""
    via: str = ""
    effect: str = ""
    connector: str = ""  # connect | interface | connection | allocation (for kind == connect)
    succession: bool = False


@dataclass
class Element:
    """A definition or usage, with its members in source order."""

    kind: str
    name: str = ""
    is_def: bool = False
    types: list[str] = field(default_factory=list)
    multiplicity: str = ""
    specializes: list[str] = field(default_factory=list)
    redefines: list[str] = field(default_factory=list)
    direction: str = ""
    modifiers: list[str] = field(default_factory=list)
    value: str = ""
    doc: str = ""
    role: str = ""  # entry | do | exit | perform | exhibit | assert | require | assume
    then_prefix: bool = False
    members: list[Element | Relation] = field(default_factory=list)
    expressions: list[str] = field(default_factory=list)

    @property
    def type(self) -> str:
        return self.types[0] if self.types else ""

    @property
    def children(self) -> list[Element]:
        return [m for m in self.members if isinstance(m, Element)]

    @property
    def relations(self) -> list[Relation]:
        return [m for m in self.members if isinstance(m, Relation)]

    @property
    def is_ref(self) -> bool:
        return "ref" in self.modifiers

    @property
    def is_abstract(self) -> bool:
        return "abstract" in self.modifiers

    @property
    def is_end(self) -> bool:
        return "end" in self.modifiers

    def keyword(self) -> str:
        """SysML keyword shown as stereotype: 'part def', 'part', 'ref part', 'action def'…"""
        base = self.kind if self.kind != "feature" else "feature"
        if self.is_def:
            return f"{base} def"
        return f"ref {base}" if self.is_ref and base != "feature" else base

    def signature(self) -> str:
        """`name : Type[m] :> Super` as written in the model."""
        text = self.name or ""
        if self.types:
            text += f" : {', '.join(self.types)}"
        if self.multiplicity:
            text += self.multiplicity
        if self.specializes and not self.is_def:
            text += f" :> {', '.join(self.specializes)}"
        if self.redefines and not self.name:
            text = f":>> {', '.join(self.redefines)}"
        return text.strip()


# --------------------------------------------------------------------------- lexing


def tokenize(code: str) -> list[Token]:
    tokens: list[Token] = []
    for m in _TOKEN_RE.finditer(code or ""):
        kind, raw = m.lastgroup or "op", m.group()
        if kind in ("ws", "note"):
            continue
        if kind == "comment":
            body = re.sub(r"^\s*\*\s?", "", raw[2:-2], flags=re.MULTILINE)
            tokens.append(Token("comment", " ".join(body.split()), raw))
        elif kind == "name":
            tokens.append(Token("name", raw[1:-1], raw))
        else:
            tokens.append(Token(kind, raw, raw))
    return tokens


@dataclass
class _Stmt:
    head: list[Token]
    body: list[_Stmt] | None = None
    doc: str | None = None


def _matching(tokens: list[Token], open_idx: int, end: int) -> int:
    depth = 0
    for k in range(open_idx, end):
        t = tokens[k]
        if t.kind == "op" and t.text == "{":
            depth += 1
        elif t.kind == "op" and t.text == "}":
            depth -= 1
            if depth == 0:
                return k
    return end


def _split(tokens: list[Token], start: int, end: int) -> list[_Stmt]:
    stmts: list[_Stmt] = []
    head: list[Token] = []
    i = start
    while i < end:
        t = tokens[i]
        if t.kind == "comment":
            if head and head[0].text in ("doc", "comment"):
                stmts.append(_Stmt(head, doc=t.text))
                head = []
            i += 1
            continue
        if t.kind == "op" and t.text == ";":
            if head:
                stmts.append(_Stmt(head))
            head = []
            i += 1
            continue
        if t.kind == "op" and t.text == "{":
            close = _matching(tokens, i, end)
            stmts.append(_Stmt(head, body=_split(tokens, i + 1, close)))
            head = []
            i = close + 1
            continue
        head.append(t)
        i += 1
    if head:
        stmts.append(_Stmt(head))
    return stmts


# --------------------------------------------------------------------- interpretation


def join_tokens(tokens: list[Token]) -> str:
    text = " ".join(t.raw if t.kind == "name" else t.text for t in tokens)
    text = re.sub(r"\s*(\.|::|->|#)\s*", r"\1", text)
    text = re.sub(r"\s+([,)\]])", r"\1", text)
    text = re.sub(r"([(\[])\s+", r"\1", text)
    text = re.sub(r"(\w)\s+\(", r"\1(", text)
    return text.strip()


class _Head:
    def __init__(self, tokens: list[Token]) -> None:
        self.toks = tokens
        self.n = len(tokens)

    def word(self, j: int) -> str | None:
        return self.toks[j].text if j < self.n and self.toks[j].kind == "id" else None

    def op(self, j: int) -> str | None:
        return self.toks[j].text if j < self.n and self.toks[j].kind == "op" else None

    def is_name(self, j: int) -> bool:
        return j < self.n and self.toks[j].kind in ("id", "name") and self.toks[j].text not in _CLAUSE_WORDS

    def find_word(self, word: str, start: int, stop: int | None = None) -> int:
        depth = 0
        for k in range(start, self.n if stop is None else stop):
            t = self.toks[k]
            if t.kind == "op" and t.text in "([":
                depth += 1
            elif t.kind == "op" and t.text in ")]":
                depth -= 1
            elif depth == 0 and t.kind == "id" and t.text == word:
                return k
        return -1

    def path(self, j: int, *, skip_index: bool = True) -> tuple[str, int]:
        """Read `a.b::c[1]` (index brackets dropped unless `skip_index` is False). Returns (path, next index)."""
        text = ""
        if self.op(j) == "~":
            j += 1
        while j < self.n and self.toks[j].kind in ("id", "name"):
            text += self.toks[j].text
            j += 1
            if self.op(j) == "[" and skip_index:
                while j < self.n and self.op(j) != "]":
                    j += 1
                j += 1
            sep = self.op(j)
            if sep in (".", "::") and j + 1 < self.n and self.toks[j + 1].kind in ("id", "name"):
                text += sep
                j += 1
                continue
            break
        return text, j

    def text(self, start: int, stop: int | None = None) -> str:
        return join_tokens(self.toks[start:self.n if stop is None else stop])


def _clean_path(path: str) -> str:
    return path.replace("::", ".")


def _connect_ends(h: _Head, j: int) -> tuple[str, str]:
    to_idx = h.find_word("to", j)
    if to_idx == -1:
        return "", ""
    ends = []
    for start, stop in ((j, to_idx), (to_idx + 1, h.n)):
        k = start
        for m in range(start, stop):
            if h.word(m) == "references" or h.op(m) == "::>":
                k = m + 1
        ends.append(h.path(k)[0])
    return ends[0], ends[1]


def _read_types(h: _Head, j: int, el: Element) -> int:
    while j < h.n:
        conj = h.op(j) == "~"
        path, nxt = h.path(j, skip_index=False)
        if not path:
            return j
        el.types.append(("~" if conj else "") + path)
        j = nxt
        if h.op(j) == "[":
            j = _read_multiplicity(h, j, el)
        if h.op(j) != ",":
            return j
        j += 1
    return j


def _read_list(h: _Head, j: int, target: list[str]) -> int:
    while j < h.n:
        path, nxt = h.path(j, skip_index=False)
        if not path:
            return j
        target.append(path)
        j = nxt
        if h.op(j) != ",":
            return j
        j += 1
    return j


def _read_multiplicity(h: _Head, j: int, el: Element) -> int:
    k = j
    while k < h.n and h.op(k) != "]":
        k += 1
    el.multiplicity = "[" + h.text(j + 1, k) + "]"
    return k + 1


def _element(h: _Head, kind: str, j: int, **attrs: object) -> tuple[Element, list[Relation]]:
    el = Element(kind=kind, **attrs)  # type: ignore[arg-type]
    rels: list[Relation] = []
    if h.word(j) == "def":
        el.is_def = True
        j += 1
    if h.op(j) == "<":
        while j < h.n and h.op(j) != ">":
            j += 1
        j += 1
    if h.is_name(j):
        el.name = h.toks[j].text
        j += 1
    while j < h.n:
        w, o = h.word(j), h.op(j)
        if o == ":" or (w == "defined" and h.word(j + 1) == "by"):
            j = _read_types(h, j + (2 if w else 1), el)
        elif o == ":>" or w in ("specializes", "subsets"):
            j = _read_list(h, j + 1, el.specializes)
        elif o == ":>>" or w == "redefines":
            j = _read_list(h, j + 1, el.redefines)
            if not el.name and el.redefines:
                el.name = el.redefines[0].split(".")[-1]
        elif o == "[":
            j = _read_multiplicity(h, j, el)
        elif o in ("=", ":=") or w == "default":
            el.value = h.text(j + 1)
            break
        elif w == "connect":
            src, dst = _connect_ends(h, j + 1)
            rels.append(Relation("connect", _clean_path(src), _clean_path(dst), label=el.type, name=el.name, connector=kind))
            break
        else:
            j += 1
    return el, rels


def _flow(h: _Head, j: int, succession: bool) -> Relation:
    rel = Relation("flow", succession=succession)
    of_idx, from_idx = h.find_word("of", j), h.find_word("from", j)
    to_idx = h.find_word("to", from_idx + 1) if from_idx != -1 else -1
    if h.is_name(j) and j not in (of_idx, from_idx):
        rel.name = h.toks[j].text
    if of_idx != -1:
        rel.label = h.path(of_idx + 1)[0]
    if from_idx != -1:
        rel.src = _clean_path(h.path(from_idx + 1)[0])
    if to_idx != -1:
        rel.dst = _clean_path(h.path(to_idx + 1)[0])
    return rel


def _trigger_clause(h: _Head, j: int, rel: Relation) -> None:
    """Parse `<trigger> [via p] [if g] [do e] then T` starting at j."""
    then_idx = h.find_word("then", j)
    stop = then_idx if then_idx != -1 else h.n
    marks = {w: h.find_word(w, j, stop) for w in ("via", "if", "do")}
    ends = sorted([k for k in marks.values() if k != -1] + [stop])
    rel.label = h.text(j, ends[0])
    for word, idx in marks.items():
        if idx == -1:
            continue
        nxt = min(k for k in ends if k > idx)
        value = h.text(idx + 1, nxt)
        if word == "via":
            rel.via = value
        elif word == "if":
            rel.guard = value
        else:
            rel.effect = value
    if then_idx != -1:
        rel.dst = h.path(then_idx + 1)[0]


def _transition(h: _Head, j: int) -> Relation:
    rel = Relation("transition")
    first_idx = h.find_word("first", j)
    if first_idx == -1:
        then_idx = h.find_word("then", j)
        rel.dst = h.path(then_idx + 1)[0] if then_idx != -1 else ""
        return rel
    if first_idx > j and h.is_name(j):
        rel.name = h.toks[j].text
    rel.src, k = h.path(first_idx + 1)
    if h.word(k) == "accept":
        _trigger_clause(h, k + 1, rel)
    else:
        trigger = Relation("tmp")
        _trigger_clause(h, k, trigger)
        rel.guard, rel.effect, rel.dst = trigger.guard, trigger.effect, trigger.dst
    return rel


def _first(h: _Head, j: int, kind: str = "first") -> Relation:
    rel = Relation(kind)
    if kind == "succession":
        first_idx = h.find_word("first", j)
        j = first_idx + 1 if first_idx != -1 else j
    rel.src, k = h.path(j)
    if_idx, then_idx = h.find_word("if", k), h.find_word("then", k)
    if if_idx != -1 and then_idx != -1:
        rel.guard = h.text(if_idx + 1, then_idx)
    if then_idx != -1:
        rel.dst = h.path(then_idx + 1)[0]
    return rel


def _interpret(head: list[Token]) -> list[Element | Relation | str]:
    h = _Head(head)
    i, mods, direction, then_prefix = 0, [], "", False
    while i < h.n:
        w = h.word(i)
        if i == 0 and w == "then":
            then_prefix = True
        elif w in _DIRECTIONS:
            direction = w
        elif w in _MODIFIERS:
            mods.append(w)
        else:
            break
        i += 1
    if i >= h.n:
        if then_prefix:
            return []
        return [Element("feature", modifiers=mods, direction=direction)] if (mods or direction) else []
    common = {"modifiers": mods, "direction": direction, "then_prefix": then_prefix}
    w, nxt = h.word(i), h.word(i + 1)

    if w in _SKIPPED:
        return []
    if w == "satisfy":
        j = i + 2 if nxt == "requirement" else i + 1
        by_idx = h.find_word("by", j)
        req = h.text(j, by_idx if by_idx != -1 else h.n).replace(" ", "")
        target = h.path(by_idx + 1)[0] if by_idx != -1 else ""
        return [Relation("satisfy", src=req, dst=_clean_path(target))]
    if w == "connect":
        src, dst = _connect_ends(h, i + 1)
        return [Relation("connect", _clean_path(src), _clean_path(dst), connector="connect")]
    if w == "bind":
        eq = next((k for k in range(i, h.n) if h.op(k) == "="), h.n)
        return [Relation("bind", _clean_path(h.text(i + 1, eq)), _clean_path(h.text(eq + 1)))]
    if w == "first":
        return [_first(h, i + 1)]
    if w == "succession" and nxt not in ("flow", "def"):
        return [_first(h, i + 1, "succession")]
    if (w == "flow" and nxt != "def") or (w == "succession" and nxt == "flow" and h.word(i + 2) != "def"):
        succession = w == "succession"
        return [_flow(h, i + (2 if succession else 1), succession)]
    if w == "message" and nxt != "def":
        rel = _flow(h, i + 1, False)
        rel.kind = "message"
        return [rel]
    if w == "transition":
        return [_transition(h, i + 1)]
    if w == "accept" and h.find_word("then", i + 1) != -1:
        rel = Relation("accept")
        _trigger_clause(h, i + 1, rel)
        return [rel]
    if w == "if":
        rel = Relation("if")
        then_idx = h.find_word("then", i + 1)
        rel.guard = h.text(i + 1, then_idx if then_idx != -1 else h.n)
        rel.dst = h.path(then_idx + 1)[0] if then_idx != -1 else ""
        return [rel]
    if w == "else":
        return [Relation("if", guard="else", dst=h.path(i + 1)[0])]
    if w in ("entry", "do", "exit"):
        if i + 1 >= h.n:
            return [Relation("entry")] if w == "entry" else []
        j = i + 2 if nxt in ("action", "state") else i + 1
        el, rels = _element(h, "action", j, role=w, **common)
        return [el, *rels]
    if w in _CONTROL_NODES:
        el = Element(w, **common)
        el.name = h.toks[i + 1].text if h.is_name(i + 1) else ""
        return [el]
    if w == "assign":
        return [Element("assign", value=h.text(i + 1), **common)]
    if w in ("for", "while", "loop"):
        return [Element("loop", value=h.text(i), **common)]
    if w in ("perform", "exhibit", "include"):
        kind = {"perform": "action", "exhibit": "state", "include": "use case"}[w]
        j = i + 1
        if nxt in ("action", "state"):
            kind, j = nxt, i + 2
        elif nxt == "use" and h.word(i + 2) == "case":
            j = i + 3
        el, rels = _element(h, kind, j, role=w, **common)
        if not el.name and not el.types:
            el.name = h.path(j)[0]
        return [el, *rels]
    if w in ("assert", "require", "assume"):
        j = i + 1
        if h.word(j) == "not":
            j += 1
        if h.word(j) == "constraint":
            j += 1
        el, rels = _element(h, "constraint", j, role=w, **common)
        return [el, *rels]
    if w in _FEATURE_KINDS:
        el, rels = _element(h, w, i + 1, **common)
        return [el, *rels]
    if w == "event":
        j = i + 2 if nxt == "occurrence" else i + 1
        el, rels = _element(h, "event", j, **common)
        return [el, *rels]
    if w in ("use", "analysis", "verification") and nxt == "case":
        el, rels = _element(h, f"{w} case", i + 2, **common)
        return [el, *rels]
    if w == "succession" and nxt == "flow":
        el, rels = _element(h, "flow", i + 2, **common)
        return [el, *rels]
    if w in _KINDS:
        el, rels = _element(h, w, i + 1, **common)
        return [el, *rels]
    if h.op(i) == ":>>":
        el, rels = _element(h, "feature", i, **common)
        return [el, *rels]
    if then_prefix:
        path, k = h.path(i)
        if path and k >= h.n:
            return [Relation("then", dst=path)]
    if h.is_name(i) and (i + 1 >= h.n or h.op(i + 1) in (":", ":>", ":>>", "[", "=", ":=", "~")
                         or h.word(i + 1) in ("redefines", "subsets", "defined", "specializes")):
        el, rels = _element(h, "feature", i, **common)
        return [el, *rels]
    return [h.text(0)]


def _build(stmts: list[_Stmt], parent: Element) -> None:
    for st in stmts:
        if st.doc is not None:
            if st.head and st.head[0].text == "doc":
                parent.doc = f"{parent.doc} {st.doc}".strip()
            continue
        items = _interpret(st.head)
        owner: Element | None = None
        for item in items:
            if isinstance(item, str):
                parent.expressions.append(item)
            else:
                parent.members.append(item)
                if owner is None and isinstance(item, Element):
                    owner = item
        if st.body is not None:
            target = owner
            if target is None:
                target = Element("block", value=join_tokens(st.head))
                if st.head:
                    parent.members.append(target)
                else:
                    target = parent
            _build(st.body, target)


def parse_tree(code: str) -> Element:
    """Parse SysML v2 text into a root element whose members are the top-level declarations."""
    tokens = tokenize(code)
    root = Element("root")
    _build(_split(tokens, 0, len(tokens)), root)
    return root


# ------------------------------------------------------------------------- queries


def walk(el: Element, parent: Element | None = None) -> Iterator[tuple[Element, Element | None]]:
    yield el, parent
    for child in el.children:
        yield from walk(child, el)


def packages(root: Element) -> list[Element]:
    return [el for el, _ in walk(root) if el.kind == "package"]


def definitions(root: Element) -> dict[str, Element]:
    found: dict[str, Element] = {}
    for el, _ in walk(root):
        if el.is_def and el.name and el.name not in found:
            found[el.name] = el
    return found


def short_name(qualified: str) -> str:
    return re.split(r"\.|::", qualified)[-1].lstrip("~")


# --------------------------------------------------------------------- behaviour views


@dataclass
class StateGraph:
    name: str
    owner: Element
    states: list[str] = field(default_factory=list)
    initial: str | None = None
    transitions: list[Relation] = field(default_factory=list)
    behaviours: dict[str, list[str]] = field(default_factory=dict)
    params: list[str] = field(default_factory=list)


def _state_graph(el: Element, name: str) -> StateGraph:
    graph = StateGraph(name=name, owner=el)
    prev: str | None = None
    after_entry = False
    for m in el.members:
        if isinstance(m, Relation):
            if m.kind == "entry":
                after_entry = True
                continue
            if m.kind == "then" and after_entry:
                graph.initial = m.dst
            elif m.kind == "then" and prev:
                graph.transitions.append(Relation("transition", src=prev, dst=m.dst))
            elif m.kind == "accept" and prev:
                graph.transitions.append(Relation("transition", src=prev, dst=m.dst, label=m.label,
                                                  guard=m.guard, via=m.via, effect=m.effect))
            elif m.kind == "transition":
                graph.transitions.append(m)
            after_entry = False
            continue
        after_entry = m.role == "entry" and not prev
        if m.kind == "state" and not m.is_def and m.name:
            graph.states.append(m.name)
            prev = m.name
            graph.behaviours[m.name] = [
                f"{c.role} / {c.name or c.type or c.kind}" for c in m.children if c.role in ("entry", "do", "exit")
            ]
        elif m.direction:
            graph.params.append(f"{m.direction} {m.signature()}")
    if graph.initial is None and graph.states:
        graph.initial = graph.states[0]
    return graph


def state_graphs(root: Element) -> list[StateGraph]:
    graphs: list[StateGraph] = []
    for el, parent in walk(root):
        if el.kind != "state":
            continue
        has_states = any(c.kind == "state" and not c.is_def for c in el.children)
        has_moves = any(r.kind in ("transition", "accept") for r in el.relations)
        if has_states or has_moves:
            owner = f"{parent.name}::" if parent is not None and parent.kind == "part" and parent.name else ""
            graphs.append(_state_graph(el, owner + (el.name or el.type or "states")))
    return graphs


@dataclass
class ActionNode:
    name: str
    kind: str  # action | merge | decide | fork | join | start | done | assign | accept | send | loop | param | ref
    label: str = ""
    params: list[str] = field(default_factory=list)
    graph: ActionGraph | None = None


@dataclass
class ActionEdge:
    src: str
    dst: str
    kind: str = "succession"  # succession | flow | bind
    label: str = ""
    guard: str = ""


@dataclass
class ActionGraph:
    name: str
    owner: Element
    nodes: dict[str, ActionNode] = field(default_factory=dict)
    edges: list[ActionEdge] = field(default_factory=list)
    params: list[str] = field(default_factory=list)

    @property
    def action_names(self) -> list[str]:
        return [n.name for n in self.nodes.values() if n.kind in ("action", "loop", "accept", "send", "assign")]


_ACTION_NODE_KINDS = {"action", "merge", "decide", "fork", "join", "assign", "accept", "send", "loop"}


def _param_lines(el: Element) -> list[str]:
    lines = []
    for c in el.children:
        if c.direction:
            text = f"{c.direction} {c.signature() or c.kind}"
            if c.value:
                text += f" = {c.value}"
            lines.append(text)
    return lines


def action_graph(el: Element, name: str | None = None) -> ActionGraph:
    graph = ActionGraph(name=name or el.name or el.type or "action", owner=el)
    counter = itertools.count(1)
    prev: str | None = None

    def node(ref: str, kind: str = "ref") -> str:
        key = ref.split(".")[0]
        if key not in graph.nodes:
            special = {"start": "start", "done": "done"}.get(key, kind)
            graph.nodes[key] = ActionNode(key, special, label=key)
        return key

    for c in el.children:
        if c.direction and c.kind not in _ACTION_NODE_KINDS:
            graph.params.append(f"{c.direction} {c.signature() or c.kind}")
            if c.name:
                graph.nodes[c.name] = ActionNode(c.name, "param", label=f"{c.direction} {c.signature()}")

    for m in el.members:
        if isinstance(m, Element):
            if m.kind not in _ACTION_NODE_KINDS or m.role in ("entry", "do", "exit"):
                continue
            key = m.name or f"{m.kind}#{next(counter)}"
            label = {"assign": f"assign {m.value}", "loop": m.value}.get(m.kind, m.signature() or m.kind)
            existing = graph.nodes.get(key)
            new = ActionNode(key, m.kind, label=label, params=_param_lines(m))
            if m.kind == "loop":
                new.graph = action_graph(m, key)
            if existing is None or existing.kind == "ref":
                graph.nodes[key] = new
            if m.then_prefix and prev:
                graph.edges.append(ActionEdge(prev, key))
            prev = key
            continue
        if m.kind == "first":
            if m.dst:
                graph.edges.append(ActionEdge(node(m.src), node(m.dst), guard=m.guard))
            else:
                prev = node(m.src)
        elif m.kind == "then" and prev:
            dst = node(m.dst)
            graph.edges.append(ActionEdge(prev, dst))
            prev = dst
        elif m.kind == "if" and prev and m.dst:
            graph.edges.append(ActionEdge(prev, node(m.dst), guard=m.guard))
        elif m.kind == "succession" and m.dst:
            graph.edges.append(ActionEdge(node(m.src), node(m.dst), guard=m.guard))
        elif m.kind == "flow" and m.src and m.dst:
            kind = "succession" if m.succession else "flow"
            graph.edges.append(ActionEdge(node(m.src), node(m.dst), kind=kind, label=m.label or m.src.split(".")[-1]))
        elif m.kind == "bind" and m.src and m.dst:
            graph.edges.append(ActionEdge(node(m.dst), node(m.src), kind="bind"))
    return graph


def action_graphs(root: Element) -> list[ActionGraph]:
    graphs: list[ActionGraph] = []
    for el, _ in walk(root):
        if el.kind != "action" or el.role in ("entry", "do", "exit"):
            continue
        graph = action_graph(el)
        if graph.action_names or any(e.kind != "bind" for e in graph.edges):
            graphs.append(graph)
    return graphs


@dataclass
class SequenceGraph:
    name: str
    lifelines: list[tuple[str, str]] = field(default_factory=list)  # (name, type)
    messages: list[Relation] = field(default_factory=list)


def _event_order(el: Element, messages: list[Relation]) -> list[Relation]:
    succ: dict[str, list[str]] = {}
    indeg: dict[str, int] = {}

    def edge(a: str, b: str) -> None:
        succ.setdefault(a, []).append(b)
        indeg[b] = indeg.get(b, 0) + 1
        indeg.setdefault(a, indeg.get(a, 0))

    for life in el.children:
        events = [f"{life.name}.{c.name}" for c in life.children if c.kind == "event" and c.name]
        for a, b in zip(events, events[1:]):
            edge(a, b)
        for e in events:
            indeg.setdefault(e, indeg.get(e, 0))
    for msg in messages:
        edge(msg.src, msg.dst)
    order: list[str] = []
    ready = [e for e, d in indeg.items() if d == 0]
    while ready:
        cur = ready.pop(0)
        order.append(cur)
        for nxt in succ.get(cur, []):
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                ready.append(nxt)
    rank = {e: k for k, e in enumerate(order)}
    return sorted(messages, key=lambda m: (rank.get(m.dst, len(rank)), rank.get(m.src, len(rank))))


def sequence_graphs(root: Element) -> list[SequenceGraph]:
    graphs: list[SequenceGraph] = []
    for el, _ in walk(root):
        messages = [r for r in el.relations if r.kind == "message"]
        if not messages:
            continue
        graph = SequenceGraph(name=el.name or el.kind)
        graph.lifelines = [(c.name, c.type) for c in el.children if c.name and c.kind in ("part", "item", "occurrence", "actor", "port")]
        graph.messages = _event_order(el, messages)
        graphs.append(graph)
    return graphs
