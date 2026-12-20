import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import type {
  AnimationStyleOption,
  CameraElevationOverride,
  CameraField,
  CameraOverrideForm,
  CapturedSensorData,
  ExifHints,
  FieldProvenance,
  PhotoInfo,
  Turbine,
  VisualizationParameters,
  VisualizationResponse,
} from '../types'
import { API_VERSION } from '../types/contract'
import {
  DEFAULT_SMARTPHONE_FOCAL_LENGTH_35MM,
  approxHorizontalFov,
  loadImageSize,
  readExifHints,
} from '../lib/exif'
import { createVisualization } from '../api/visualizations'
import { ApiProblem } from '../api/client'
import { SAMPLE_CAMERA, loadSamplePhoto, sampleTurbines } from '../lib/sample'

const EMPTY_OVERRIDES: CameraOverrideForm = {
  latitude: null,
  longitude: null,
  elevationM: null,
  headingDeg: null,
  pitchDeg: null,
  rollDeg: null,
  horizontalFovDeg: null,
}

/** JSON Pointer in the request parameters for each form field (contract §4). */
export const CAMERA_FIELD_PATHS: Record<CameraField, string> = {
  latitude: '/camera/position/latitude_deg',
  longitude: '/camera/position/longitude_deg',
  elevationM: '/camera/position/elevation/value_m',
  headingDeg: '/camera/orientation/heading_deg',
  pitchDeg: '/camera/orientation/pitch_deg',
  rollDeg: '/camera/orientation/roll_deg',
  horizontalFovDeg: '/camera/intrinsics/horizontal_fov_deg',
}

const isFiniteNumber = (v: number | null): v is number => typeof v === 'number' && Number.isFinite(v)

/** Build the contract's `parameters` part: only explicitly set camera values are sent. */
export function buildParameters(
  overrides: CameraOverrideForm,
  turbines: Turbine[],
  overrideSource: FieldProvenance['source'],
  animationStyle: AnimationStyleOption = 'schematic',
  occlusionEnabled = true,
): VisualizationParameters {
  const o = overrides
  const params: VisualizationParameters = {
    api_version: API_VERSION,
    visualization: animationStyle === 'blender' ? 'blender' : 'schematic',
    animation: animationStyle === 'schematic-animated',
    occlusion: { enabled: occlusionEnabled },
    turbines,
    reference_points: [],
  }
  const camera: NonNullable<VisualizationParameters['camera']> = {}
  const provenance: Record<string, FieldProvenance> = {}

  if (isFiniteNumber(o.latitude) || isFiniteNumber(o.longitude) || isFiniteNumber(o.elevationM)) {
    const position: { longitude_deg?: number; latitude_deg?: number; elevation?: CameraElevationOverride } = {}
    if (isFiniteNumber(o.longitude)) position.longitude_deg = o.longitude
    if (isFiniteNumber(o.latitude)) position.latitude_deg = o.latitude
    if (isFiniteNumber(o.elevationM)) {
      position.elevation = {
        value_m: o.elevationM,
        datum: 'DHHN2016_NHN',
        source: overrideSource === 'fixture' ? 'fixture' : 'user_input',
      }
    }
    camera.position = position
  }
  if (isFiniteNumber(o.headingDeg) || isFiniteNumber(o.pitchDeg) || isFiniteNumber(o.rollDeg)) {
    camera.orientation = {}
    if (isFiniteNumber(o.headingDeg)) {
      camera.orientation.heading_deg = o.headingDeg
      camera.orientation.north_reference = 'true'
    }
    if (isFiniteNumber(o.pitchDeg)) camera.orientation.pitch_deg = o.pitchDeg
    if (isFiniteNumber(o.rollDeg)) camera.orientation.roll_deg = o.rollDeg
  }
  if (isFiniteNumber(o.horizontalFovDeg)) {
    camera.intrinsics = { kind: 'horizontal_fov', horizontal_fov_deg: o.horizontalFovDeg }
  }
  for (const [field, path] of Object.entries(CAMERA_FIELD_PATHS) as [CameraField, string][]) {
    if (isFiniteNumber(o[field])) provenance[path] = { source: overrideSource }
  }

  if (Object.keys(camera).length) params.camera = camera
  if (Object.keys(provenance).length) params.provenance = provenance
  return params
}

