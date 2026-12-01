"""Brace-aware structural reader for the SysML v2 subset produced by SysmEasy agents.

ANTLR validates the grammar; this module extracts the elements that the semantic
checks and the diagram views need (parts, ports, connections, requirements,
satisfy links, states, transitions, actions). Comments are masked before the
structure is scanned so that braces or keywords inside `doc /* ... */` are ignored.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_NAME = r"(?:'[^']+'|\w+)"


def _unquote(name: str) -> str:
    name = name.strip()
    return name[1:-1] if len(name) >= 2 and name[0] == name[-1] == "'" else name


def normalize_req_id(raw: str) -> str:
    """'REQ-01', REQ_01, req01 -> REQ-01 (leading zeros kept as written)."""
    name = _unquote(raw)
    m = re.fullmatch(r"(?i)req[-_ ]?(\d+)", name)
    return f"REQ-{m.group(1)}" if m else name


def normalize_name(name: str) -> str:
    import unicodedata

    decomposed = unicodedata.normalize("NFKD", _unquote(name))
    ascii_only = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]", "", ascii_only.lower())


_STOPWORDS = {"de", "d", "du", "des", "la", "le", "les", "l", "et", "un", "une", "au", "aux", "en", "a"}


def _ascii_tokens(name: str) -> list[str]:
    import unicodedata

    decomposed = unicodedata.normalize("NFKD", _unquote(name))
    ascii_only = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.findall(r"[a-z0-9]+", ascii_only.lower())


def component_key(name: str) -> str:
    """Comparison key for a component name: accents, symbols and small words (de, d', et…) ignored."""
    return "".join(t for t in _ascii_tokens(name) if t not in _STOPWORDS)


def sysml_identifier(name: str) -> str:
    """Deterministic SysML identifier expected for a component: 'Alimentation & Gestion d'énergie' -> AlimentationGestionEnergie."""
    ident = "".join(t[:1].upper() + t[1:] for t in _ascii_tokens(name) if t not in _STOPWORDS)
    return ident if ident and not ident[0].isdigit() else f"C{ident}"


def _mask_comments(code: str) -> str:
    """Replace comment and string contents with spaces, keeping offsets identical."""
    out = list(code)
    i, n = 0, len(code)
    while i < n:
        if code.startswith("/*", i):
            end = code.find("*/", i + 2)
            end = n if end == -1 else end + 2
            for k in range(i, end):
                if out[k] != "\n":
                    out[k] = " "
            i = end
        elif code.startswith("//", i):
            end = code.find("\n", i)
            end = n if end == -1 else end
            for k in range(i, end):
                out[k] = " "
            i = end
        elif code[i] == '"':
            end = code.find('"', i + 1)
            end = n if end == -1 else end + 1
            for k in range(i + 1, end - 1):
                if out[k] != "\n":
                    out[k] = " "
            i = end
        else:
            i += 1
    return "".join(out)


def _matching_brace(masked: str, open_idx: int) -> int:
    depth = 0
    for k in range(open_idx, len(masked)):
        if masked[k] == "{":
            depth += 1
        elif masked[k] == "}":
            depth -= 1
            if depth == 0:
                return k
    return len(masked) - 1


@dataclass
class Block:
    kind: str
    name: str
    body: str  # original text (comments preserved)
    masked_body: str  # comments masked, same offsets as body
    depth: int


def _iter_blocks(code: str, masked: str, header_re: str, kind: str) -> list[Block]:
    """Find `<header> name { ... }` blocks and `<header> name;` declarations."""
    blocks: list[Block] = []
    for m in re.finditer(header_re + r"\s+(" + _NAME + r")\s*(?::>\s*\w+\s*)?([{;])", masked):
        name = _unquote(code[m.start(1):m.end(1)])
        depth = masked[: m.start()].count("{") - masked[: m.start()].count("}")
        if m.group(2) == ";":
            blocks.append(Block(kind, name, "", "", depth))
            continue
        open_idx = m.end() - 1
        close_idx = _matching_brace(masked, open_idx)
        blocks.append(Block(kind, name, code[open_idx + 1:close_idx], masked[open_idx + 1:close_idx], depth))
    return blocks


def _direct(masked_body: str) -> str:
    """Keep only the top level of a block body (nested blocks blanked)."""
    out = list(masked_body)
    depth = 0
    for k, ch in enumerate(masked_body):
        if ch == "{":
            depth += 1
            out[k] = " "
        elif ch == "}":
            depth -= 1
            out[k] = " "
        elif depth > 0 and ch != "\n":
            out[k] = " "
    return "".join(out)


@dataclass
class PortDecl:
    name: str
    direction: str  # in | out | inout | "" (unspecified)
    type: str


@dataclass
class PartDef:
    name: str
    doc: str = ""
    ports: dict[str, PortDecl] = field(default_factory=dict)
    parts: dict[str, str] = field(default_factory=dict)  # usage name -> type
    connections: list[tuple[str, str, str, str]] = field(default_factory=list)
    attributes: dict[str, str] = field(default_factory=dict)


@dataclass
class StateMachine:
    name: str
    states: list[str] = field(default_factory=list)
    initial: str | None = None
    transitions: list[tuple[str, str, str]] = field(default_factory=list)  # (src, trigger, dst)


@dataclass
class ActionFlow:
    name: str
    actions: list[str] = field(default_factory=list)
    successions: list[tuple[str, str]] = field(default_factory=list)


@dataclass
class SysMLModel:
    package: str = ""
    doc: str = ""
    port_defs: list[str] = field(default_factory=list)
    part_defs: dict[str, PartDef] = field(default_factory=dict)
    requirements: dict[str, str] = field(default_factory=dict)  # REQ-id -> doc
    satisfies: list[tuple[str, str]] = field(default_factory=list)  # (REQ-id, target)
    state_machines: list[StateMachine] = field(default_factory=list)
    action_flows: list[ActionFlow] = field(default_factory=list)
    top_usages: dict[str, str] = field(default_factory=dict)  # `part system : Sys;` outside part defs

    def assemblies(self) -> list[PartDef]:
        return [p for p in self.part_defs.values() if p.parts]

    def root(self) -> PartDef | None:
        """Top-level assembly: an assembly not used as a sub-part of another assembly."""
        assemblies = self.assemblies()
        if not assemblies:
            return None
        used = {t for p in self.part_defs.values() for t in p.parts.values()}
        roots = [a for a in assemblies if a.name not in used]
        for name in self.top_usages.values():
            for a in roots:
                if a.name == name:
                    return a
        candidates = roots or assemblies
        return max(candidates, key=lambda a: len(a.parts))


_DOC_RE = re.compile(r"doc\s*/\*\s*(.*?)\s*\*/", re.DOTALL)
_SATISFY_RE = re.compile(
    r"\bsatisfy\s+(?:requirement\s+)?('[^']+'|[\w-]+)(?:\s+by\s+(" + _NAME + r"(?:\." + _NAME + r")*))?\s*;"
)
_PART_USAGE_RE = re.compile(r"(?<![\w.'])part\s+(?!def\b)(" + _NAME + r")\s*(?:\[[^\]]*\])?\s*:\s*(" + _NAME + ")")
_CONNECT_RE = re.compile(
    r"\bconnect\s+(" + _NAME + r")\.(" + _NAME + r")\s+to\s+(" + _NAME + r")\.(" + _NAME + r")\s*;"
)


def parse_model(code: str) -> SysMLModel:
    code = code or ""
    masked = _mask_comments(code)
    model = SysMLModel()

    if m := re.search(r"\bpackage\s+(" + _NAME + r")", masked):
        model.package = _unquote(code[m.start(1):m.end(1)])
    if m := _DOC_RE.search(code):
        model.doc = " ".join(m.group(1).split())

    model.port_defs = [_unquote(n) for n in re.findall(r"\bport\s+def\s+(" + _NAME + r")", masked)]

    for blk in _iter_blocks(code, masked, r"\bpart\s+def", "part"):
        pd = model.part_defs.setdefault(blk.name, PartDef(blk.name))
        top = _direct(blk.masked_body)
        if m := _DOC_RE.search(blk.body):
            pd.doc = " ".join(m.group(1).split())
        for d, n, t in re.findall(r"\b(?:(in|out|inout)\s+)?port\s+(?!def\b)(" + _NAME + r")\s*:\s*~?\s*(" + _NAME + ")", top):
            pd.ports[_unquote(n)] = PortDecl(_unquote(n), d or "", _unquote(t))
        for n, t in _PART_USAGE_RE.findall(top):
            pd.parts[_unquote(n)] = _unquote(t)
        for groups in _CONNECT_RE.findall(top):
            pd.connections.append(tuple(_unquote(g) for g in groups))
        for n, v in re.findall(r"\battribute\s+(\w+)\s*(?::\s*[\w:]+)?\s*=\s*([^;]+);", top):
            pd.attributes[n] = v.strip()

    for blk in _iter_blocks(code, masked, r"\brequirement\s+def", "requirement"):
        doc = _DOC_RE.search(blk.body)
        model.requirements[normalize_req_id(blk.name)] = " ".join(doc.group(1).split()) if doc else ""

    for m in _SATISFY_RE.finditer(masked):
        req = normalize_req_id(code[m.start(1):m.end(1)])
        target = code[m.start(2):m.end(2)] if m.group(2) else ""
        segments = re.findall(_NAME, target)
        model.satisfies.append((req, ".".join(_unquote(s) for s in segments)))

    for blk in _iter_blocks(code, masked, r"\bstate\s+def", "state"):
        sm = StateMachine(blk.name)
        top = _direct(blk.masked_body)
        sm.states = re.findall(r"(?<![\w.])state\s+(?!def\b)(\w+)\s*[;{]", top)
        if m := re.search(r"\bentry\s*(?:action\s+\w+\s*)?;\s*then\s+(\w+)\s*;", top):
            sm.initial = m.group(1)
        for m in re.finditer(
            r"\btransition\s+(?:(\w+)\s+)?first\s+(\w+)\s+(?:accept\s+(\w+)\s+)?(?:if\s+[^;]*?\s+)?(?:do\s+[^;]*?\s+)?then\s+(\w+)\s*;",
            top,
        ):
            sm.transitions.append((m.group(2), m.group(3) or m.group(1) or "", m.group(4)))
        if sm.initial is None and sm.states:
            sm.initial = sm.states[0]
        model.state_machines.append(sm)

    for blk in _iter_blocks(code, masked, r"\baction\s+def", "action"):
        af = ActionFlow(blk.name)
        top = _direct(blk.masked_body)
        af.actions = re.findall(r"(?<![\w.])action\s+(?!def\b)(\w+)\s*(?::\s*\w+\s*)?[;{]", top)
        for chain in re.findall(r"\bfirst\s+(\w+(?:\s+then\s+\w+)+)\s*;", top):
            steps = re.split(r"\s+then\s+", chain)
            af.successions.extend(zip(steps, steps[1:]))
        model.action_flows.append(af)

    part_def_spans = [
        (m.start(), _matching_brace(masked, m.end() - 1))
        for m in re.finditer(r"\bpart\s+def\s+" + _NAME + r"\s*\{", masked)
    ]
    for m in _PART_USAGE_RE.finditer(masked):
        if not any(s <= m.start() <= e for s, e in part_def_spans):
            model.top_usages[_unquote(m.group(1))] = _unquote(m.group(2))

    return model
