"""Verify source or approved-assumption support for physical SysML literals."""

from __future__ import annotations

import re
import unicodedata
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable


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

    # Every other numeric attribute (tension, capacité, couple, durée…) must at least
    # appear as a number in the source, a user answer or an approved assumption.
    known_numbers = {
        _number(raw)
        for text in (source_text, *approved_assumptions)
        for raw in re.findall(r"(?<![\w.])[-+]?[0-9]+(?:[.,][0-9]+)?", text)
    }
    masked = re.sub(r"/\*.*?\*/", " ", sysml_source, flags=re.DOTALL)
    for owner, body in re.findall(r"(?:part|requirement|attribute|item|port)\s+def\s+('?[\w-]+'?)\s*\{(.*?)\}", masked, re.DOTALL):
        for attribute, value in re.findall(r"attribute\s+(\w+)\s*(?::\s*[\w:]+)?\s*=\s*([-+]?[0-9]+(?:[.,][0-9]+)?)", body):
            if attribute in _FIELD_UNITS:
                continue
            if _number(value) not in known_numbers:
                claims.append({
                    "component": owner.strip("'"),
                    "attribute": attribute,
                    "value": value,
                    "reason": "Nombre absent de la source, des réponses utilisateur et des hypothèses approuvées.",
                })

    return claims
