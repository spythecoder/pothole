"""
FastAPI backend for the pothole detection system.
Stores detections in SQLite, exposes endpoints to add and fetch them.

SETUP:
1. pip install fastapi "uvicorn[standard]" sqlalchemy
2. Run: uvicorn backend:app
3. Open http://127.0.0.1:8000/docs to test endpoints in browser (auto-generated UI)
"""

import asyncio
import base64
import json
import threading
import time
import numpy as np
import csv
import io
import math
from fastapi import FastAPI, HTTPException, UploadFile, File, Form, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel
from complaint_generator import generate_complaint_pdf, draft_email, generate_batch_complaint_pdf, draft_batch_email
from routing import route_complaint
from geocode import reverse_geocode
import shutil
import cv2
import re
import uuid
from ultralytics import YOLO
import pytesseract
from PIL import Image
import os
# Point pytesseract to the actual tesseract.exe install location on Windows.
# On Linux/macOS (e.g., GitHub Codespaces), pytesseract uses `tesseract` from PATH.
if os.name == "nt":
    pytesseract.pytesseract.tesseract_cmd = r"C:\Program Files\Tesseract-OCR\tesseract.exe"
from sqlalchemy import create_engine, Column, Integer, String, Float, DateTime, Boolean, text
from sqlalchemy.orm import declarative_base, sessionmaker
from datetime import datetime
from typing import Optional, List
import os
from dedup import dedup_list, is_duplicate

# ---- DATABASE SETUP ----
DATABASE_URL = "sqlite:///./potholes.db"
engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})
SessionLocal = sessionmaker(bind=engine)
Base = declarative_base()


class Detection(Base):
    __tablename__ = "detections"

    id = Column(Integer, primary_key=True, index=True)
    lat = Column(Float, nullable=True)
    lng = Column(Float, nullable=True)
    address = Column(String, nullable=True)
    severity = Column(String)
    confidence = Column(Float)
    snapshot_path = Column(String, nullable=True)
    status = Column(String, default="new")   # new / reported / resolved
    is_flagged = Column(Boolean, default=False)  # soft-delete for false positives
    created_at = Column(DateTime, default=datetime.utcnow)
    source = Column(String, default="video")     # video / public / live
    frame_time = Column(Float, nullable=True)    # seconds into the source video
    location_source = Column(String, nullable=True)  # frame_overlay / device_gps
    gps_accuracy_m = Column(Float, nullable=True)
    city = Column(String, nullable=True)
    district = Column(String, nullable=True)
    state = Column(String, nullable=True)
    country = Column(String, nullable=True)
    repair_snapshot_path = Column(String, nullable=True)
    repair_verified = Column(Boolean, nullable=True)


class Scan(Base):
    __tablename__ = "scans"

    id = Column(Integer, primary_key=True, index=True)
    upload_id = Column(String, unique=True, index=True)
    filename = Column(String, nullable=False)
    pothole_count = Column(Integer, nullable=False, default=0)
    duration_seconds = Column(Float, nullable=True)
    status = Column(String, nullable=False, default="clear")
    annotated_video_path = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


Base.metadata.create_all(bind=engine)

# ---- SAFE SCHEMA MIGRATION (adds new columns to existing DB without data loss) ----
# SQLite create_all only creates missing TABLES, not missing COLUMNS.
# We attempt each ALTER TABLE; SQLite raises OperationalError if column exists,
# which we silently ignore.
_migration_stmts = [
    "ALTER TABLE detections ADD COLUMN source TEXT DEFAULT 'video'",
    "ALTER TABLE detections ADD COLUMN frame_time REAL",
    "ALTER TABLE detections ADD COLUMN location_source TEXT",
    "ALTER TABLE detections ADD COLUMN gps_accuracy_m REAL",
    "ALTER TABLE detections ADD COLUMN city TEXT",
    "ALTER TABLE detections ADD COLUMN district TEXT",
    "ALTER TABLE detections ADD COLUMN state TEXT",
    "ALTER TABLE detections ADD COLUMN country TEXT",
    "ALTER TABLE detections ADD COLUMN repair_snapshot_path TEXT",
    "ALTER TABLE detections ADD COLUMN repair_verified INTEGER",
    "ALTER TABLE scans ADD COLUMN annotated_video_path TEXT",
]
with engine.connect() as _conn:
    for _stmt in _migration_stmts:
        try:
            _conn.execute(text(_stmt))
            _conn.commit()
        except Exception:
            pass  # Column already exists – that's fine

# ---- PYDANTIC SCHEMAS (what the API accepts/returns) ----
class DetectionCreate(BaseModel):
    lat: Optional[float] = None
    lng: Optional[float] = None
    address: Optional[str] = None
    severity: str
    confidence: float
    snapshot_path: Optional[str] = None
    is_flagged: Optional[bool] = False
    source: Optional[str] = "video"
    frame_time: Optional[float] = None
    location_source: Optional[str] = None
    gps_accuracy_m: Optional[float] = None
    city: Optional[str] = None
    district: Optional[str] = None
    state: Optional[str] = None
    country: Optional[str] = None


class DetectionOut(DetectionCreate):
    id: int
    status: str
    is_flagged: Optional[bool] = False
    repair_snapshot_path: Optional[str] = None
    repair_verified: Optional[bool] = None
    created_at: datetime

    class Config:
        from_attributes = True


