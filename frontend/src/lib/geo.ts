import type { LatLon, ProjectedCoordinates } from '../types'

const R = 6371008.8 // mean Earth radius in metres
const toRad = (d: number) => (d * Math.PI) / 180
const toDeg = (r: number) => (r * 180) / Math.PI

/* GRS80 ellipsoid & UTM Zone 32N (EPSG:25832) constants */
const GRS80_A = 6378137.0
const GRS80_F = 1 / 298.257222101
const GRS80_E2 = GRS80_F * (2 - GRS80_F)
const GRS80_EP2 = GRS80_E2 / (1 - GRS80_E2)
const UTM32_K0 = 0.9996
const UTM32_LON0 = toRad(9) // central meridian 9°E
const UTM32_FALSE_EASTING = 500000.0

/** Project WGS84 (EPSG:4326) decimal degrees to ETRS89 / UTM zone 32N (EPSG:25832) metres. */
export function wgs84ToEpsg25832(p: LatLon): ProjectedCoordinates {
  const phi = toRad(p.lat)
  const lam = toRad(p.lon)
  const sinPhi = Math.sin(phi)
  const cosPhi = Math.cos(phi)
  const tanPhi = Math.tan(phi)

  const N = GRS80_A / Math.sqrt(1 - GRS80_E2 * sinPhi * sinPhi)
  const T = tanPhi * tanPhi
  const C = GRS80_EP2 * cosPhi * cosPhi
  const A = cosPhi * (lam - UTM32_LON0)

  const e2 = GRS80_E2
  const e4 = e2 * e2
  const e6 = e4 * e2
  const M =
    GRS80_A *
    ((1 - e2 / 4 - (3 * e4) / 64 - (5 * e6) / 256) * phi -
      ((3 * e2) / 8 + (3 * e4) / 32 + (45 * e6) / 1024) * Math.sin(2 * phi) +
      ((15 * e4) / 256 + (45 * e6) / 1024) * Math.sin(4 * phi) -
      ((35 * e6) / 3072) * Math.sin(6 * phi))

  const easting_m =
    UTM32_FALSE_EASTING +
    UTM32_K0 *
      N *
      (A +
        ((1 - T + C) * A ** 3) / 6 +
        ((5 - 18 * T + T * T + 72 * C - 58 * GRS80_EP2) * A ** 5) / 120)

  const northing_m =
    UTM32_K0 *
    (M +
      N *
        tanPhi *
        ((A * A) / 2 +
          ((5 - T + 9 * C + 4 * C * C) * A ** 4) / 24 +
          ((61 - 58 * T + T * T + 600 * C - 330 * GRS80_EP2) * A ** 6) / 720))

  return {
    easting_m: Number(easting_m.toFixed(3)),
    northing_m: Number(northing_m.toFixed(3)),
  }
}

