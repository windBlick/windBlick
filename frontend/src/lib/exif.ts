import exifr from 'exifr'
import type { ExifHints } from '../types'

/**
 * Read a few EXIF values in the browser to *preview* what the photo contains
 * (badge text, placeholders, map centre). These hints are never sent as
 * overrides — the backend resolves EXIF itself (docs/api-contract.md §1).
 */
export async function readExifHints(file: File): Promise<ExifHints> {
  const empty: ExifHints = { position: null, heading: null, gpsAltitudeM: null, focalLength35mm: null }
  try {
    const data = await exifr.parse(file, {
      gps: true,
      // exifr derives latitude/longitude from the raw GPS tags, so those must be picked too
      pick: [
        'GPSLatitude',
        'GPSLatitudeRef',
        'GPSLongitude',
        'GPSLongitudeRef',
        'GPSImgDirection',
        'GPSImgDirectionRef',
        'GPSAltitude',
        'FocalLengthIn35mmFormat',
      ],
    })
    if (!data) return empty
    const num = (v: unknown) => (typeof v === 'number' && Number.isFinite(v) ? v : null)
    const lat = num(data.latitude)
    const lon = num(data.longitude)
    const dir = num(data.GPSImgDirection)
    return {
      position: lat !== null && lon !== null ? { lat, lon } : null,
      heading:
        dir !== null
          ? { value: dir, reference: data.GPSImgDirectionRef === 'T' ? 'true' : data.GPSImgDirectionRef === 'M' ? 'magnetic' : 'unknown' }
          : null,
      gpsAltitudeM: num(data.GPSAltitude),
      focalLength35mm: num(data.FocalLengthIn35mmFormat),
    }
  } catch (err) {
    console.warn('Could not read EXIF hints', err)
    return empty
  }
}

/** Natural pixel size of an image URL, as the browser displays it. */
export function loadImageSize(url: string): Promise<{ width: number; height: number }> {
  return new Promise((resolve, reject) => {
    const img = new Image()
    img.onload = () => resolve({ width: img.naturalWidth, height: img.naturalHeight })
    img.onerror = () => reject(new Error('Could not load image'))
    img.src = url
  })
}

/**
 * Approximate horizontal FOV from a 35 mm-equivalent focal length. The
 * equivalence is defined on the 43.27 mm full-frame diagonal, so the photo's
 * own aspect ratio and orientation decide the horizontal extent.
 */
export function approxHorizontalFov(f35: number, size: { width: number; height: number }): number {
  const horizontalMm = (43.27 * size.width) / Math.hypot(size.width, size.height)
  return (2 * Math.atan(horizontalMm / (2 * f35)) * 180) / Math.PI
}

export interface LensPreset {
  id: 'wide' | 'main' | 'tele'
  label: string
  /** Typical 35 mm-equivalent focal length in millimetres. */
  focalLength35mm: number
}

/**
 * Typical smartphone lens 35 mm-equivalent focal lengths used as a transparent
 * fallback when the browser or photo does not expose EXIF focal length.
 */
export const SMARTPHONE_LENS_PRESETS: readonly LensPreset[] = [
  { id: 'wide', label: '0.5× Wide', focalLength35mm: 14 },
  { id: 'main', label: '1× Main', focalLength35mm: 26 },
  { id: 'tele', label: '2× Zoom', focalLength35mm: 52 },
]

export const DEFAULT_SMARTPHONE_FOCAL_LENGTH_35MM = 26