class ScanOut(BaseModel):
    id: int
    upload_id: Optional[str] = None
    filename: str
    pothole_count: int
    duration_seconds: Optional[float] = None
    status: str
    annotated_video_path: Optional[str] = None
    created_at: datetime

    class Config:
        from_attributes = True


# ---- APP ----
app = FastAPI(title="Pothole Detection API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/")
def get_dashboard():
    return FileResponse("dashboard.html")


def backfill_scan_history():
    """Build scan cards for uploads saved by older versions of the app."""
    uploads_dir = "uploads"
    if not os.path.isdir(uploads_dir):
        return

    db = SessionLocal()
    try:
        for entry in os.scandir(uploads_dir):
            if not entry.is_file():
                continue
            upload_id, separator, filename = entry.name.partition("_")
            if not separator or not re.fullmatch(r"[0-9a-f]{12}", upload_id):
                continue
            if db.query(Scan).filter(Scan.upload_id == upload_id).first():
                continue
            count = db.query(Detection).filter(
                Detection.snapshot_path.like(f"%upload_{upload_id}_%")
            ).count()
            db.add(Scan(
                upload_id=upload_id,
                filename=filename,
                pothole_count=count,
                status="found" if count else "clear",
                created_at=datetime.fromtimestamp(entry.stat().st_mtime),
            ))

        db.flush()
        linked_uploads = [
            scan.upload_id for scan in db.query(Scan).all()
            if scan.upload_id and scan.upload_id != "legacy-video-history"
        ]
        video_rows = db.query(Detection).filter(Detection.source == "video").all()
        unlinked_video_rows = []
        for detection in video_rows:
            snapshot = (detection.snapshot_path or "").replace("\\", "/").rsplit("/", 1)[-1]
            if not snapshot.startswith("upload_"):
                continue
            if any(snapshot.startswith(f"upload_{upload_id}_") for upload_id in linked_uploads):
                continue
            unlinked_video_rows.append(detection)

        if unlinked_video_rows:
            legacy_scan = db.query(Scan).filter(Scan.upload_id == "legacy-video-history").first()
            legacy_values = {
                "filename": "Older video history (individual scan details unavailable)",
                "pothole_count": len(unlinked_video_rows),
                "status": "found",
                "created_at": max(row.created_at for row in unlinked_video_rows if row.created_at),
            }
            if legacy_scan:
                for key, value in legacy_values.items():
                    setattr(legacy_scan, key, value)
            else:
                db.add(Scan(upload_id="legacy-video-history", **legacy_values))
        db.commit()
    finally:
        db.close()


backfill_scan_history()


@app.get("/scans", response_model=List[ScanOut])
def get_scans():
    db = SessionLocal()
    try:
        return db.query(Scan).order_by(Scan.created_at.desc()).limit(50).all()
    finally:
        db.close()


@app.post("/detections", response_model=DetectionOut)
def create_detection(detection: DetectionCreate):
    db = SessionLocal()
    db_detection = Detection(**detection.dict())
    db.add(db_detection)
    db.commit()
    db.refresh(db_detection)
    db.close()
    return db_detection


@app.get("/detections", response_model=List[DetectionOut])
def get_detections(include_flagged: bool = False):
    db = SessionLocal()
    if include_flagged:
        results = db.query(Detection).all()
    else:
        results = db.query(Detection).filter((Detection.is_flagged == False) | (Detection.is_flagged == None)).all()
    db.close()
    return results


@app.get("/detections/flagged", response_model=List[DetectionOut])
def get_flagged_detections():
    db = SessionLocal()
    results = db.query(Detection).filter(Detection.is_flagged == True).all()
    db.close()
    return results


@app.get("/detections/export")
def export_detections(format: str = "csv"):
    db = SessionLocal()
    rows = db.query(Detection).filter((Detection.is_flagged == False) | (Detection.is_flagged == None)).all()
    db.close()

    fmt = format.lower().strip()
    if fmt == "geojson":
        features = []
        for d in rows:
            if d.lat is None or d.lng is None:
                continue
            features.append({
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [d.lng, d.lat]},
                "properties": {
                    "id": d.id,
                    "severity": d.severity,
                    "confidence": d.confidence,
                    "status": d.status,
                    "address": d.address,
                    "source": d.source,
                    "created_at": d.created_at.isoformat() if d.created_at else None,
                },
            })
        return Response(
            content=json.dumps({"type": "FeatureCollection", "features": features}, indent=2),
            media_type="application/geo+json",
            headers={"Content-Disposition": 'attachment; filename="potholes.geojson"'},
        )

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["id", "lat", "lng", "address", "severity", "confidence", "status", "source", "repair_verified", "created_at"])
    for d in rows:
        writer.writerow([
            d.id, d.lat, d.lng, d.address or "", d.severity,
            round(d.confidence or 0, 4), d.status, d.source,
            d.repair_verified, d.created_at.isoformat() if d.created_at else "",
        ])
    return Response(
        content=buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="potholes.csv"'},
    )


