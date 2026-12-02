"""
Generates a complaint PDF for a given detection, and a rich email draft
with smart TO/CC tagging, Google Maps link, and photo evidence references.
"""

import os
import base64
from datetime import datetime
from xml.sax.saxutils import escape
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import cm
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Image as RLImage
from reportlab.lib.styles import getSampleStyleSheet

OUTPUT_DIR = "complaints"

SEVERITY_REQUESTS = {
    "major": {
        "priority": "High",
        "subject": "Urgent pothole inspection and repair request",
        "action": "Please arrange prompt site verification and prioritize repair if confirmed.",
    },
    "medium": {
        "priority": "Medium",
        "subject": "Pothole inspection and repair request",
        "action": "Please inspect the reported pothole and schedule repair based on the site condition.",
    },
    "minor": {
        "priority": "Routine",
        "subject": "Routine pothole inspection and repair request",
        "action": "Please verify the reported pothole and include it in routine maintenance if confirmed.",
    },
}


def severity_request(severity):
    key = str(severity or "unknown").lower()
    return SEVERITY_REQUESTS.get(key, {
        "priority": "Unrated",
        "subject": "Pothole inspection request",
        "action": "Please inspect the reported road defect and determine the appropriate repair.",
    })


def generate_complaint_pdf(detection: dict) -> str:
    """
    Generates a formal PDF report.
    detection expects keys: id, lat, lng, address, severity, confidence, snapshot_path, created_at
    """
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    pdf_path = os.path.join(OUTPUT_DIR, f"complaint_{detection['id']}.pdf")

    doc = SimpleDocTemplate(pdf_path, pagesize=A4)
    styles = getSampleStyleSheet()
    elements = []

    elements.append(Paragraph("POTHOLE INSPECTION & REPAIR REQUEST", styles["Title"]))
    elements.append(Spacer(1, 0.5 * cm))

    ref_id = f"REF-ROAD-{detection['id']:06d}"
    request = severity_request(detection.get("severity"))
    elements.append(Paragraph(f"<b>Reference:</b> {escape(ref_id)}", styles["Normal"]))
    elements.append(Paragraph(f"<b>AI-estimated priority:</b> {escape(request['priority'])} ({escape(str(detection.get('severity', 'unrated')).title())})", styles["Normal"]))
    elements.append(Paragraph(f"<b>AI Detection Confidence:</b> {detection['confidence']*100:.0f}%", styles["Normal"]))
    elements.append(Paragraph(f"<b>Road / Location:</b> {escape(str(detection.get('address') or 'Address unavailable'))}", styles["Normal"]))
    
    lat = detection.get('lat')
    lng = detection.get('lng')
    if lat is not None and lng is not None:
        elements.append(Paragraph(f"<b>GPS Coordinates:</b> {lat:.6f}, {lng:.6f}", styles["Normal"]))
        elements.append(Paragraph(f"<b>Maps Navigation:</b> https://www.google.com/maps?q={lat},{lng}", styles["Normal"]))

    elements.append(Paragraph(f"<b>Detected On:</b> {detection.get('created_at', datetime.now().isoformat())}", styles["Normal"]))
    elements.append(Spacer(1, 0.5 * cm))

    snapshot = detection.get("snapshot_path")
    if snapshot and os.path.exists(snapshot):
        try:
            elements.append(RLImage(snapshot, width=14 * cm, height=9 * cm))
            elements.append(Spacer(1, 0.5 * cm))
        except Exception as e:
            print(f"Could not include image in PDF: {e}")

    elements.append(Paragraph(f"<b>Requested action:</b> {escape(request['action'])}", styles["Normal"]))
    elements.append(Spacer(1, 0.3 * cm))
    elements.append(Paragraph(
        "This AI estimate is for inspection triage. Verify the pothole and its condition on site before deciding the repair.",
        styles["Normal"],
    ))

    doc.build(elements)
    return pdf_path


def draft_email(detection: dict, authority: dict) -> dict:
    """
    Returns an actionable dict with to, cc, subject, body, photo preview info,
    and a pre-computed mailto URL for 1-click emailing.
    """
    ref_id = f"REF-ROAD-{detection['id']:06d}"
    severity_label = detection.get('severity', 'MODERATE').upper()
    request = severity_request(severity_label)
    address = detection.get('address') or "Address unavailable"
    lat = detection.get('lat')
    lng = detection.get('lng')
    
    maps_link = f"https://www.google.com/maps?q={lat},{lng}" if (lat is not None and lng is not None) else "No GPS coordinates available"

    to_list = authority.get("to", [])
    cc_list = authority.get("cc", [])

    to_str = ", ".join(to_list) if isinstance(to_list, list) else str(to_list)
    cc_str = ", ".join(cc_list) if isinstance(cc_list, list) else str(cc_list)

    subject = f"{request['subject']} [{severity_label}] — {address} ({ref_id})"

    snapshot_filename = os.path.basename(detection.get("snapshot_path") or "")
    photo_url = "Attached in the downloadable PDF report" if snapshot_filename else "No photo evidence available"

    department = authority.get("department")
    jurisdiction = authority.get("jurisdiction")
    contact_phone = authority.get("phone")
    portal = authority.get("portal")
    source_url = authority.get("source_url")
    recipient_note = (
        f"Auto-matched authority: {department}\nJurisdiction: {jurisdiction}"
        if department else
        "No verified authority match is available for this location yet."
    )
    contact_note = "\n".join(part for part in (
        f"Authority phone: {contact_phone}" if contact_phone else None,
        f"Official grievance portal: {portal}" if portal else None,
        f"Contact source: {source_url}" if source_url else None,
    ) if part)
    cc_note = f"Cc: {cc_str}" if cc_str else "Cc: (none selected)"
    coordinate_text = f"{lat if lat is not None else 'Unavailable'}, {lng if lng is not None else 'Unavailable'}"

    body = f"""{recipient_note}
{cc_note}
{contact_note}

Subject: {subject}

Hello,

An AI road survey detected a pothole that needs on-site verification:

---------------------------------------------------------
• Reference ID: {ref_id}
• Location / Landmark: {address}
• GPS Coordinates: {coordinate_text}
• Google Maps Navigation: {maps_link}
• Photo Proof: {photo_url}
• AI-estimated priority: {request['priority']} ({severity_label}; confidence {detection.get('confidence', 0)*100:.0f}%)
• Date Logged: {detection.get('created_at', datetime.now().strftime('%Y-%m-%d %H:%M:%S'))}
---------------------------------------------------------

{request['action']}
The severity is an image-based estimate; please confirm the defect and its condition on site. The downloadable PDF contains the captured evidence image.

Thank you,
Road Safety Survey
"""

    snapshot_path = detection.get("snapshot_path")
    has_photo = bool(snapshot_path and os.path.exists(snapshot_path))

    return {
        "to": to_str,
        "cc": cc_str,
        "subject": subject,
        "body": body,
        "maps_link": maps_link,
        "department": authority.get("department"),
        "officer_title": authority.get("officer_title"),
        "snapshot_path": snapshot_path,
        "photo_url": photo_url,
        "has_photo": has_photo
    }


