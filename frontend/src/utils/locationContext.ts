/** Unified selected location context (analysis default position). Coordinates are always WGS84. */

export type LocationSource = 'BROWSER_GPS' | 'MAP_POI' | 'ADDRESS'

export interface SelectedLocationContext {
  coordinates: { longitude: number; latitude: number }
  coordinateSystem: 'WGS84'
  source: LocationSource
  name: string
  timestamp: number
  accuracy: number | null
  placeId: string | null
  requestId: number | null
}

export const MAX_LOCATION_CONTEXT_AGE_MS = 24 * 60 * 60 * 1000
export const MAX_FUTURE_LOCATION_CLOCK_SKEW_MS = 5 * 60 * 1000
export const MAX_BROWSER_GPS_ACCURACY_METERS = 5_000

const REAL_GPS_PATTERN =
  /(?:真实(?:的)?(?:当前位置|位置|定位)|重新定位|重新获取(?:当前)?(?:位置|定位)|我现在所在的位置|我现在所在位置|我所在的位置|我所在位置|我的真实位置|我真实的位置)/

/** Only these expressions force a fresh browser Geolocation call; generic 当前位置 uses selected context. */
export function requiresRealBrowserGps(text: string): boolean {
  return REAL_GPS_PATTERN.test(text || '')
}

export function isStaleLocationUpdate(currentRequestId: number | null, incomingRequestId: number | null): boolean {
  return currentRequestId !== null && incomingRequestId !== null && incomingRequestId < currentRequestId
}

export function normalizeSelectedLocation(value: unknown, now: number = Date.now()): SelectedLocationContext | null {
  if (!value || typeof value !== 'object') return null
  const raw = value as Record<string, any>
  const coords = raw.coordinates
  if (!coords || typeof coords !== 'object') return null
  const longitude = Number(coords.longitude)
  const latitude = Number(coords.latitude)
  if (!Number.isFinite(longitude) || !Number.isFinite(latitude) || longitude < -180 || longitude > 180 || latitude < -90 || latitude > 90) return null
  if (raw.coordinateSystem !== 'WGS84') return null
  if (raw.source !== 'BROWSER_GPS' && raw.source !== 'MAP_POI' && raw.source !== 'ADDRESS') return null
  const name = String(raw.name || '').trim()
  if (!name || name.length > 200) return null
  const timestamp = Number(raw.timestamp)
  if (!Number.isFinite(timestamp) || timestamp <= 0 || timestamp > now + MAX_FUTURE_LOCATION_CLOCK_SKEW_MS) return null
  if (now - timestamp > MAX_LOCATION_CONTEXT_AGE_MS) return null
  let accuracy: number | null = null
  if (raw.accuracy !== null && raw.accuracy !== undefined && raw.accuracy !== '') {
    accuracy = Number(raw.accuracy)
    if (!Number.isFinite(accuracy) || accuracy < 0) return null
  }
  if (raw.source !== 'BROWSER_GPS') {
    if (accuracy !== null && accuracy > 0) return null
    accuracy = null
  } else if (accuracy !== null && accuracy > MAX_BROWSER_GPS_ACCURACY_METERS) return null
  const placeId = raw.placeId === null || raw.placeId === undefined ? null : String(raw.placeId)
  const requestIdRaw = raw.requestId
  const requestId = requestIdRaw === null || requestIdRaw === undefined || !Number.isFinite(Number(requestIdRaw)) ? null : Number(requestIdRaw)
  return {
    coordinates: { longitude, latitude },
    coordinateSystem: 'WGS84',
    source: raw.source,
    name,
    timestamp,
    accuracy,
    placeId,
    requestId,
  }
}

export function browserGpsContext(
  location: { longitude: number; latitude: number; accuracy: number; timestamp?: number },
  requestId: number | null = null,
  now: number = Date.now(),
): SelectedLocationContext | null {
  return normalizeSelectedLocation(
    {
      coordinates: { longitude: location.longitude, latitude: location.latitude },
      coordinateSystem: 'WGS84',
      source: 'BROWSER_GPS',
      name: '我的真实位置',
      timestamp: now,
      accuracy: location.accuracy,
      placeId: null,
      requestId,
    },
    now,
  )
}

export function mapLocationContext(
  data: Record<string, any>,
  requestId: number | null = null,
  now: number = Date.now(),
): SelectedLocationContext | null {
  const longitude = Number(data.longitude)
  const latitude = Number(data.latitude)
  const source: LocationSource =
    data.locationSource === 'BROWSER_GPS' || data.provider === 'BROWSER_GEOLOCATION' ? 'BROWSER_GPS' : 'MAP_POI'
  const accuracy = source === 'BROWSER_GPS' ? Number(data.accuracy) : null
  return normalizeSelectedLocation(
    {
      coordinates: { longitude, latitude },
      coordinateSystem: 'WGS84',
      source,
      name: source === 'BROWSER_GPS' ? '我的真实位置' : String(data.locationName || '选定地点'),
      timestamp: now,
      accuracy: Number.isFinite(accuracy) ? accuracy : null,
      placeId: data.placeId ?? null,
      requestId,
    },
    now,
  )
}