@app.get("/analytics/summary")
def get_analytics_summary(sla_days: int = 7):
    db = SessionLocal()
    rows = db.query(Detection).filter((Detection.is_flagged == False) | (Detection.is_flagged == None)).all()
    db.close()

    now = datetime.utcnow()
    sla_overdue_ids = []
    for d in rows:
        if d.status == "reported" and d.severity == "major" and d.created_at:
            if (now - d.created_at).total_seconds() > sla_days * 86400:
                sla_overdue_ids.append(d.id)

    # Cluster nearby detections (~150m grid cell) to surface repeat hotspots
    cells = {}
    for d in rows:
        if d.lat is None or d.lng is None or d.status == "resolved":
            continue
        key = (round(d.lat, 3), round(d.lng, 3))
        cells.setdefault(key, []).append(d)

    hotspots = []
    for (clat, clng), group in cells.items():
        if len(group) >= 2:
            hotspots.append({
                "lat": sum(x.lat for x in group) / len(group),
                "lng": sum(x.lng for x in group) / len(group),
                "count": len(group),
                "major_count": sum(1 for x in group if x.severity == "major"),
                "address": next((x.address for x in group if x.address), None),
            })
    hotspots.sort(key=lambda h: h["count"], reverse=True)

    unresolved = [d for d in rows if d.status != "resolved"]
    penalty = sum(14 if d.severity == "major" else (6 if d.severity == "medium" else 2) for d in unresolved)
    health_score = max(15, min(100, 100 - penalty)) if rows else 100

    return {
        "total_active": len(rows),
        "unresolved_count": len(unresolved),
        "sla_overdue_count": len(sla_overdue_ids),
        "sla_overdue_ids": sla_overdue_ids,
        "hotspots": hotspots[:10],
        "health_score": health_score,
    }


@app.post("/detections/{detection_id:int}/flag")
def flag_detection(detection_id: int):
    db = SessionLocal()
    detection = db.query(Detection).filter(Detection.id == detection_id).first()
    if not detection:
        db.close()
        raise HTTPException(status_code=404, detail="Detection not found")
    detection.is_flagged = True
    snap = detection.snapshot_path
    db.commit()
    db.close()

    # Archive false positive snapshot for hard-negative model retraining
    if snap and os.path.exists(snap):
        fp_dir = os.path.join("detections", "false_positives")
        os.makedirs(fp_dir, exist_ok=True)
        try:
            shutil.copy2(snap, os.path.join(fp_dir, f"fp_{detection_id}_{os.path.basename(snap)}"))
        except Exception as exc:
            print(f"False-positive archive copy failed: {exc}")

    return {"id": detection_id, "is_flagged": True, "message": "Detection flagged as false positive"}


@app.post("/detections/{detection_id:int}/restore")
def restore_detection(detection_id: int):
    db = SessionLocal()
    detection = db.query(Detection).filter(Detection.id == detection_id).first()
    if not detection:
        db.close()
        raise HTTPException(status_code=404, detail="Detection not found")
    detection.is_flagged = False
    db.commit()
    db.close()
    return {"id": detection_id, "is_flagged": False, "message": "Detection restored to active map"}


@app.get("/detections/{detection_id:int}", response_model=DetectionOut)
def get_detection(detection_id: int):
    db = SessionLocal()
    result = db.query(Detection).filter(Detection.id == detection_id).first()
    db.close()
    if not result:
        raise HTTPException(status_code=404, detail="Detection not found")
    return result


@app.patch("/detections/{detection_id:int}/status")
def update_status(detection_id: int, status: str):
    if status not in {"new", "reported", "resolved"}:
        raise HTTPException(status_code=422, detail="Status must be new, reported, or resolved.")
    db = SessionLocal()
    detection = db.query(Detection).filter(Detection.id == detection_id).first()
    if not detection:
        db.close()
        raise HTTPException(status_code=404, detail="Detection not found")
    detection.status = status
    db.commit()
    db.close()
    return {"id": detection_id, "status": status}


@app.post("/detections/{detection_id:int}/complaint")
def create_complaint(detection_id: int):
    db = SessionLocal()
    detection = db.query(Detection).filter(Detection.id == detection_id).first()
    if not detection:
        db.close()
        raise HTTPException(status_code=404, detail="Detection not found")

    # GPS is authoritative for the jurisdiction. Refresh the address and
    # administrative area from coordinates before choosing any recipients.
    if detection.lat is not None and detection.lng is not None:
        try:
            geo = reverse_geocode(detection.lat, detection.lng)
            if geo:
                detection.address = formatted_geocode_address(geo) or detection.address
                detection.city = geo.get("city")
                detection.district = geo.get("district")
                detection.state = geo.get("state")
                detection.country = geo.get("country")
                db.commit()
                db.refresh(detection)
        except Exception as e:
            print(f"Auto-geocoding failed: {e}")

    detection_dict = {
        "id": detection.id,
        "lat": detection.lat,
        "lng": detection.lng,
        "address": detection.address or "Address unavailable — use the GPS coordinates below",
        "severity": detection.severity,
        "confidence": detection.confidence,
        "snapshot_path": detection.snapshot_path,
        "created_at": detection.created_at.isoformat()
    }

    authority = route_complaint(
        detection.address,
        city=detection.city,
        district=detection.district,
        state=detection.state,
        country=detection.country,
    )
    pdf_path = generate_complaint_pdf(detection_dict)
    email = draft_email(detection_dict, authority or {})
    db.close()

    return {
        "pdf_path": pdf_path,
        "routed_to": authority,
        "location": {
            "address": detection.address,
            "city": detection.city,
            "district": detection.district,
            "state": detection.state,
            "country": detection.country,
        },
        "email": email
    }


