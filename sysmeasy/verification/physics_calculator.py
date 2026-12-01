"""Deterministic physics and budget calculator (Module 5 — Agent consultatif).

Computes total mass, power consumption, and continuous autonomy from
an INPUT 1 component list, and checks budget constraints with simple
Python comparisons (Soft Warning, non-blocking — Livrable 2 §6).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence


@dataclass(frozen=True)
class PhysicsReport:
    """Result of deterministic physics constraint evaluation."""

    total_mass_kg: float
    total_power_w: float
    usable_energy_wh: float
    autonomy_min: float
    mass_margin_kg: float
    autonomy_margin_min: float
    budget_feasible: bool  # renamed from z3_satisfiable — simple Python comparison
    status: str
    warnings: tuple[str, ...] = field(default_factory=tuple)


def missing_values(components: Sequence[Mapping[str, Any]]) -> list[str]:
    """List `component.attribute` entries whose value is unknown (absent or None)."""
    return [
        f"{c.get('name', '?')}.{attr}"
        for c in components
        for attr in ("mass_kg", "power_w")
        if c.get(attr) is None
    ]


def compute_total_mass(components: Sequence[Mapping[str, Any]]) -> float:
    """Return the sum of the known component masses in kilograms (see `missing_values`)."""
    return round(sum(float(c["mass_kg"]) for c in components if c.get("mass_kg") is not None), 4)


def compute_total_power(components: Sequence[Mapping[str, Any]]) -> float:
    """Return the sum of the known component power draws in watts (see `missing_values`)."""
    return round(sum(float(c["power_w"]) for c in components if c.get("power_w") is not None), 4)


def compute_autonomy_minutes(
    capacity_nominal_wh: float,
    power_load_w: float,
    dod: float = 0.85,
) -> float:
    """Compute continuous autonomy in minutes given nominal capacity, load, and DoD."""
    if capacity_nominal_wh <= 0.0:
        raise ValueError("capacity_nominal_wh must be positive")
    if power_load_w <= 0.0:
        raise ValueError("power_load_w must be positive")
    if not 0.0 < dod <= 1.0:
        raise ValueError("dod must be in (0, 1]")
    usable_wh = capacity_nominal_wh * dod
    return (usable_wh / power_load_w) * 60.0


def check_budget_feasibility(
    total_mass_kg: float,
    max_mass_kg: float,
    autonomy_min: float,
    min_autonomy_min: float,
) -> bool:
    """Check mass and autonomy budget constraints with simple Python comparisons.

    Replaces the former Z3 SMT solver call — the constraints are plain
    inequalities (mass <= max, autonomy >= min) that need no formal solver.
    Agent 5 is purely advisory: a False result emits a Soft Warning, never
    blocks the pipeline (Livrable 2 §6 and §8).
    """
    mass_ok = total_mass_kg <= max_mass_kg
    autonomy_ok = autonomy_min >= min_autonomy_min
    return mass_ok and autonomy_ok


def evaluate_system_budgets(
    components: Sequence[Mapping[str, Any]],
    *,
    bus_voltage_v: float,
    battery_capacity_ah: float,
    dod: float = 0.85,
    max_mass_kg: float = 25.0,
    min_autonomy_min: float = 90.0,
) -> PhysicsReport:
    """Evaluate mass, power, autonomy budgets and emit SOFT_WARNING on violations.

    If a mass or power value is unknown, the totals are partial and the status is INCOMPLET.
    """
    missing = missing_values(components)
    if missing:
        partial_mass = compute_total_mass(components)
        partial_power = compute_total_power(components)
        return PhysicsReport(
            total_mass_kg=partial_mass,
            total_power_w=partial_power,
            usable_energy_wh=round(bus_voltage_v * battery_capacity_ah * dod, 4),
            autonomy_min=0.0,
            mass_margin_kg=0.0,
            autonomy_margin_min=0.0,
            budget_feasible=False,
            status="INCOMPLET",
            warnings=(f"Valeurs inconnues : {', '.join(missing)}. Totaux partiels, bilan non concluant.",),
        )
    total_mass = compute_total_mass(components)
    total_power = compute_total_power(components)
    nominal_wh = bus_voltage_v * battery_capacity_ah
    usable_wh = nominal_wh * dod

    warnings: list[str] = []
    if total_power > 0.0:
        autonomy = compute_autonomy_minutes(nominal_wh, total_power, dod)
        autonomy_margin = round(autonomy - min_autonomy_min, 4)
        if autonomy_margin < 0.0:
            warnings.append(
                f"Autonomy below target: {autonomy:.1f} min < {min_autonomy_min:.1f} min"
            )
    else:
        # Power draw not itemized or AC-mains system: skip division by zero, check mass only.
        autonomy = 0.0
        autonomy_margin = 0.0
        warnings.append("Total component power_w is 0 W (AC mains or unitemized load): autonomy check skipped.")

    mass_margin = round(max_mass_kg - total_mass, 4)
    if mass_margin < 0.0:
        warnings.append(
            f"Mass budget exceeded: {total_mass:.2f} kg > {max_mass_kg:.2f} kg"
        )

    sat = check_budget_feasibility(
        total_mass,
        max_mass_kg,
        autonomy if total_power > 0.0 else min_autonomy_min,
        min_autonomy_min,
    )
    status = "OK" if (sat and not warnings) else "SOFT_WARNING"

    return PhysicsReport(
        total_mass_kg=total_mass,
        total_power_w=total_power,
        usable_energy_wh=round(usable_wh, 4),
        autonomy_min=round(autonomy, 4),
        mass_margin_kg=mass_margin,
        autonomy_margin_min=autonomy_margin,
        budget_feasible=sat,
        status=status,
        warnings=tuple(warnings),
    )
