"""Verify source or approved-assumption support for literal SysML attributes."""

from __future__ import annotations

import re
import unicodedata
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable

from sysmeasy.verification.sysml_tree import parse_tree, walk

_PART_DEF_RE = re.compile(r"part\s+def\s+(\w+)\s*\{(.*?)\}", re.DOTALL)
_ATTRIBUTE_RE = re.compile(
    r"attribute\s+(mass_kg|power_w)\s*:\s*Real\s*=\s*([-+]?[0-9]+(?:[.,][0-9]+)?)\s*;"
)
_MEASURE_RE = re.compile(r"(?<![\w.])([-+]?[0-9]+(?:[.,][0-9]+)?)\s*(kg|w)\b", re.IGNORECASE)
_FIELD_UNITS = {"mass_kg": "kg", "power_w": "w"}


def _normalize(text: str) -> str:
    text = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text)
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(char for char in decomposed if not unicodedata.combining(char)).lower()


def _number(value: str) -> Decimal:
    return Decimal(value.replace(",", ".")).normalize()


def _component_aliases(component: Any) -> tuple[tuple[str, ...], ...]:
    name = component.name if hasattr(component, "name") else str(component.get("name", ""))
    description = (
        component.description
        if hasattr(component, "description")
        else str(component.get("description", ""))
    )
    labels = [name, description]
    aliases: list[tuple[str, ...]] = []
    for label in labels:
        terms = tuple(word for word in re.findall(r"[a-z0-9]+", _normalize(label)) if len(word) > 2)
        if terms and terms not in aliases:
            aliases.append(terms)
    return tuple(aliases)


def _supported_in_text(
    component: Any,
    attribute: str,
    value: str,
    text: str,
) -> bool:
    expected_unit = _FIELD_UNITS[attribute]
    expected_value = _number(value)
    aliases = _component_aliases(component)
    segments = re.split(r"(?<=[!?;\n])\s*|(?<=\.)\s+(?=[A-ZÀ-Þ])", text)
    for segment in segments:
        normalized_segment = _normalize(segment)
        if not aliases or not any(all(term in normalized_segment for term in alias) for alias in aliases):
            continue
        for match in _MEASURE_RE.finditer(segment):
            try:
                measured_value = _number(match.group(1))
            except InvalidOperation:
                continue
            if measured_value == expected_value and match.group(2).lower() == expected_unit:
                return True
    return False


def find_ungrounded_numeric_claims(
    sysml_source: str,
    source_text: str,
    components: Iterable[Any],
    assumptions: Iterable[str] = (),
) -> list[dict[str, str]]:
    """Return mass/power literals lacking component-specific source or hypothesis support."""
    component_by_name = {
        str(component.name if hasattr(component, "name") else component.get("name", "")): component
        for component in components
    }
    approved_assumptions = tuple(assumptions)
    claims: list[dict[str, str]] = []

    for part_name, body in _PART_DEF_RE.findall(sysml_source):
        component = component_by_name.get(part_name)
        for attribute, value in _ATTRIBUTE_RE.findall(body):
            if component is None:
                claims.append({
                    "component": part_name,
                    "attribute": attribute,
                    "value": value,
                    "reason": "Aucun composant Input1 correspondant ne permet d'établir la provenance.",
                })
                continue

            source_supported = _supported_in_text(component, attribute, value, source_text)
            assumption_supported = any(
                _supported_in_text(component, attribute, value, assumption)
                and attribute in assumption
                for assumption in approved_assumptions
            )
            if not source_supported and not assumption_supported:
                claims.append({
                    "component": part_name,
                    "attribute": attribute,
                    "value": value,
                    "reason": "Valeur absente de la source et des hypothèses explicitement approuvées.",
                })

    # Every other literal attribute (numeric or quoted string) must appear
    # in the source, a user answer or an approved assumption.
    provenance_texts = (source_text, *approved_assumptions)
    known_numbers = {
        _number(raw)
        for text in provenance_texts
        for raw in re.findall(r"(?<![\w.])[-+]?[0-9]+(?:[.,][0-9]+)?", text)
    }
    normalized_provenance = " ".join(
        re.findall(r"[a-z0-9]+", _normalize(" ".join(provenance_texts)))
    )
    seen: set[tuple[str, str, str]] = {(c["component"], c["attribute"], c["value"]) for c in claims}
    tree = parse_tree(sysml_source)
    for el, parent in walk(tree):
        if el.kind != "attribute" or not el.value:
            continue
        owner_name = (parent.name if parent and parent.name else "Model").strip("'")
        attr_name = el.name or "attribute"
        raw_val = el.value.strip()

        num_match = re.fullmatch(r"([-+]?)\s*([0-9]+(?:[.,][0-9]+)?)", raw_val)
        if num_match:
            compact = f"{num_match.group(1)}{num_match.group(2)}"
            if attr_name in _FIELD_UNITS and parent and parent.is_def and parent.kind == "part":
                continue
            if _number(compact) not in known_numbers and (owner_name, attr_name, compact) not in seen:
                seen.add((owner_name, attr_name, compact))
                claims.append({
                    "component": owner_name,
                    "attribute": attr_name,
                    "value": compact,
                    "reason": "Nombre absent de la source, des réponses utilisateur et des hypothèses approuvées.",
                })
            continue

        if len(raw_val) >= 2 and raw_val[0] == '"' and raw_val[-1] == '"':
            inner = raw_val[1:-1].strip()
            text_tokens = " ".join(re.findall(r"[a-z0-9]+", _normalize(inner)))
            if text_tokens and text_tokens not in normalized_provenance:
                key = (owner_name, attr_name, raw_val)
                if key not in seen:
                    seen.add(key)
                    claims.append({
                        "component": owner_name,
                        "attribute": attr_name,
                        "value": raw_val,
                        "reason": "Valeur textuelle absente de la source, des réponses utilisateur et des hypothèses approuvées.",
                    })

    return claims