@app.get("/detections/{detection_id}/complaint/download")
def download_complaint_pdf(detection_id: int):
    pdf_path = f"complaints/complaint_{detection_id}.pdf"
    if not os.path.exists(pdf_path):
        raise HTTPException(status_code=404, detail="PDF not found. Generate it first via POST /detections/{id}/complaint")
    return FileResponse(pdf_path, media_type="application/pdf", filename=f"complaint_{detection_id}.pdf")


@app.post("/detections/{detection_id:int}/verify-repair")
def verify_repair(detection_id: int, file: UploadFile = File(...)):
    """Run YOLO on a post-repair photo to verify whether the pothole is resolved."""
    if model is None:
        raise HTTPException(status_code=500, detail="Model not loaded")

    db = SessionLocal()
    detection = db.query(Detection).filter(Detection.id == detection_id).first()
    if not detection:
        db.close()
        raise HTTPException(status_code=404, detail="Detection not found")

    raw_bytes = file.file.read()
    arr = np.frombuffer(raw_bytes, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        db.close()
        raise HTTPException(status_code=400, detail="Invalid image file")

    results = model(img, conf=CONF_THRESHOLD, verbose=False)
    boxes = results[0].boxes
    remaining = len(boxes)
    verified = remaining == 0

    annotated = img.copy()
    for box in boxes:
        x1, y1, x2, y2 = [int(v) for v in box.xyxy[0].tolist()]
        cv2.rectangle(annotated, (x1, y1), (x2, y2), (0, 0, 255), 2)

    os.makedirs("detections", exist_ok=True)
    repair_path = os.path.join("detections", f"repair_{detection_id}_{int(time.time())}.jpg")
    cv2.imwrite(repair_path, annotated)

    detection.repair_snapshot_path = repair_path
    detection.repair_verified = verified
    if verified:
        detection.status = "resolved"
    db.commit()
    db.refresh(detection)
    db.close()

    return {
        "id": detection_id,
        "repair_verified": verified,
        "remaining_potholes": remaining,
        "status": detection.status,
        "repair_snapshot_path": repair_path,
    }


@app.post("/complaints/batch")
def create_batch_complaint(detection_ids: Optional[List[int]] = None):
    """Group unresolved detections by authority into consolidated PDFs & email drafts."""
    db = SessionLocal()
    query = db.query(Detection).filter(
        (Detection.is_flagged == False) | (Detection.is_flagged == None),
        Detection.status != "resolved",
    )
    if detection_ids:
        query = query.filter(Detection.id.in_(detection_ids))
    rows = query.all()
    db.close()

    if not rows:
        raise HTTPException(status_code=404, detail="No unresolved detections found for batching.")

    grouped = {}
    for d in rows:
        auth = route_complaint(
            d.address,
            city=d.city,
            district=d.district,
            state=d.state,
            country=d.country,
        ) or {
            "department": "Unassigned / General Road Authority",
            "to": [],
            "cc": [],
        }
        dept_key = auth.get("department") or "Unassigned"
        if dept_key not in grouped:
            grouped[dept_key] = {"authority": auth, "detections": []}
        grouped[dept_key]["detections"].append({
            "id": d.id,
            "lat": d.lat,
            "lng": d.lng,
            "address": d.address,
            "severity": d.severity,
            "confidence": d.confidence,
            "snapshot_path": d.snapshot_path,
            "created_at": d.created_at.isoformat() if d.created_at else "",
        })

    batches = []
    for dept_key, bundle in grouped.items():
        batch_id = uuid.uuid4().hex[:8]
        pdf_path = generate_batch_complaint_pdf(bundle["detections"], bundle["authority"], batch_id)
        email = draft_batch_email(bundle["detections"], bundle["authority"])
        batches.append({
            "batch_id": batch_id,
            "department": dept_key,
            "count": len(bundle["detections"]),
            "detection_ids": [x["id"] for x in bundle["detections"]],
            "pdf_url": f"/complaints/batch/download/{batch_id}",
            "pdf_path": pdf_path,
            "email": email,
        })

    return {"batches": batches, "total_detections": len(rows)}


@app.get("/complaints/batch/download/{batch_id}")
def download_batch_complaint_pdf(batch_id: str):
    safe_id = re.sub(r"[^a-zA-Z0-9_-]", "", batch_id)
    pdf_path = os.path.join("complaints", f"batch_complaint_{safe_id}.pdf")
    if not os.path.exists(pdf_path):
        raise HTTPException(status_code=404, detail="Batch PDF not found.")
    return FileResponse(pdf_path, media_type="application/pdf", filename=f"batch_complaint_{safe_id}.pdf")


# Keep the catch-all snapshot route after specific detection routes such as
# ``/{id}/complaint/download`` so report requests are not mistaken for images.
@app.get("/detections/{filename:path}")
def get_detection_snapshot(filename: str):
    file_path = os.path.join("detections", os.path.basename(filename))
    if os.path.exists(file_path):
        return FileResponse(file_path)
    if os.path.exists(filename):
        return FileResponse(filename)
    raise HTTPException(status_code=404, detail="File not found")


# ---- MODEL (loaded once at startup) ----
MODEL_PATH = "best.pt"
model = None
try:
    model = YOLO(MODEL_PATH)
except Exception as e:
    print(f"WARNING: could not load model at {MODEL_PATH}: {e}")

SEVERITY_THRESHOLDS = {"minor": 0.02, "medium": 0.06}
CONF_THRESHOLD = 0.5
FRAME_SKIP = 8


def estimate_severity(area_ratio):
    if area_ratio < SEVERITY_THRESHOLDS["minor"]:
        return "minor"
    elif area_ratio < SEVERITY_THRESHOLDS["medium"]:
        return "medium"
    return "major"


def extract_frame_location(frame):
    h, w = frame.shape[:2]
    crop = frame[int(h * 0.82):h, 0:w]
    if crop.size == 0:
        return None, None, ""
    crop = cv2.resize(crop, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    pil_img = Image.fromarray(cv2.cvtColor(crop, cv2.COLOR_BGR2RGB))
    try:
        text = pytesseract.image_to_string(pil_img)
    except Exception as exc:
        print(f"GPS/address OCR failed: {exc}")
        text = ""

    lat, lng = None, None
    # OCR often includes punctuation immediately after coordinates (for example,
    # ``Long 75.650359.``). Match numeric coordinate tokens only so trailing
    # punctuation cannot make float conversion fail.
    match = re.search(
        r"Lat\s*[:=]?\s*(-?\d{1,2}(?:\.\d+)?)\s*,?\s*"
        r"Long\s*[:=]?\s*(-?\d{1,3}(?:\.\d+)?)",
        text,
        re.IGNORECASE,
    )
    if match:
        parsed_lat, parsed_lng = float(match.group(1)), float(match.group(2))
        if -90 <= parsed_lat <= 90 and -180 <= parsed_lng <= 180:
            lat, lng = parsed_lat, parsed_lng

    return lat, lng, text


def formatted_geocode_address(geo):
    full_address = geo.get("full_address")
    if full_address:
        return full_address
    parts = [
        geo.get("road"),
        geo.get("suburb"),
        geo.get("city"),
        geo.get("district"),
        geo.get("state"),
        geo.get("country"),
        geo.get("postcode"),
    ]
    return ", ".join(dict.fromkeys(part for part in parts if part)) or None


def address_for_coordinates(lat, lng):
    if lat is None or lng is None:
        return {"address": None, "city": None, "district": None, "state": None, "country": None}
    try:
        geo = reverse_geocode(lat, lng)
        if geo:
            return {
                "address": formatted_geocode_address(geo),
                "city": geo.get("city"),
                "district": geo.get("district"),
                "state": geo.get("state"),
                "country": geo.get("country"),
            }
    except Exception as exc:
        print(f"Address lookup failed for ({lat}, {lng}): {exc}")
    return {"address": None, "city": None, "district": None, "state": None, "country": None}


def extract_gps_from_frame(frame):
    lat, lng, text = extract_frame_location(frame)
    location = address_for_coordinates(lat, lng)
    address = location["address"]
    if not address:
        # Preserve a clearly readable address from a camera overlay, but do not
        # invent a Bagalkote street when OCR found no location at all.
        lines = [
            line.strip() for line in text.split("\n")
            if line.strip() and len(line.strip()) > 3 and "=" not in line
            and not re.search(r"\b(?:lat|long)\b", line, re.IGNORECASE)
        ]
        address = lines[0] if lines else None

    return lat, lng, address, location["city"], location["district"], location["state"], location["country"]


def detect_live_location(frame, device_lat, device_lng, device_accuracy_m, device_gps_timestamp):
    """Prefer the location burned into this frame, then a fresh device fix."""
    frame_lat, frame_lng, _ = extract_frame_location(frame)
    if frame_lat is not None and frame_lng is not None:
        return frame_lat, frame_lng, None, "frame_overlay"

    if device_lat is None or device_lng is None or device_gps_timestamp is None:
        return None, None, None, None

    try:
        fix_age = abs(time.time() * 1000 - float(device_gps_timestamp)) / 1000
        if fix_age > 10:
            return None, None, None, None
        return float(device_lat), float(device_lng), device_accuracy_m, "device_gps"
    except (TypeError, ValueError):
        return None, None, None, None


_upload_jobs: dict = {}


@app.get("/upload-video/progress/{job_id}")
def get_upload_progress(job_id: str):
    return _upload_jobs.get(job_id, {"status": "unknown", "percent": 0})


@app.get("/uploads/{filename:path}")
def get_uploaded_file(filename: str):
    file_path = os.path.join("uploads", os.path.basename(filename))
    if os.path.exists(file_path):
        return FileResponse(file_path)
    raise HTTPException(status_code=404, detail="Uploaded file not found")


def _dms_to_deg(dms, ref):
    d = float(dms[0])
    m = float(dms[1])
    s = float(dms[2])
    val = d + (m / 60.0) + (s / 3600.0)
    return -val if ref in ("S", "W") else val


def _extract_exif_gps(pil_img):
    try:
        exif = pil_img.getexif()
        if not exif:
            return None, None
        gps_ifd = exif.get_ifd(34853)
        if not gps_ifd:
            return None, None
        lat = _dms_to_deg(gps_ifd[2], gps_ifd.get(1, "N"))
        lng = _dms_to_deg(gps_ifd[4], gps_ifd.get(3, "E"))
        return lat, lng
    except Exception:
        return None, None


@app.get("/report")
def get_report_page():
    return FileResponse("report.html")


@app.post("/report")
def submit_public_report(
    file: UploadFile = File(...),
    lat: Optional[float] = Form(None),
    lng: Optional[float] = Form(None),
    accuracy_m: Optional[float] = Form(None),
):
    """Citizen photo upload portal: runs YOLO, reads EXIF/browser GPS, deduplicates, and saves."""
    if model is None:
        raise HTTPException(status_code=500, detail="Model not loaded")

    raw_bytes = file.file.read()
    arr = np.frombuffer(raw_bytes, dtype=np.uint8)
    frame = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if frame is None:
        raise HTTPException(status_code=400, detail="Invalid image file")

    location_source = "device_gps" if (lat is not None and lng is not None) else None
    if lat is None or lng is None:
        try:
            pil_img = Image.open(io.BytesIO(raw_bytes))
            exif_lat, exif_lng = _extract_exif_gps(pil_img)
            if exif_lat is not None and exif_lng is not None:
                lat, lng = exif_lat, exif_lng
                location_source = "exif_gps"
        except Exception:
            pass

    if lat is None or lng is None:
        f_lat, f_lng, _ = extract_frame_location(frame)
        if f_lat is not None and f_lng is not None:
            lat, lng = f_lat, f_lng
            location_source = "frame_overlay"

    results = model(frame, conf=CONF_THRESHOLD, verbose=False)
    boxes = results[0].boxes
    if len(boxes) == 0:
        return {"detected": False, "message": "No pothole detected in this photo.", "saved_ids": []}

    h, w = frame.shape[:2]
    frame_area = max(1, h * w)
    location = address_for_coordinates(lat, lng)

    os.makedirs("detections", exist_ok=True)
    db = SessionLocal()
    saved_ids = []
    try:
        existing = []
        if lat is not None and lng is not None:
            existing = [
                {"lat": r.lat, "lng": r.lng, "severity": r.severity}
                for r in db.query(Detection).filter(Detection.lat.isnot(None)).all()
            ]
        for idx, box in enumerate(boxes):
            x1, y1, x2, y2 = box.xyxy[0].tolist()
            conf = float(box.conf[0])
            severity = estimate_severity(((x2 - x1) * (y2 - y1)) / frame_area)

            if lat is not None and lng is not None and is_duplicate({"lat": lat, "lng": lng}, existing):
                continue

            snap = frame.copy()
            cv2.rectangle(snap, (int(x1), int(y1)), (int(x2), int(y2)), (0, 0, 255), 2)
            snap_path = os.path.join("detections", f"public_{int(time.time() * 1000)}_{idx}.jpg")
            cv2.imwrite(snap_path, snap)

            det = Detection(
                lat=lat,
                lng=lng,
                address=location["address"],
                severity=severity,
                confidence=conf,
                snapshot_path=snap_path,
                source="public",
                location_source=location_source,
                gps_accuracy_m=accuracy_m,
                city=location["city"],
                district=location["district"],
                state=location["state"],
                country=location["country"],
            )
            db.add(det)
            db.flush()
            saved_ids.append(det.id)
            if lat is not None and lng is not None:
                existing.append({"lat": lat, "lng": lng, "severity": severity})
        db.commit()
    finally:
        db.close()

    return {
        "detected": True,
        "potholes_found": len(boxes),
        "saved_ids": saved_ids,
        "duplicate_skipped": len(boxes) > 0 and len(saved_ids) == 0,
        "address": location["address"],
        "lat": lat,
        "lng": lng,
    }


@app.post("/upload-video")
def upload_video(file: UploadFile = File(...), job_id: Optional[str] = None):
    if model is None:
        raise HTTPException(status_code=500, detail=f"Model not loaded. Make sure {MODEL_PATH} is in this folder.")

    os.makedirs("uploads", exist_ok=True)
    os.makedirs("detections", exist_ok=True)
    upload_id = uuid.uuid4().hex[:12]
    original_name = os.path.basename((file.filename or "road_video.mp4").replace("\\", "/"))
    video_path = os.path.join("uploads", f"{upload_id}_{original_name}")
    with open(video_path, "wb") as f:
        shutil.copyfileobj(file.file, f)

    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        cap.release()
        raise HTTPException(status_code=400, detail="Could not open uploaded video.")

    frame_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    frame_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    source_fps = cap.get(cv2.CAP_PROP_FPS) or 24.0
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    frame_area = frame_w * frame_h
    if frame_area <= 0:
        cap.release()
        raise HTTPException(status_code=400, detail="Uploaded video has invalid frame dimensions.")

    if job_id:
        _upload_jobs[job_id] = {"status": "processing", "processed": 0, "total": total_frames, "percent": 0, "detections_saved": 0}

    annotated_name = f"annotated_{upload_id}.mp4"
    annotated_path = os.path.join("uploads", annotated_name)
    writer = cv2.VideoWriter(annotated_path, cv2.VideoWriter_fourcc(*"mp4v"), source_fps, (frame_w, frame_h))

    frame_count = 0
    saved_count = 0
    last_boxes = []
    db = SessionLocal()

    try:
        while True:
            ret, frame = cap.read()
            if not ret:
                break
            frame_count += 1
            if job_id and total_frames > 0 and frame_count % 4 == 0:
                _upload_jobs[job_id].update({
                    "processed": frame_count,
                    "percent": min(99, int(frame_count * 100 / total_frames)),
                    "detections_saved": saved_count,
                })

            if frame_count % FRAME_SKIP != 0:
                # Draw last detected boxes onto skipped frames for smooth annotated playback
                out_f = frame.copy()
                for (bx1, by1, bx2, by2, lbl) in last_boxes:
                    cv2.rectangle(out_f, (bx1, by1), (bx2, by2), (0, 0, 255), 2)
                    cv2.putText(out_f, lbl, (bx1, max(16, by1 - 6)), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 0, 255), 2)
                writer.write(out_f)
                continue

            results = model(frame, conf=CONF_THRESHOLD, verbose=False)
            last_boxes = []
            if len(results[0].boxes) == 0:
                writer.write(frame)
                continue

            lat, lng, address, city, district, state, country = extract_gps_from_frame(frame)
            out_f = frame.copy()

            for box in results[0].boxes:
                xyxy = box.xyxy[0].tolist()
                conf = float(box.conf[0])
                x1, y1, x2, y2 = xyxy
                area_ratio = ((x2 - x1) * (y2 - y1)) / frame_area
                severity = estimate_severity(area_ratio)
                lbl = f"{severity.upper()} {int(conf * 100)}%"
                last_boxes.append((int(x1), int(y1), int(x2), int(y2), lbl))
                cv2.rectangle(out_f, (int(x1), int(y1)), (int(x2), int(y2)), (0, 0, 255), 2)
                cv2.putText(out_f, lbl, (int(x1), max(16, int(y1) - 6)), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 0, 255), 2)

                snapshot = frame.copy()
                cv2.rectangle(snapshot, (int(x1), int(y1)), (int(x2), int(y2)), (0, 0, 255), 2)
                snapshot_path = os.path.join("detections", f"upload_{upload_id}_{frame_count}_{saved_count}.jpg")
                if not cv2.imwrite(snapshot_path, snapshot):
                    raise RuntimeError(f"Could not save detection evidence image: {snapshot_path}")

                db_detection = Detection(
                    lat=lat, lng=lng, address=address,
                    severity=severity, confidence=conf,
                    snapshot_path=snapshot_path,
                    location_source="frame_overlay" if lat is not None and lng is not None else None,
                    city=city,
                    district=district,
                    state=state,
                    country=country,
                )
                db.add(db_detection)
                saved_count += 1
            writer.write(out_f)

        if frame_count == 0:
            raise HTTPException(status_code=400, detail="Uploaded video contains no readable frames.")
        scan = Scan(
            upload_id=upload_id,
            filename=original_name,
            pothole_count=saved_count,
            duration_seconds=frame_count / source_fps if source_fps and source_fps > 0 else None,
            status="found" if saved_count else "clear",
            annotated_video_path=annotated_path,
        )
        db.add(scan)
        db.commit()
        db.refresh(scan)
        scan_id = scan.id
        scan_status = scan.status
        if job_id:
            _upload_jobs[job_id].update({"status": "done", "percent": 100, "detections_saved": saved_count})
    except Exception:
        db.rollback()
        if job_id:
            _upload_jobs[job_id] = {"status": "error", "percent": 0}
        raise
    finally:
        db.close()
        cap.release()
        writer.release()

    return {
        "message": "Video processed",
        "detections_saved": saved_count,
        "scan_id": scan_id,
        "scan_status": scan_status,
        "annotated_video_url": f"/uploads/{annotated_name}",
    }


