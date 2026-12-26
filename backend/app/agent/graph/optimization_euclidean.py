"""Euclidean coverage-matrix inputs for the optimization node."""

from __future__ import annotations

import numpy as np

DISTANCE_CHUNK_SIZE = 500


def build_euclidean_coverage_terms(
    *,
    demand_xy: np.ndarray,
    existing_xy: np.ndarray,
    candidate_xy: np.ndarray,
    threshold: float,
) -> tuple[np.ndarray, list[list[int]]]:
    """Return baseline-covered demand mask and candidate covering lists."""
    baseline_mask = np.zeros(len(demand_xy), dtype=bool)
    radius_sq = threshold * threshold
    if len(existing_xy) and len(demand_xy):
        for start in range(0, len(demand_xy), DISTANCE_CHUNK_SIZE):
            chunk = demand_xy[start : start + DISTANCE_CHUNK_SIZE]
            diff = chunk[:, None, :] - existing_xy[None, :, :]
            dist_sq = np.sum(diff * diff, axis=2)
            baseline_mask[start : start + DISTANCE_CHUNK_SIZE] = np.any(dist_sq <= radius_sq, axis=1)

    covering: list[list[int]] = []
    if len(candidate_xy) and len(demand_xy):
        for start in range(0, len(demand_xy), DISTANCE_CHUNK_SIZE):
            chunk = demand_xy[start : start + DISTANCE_CHUNK_SIZE]
            diff = chunk[:, None, :] - candidate_xy[None, :, :]
            dist_sq = np.sum(diff * diff, axis=2)
            mask = dist_sq <= radius_sq
            for row in mask:
                covering.append(np.flatnonzero(row).astype(int).tolist())
    else:
        covering = [[] for _ in range(len(demand_xy))]
    return baseline_mask, covering


__all__ = ["DISTANCE_CHUNK_SIZE", "build_euclidean_coverage_terms"]