def generate_batch_complaint_pdf(detections: list, authority: dict, batch_id: str) -> str:
    """Generate a single consolidated PDF digest for multiple detections."""
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    pdf_path = os.path.join(OUTPUT_DIR, f"batch_complaint_{batch_id}.pdf")

    doc = SimpleDocTemplate(pdf_path, pagesize=A4)
    styles = getSampleStyleSheet()
    elements = [
        Paragraph("CONSOLIDATED POTHOLE INSPECTION & REPAIR DIGEST", styles["Title"]),
        Spacer(1, 0.4 * cm),
        Paragraph(f"<b>Batch Reference:</b> BATCH-{escape(batch_id)}", styles["Normal"]),
        Paragraph(f"<b>Generated:</b> {datetime.now().strftime('%Y-%m-%d %H:%M')}", styles["Normal"]),
        Paragraph(f"<b>Authority:</b> {escape(str(authority.get('department') or 'Unassigned / Manual Review'))}", styles["Normal"]),
        Paragraph(f"<b>Total Defects Included:</b> {len(detections)}", styles["Normal"]),
        Spacer(1, 0.5 * cm),
    ]

    for idx, d in enumerate(detections, start=1):
        lat = d.get("lat")
        lng = d.get("lng")
        coords = f"{lat:.6f}, {lng:.6f}" if lat is not None and lng is not None else "Unavailable"
        addr = escape(str(d.get("address") or "Address unavailable"))
        sev = escape(str(d.get("severity") or "unknown").upper())
        conf = f"{round((d.get('confidence') or 0) * 100)}%"
        elements.append(Paragraph(f"<b>{idx}. Detection #{d['id']} [{sev}]</b> — Confidence: {conf}", styles["Heading3"]))
        elements.append(Paragraph(f"Location: {addr} (GPS: {coords})", styles["Normal"]))
        snap = d.get("snapshot_path")
        if snap and os.path.exists(snap):
            try:
                elements.append(Spacer(1, 0.15 * cm))
                elements.append(RLImage(snap, width=10 * cm, height=6 * cm))
            except Exception:
                pass
        elements.append(Spacer(1, 0.35 * cm))

    doc.build(elements)
    return pdf_path


def draft_batch_email(detections: list, authority: dict) -> dict:
    """Draft a consolidated email covering multiple potholes for one authority."""
    to_list = authority.get("to", [])
    cc_list = authority.get("cc", [])
    dept = authority.get("department") or "Road Maintenance Authority"
    officer = authority.get("officer_title") or "Sir/Madam"
    major_cnt = sum(1 for d in detections if d.get("severity") == "major")
    subject = f"Consolidated pothole repair digest ({len(detections)} defects, {major_cnt} major) — {dept}"

    lines = [
        f"To: {officer}",
        f"Department: {dept}",
        "",
        f"Please find below a consolidated list of {len(detections)} unresolved road pothole detections:",
        "",
    ]
    for idx, d in enumerate(detections, start=1):
        lat, lng = d.get("lat"), d.get("lng")
        gps = f"https://www.google.com/maps?q={lat},{lng}" if lat is not None and lng is not None else "GPS unavailable"
        lines.append(
            f"{idx}. #{d['id']} [{str(d.get('severity', '')).upper()}] — "
            f"{d.get('address') or 'Address unavailable'} | {gps}"
        )
    lines.extend([
        "",
        "A consolidated PDF digest with photo evidence is attached.",
        "",
        "Thank you,",
        "AI Road Damage Surveillance System",
    ])
    return {
        "to": ", ".join(to_list),
        "cc": ", ".join(cc_list),
        "subject": subject,
        "body": "\n".join(lines),
        "department": authority.get("department"),
    }


if __name__ == "__main__":
    from routing import route_complaint
    sample_det = {
        "id": 101,
        "lat": 16.1820,
        "lng": 75.6980,
        "address": "Navanagara Main Road, Bagalkote",
        "severity": "major",
        "confidence": 0.89,
        "snapshot_path": "detections/detection_1.jpg",
        "created_at": datetime.now().isoformat()
    }
    auth = route_complaint(sample_det["address"])
    res = draft_email(sample_det, auth)
    print("TO:", res["to"])
    print("CC:", res["cc"])
    print("SUBJECT:", res["subject"])
