import type { CapturedSensorData } from '../types'

interface IOSDeviceOrientationEvent extends DeviceOrientationEvent {
  webkitCompassHeading?: number
  webkitCompassAccuracy?: number
}

interface DeviceOrientationEventWithPermission {
  requestPermission?: () => Promise<'granted' | 'denied'>
}

const toRad = (deg: number) => (deg * Math.PI) / 180
const toDeg = (rad: number) => (rad * 180) / Math.PI
const clamp = (v: number, min: number, max: number) => Math.max(min, Math.min(max, v))
const normalizeHeading = (deg: number) => ((deg % 360) + 360) % 360

function getScreenOrientationAngle(): number {
  if (typeof window === 'undefined') return 0
  if (typeof screen?.orientation?.angle === 'number') return screen.orientation.angle
  const legacy = (window as Window & { orientation?: number }).orientation
  return typeof legacy === 'number' ? legacy : 0
}

/**
 * Request iOS 13+ DeviceOrientation permission. Must be invoked directly from a
 * user gesture (click/tap). On non-iOS browsers this resolves to 'granted'.
 */
export async function requestOrientationPermission(): Promise<'granted' | 'denied' | 'unsupported'> {
  if (typeof window === 'undefined' || typeof DeviceOrientationEvent === 'undefined') {
    return 'unsupported'
  }
  const ctor = DeviceOrientationEvent as unknown as DeviceOrientationEventWithPermission
  if (typeof ctor.requestPermission !== 'function') return 'granted'
  try {
    return await ctor.requestPermission()
  } catch {
    return 'denied'
  }
}

export function needsOrientationPermissionPrompt(): boolean {
  if (typeof window === 'undefined' || typeof DeviceOrientationEvent === 'undefined') return false
  const ctor = DeviceOrientationEvent as unknown as DeviceOrientationEventWithPermission
  return typeof ctor.requestPermission === 'function'
}

/**
 * Convert a W3C DeviceOrientationEvent (alpha, beta, gamma) + current screen
 * rotation into rear-camera heading (clockwise from north), pitch (+ up / - down),
 * and roll (clockwise tilt), all in degrees.
 */
export function computeCameraOrientation(
  e: DeviceOrientationEvent,
  isAbsoluteEvent: boolean,
): {
  headingDeg: number | null
  headingSource: CapturedSensorData['headingSource']
  pitchDeg: number | null
  rollDeg: number | null
} {
  const ios = e as IOSDeviceOrientationEvent
  const screenAngle = getScreenOrientationAngle()
  const s = toRad(screenAngle)

  if (e.alpha === null || e.beta === null || e.gamma === null) {
    const webkitHeading =
      typeof ios.webkitCompassHeading === 'number' && Number.isFinite(ios.webkitCompassHeading)
        ? normalizeHeading(ios.webkitCompassHeading + screenAngle)
        : null
    return {
      headingDeg: webkitHeading,
      headingSource: webkitHeading !== null ? 'webkit' : null,
      pitchDeg: null,
      rollDeg: null,
    }
  }

  const a = toRad(e.alpha)
  const b = toRad(e.beta)
  const g = toRad(e.gamma)

  const ca = Math.cos(a)
  const sa = Math.sin(a)
  const cb = Math.cos(b)
  const sb = Math.sin(b)
  const cg = Math.cos(g)
  const sg = Math.sin(g)

  // Rear camera optical axis is -Z in device frame; transform to ENU world frame.
  const fx = -(ca * sg + sa * sb * cg)
  const fy = -(sa * sg - ca * sb * cg)
  const fz = -cb * cg

  const pitchDeg = clamp(toDeg(Math.asin(clamp(fz, -1, 1))), -89, 89)

  // Project world Up onto screen-adjusted right & up axes for camera roll.
  const rz = -cb * sg * Math.cos(s) + sb * Math.sin(s)
  const uz = cb * sg * Math.sin(s) + sb * Math.cos(s)
  const rollDeg = toDeg(Math.atan2(-rz, uz))

  let headingDeg: number | null = null
  let headingSource: CapturedSensorData['headingSource'] = null

  if (typeof ios.webkitCompassHeading === 'number' && Number.isFinite(ios.webkitCompassHeading) && ios.webkitCompassHeading >= 0) {
    headingDeg = normalizeHeading(ios.webkitCompassHeading + screenAngle)
    headingSource = 'webkit'
  } else if (isAbsoluteEvent || e.absolute) {
    headingDeg = normalizeHeading(toDeg(Math.atan2(fx, fy)))
    headingSource = 'absolute'
  } else {
    headingDeg = normalizeHeading(toDeg(Math.atan2(fx, fy)))
    headingSource = 'relative'
  }

  return { headingDeg, headingSource, pitchDeg, rollDeg }
}

/** Format a compass heading in degrees with a cardinal direction label (e.g. "142° SE"). */
export function formatCardinal(deg: number): string {
  const dirs = ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW']
  const idx = Math.round(normalizeHeading(deg) / 45) % 8
  return `${Math.round(normalizeHeading(deg))}° ${dirs[idx]}`
}
