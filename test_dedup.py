"""
test_dedup.py -- unit tests for dedup.py
Run with: python test_dedup.py
No server or DB required.
"""

import sys
import os
# Force UTF-8 on Windows so Unicode chars don't crash cp1252 console
if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    import io
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
sys.path.insert(0, os.path.dirname(__file__))

from datetime import datetime, timedelta
from dedup import (
    is_duplicate,
    dedup_list,
    GPS_DIST_M,
    TIME_WINDOW_S,
    IOU_THRESHOLD,
)

PASS = "\033[92mPASS\033[0m"
FAIL = "\033[91mFAIL\033[0m"
_results = []


def check(label: str, condition: bool):
    status = PASS if condition else FAIL
    print(f"  [{status}]  {label}")
    _results.append(condition)


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

BASE_TIME = datetime(2026, 10, 8, 12, 0, 0)

def make_det(conf=0.80, lat=16.1656, lng=75.6503, dt_seconds=0, bbox=None, snap=None):
    """Build a detection dict as dedup_list expects."""
    return {
        "lat": lat,
        "lng": lng,
        "created_at": BASE_TIME + timedelta(seconds=dt_seconds),
        "confidence": conf,
        "bbox": bbox,
        "snapshot_path": snap or f"detections/fake_{conf}_{dt_seconds}.jpg",
    }


# ─────────────────────────────────────────────────────────────────────────────
# Test 1 – 5 near-identical GPS detections → 1 survivor
# ─────────────────────────────────────────────────────────────────────────────
print("\n── Test 1: 5 near-identical detections → should collapse to 1 ──")

near_dets = [
    make_det(conf=0.71, dt_seconds=0),
    make_det(conf=0.85, dt_seconds=5),    # best confidence
    make_det(conf=0.62, dt_seconds=10),
    make_det(conf=0.77, dt_seconds=15),
    make_det(conf=0.68, dt_seconds=20),
]
keep1, drop1 = dedup_list(near_dets)

check("keep list has exactly 1 detection",  len(keep1) == 1)
check("drop list has exactly 4 detections", len(drop1) == 4)
check("winner has highest confidence (0.85)", keep1[0]["confidence"] == 0.85)


# ─────────────────────────────────────────────────────────────────────────────
# Test 2 – 2 detections far apart (>10 m) → both survive
# ─────────────────────────────────────────────────────────────────────────────
print("\n── Test 2: 2 detections >10 m apart → should stay 2 ──")

# ~111 m per 0.001° latitude at this latitude
far_dets = [
    make_det(conf=0.80, lat=16.1656, lng=75.6503, dt_seconds=0),
    make_det(conf=0.75, lat=16.1667, lng=75.6503, dt_seconds=5),  # ~122 m north
]
keep2, drop2 = dedup_list(far_dets)

check("keep list has exactly 2 detections", len(keep2) == 2)
check("drop list is empty",                 len(drop2) == 0)


# ─────────────────────────────────────────────────────────────────────────────
# Test 3 – outside time window (>30 s) → both survive even if same GPS
# ─────────────────────────────────────────────────────────────────────────────
print("\n── Test 3: same GPS but >30 s apart → should stay 2 ──")

time_far = [
    make_det(conf=0.80, dt_seconds=0),
    make_det(conf=0.75, dt_seconds=35),   # 35 s > TIME_WINDOW_S
]
keep3, drop3 = dedup_list(time_far)

check("keep list has exactly 2 detections", len(keep3) == 2)
check("drop list is empty",                 len(drop3) == 0)


# ─────────────────────────────────────────────────────────────────────────────
# Test 4 – no-GPS fallback: high-IoU + within time → duplicate
# ─────────────────────────────────────────────────────────────────────────────
print("\n── Test 4: no GPS, high IoU within 30 s → duplicate ──")

box_a = (100, 100, 300, 300)   # 200×200 box
box_b = (110, 110, 310, 310)   # slightly shifted – IoU ~0.82
no_gps_dup = [
    {"lat": None, "lng": None, "created_at": BASE_TIME,
     "confidence": 0.80, "bbox": box_a, "snapshot_path": "det_a.jpg"},
    {"lat": None, "lng": None, "created_at": BASE_TIME + timedelta(seconds=10),
     "confidence": 0.70, "bbox": box_b, "snapshot_path": "det_b.jpg"},
]
keep4, drop4 = dedup_list(no_gps_dup)

check("keep list has exactly 1 detection",  len(keep4) == 1)
check("drop list has exactly 1 detection",  len(drop4) == 1)
check("winner has higher confidence (0.80)", keep4[0]["confidence"] == 0.80)


# ─────────────────────────────────────────────────────────────────────────────
# Test 5 – no-GPS fallback: low-IoU → NOT duplicate
# ─────────────────────────────────────────────────────────────────────────────
print("\n── Test 5: no GPS, low IoU (<0.3) within 30 s → NOT duplicate ──")

box_c = (100, 100, 200, 200)    # 100×100
box_d = (500, 500, 600, 600)    # entirely separate region – IoU = 0
no_gps_sep = [
    {"lat": None, "lng": None, "created_at": BASE_TIME,
     "confidence": 0.80, "bbox": box_c, "snapshot_path": "det_c.jpg"},
    {"lat": None, "lng": None, "created_at": BASE_TIME + timedelta(seconds=5),
     "confidence": 0.75, "bbox": box_d, "snapshot_path": "det_d.jpg"},
]
keep5, drop5 = dedup_list(no_gps_sep)

check("keep list has exactly 2 detections", len(keep5) == 2)
check("drop list is empty",                 len(drop5) == 0)


# ─────────────────────────────────────────────────────────────────────────────
# Test 6 – new batch vs existing DB rows: duplicate against DB → dropped
# ─────────────────────────────────────────────────────────────────────────────
print("\n── Test 6: new detection duplicates an existing DB row → dropped ──")

existing_db = [make_det(conf=0.90, dt_seconds=-5)]   # already committed
new_batch   = [make_det(conf=0.70, dt_seconds=0)]    # same GPS, within 30 s

keep6, drop6 = dedup_list(new_batch, existing=existing_db)

check("keep list is empty (new is weaker, existing wins)", len(keep6) == 0)
check("drop list has 1",                                   len(drop6) == 1)


# ─────────────────────────────────────────────────────────────────────────────
# Test 7 – is_duplicate() direct API check
# ─────────────────────────────────────────────────────────────────────────────
print("\n── Test 7: is_duplicate() direct checks ──")

t0 = BASE_TIME
t1 = BASE_TIME + timedelta(seconds=10)

check("same coords, within time → True",
      is_duplicate(16.1656, 75.6503, t0, None,
                   16.1656, 75.6503, t1, None))

check("same coords, outside time → False",
      not is_duplicate(16.1656, 75.6503, t0, None,
                       16.1656, 75.6503,
                       t0 + timedelta(seconds=60), None))

check("far coords, within time → False",
      not is_duplicate(16.1656, 75.6503, t0, None,
                       16.1700, 75.6503, t1, None))


# ─────────────────────────────────────────────────────────────────────────────
# Summary
# ─────────────────────────────────────────────────────────────────────────────
passed = sum(_results)
total  = len(_results)
print(f"\n{'─'*50}")
print(f"  Result: {passed}/{total} checks passed")
if passed == total:
    print(f"  {PASS}  All tests passed!")
else:
    print(f"  {FAIL}  {total - passed} check(s) failed.")
print(f"{'─'*50}\n")

sys.exit(0 if passed == total else 1)
