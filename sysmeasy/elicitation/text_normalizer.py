"""Deterministic text normalization for raw engineering specifications.

Cleans up extraction noise, LaTeX artifacts ($ ~), non-standard spaces,
and normalizes numbers before elicitation (Agent 1/2) without project-specific rules.
"""

from __future__ import annotations

import re
import unicodedata


def normalize_specification_text(raw_text: str) -> str:
    """Standardize raw specification text.
    
    1. Unicode NFKC normalization (ligatures, exotic spaces, accents).
    2. Remove LaTeX math wrappers ($...$, $$...$$, ~).
    3. Replace LaTeX symbols with plain equivalents (e.g. \\le -> <=, \\ge -> >=, \\approx -> ~).
    4. Normalize decimal separators in numbers (e.g. 90,0 -> 90.0) when followed by digits.
    5. Clean up multiple spaces while preserving structure and newlines.
    """
    if not raw_text:
        return ""

    # 1. Unicode NFKC normalization
    text = unicodedata.normalize("NFKC", raw_text)

    # 2. Replace non-breaking and thin spaces with standard space
    text = re.sub(r"[\u00a0\u200b\u202f\u2009]", " ", text)

    # 3. Clean common LaTeX math operators/symbols
    text = re.sub(r"\\(?:le|leq)\b", "<=", text)
    text = re.sub(r"\\(?:ge|geq)\b", ">=", text)
    text = re.sub(r"\\times\b", "*", text)
    text = re.sub(r"\\approx\b", "environ", text)
    text = re.sub(r"\\pm\b", "+/-", text)
    text = re.sub(r"\\frac\{([^}]+)\}\{([^}]+)\}", r"(\1/\2)", text)

    # 4. Remove dollar signs used for inline or display math ($90$ -> 90)
    text = re.sub(r"\$\$|\$", "", text)

    # 5. Replace tilde used as non-breaking space or math glue by space,
    # except when used as prefix for approximation (~5 kg -> ~5 kg is fine, but 90.0~i -> 90.0 i)
    text = re.sub(r"(\w)~+(\w)", r"\1 \2", text)
    text = re.sub(r"(\d)~+(\w)", r"\1 \2", text)
    text = re.sub(r"(\w)~+(\d)", r"\1 \2", text)
    # Remove standalone trailing tildes
    text = re.sub(r"\s+~\s+", " ", text)

    # 6. Normalize decimal numbers: replace comma with dot between digits (e.g. 90,5 -> 90.5)
    text = re.sub(r"(\d+),(\d+)", r"\1.\2", text)

    # 7. Normalize spaces per line
    lines = []
    for line in text.splitlines():
        cleaned_line = re.sub(r"[ \t]+", " ", line).strip()
        lines.append(cleaned_line)

    return "\n".join(lines).strip()