/** Inverse-project ETRS89 / UTM zone 32N (EPSG:25832) metres to WGS84 (EPSG:4326) decimal degrees. */
export function epsg25832ToWgs84(p: ProjectedCoordinates): LatLon {
  const x = p.easting_m - UTM32_FALSE_EASTING
  const y = p.northing_m

  const e2 = GRS80_E2
  const e4 = e2 * e2
  const e6 = e4 * e2
  const e1 = (1 - Math.sqrt(1 - e2)) / (1 + Math.sqrt(1 - e2))

  const M = y / UTM32_K0
  const mu = M / (GRS80_A * (1 - e2 / 4 - (3 * e4) / 64 - (5 * e6) / 256))

  const phi1 =
    mu +
    ((3 * e1) / 2 - (27 * e1 ** 3) / 32) * Math.sin(2 * mu) +
    ((21 * e1 ** 2) / 16 - (55 * e1 ** 4) / 32) * Math.sin(4 * mu) +
    ((151 * e1 ** 3) / 96) * Math.sin(6 * mu) +
    ((1097 * e1 ** 4) / 512) * Math.sin(8 * mu)

  const sinPhi1 = Math.sin(phi1)
  const cosPhi1 = Math.cos(phi1)
  const tanPhi1 = Math.tan(phi1)

  const C1 = GRS80_EP2 * cosPhi1 * cosPhi1
  const T1 = tanPhi1 * tanPhi1
  const N1 = GRS80_A / Math.sqrt(1 - e2 * sinPhi1 * sinPhi1)
  const R1 = (GRS80_A * (1 - e2)) / Math.pow(1 - e2 * sinPhi1 * sinPhi1, 1.5)
  const D = x / (N1 * UTM32_K0)

  const lat =
    phi1 -
    ((N1 * tanPhi1) / R1) *
      ((D * D) / 2 -
        ((5 + 3 * T1 + 10 * C1 - 4 * C1 * C1 - 9 * GRS80_EP2) * D ** 4) / 24 +
        ((61 + 90 * T1 + 298 * C1 + 45 * T1 * T1 - 252 * GRS80_EP2 - 3 * C1 * C1) * D ** 6) / 720)

  const lon =
    UTM32_LON0 +
    (D -
      ((1 + 2 * T1 + C1) * D ** 3) / 6 +
      ((5 - 2 * C1 + 28 * T1 - 3 * C1 * C1 + 8 * GRS80_EP2 + 24 * T1 * T1) * D ** 5) / 120) /
      cosPhi1

  return { lat: toDeg(lat), lon: toDeg(lon) }
}

/** Great-circle distance in metres. */
export function distance(a: LatLon, b: LatLon): number {
  const dLat = toRad(b.lat - a.lat)
  const dLon = toRad(b.lon - a.lon)
  const h =
    Math.sin(dLat / 2) ** 2 +
    Math.cos(toRad(a.lat)) * Math.cos(toRad(b.lat)) * Math.sin(dLon / 2) ** 2
  return 2 * R * Math.asin(Math.sqrt(h))
}

/** Initial bearing from a to b in degrees (0–360, clockwise from north). */
export function bearing(a: LatLon, b: LatLon): number {
  const φ1 = toRad(a.lat)
  const φ2 = toRad(b.lat)
  const Δλ = toRad(b.lon - a.lon)
  const y = Math.sin(Δλ) * Math.cos(φ2)
  const x = Math.cos(φ1) * Math.sin(φ2) - Math.sin(φ1) * Math.cos(φ2) * Math.cos(Δλ)
  return (toDeg(Math.atan2(y, x)) + 360) % 360
}

/** Point reached from `start` after `meters` along `bearingDeg`. */
export function destination(start: LatLon, bearingDeg: number, meters: number): LatLon {
  const δ = meters / R
  const θ = toRad(bearingDeg)
  const φ1 = toRad(start.lat)
  const λ1 = toRad(start.lon)
  const φ2 = Math.asin(Math.sin(φ1) * Math.cos(δ) + Math.cos(φ1) * Math.sin(δ) * Math.cos(θ))
  const λ2 =
    λ1 + Math.atan2(Math.sin(θ) * Math.sin(δ) * Math.cos(φ1), Math.cos(δ) - Math.sin(φ1) * Math.sin(φ2))
  return { lat: toDeg(φ2), lon: ((toDeg(λ2) + 540) % 360) - 180 }
}

/** Signed difference a - b in degrees, normalised to (-180, 180]. */
export function angleDiff(a: number, b: number): number {
  let d = (a - b) % 360
  if (d > 180) d -= 360
  if (d <= -180) d += 360
  return d
}

/** Parse "51.0603, 6.2187" into a LatLon, or null if invalid. */
export function parseLatLon(text: string): LatLon | null {
  const parts = text.split(/[,;\s]+/).filter(Boolean).map(Number)
  if (parts.length !== 2 || parts.some((n) => !Number.isFinite(n))) return null
  const [lat, lon] = parts as [number, number]
  if (Math.abs(lat) > 90 || Math.abs(lon) > 180) return null
  return { lat, lon }
}

export function formatLatLon(p: LatLon, digits = 4): string {
  return `${p.lat.toFixed(digits)}, ${p.lon.toFixed(digits)}`
}
