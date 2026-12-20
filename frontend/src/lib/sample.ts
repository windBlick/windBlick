import type { CameraOverrideForm, Turbine } from '../types'
import { wfsFixture } from '../api/mocks/wfsFixture'

/**
 * Demo scenario: a real iPhone photo (IMG_2418 from example_images/…/multi_turbine_merfeld
 * on dev) with its EXIF intact, so position, heading and field of view come from the photo
 * and the backend derives pitch and roll from the iPhone's gravity vector. The six
 * turbines of its turbines.json are preselected.
 */
export const SAMPLE_CAMERA: CameraOverrideForm = {
  latitude: null,
  longitude: null,
  elevationM: null,
  headingDeg: null,
  pitchDeg: null,
  rollDeg: null,
  horizontalFovDeg: null,
}

/** Map centre when a photo has no location. */
export const DEMO_AREA_CENTER = { lat: 51.0603, lon: 6.2187 }

export const SAMPLE_TURBINE_IDS = [
  'turbine-SEE903000555665',
  'turbine-SEE930474514485',
  'turbine-SEE931743939244',
  'turbine-SEE941982919198',
  'turbine-SEE972216360981',
  'turbine-SEE990579331820',
]

export function sampleTurbines(): Turbine[] {
  return wfsFixture.filter((t) => SAMPLE_TURBINE_IDS.includes(t.id))
}

export async function loadSamplePhoto(): Promise<File> {
  const res = await fetch('/sample/IMG_2418.JPEG')
  if (!res.ok) throw new Error('Could not load the sample photo')
  return new File([await res.blob()], 'IMG_2418.JPEG', { type: 'image/jpeg' })
}