/** Everything the user does across the three steps. */
export const useSessionStore = defineStore('session', () => {
  const photo = ref<PhotoInfo | null>(null)
  const exif = ref<ExifHints | null>(null)
  const overrides = ref<CameraOverrideForm>({ ...EMPTY_OVERRIDES })
  /** Whether the current override values come from the demo fixture or the user. */
  const overrideSource = ref<'user_input' | 'fixture'>('user_input')
  /** True when horizontalFovDeg was filled from a smartphone lens estimate (no EXIF focal length). */
  const fovIsEstimated = ref(false)
  const turbines = ref<Turbine[]>([])
  const animationStyle = ref<AnimationStyleOption>('schematic')
  const occlusionEnabled = ref(true)

  const result = ref<VisualizationResponse | null>(null)
  const loading = ref(false)
  const problem = ref<ApiProblem | null>(null)

  const hasPhoto = computed(() => photo.value !== null)
  const canGenerate = computed(() => hasPhoto.value && turbines.value.length > 0)

  /** Messages from the last error response, keyed by JSON Pointer. */
  const fieldErrors = computed<Record<string, string>>(() => {
    const out: Record<string, string> = {}
    for (const e of problem.value?.problem.errors ?? []) if (e.path) out[e.path] ??= e.message
    return out
  })

  /** Effective values for drawing the map (override, else EXIF hint). Not sent to the API. */
  const mapCamera = computed(() => {
    const o = overrides.value
    const hintPos = exif.value?.position
    const hintHeading = exif.value?.heading?.reference === 'true' ? exif.value.heading.value : null
    const hintFov =
      exif.value?.focalLength35mm && exif.value.focalLength35mm > 0 && photo.value
        ? approxHorizontalFov(exif.value.focalLength35mm, photo.value)
        : null
    return {
      lat: o.latitude ?? hintPos?.lat ?? null,
      lon: o.longitude ?? hintPos?.lon ?? null,
      headingDeg: o.headingDeg ?? hintHeading,
      fovDeg: o.horizontalFovDeg ?? hintFov,
    }
  })

  function invalidate() {
    result.value = null
    problem.value = null
  }

  async function setPhoto(file: File, hints: ExifHints) {
    if (photo.value) URL.revokeObjectURL(photo.value.url)
    const url = URL.createObjectURL(file)
    const size = await loadImageSize(url)
    photo.value = { file, url, name: file.name, ...size }
    exif.value = hints
  }

  async function loadPhoto(file: File) {
    await setPhoto(file, await readExifHints(file))
    overrides.value = { ...EMPTY_OVERRIDES }
    overrideSource.value = 'user_input'
    fovIsEstimated.value = false
    turbines.value = []
    invalidate()
  }

  /** Load a photo taken directly in the browser along with its real-time sensor snapshot. */
  async function loadCapturedPhoto(file: File, sensors: CapturedSensorData) {
    const round = (v: number, digits: number) => Number(v.toFixed(digits))
    // Check if ImageCapture preserved any EXIF metadata (e.g. focal length on some devices).
    const fileExif = await readExifHints(file)
    const hasNorthHeading =
      sensors.headingDeg !== null && (sensors.headingSource === 'absolute' || sensors.headingSource === 'webkit')
    const hints: ExifHints = {
      position:
        sensors.latitude !== null && sensors.longitude !== null
          ? { lat: sensors.latitude, lon: sensors.longitude }
          : fileExif.position,
      heading: hasNorthHeading ? { value: sensors.headingDeg!, reference: 'true' } : fileExif.heading,
      gpsAltitudeM: sensors.altitudeM ?? fileExif.gpsAltitudeM,
      focalLength35mm: fileExif.focalLength35mm,
    }
    await setPhoto(file, hints)

    const hasExifFov = hints.focalLength35mm !== null && hints.focalLength35mm > 0
    const estimatedFovDeg =
      !hasExifFov && photo.value
        ? Math.round(approxHorizontalFov(DEFAULT_SMARTPHONE_FOCAL_LENGTH_35MM, photo.value))
        : null

    overrides.value = {
      ...EMPTY_OVERRIDES,
      latitude: sensors.latitude !== null ? round(sensors.latitude, 6) : null,
      longitude: sensors.longitude !== null ? round(sensors.longitude, 6) : null,
      headingDeg: hasNorthHeading ? round(sensors.headingDeg!, 1) : null,
      pitchDeg: sensors.pitchDeg !== null ? round(sensors.pitchDeg, 1) : null,
      rollDeg: sensors.rollDeg !== null ? round(sensors.rollDeg, 1) : null,
      horizontalFovDeg: estimatedFovDeg,
    }
    overrideSource.value = 'user_input'
    fovIsEstimated.value = estimatedFovDeg !== null
    turbines.value = []
    invalidate()
  }

  /** Demo: bundled photo + fixture camera values + two fixture turbines. */
  async function loadSample() {
    await setPhoto(await loadSamplePhoto(), { position: null, heading: null, gpsAltitudeM: null, focalLength35mm: null })
    overrides.value = { ...SAMPLE_CAMERA }
    overrideSource.value = 'fixture'
    fovIsEstimated.value = false
    turbines.value = sampleTurbines()
    invalidate()
  }

  function setOverride(field: CameraField, value: number | null) {
    overrides.value = { ...overrides.value, [field]: value }
    overrideSource.value = 'user_input'
    if (field === 'horizontalFovDeg') fovIsEstimated.value = false
    invalidate()
  }

  /** Fill horizontalFovDeg from a typical smartphone lens preset for the current photo orientation. */
  function applyLensPreset(focalLength35mm: number) {
    if (!photo.value) return
    const fov = Math.round(approxHorizontalFov(focalLength35mm, photo.value))
    overrides.value = { ...overrides.value, horizontalFovDeg: fov }
    overrideSource.value = 'user_input'
    fovIsEstimated.value = true
    invalidate()
  }

  function toggleTurbine(t: Turbine) {
    const i = turbines.value.findIndex((x) => x.id === t.id)
    if (i >= 0) turbines.value.splice(i, 1)
    else if (turbines.value.length < 100) turbines.value.push(t)
    invalidate()
  }

  function removeTurbine(id: string) {
    turbines.value = turbines.value.filter((t) => t.id !== id)
    invalidate()
  }

  function setAnimationStyle(style: AnimationStyleOption) {
    animationStyle.value = style
    invalidate()
  }

  function setOcclusionEnabled(enabled: boolean) {
    occlusionEnabled.value = enabled
    invalidate()
  }

  async function generate(): Promise<boolean> {
    if (!photo.value || !turbines.value.length) return false
    loading.value = true
    problem.value = null
    try {
      const params = buildParameters(
        overrides.value,
        turbines.value,
        overrideSource.value,
        animationStyle.value,
        occlusionEnabled.value,
      )
      result.value = await createVisualization(photo.value.file, params)
      return true
    } catch (e) {
      problem.value =
        e instanceof ApiProblem
          ? e
          : new ApiProblem({
              type: 'about:blank',
              title: 'Error',
              status: 0,
              detail: e instanceof Error ? e.message : 'The preview could not be generated.',
              request_id: '',
              code: 'CLIENT_ERROR',
              errors: [],
            })
      return false
    } finally {
      loading.value = false
    }
  }

  return {
    photo,
    exif,
    overrides,
    fovIsEstimated,
    turbines,
    animationStyle,
    occlusionEnabled,
    result,
    loading,
    problem,
    hasPhoto,
    canGenerate,
    fieldErrors,
    mapCamera,
    loadPhoto,
    loadCapturedPhoto,
    loadSample,
    setOverride,
    applyLensPreset,
    toggleTurbine,
    removeTurbine,
    setAnimationStyle,
    setOcclusionEnabled,
    generate,
  }
})
