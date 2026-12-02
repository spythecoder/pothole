"""
Pothole video detection pipeline.
Reads a road video, runs your trained YOLOv8 model frame-by-frame,
logs each detection (with severity estimated from box size, timestamp,
and a saved snapshot image).

SETUP:
1. pip install ultralytics opencv-python
2. Put your trained model file (best.pt) in the same folder as this script
3. Put your road video (e.g. road_video.mp4) in the same folder too
4. Run: python detect_video.py

OUTPUT:
- A "detections/" folder with a snapshot image per detection
- A "detections_log.csv" file with one row per detection:
  id, timestamp_sec, severity, confidence, bbox, snapshot_path
"""

import cv2
import csv
import os
from datetime import datetime
from ultralytics import YOLO

# ---- CONFIG ----
MODEL_PATH = "best.pt"
VIDEO_PATH = "road_video.mp4"      # change to your video filename
OUTPUT_DIR = "detections"
LOG_FILE = "detections_log.csv"
CONF_THRESHOLD = 0.5
FRAME_SKIP = 8                      # only process every Nth frame

# severity thresholds based on bbox area as % of frame area
# tune these after looking at a few real detections
SEVERITY_THRESHOLDS = {
    "minor": 0.02,    # bbox area < 2% of frame -> minor
    "medium": 0.06,   # 2-6% of frame -> medium
    # anything bigger -> major
}


def estimate_severity(box_area_ratio):
    if box_area_ratio < SEVERITY_THRESHOLDS["minor"]:
        return "minor"
    elif box_area_ratio < SEVERITY_THRESHOLDS["medium"]:
        return "medium"
    else:
        return "major"


def main():
    os.makedirs(OUTPUT_DIR, exist_ok=True)

    model = YOLO(MODEL_PATH)
    cap = cv2.VideoCapture(VIDEO_PATH)

    if not cap.isOpened():
        print(f"ERROR: could not open video at {VIDEO_PATH}")
        return

    fps = cap.get(cv2.CAP_PROP_FPS) or 30
    frame_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    frame_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    frame_area = frame_w * frame_h

    detection_id = 0
    frame_count = 0

    log_rows = []

    while True:
        ret, frame = cap.read()
        if not ret:
            break

        frame_count += 1
        if frame_count % FRAME_SKIP != 0:
            continue

        timestamp_sec = frame_count / fps
        results = model(frame, conf=CONF_THRESHOLD, verbose=False)

        for box in results[0].boxes:
            detection_id += 1

            xyxy = box.xyxy[0].tolist()  # [x1, y1, x2, y2]
            conf = float(box.conf[0])
            x1, y1, x2, y2 = xyxy
            box_area = (x2 - x1) * (y2 - y1)
            area_ratio = box_area / frame_area
            severity = estimate_severity(area_ratio)

            # save snapshot with box drawn
            snapshot = frame.copy()
            cv2.rectangle(snapshot, (int(x1), int(y1)), (int(x2), int(y2)), (0, 0, 255), 2)
            cv2.putText(snapshot, f"{severity} ({conf:.2f})", (int(x1), int(y1) - 10),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 255), 2)
            snapshot_path = os.path.join(OUTPUT_DIR, f"detection_{detection_id}.jpg")
            cv2.imwrite(snapshot_path, snapshot)

            log_rows.append({
                "id": detection_id,
                "timestamp_sec": round(timestamp_sec, 2),
                "confidence": round(conf, 3),
                "severity": severity,
                "bbox": f"{int(x1)},{int(y1)},{int(x2)},{int(y2)}",
                "snapshot_path": snapshot_path,
                "logged_at": datetime.now().isoformat()
                # NOTE: GPS lat/lng needs to be added here — either from
                # video file metadata or a paired GPS log matched by timestamp.
                # Left as a placeholder until you decide your GPS source.
            })

    cap.release()

    # write CSV log
    if log_rows:
        with open(LOG_FILE, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=log_rows[0].keys())
            writer.writeheader()
            writer.writerows(log_rows)

    print(f"Done. {detection_id} detections logged.")
    print(f"Snapshots saved in: ./{OUTPUT_DIR}/")
    print(f"Log saved as: ./{LOG_FILE}")


if __name__ == "__main__":
    main()
