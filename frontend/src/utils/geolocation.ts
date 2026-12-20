/** Browser geolocation normalization and explicit failure classification.
 * Only the browser Geolocation API is accepted here; no IP/AMap fallback is allowed.
 */

export const BROWSER_GEOLOCATION_SOURCE = 'BROWSER_GEOLOCATION' as const
export const MAX_ACCEPTABLE_LOCATION_ACCURACY_METERS = 5_000

export interface BrowserLocation {
  longitude: number
  latitude: number
  accuracy: number
  source: typeof BROWSER_GEOLOCATION_SOURCE
  timestamp: number
}

export interface BrowserLocationInput {
  longitude: number
  latitude: number
  accuracy?: number
  timestamp?: number
}

export type BrowserGeolocationErrorCode =
  | 'UNSUPPORTED'
  | 'PERMISSION_DENIED'
  | 'POSITION_UNAVAILABLE'
  | 'TIMEOUT'
  | 'INVALID_COORDINATES'
  | 'ACCURACY_TOO_COARSE'
  | 'GEOLOCATION_ERROR'

export interface BrowserLocationFailure {
  ok: false
  code: BrowserGeolocationErrorCode
  message: string
}

export type BrowserLocationResult = { ok: true; location: BrowserLocation } | BrowserLocationFailure

const USER_LOCATION_PHRASES = [
  '我当前位置',
  '我的当前位置',
  '当前位置',
  '我的位置',
  '我现在的位置',
  '我现在位置',
  '我当前的位置',
  '我当前所在的位置',
  '我所在的位置',
  '我所在位置',
  '我现在所在的位置',
  '我现在所在位置',
  '我的真实位置',
  '我真实的位置',
  '真实当前位置',
  '真实位置',
  '重新定位我',
  '当前定位',
  '我的定位',
  '我这里',
  '我附近',
  '离我最近',
  '离我近的',
  '离我',
  '距我',
  '距离我',
  '我周围',
  '我周边',
  '以我为中心',
  '以我的位置为中心',
  '以我当前位置为中心',
  '以我当前的位置为中心',
  '以我现在的位置为中心',
  '我为中心',
] as const

/** Keep this list aligned with backend region_parser._USER_LOCATION_PHRASES. */
export function isUserLocationPrompt(text: string): boolean {
  const value = text || ''
  return USER_LOCATION_PHRASES.some((phrase) => value.includes(phrase))
}

function failure(code: BrowserGeolocationErrorCode, message: string): BrowserLocationFailure {
  return { ok: false, code, message }
}

export function formatLocationAccuracy(accuracyMeters: number): string {
  if (!Number.isFinite(accuracyMeters) || accuracyMeters <= 0) return ''
  return accuracyMeters >= 1000 ? `${(accuracyMeters / 1000).toFixed(1)} km` : `±${Math.round(accuracyMeters)} m`
}

export function normalizeBrowserLocation(
  input: BrowserLocationInput,
  now: number = Date.now(),
): BrowserLocationResult {
  const longitude = Number(input.longitude)
  const latitude = Number(input.latitude)
  if (
    !Number.isFinite(longitude) ||
    !Number.isFinite(latitude) ||
    longitude < -180 ||
    longitude > 180 ||
    latitude < -90 ||
    latitude > 90
  ) {
    return failure('INVALID_COORDINATES', '浏览器返回的定位经纬度无效，已拒绝使用。请重试或直接输入地点。')
  }
  const accuracy = input.accuracy === undefined ? 0 : Number(input.accuracy)
  if (!Number.isFinite(accuracy) || accuracy < 0) {
    return failure('INVALID_COORDINATES', '浏览器返回的定位精度无效，已拒绝使用。请重试或直接输入地点。')
  }
  if (accuracy > MAX_ACCEPTABLE_LOCATION_ACCURACY_METERS) {
    return failure(
      'ACCURACY_TOO_COARSE',
      `浏览器定位精度不足（约 ±${formatLocationAccuracy(accuracy)}，可能来自网络粗定位），无法可靠确认当前位置。请开启设备定位后重试，或直接输入地点。`,
    )
  }
  const rawTimestamp = Number(input.timestamp)
  return {
    ok: true,
    location: {
      longitude,
      latitude,
      accuracy,
      source: BROWSER_GEOLOCATION_SOURCE,
      timestamp: Number.isFinite(rawTimestamp) && rawTimestamp > 0 ? rawTimestamp : now,
    },
  }
}

export function messageForGeolocationError(code: BrowserGeolocationErrorCode): string {
  switch (code) {
    case 'UNSUPPORTED':
      return '当前浏览器不支持定位。请允许浏览器位置权限后重试，或直接输入地点。'
    case 'PERMISSION_DENIED':
      return '定位权限被拒绝，无法获取当前位置。请在浏览器地址栏允许位置权限后重试，或直接输入地点。'
    case 'POSITION_UNAVAILABLE':
      return '设备定位服务不可用（可能未开启系统定位或网络定位失败）。请开启定位后重试，或直接输入地点。'
    case 'TIMEOUT':
      return '获取当前位置超时。请开启设备定位后重试，或直接输入地点。'
    case 'INVALID_COORDINATES':
      return '浏览器返回的定位坐标无效，已拒绝使用。请重试或直接输入地点。'
    case 'ACCURACY_TOO_COARSE':
      return '浏览器定位精度不足，可能来自网络粗定位，无法可靠确认当前位置。请开启设备定位后重试，或直接输入地点。'
    default:
      return '获取当前位置失败。请检查浏览器位置权限或直接输入地点。'
  }
}

function errorCodeFromBrowser(code: number | undefined): BrowserGeolocationErrorCode {
  if (code === 1) return 'PERMISSION_DENIED'
  if (code === 2) return 'POSITION_UNAVAILABLE'
  if (code === 3) return 'TIMEOUT'
  return 'GEOLOCATION_ERROR'
}

export interface GeolocationLike {
  getCurrentPosition: (
    success: (position: { coords: { longitude: number; latitude: number; accuracy?: number }; timestamp?: number }) => void,
    error?: (error: { code?: number; message?: string }) => void,
    options?: PositionOptions,
  ) => void
}

export function requestBrowserLocation(
  geolocation: GeolocationLike | null | undefined,
  options: { timeoutMs?: number } = {},
): Promise<BrowserLocationResult> {
  if (!geolocation || typeof geolocation.getCurrentPosition !== 'function') {
    return Promise.resolve(failure('UNSUPPORTED', messageForGeolocationError('UNSUPPORTED')))
  }
  return new Promise((resolve) => {
    try {
      geolocation.getCurrentPosition(
        (position) => {
          resolve(
            normalizeBrowserLocation(
              {
                longitude: position.coords.longitude,
                latitude: position.coords.latitude,
                accuracy: position.coords.accuracy,
                timestamp: position.timestamp,
              },
              Date.now(),
            ),
          )
        },
        (error) => {
          const code = errorCodeFromBrowser(error?.code)
          resolve(failure(code, messageForGeolocationError(code)))
        },
        { enableHighAccuracy: true, timeout: options.timeoutMs ?? 10_000, maximumAge: 0 },
      )
    } catch {
      resolve(failure('GEOLOCATION_ERROR', messageForGeolocationError('GEOLOCATION_ERROR')))
    }
  })
}
