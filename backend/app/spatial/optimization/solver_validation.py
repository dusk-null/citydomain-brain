"""Contract validation for solver outputs before they enter business evidence."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any


class SolverResultValidationError(ValueError):
    """The solver returned an internally inconsistent result; never report it as valid."""


def validate_solver_solution(
    solution: Any,
    *,
    candidate_count: int,
    k: int | None = None,
    eligible_candidates: Sequence[bool] | None = None,
) -> None:
    """Validate indices, budget, status and objective before selecting/reporting points."""
    errors: list[str] = []
    status = getattr(solution, "status", None)
    if not isinstance(status, str) or not status:
        errors.append("missing solver status")
        status = ""
    if int(candidate_count) < 0:
        errors.append("candidate_count must be >= 0")
    selected = getattr(solution, "selected_indices", None)
    if selected is None:
        selected = []
    if not isinstance(selected, (list, tuple)):
        errors.append("selected_indices must be a list")
        selected = []
    valid_indices: list[int] = []
    for index in selected:
        if isinstance(index, bool) or not isinstance(index, int):
            errors.append(f"selected index is not an integer: {index!r}")
            continue
        if index < 0 or index >= int(candidate_count):
            errors.append(f"selected index out of range: {index} not in [0,{candidate_count})")
            continue
        valid_indices.append(index)
    if len(set(valid_indices)) != len(valid_indices):
        errors.append("selected_indices contains duplicates")
    if k is not None:
        try:
            if int(k) < 0:
                errors.append("budget k must be >= 0")
            elif len(valid_indices) > int(k):
                errors.append(f"selected count {len(valid_indices)} exceeds budget k={k}")
        except (TypeError, ValueError):
            errors.append("budget k is not an integer")
    objective = getattr(solution, "objective_weight", None)
    try:
        objective_value = float(objective)
        if not math.isfinite(objective_value) or objective_value < 0:
            errors.append(f"invalid objective weight: {objective!r}")
    except (TypeError, ValueError):
        errors.append(f"invalid objective weight: {objective!r}")
    has_solution = bool(getattr(solution, "has_solution", False))
    if valid_indices and not has_solution:
        errors.append(f"status {status!r} carries selected candidates but is not a solution status")
    if eligible_candidates is not None:
        if len(eligible_candidates) != int(candidate_count):
            errors.append(
                f"eligible candidate mask length {len(eligible_candidates)} != candidate_count {candidate_count}"
            )
        else:
            ineligible = [idx for idx in valid_indices if not bool(eligible_candidates[idx])]
            if ineligible:
                errors.append(f"selected unsnapped/ineligible candidates: {ineligible}")
    if errors:
        raise SolverResultValidationError("; ".join(errors))


__all__ = ["SolverResultValidationError", "validate_solver_solution"]
