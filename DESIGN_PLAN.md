# Bento Grid Dashboard Redesign Plan

## Overview
Redesign the existing dashboard.html to implement a modern bento grid layout while preserving all current functionality (map, markers, severity filter, video upload, scans, and complaint generation).

## Key Design Requirements
- Light background #f5f5f7, white tiles with 20-24px radius, 1px soft borders, subtle shadow, 16px gap
- Accent colour: indigo #4f46e5
- Severity colours on data: green #16a34a, amber #d97706, red #dc2626
- Font: Inter
- Tiles of different sizes in responsive CSS grid
- Replace all alert() with toasts
- Add loading skeletons, upload progress state, empty states
- Mobile: collapse to single column
- No build tools, no frameworks

## Tile Layout
1. **Map Tile (Hero)** - Large, spans 2x2 grid area
2. **KPI Tiles (4)** - Total potholes, major unresolved, km scanned, roads clear %
3. **Severity Donut Tile** - Chart.js donut chart
4. **Potholes-per-week Line Chart Tile** - Chart.js line chart
5. **Recent Potholes List Tile** - With thumbnails
6. **Scans History Tile** - Timeline of processed videos
7. **Upload Tile with drag-and-drop**
8. **Complaints Status Tile** - Queue status

## Implementation Strategy
1. Create new dashboard.html with CSS grid layout
2. Preserve all existing JavaScript functionality
3. Update HTML structure to match new grid
4. Add Chart.js for donut and line charts
5. Implement toast notifications (replace existing alert/toast)
6. Add loading skeletons and empty states
7. Ensure responsive behavior
8. Test all features

## Existing Features to Preserve
- Map with OSM tiles (apply filter: grayscale(1) contrast(1.05) brightness(1.05))
- Markers with severity colours and pulsing for major
- Severity filter (all/major/medium/minor)
- Video upload (with progress HUD)
- Scan markers (green/red/orange road segments)
- Pothole inspector view with photo, address, severity, confidence
- Generate complaint (email draft + PDF)
- Flag false positives
- Review false positives drawer
- RSI calculation
- Heatmap toggle
- Tile layer switching
- Toast notifications

## Testing Checklist
- [ ] All tiles render correctly
- [ ] Map maintains functionality
- [ ] Severity filtering works
- [ ] Upload process functions
- [ ] Complaint generation works
- [ ] Mobile responsiveness
- [ ] Charts render correctly
- [ ] Toast notifications work