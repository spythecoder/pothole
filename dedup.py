"""
dedup.py – Pothole detection deduplication.

Two detections are considered duplicates when they satisfy EITHER:
  GPS path  : haversine distance < GPS_DIST_M  AND  |Δt| < TIME_WINDOW_S
  No-GPS    : |Δt| < TIME_WINDOW_S             AND  bbox IoU  > IOU_THRESHOLD

When merging a duplicate pair the row with the HIGHER confidence wins;
the weaker row should be deleted / skipped by the caller.
"""

import math
from datetime import datetime
from typing import Optional

# ── Tuneable thresholds ────────────────────────────────────────────────────────
GPS_DIST_M     = 10.0   # metres  – haversine radius for GPS-based dedup
TIME_WINDOW_S  = 30.0   # seconds – maximum age difference between two detections
IOU_THRESHOLD  = 0.3    # minimum IoU to call no-GPS detections duplicates
# ──────────────────────────────────────────────────────────────────────────────


# ── Geometry helpers ───────────────────────────────────────────────────────────

def _haversine_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Return the great-circle distance in metres between two GPS points."""
    R = 6_371_000  # Earth radius in metres
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lng2 - lng1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return R * 2 * math.asin(math.sqrt(a))


def _iou(box_a: tuple, box_b: tuple) -> float:
    """
    Compute IoU for two axis-aligned bounding boxes.
    Each box is (x1, y1, x2, y2) in pixel coordinates.
    Returns 0.0 if either box has zero area.
    """
    ax1, ay1, ax2, ay2 = box_a
    bx1, by1, bx2, by2 = box_b

    inter_x1 = max(ax1, bx1)
    inter_y1 = max(ay1, by1)
    inter_x2 = min(ax2, bx2)
    inter_y2 = min(ay2, by2)

    inter_w = max(0.0, inter_x2 - inter_x1)
    inter_h = max(0.0, inter_y2 - inter_y1)
    inter_area = inter_w * inter_h

    area_a = max(0.0, ax2 - ax1) * max(0.0, ay2 - ay1)
    area_b = max(0.0, bx2 - bx1) * max(0.0, by2 - by1)
    union = area_a + area_b - inter_area

    return inter_area / union if union > 0 else 0.0


def _delta_seconds(t1: datetime, t2: datetime) -> float:
    """Absolute time difference in seconds between two datetimes."""
    return abs((t1 - t2).total_seconds())


# ── Core duplicate check ───────────────────────────────────────────────────────

def is_duplicate(
    new_lat:  Optional[float],
    new_lng:  Optional[float],
    new_time: datetime,
    new_box:  Optional[tuple],          # (x1,y1,x2,y2) or None
    existing_lat:  Optional[float],
    existing_lng:  Optional[float],
    existing_time: datetime,
    existing_box:  Optional[tuple],     # (x1,y1,x2,y2) or None
) -> bool:
    """
    Return True if the *new* detection should be considered a duplicate of an
    *existing* one.

    Strategy A – GPS available for both:
        haversine < GPS_DIST_M  AND  |Δt| < TIME_WINDOW_S

    Strategy B – GPS missing on either side (fallback):
        |Δt| < TIME_WINDOW_S   AND  IoU(boxes) > IOU_THRESHOLD
        (If boxes are also missing we cannot decide → return False.)
    """
    dt = _delta_seconds(new_time, existing_time)

    # Both have GPS → strategy A
    if (new_lat is not None and new_lng is not None
            and existing_lat is not None and existing_lng is not None):
        dist = _haversine_m(new_lat, new_lng, existing_lat, existing_lng)
        return dist < GPS_DIST_M and dt < TIME_WINDOW_S

    # Fallback: time + IoU
    if dt < TIME_WINDOW_S and new_box is not None and existing_box is not None:
        return _iou(new_box, existing_box) > IOU_THRESHOLD

    return False


# ── Merge helpers ──────────────────────────────────────────────────────────────

def pick_winner(det_a: dict, det_b: dict) -> tuple[dict, dict]:
    """
    Given two detection dicts (each must have a 'confidence' key),
    return (winner, loser).  Ties go to det_a.
    """
    if det_b["confidence"] > det_a["confidence"]:
        return det_b, det_a
    return det_a, det_b


def merge_detections(candidates: list[dict]) -> tuple[dict, list[dict]]:
    """
    Collapse a list of candidate detections (assumed all duplicates of each
    other) into a single winner.

    Each dict must have at minimum:
        lat, lng, created_at (datetime), confidence,
        bbox (tuple|None),  snapshot_path (str|None)

    Returns (winner_dict, [loser_dict, ...]).
    The caller is responsible for deleting loser snapshot files and DB rows.
    """
    if not candidates:
        raise ValueError("candidates must be non-empty")

    # Sort descending by confidence; highest wins
    ranked = sorted(candidates, key=lambda d: d["confidence"], reverse=True)
    winner = ranked[0]
    losers = ranked[1:]
    return winner, losers


# ── Batch dedup across a list ──────────────────────────────────────────────────

def dedup_list(
    detections: list[dict],
    existing: list[dict] | None = None,
) -> tuple[list[dict], list[dict]]:
    """
    Deduplicate *detections* (new candidates) against themselves and optionally
    against *existing* (already-committed DB rows).

    Each dict must contain:
        lat (float|None), lng (float|None),
        created_at (datetime),
        confidence (float),
        bbox (tuple|None),
        snapshot_path (str|None)

    Returns:
        (keep_list, drop_list)

    keep_list  – unique detections to save (highest-confidence survivors)
    drop_list  – detections to discard; caller should delete their snapshot
                 files and, if they have a DB id, delete the DB row.
    """
    existing = existing or []
    keep: list[dict] = []
    drop: list[dict] = []

    # --- Step 1: deduplicate within the new batch ---
    # Greedy: process in confidence-descending order so the best one "absorbs"
    # weaker duplicates.
    batch_sorted = sorted(detections, key=lambda d: d["confidence"], reverse=True)
    accepted: list[dict] = []   # running list of accepted-within-batch

    for cand in batch_sorted:
        duplicate_found = False
        for acc in accepted:
            if is_duplicate(
                cand["lat"], cand["lng"], cand["created_at"], cand.get("bbox"),
                acc["lat"],  acc["lng"],  acc["created_at"], acc.get("bbox"),
            ):
                duplicate_found = True
                break
        if duplicate_found:
            drop.append(cand)
        else:
            accepted.append(cand)

    # --- Step 2: deduplicate accepted batch against existing DB rows ---
    final_keep: list[dict] = []
    for cand in accepted:
        dup_of_existing = False
        for ex in existing:
            ex_time = ex["created_at"]
            if isinstance(ex_time, str):
                ex_time = datetime.fromisoformat(ex_time)
            if is_duplicate(
                cand["lat"], cand["lng"], cand["created_at"], cand.get("bbox"),
                ex.get("lat"), ex.get("lng"), ex_time, ex.get("bbox"),
            ):
                dup_of_existing = True
                # If the new candidate is better, mark existing for replacement
                if cand["confidence"] > ex.get("confidence", 0):
                    ex["_replace_with"] = cand  # signal to caller
                break
        if dup_of_existing and not cand.get("_replace_with"):
            drop.append(cand)
        else:
            if not dup_of_existing:
                final_keep.append(cand)
            # If it IS a dup but wins on confidence, caller handles replacement
            elif cand.get("_replace_with"):
                final_keep.append(cand)

    return final_keep, drop