# ── Live page ──────────────────────────────────────────────────────────────────

@app.get("/live")
def get_live_page():
    return FileResponse("live.html")


# ── WebSocket /ws/live ─────────────────────────────────────────────────────────
# Each browser connection gets its own LiveSession that tracks:
#   • a busy flag so we drop frames while one is still being processed (CPU safe)
#   • a list of detections saved this session for within-session dedup
#   • a running server-side FPS counter

class _LiveSession:
    """Lightweight per-connection state."""
    def __init__(self):
        self.busy = False                    # True while YOLO is running
        self.saved: list[dict] = []          # detections committed this session
        self.saved_count = 0
        self._t_last = time.perf_counter()   # for server FPS calculation
        self.fps_server = 0.0

    def tick_fps(self):
        now = time.perf_counter()
        dt = now - self._t_last
        self.fps_server = round(1.0 / dt, 1) if dt > 0 else 0.0
        self._t_last = now


def _run_inference_sync(
    frame_bgr: np.ndarray,
    lat: float | None,
    lng: float | None,
    gps_accuracy_m: float | None,
    gps_timestamp: float | None,
    session: _LiveSession,
    db_session,
) -> dict:
    """
    Runs synchronously in a thread-pool thread.
    Returns a dict with 'boxes' (for the browser) and 'saved' count delta.
    """
    h, w = frame_bgr.shape[:2]
    frame_area = h * w

    results = model(frame_bgr, conf=CONF_THRESHOLD, imgsz=640, verbose=False)
    boxes_out = []
    new_dets = []
    if len(results[0].boxes) == 0:
        return {"boxes": boxes_out, "newly_saved": 0, "saved_ids": []}

    lat, lng, gps_accuracy_m, location_source = detect_live_location(
        frame_bgr, lat, lng, gps_accuracy_m, gps_timestamp
    )

    for box in results[0].boxes:
        xyxy = box.xyxy[0].tolist()
        conf = float(box.conf[0])
        x1, y1, x2, y2 = xyxy
        area_ratio = ((x2 - x1) * (y2 - y1)) / frame_area
        severity = estimate_severity(area_ratio)
        now_dt = datetime.utcnow()

        boxes_out.append({
            "x1": x1, "y1": y1, "x2": x2, "y2": y2,
            "conf": round(conf, 3),
            "severity": severity,
        })

        new_dets.append({
            "lat": lat,
            "lng": lng,
            "created_at": now_dt,
            "confidence": conf,
            "severity": severity,
            "bbox": (x1, y1, x2, y2),
            "snapshot_path": None,  # filled in below if kept
        })

    # Show detections live, but don't archive a locationless pothole as if it
    # had an exact position. The frame overlay or a fresh device fix is needed.
    if lat is None or lng is None:
        return {
            "boxes": boxes_out,
            "newly_saved": 0,
            "saved_ids": [],
            "lat": None,
            "lng": None,
            "location_source": None,
            "gps_accuracy_m": None,
        }

    # ── dedup against everything saved this session ──────────────────────────
    keep, _ = dedup_list(new_dets, existing=session.saved)

    newly_saved = 0
    saved_ids = []
    for det in keep:
        # Save snapshot
        os.makedirs("detections", exist_ok=True)
        snap_name = f"live_{int(time.time()*1000)}_{session.saved_count}.jpg"
        snap_path = os.path.join("detections", snap_name)

        # Draw box on a copy for the snapshot
        snap_frame = frame_bgr.copy()
        b = det["bbox"]
        cv2.rectangle(snap_frame, (int(b[0]), int(b[1])), (int(b[2]), int(b[3])), (0, 255, 0), 2)
        cv2.imwrite(snap_path, snap_frame)
        det["snapshot_path"] = snap_path

        db_det = Detection(
            lat=det["lat"],
            lng=det["lng"],
            severity=det["severity"],
            confidence=det["confidence"],
            snapshot_path=snap_path,
            source="live",
            location_source=location_source,
            gps_accuracy_m=gps_accuracy_m,
            created_at=det["created_at"],
        )
        db_session.add(db_det)
        db_session.commit()
        db_session.refresh(db_det)
        saved_ids.append(db_det.id)

        # Keep a lightweight copy in session memory for future dedup
        session.saved.append({
            "lat": det["lat"],
            "lng": det["lng"],
            "created_at": det["created_at"],
            "confidence": det["confidence"],
            "bbox": det["bbox"],
            "snapshot_path": snap_path,
        })
        session.saved_count += 1
        newly_saved += 1

    return {
        "boxes": boxes_out,
        "newly_saved": newly_saved,
        "saved_ids": saved_ids,
        "lat": lat,
        "lng": lng,
        "location_source": location_source,
        "gps_accuracy_m": gps_accuracy_m,
    }


