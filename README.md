---
title: CivicPulse Pothole
emoji: 🛣️
colorFrom: green
colorTo: yellow
sdk: docker
app_port: 7860
pinned: false
---

# CivicPulse — AI Pothole Detection & Grievance Pipeline

AI-powered road damage surveillance system using **YOLOv8** (`best.pt`), **FastAPI**, **Leaflet**, and automated municipal grievance routing.

## Features
- **Road Video Analysis (`POST /upload-video`)**: Frame-level YOLO pothole detection, OCR GPS extraction, annotated MP4 export, and real-time progress tracking.
- **Live Camera WebSocket (`/ws/live`)**: Real-time pothole detection with device GPS tagging.
- **Citizen Photo Reporting (`/report`)**: Mobile-friendly photo upload with EXIF/browser GPS and automatic deduplication.
- **Before / After Repair Verification (`POST /detections/{id}/verify-repair`)**: Runs YOLO on post-repair photos to verify resolution.
- **Automated Authority Routing & PDF Reports**: Routes complaints to GHMC / NHAI / PWD / Municipal authorities with single or batch consolidated PDF digests.
- **Analytics & Exports**: Road Health Score, hotspot clustering, SLA overdue tracking, CSV/GeoJSON export, and false-positive archive.

## Quick Start (Local)
```bash
python -m venv venv
# Windows: .\venv\Scripts\Activate.ps1
# Linux/macOS: source venv/bin/activate
pip install -r requirements.txt
uvicorn backend:app --host 127.0.0.1 --port 8000
```
Open **http://127.0.0.1:8000/** (Dashboard) or **http://127.0.0.1:8000/report** (Citizen Portal).

## Quick Start (GitHub Codespaces)
```bash
uvicorn backend:app --host 0.0.0.0 --port 8000
```
