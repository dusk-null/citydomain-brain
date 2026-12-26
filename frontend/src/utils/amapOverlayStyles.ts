/** Engine-specific overlay styles for AMap 2.0; kept out of canvas orchestration. */
export const AMAP_OVERLAY_Z_INDEX: Record<string, number> = {
  region: 10,
  coverage: 20,
  uncovered_areas: 30,
  waterways: 35,
  roads: 40,
  bridges: 50,
  walking_slopes: 46,
  candidate_service_areas: 60,
  facilities: 80,
  candidates: 90,
}

export const AMAP_POLYGON_STYLES: Record<string, Record<string, any>> = {
  region: { strokeColor: '#0f172a', strokeWeight: 2, fillColor: '#0f172a', fillOpacity: 0.02, clickable: false },
  coverage: { strokeColor: '#2563eb', strokeWeight: 1, strokeOpacity: 0.55, fillColor: '#2563eb', fillOpacity: 0.23, clickable: false },
  uncovered_areas: { strokeColor: '#ea580c', strokeWeight: 1.3, strokeStyle: 'dashed', fillColor: '#f97316', fillOpacity: 0.25, clickable: false },
  candidate_service_areas: { strokeColor: '#059669', strokeWeight: 1.2, strokeStyle: 'dashed', fillColor: '#10b981', fillOpacity: 0.08, clickable: false },
  waterways: { strokeColor: '#38bdf8', strokeWeight: 1, fillColor: '#7dd3fc', fillOpacity: 0.5, clickable: false },
}

export const AMAP_LINE_STYLES: Record<string, Record<string, any>> = {
  roads: { strokeColor: '#94a3b8', strokeWeight: 1.1, strokeOpacity: 0.85 },
  waterways: { strokeColor: '#38bdf8', strokeWeight: 1.6, strokeOpacity: 0.9 },
  bridges: { strokeColor: '#7c3aed', strokeWeight: 2.2, strokeOpacity: 0.9 },
  walking_slopes: { strokeColor: '#eab308', strokeWeight: 2.4, strokeOpacity: 0.95 },
}