@app.websocket("/ws/live")
async def ws_live(websocket: WebSocket):
    await websocket.accept()
    session = _LiveSession()
    db = SessionLocal()

    try:
        while True:
            raw = await websocket.receive_text()

            # ── skip frame if still processing previous one ──────────────────
            if session.busy:
                await websocket.send_text(json.dumps({
                    "status": "busy",
                    "fps_server": session.fps_server,
                    "saved": session.saved_count,
                    "boxes": [],
                }))
                continue

            session.busy = True
            session.tick_fps()

            try:
                msg = json.loads(raw)
                # Payload includes the best current device fix; an image overlay
                # is checked server-side and takes precedence for that frame.
                frame_b64: str = msg.get("frame", "")
                lat = msg.get("lat")   # may be None/null
                lng = msg.get("lng")
                gps_accuracy_m = msg.get("accuracy_m")
                gps_timestamp = msg.get("gps_timestamp")

                # Decode JPEG → numpy BGR
                img_bytes = base64.b64decode(frame_b64)
                np_arr = np.frombuffer(img_bytes, dtype=np.uint8)
                frame_bgr = cv2.imdecode(np_arr, cv2.IMREAD_COLOR)

                if frame_bgr is None or model is None:
                    await websocket.send_text(json.dumps({
                        "status": "error",
                        "detail": "bad frame or model not loaded",
                        "boxes": [],
                        "saved": session.saved_count,
                        "fps_server": session.fps_server,
                    }))
                    continue

                # Run YOLO in a thread so the event loop stays free
                loop = asyncio.get_event_loop()
                result = await loop.run_in_executor(
                    None,
                    _run_inference_sync,
                    frame_bgr, lat, lng, gps_accuracy_m, gps_timestamp, session, db,
                )

                await websocket.send_text(json.dumps({
                    "status": "ok",
                    "boxes": result["boxes"],
                    "saved": session.saved_count,
                    "newly_saved": result["newly_saved"],
                    "saved_ids": result["saved_ids"],
                    "lat": result.get("lat"),
                    "lng": result.get("lng"),
                    "location_source": result.get("location_source"),
                    "gps_accuracy_m": result.get("gps_accuracy_m"),
                    "fps_server": session.fps_server,
                }))

            except Exception as exc:
                await websocket.send_text(json.dumps({
                    "status": "error",
                    "detail": str(exc),
                    "boxes": [],
                    "saved": session.saved_count,
                    "fps_server": session.fps_server,
                }))
            finally:
                session.busy = False

    except WebSocketDisconnect:
        print(f"[live] client disconnected  saved={session.saved_count}")
    finally:
        db.close()
