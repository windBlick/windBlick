/**
 * Transport types for the visualization API, mirroring docs/api-contract.md
 * (v0.1 draft) and docs/api/visualization-request.schema.json.
 *
 * Field names stay snake_case exactly as on the wire. Keep this file in sync
 * with the contract; UI-only models live in ./index.ts.
 *
 * Conventions (from the contract):
 * - Coordinates: ETRS89 / UTM zone 32N (EPSG:25832) easting_m / northing_m for
 *   turbines and effective camera positions; camera position overrides also
 *   accept WGS84 (EPSG:4326) longitude_deg / latitude_deg.
 * - Elevations: metres above NHN in DHHN2016 ("DHHN2016_NHN").
 * - Angles: degrees; heading clockwise from true north.
 * - Pixels: origin top-left of the backend-normalized image, x right, y down.
 */

export const API_VERSION = '0.1' as const
export const VISUALIZATIONS_PATH = '/api/v0/visualizations'

export type ElevationSource = 'survey' | 'user_input' | 'fixture' | 'backend_model'

export interface Elevation {
  value_m: number
  datum: 'DHHN2016_NHN'
  source: ElevationSource
  uncertainty_m?: number
}

export interface ResolvedElevation extends Elevation {
  dataset?: string
}

/** ETRS89 / UTM zone 32N (EPSG:25832) coordinates in metres. */
export interface ProjectedCoordinates {
  easting_m: number
  northing_m: number
}

/** WGS84 (EPSG:4326) geographic coordinates in decimal degrees (camera input only). */
export interface CameraGeographicCoordinates {
  longitude_deg: number
  latitude_deg: number
}

/** Turbine position in EPSG:25832; legacy elevation is optional (backend uses NRW DGM1). */
export interface Position extends ProjectedCoordinates {
  elevation?: Elevation
}

/** Effective camera position returned by the backend in EPSG:25832 with resolved elevation. */
export interface EffectivePosition extends ProjectedCoordinates {
  elevation: Elevation
}

/* ---------- Request ---------- */

export interface CameraElevationOverride {
  value_m?: number
  datum?: 'DHHN2016_NHN'
  source?: ElevationSource | 'exif'
  uncertainty_m?: number
}

export type CameraPositionOverride =
  | {
      easting_m?: number
      northing_m?: number
      elevation?: CameraElevationOverride
    }
  | {
      longitude_deg?: number
      latitude_deg?: number
      elevation?: CameraElevationOverride
    }

export interface OrientationOverrides {
  heading_deg?: number
  pitch_deg?: number
  roll_deg?: number
  north_reference?: 'true'
}

export type IntrinsicsOverrides =
  | { kind?: 'horizontal_fov'; horizontal_fov_deg?: number }
  | { kind?: 'physical_focal_length'; focal_length_mm?: number; sensor_width_mm?: number; sensor_height_mm?: number }
  | { kind?: 'calibrated'; fx_px?: number; fy_px?: number; cx_px?: number; cy_px?: number }

export interface CameraOverrides {
  position?: CameraPositionOverride
  orientation?: OrientationOverrides
  intrinsics?: IntrinsicsOverrides
}

export type TurbineStatus = 'operating' | 'approved'

export const WFS_FEATURE_TYPES = {
  operating: 'erneuerbare_energien_wfs:Windenergieinbetrieb',
  approved: 'erneuerbare_energien_wfs:Windenergiegehnemigt',
} as const satisfies Record<TurbineStatus, string>

export interface TurbineSource {
  dataset: 'nrw_renewable_energies_wfs'
  feature_type: (typeof WFS_FEATURE_TYPES)[TurbineStatus]
  feature_id: string
  retrieved_at: string
  raw_status: string
  unit_id?: string
  data_as_of?: string
}

export interface Turbine {
  id: string
  name?: string
  position: Position
  hub_height_m: number
  rotor_diameter_m: number
  turbine_type?: string
  status: TurbineStatus
  source: TurbineSource
}

export type ProvenanceSource = 'exif' | 'device_sensor' | 'user_input' | 'wfs' | 'fixture' | 'derived'

export interface FieldProvenance {
  source: ProvenanceSource
  observed_at?: string
  note?: string
}

export type VisualizationMode = 'schematic' | 'blender'

export interface OcclusionOptions {
  enabled?: boolean
  min_distance_m?: number
}

export interface VisualizationParameters {
  api_version: typeof API_VERSION
  visualization?: VisualizationMode
  animation?: boolean
  image?: { width_px?: number; height_px?: number; orientation?: 'normalized'; captured_at?: string }
  camera?: CameraOverrides
  assume_turbines_in_frame?: boolean
  occlusion?: OcclusionOptions
  turbines: Turbine[]
  /** JSON Pointer (into the parameters) → provenance. */
  provenance?: Record<string, FieldProvenance>
  reference_points?: []
}

/* ---------- Success response ---------- */

export interface PixelPoint {
  x_px: number
  y_px: number
}

export interface CameraUsed {
  position: EffectivePosition
  orientation: { heading_deg: number; pitch_deg: number; roll_deg: number }
  intrinsics: { fx_px: number; fy_px: number; cx_px: number; cy_px: number }
}

export interface CameraValueSource {
  source: 'override' | 'exif' | 'derived'
  input_paths?: string[]
  exif_tags?: string[]
  dataset?: string
}

export type TurbineOutcome = 'drawn' | 'outside_frame' | 'behind_camera' | 'occluded'

export type TurbineOcclusionResult =
  | { status: 'applied'; hidden_fraction: number }
  | { status: 'skipped'; reason: 'no_data' | 'unavailable' | 'work_limit' | 'time_limit' }

export interface TurbineResult {
  id: string
  label: string
  status: TurbineStatus
  source: TurbineSource
  base_elevation?: ResolvedElevation
  outcome: TurbineOutcome
  style: { color_hex: string; category: 'uniform' | 'model' | TurbineStatus }
  projected_hub_px?: PixelPoint
  occlusion?: TurbineOcclusionResult
}

export interface ApiWarning {
  code: string
  message: string
  path?: string
  turbine_id?: string
  offset_m?: number
  original_heading_deg?: number
  offset_deg?: number
}

export interface VisualizationResponse {
  api_version: typeof API_VERSION
  request_id: string
  visualization?: VisualizationMode
  lighting?: {
    mode: 'sun_and_sky' | 'diffuse_sky'
    source: 'request' | 'exif' | 'unspecified'
    sun_azimuth_deg: number | null
    sun_elevation_deg: number | null
  }
  blender_render_ms?: number
  image: { mime_type: 'image/png' | 'image/gif'; encoding: 'base64'; data: string; width_px: number; height_px: number }
  animation?: {
    fps: number
    rotor_rpm: number
    loop_duration_ms: number
    source_width_px: number
    source_height_px: number
  }
  camera_used: CameraUsed
  /** JSON Pointer into camera_used → where the effective value came from. */
  camera_value_sources: Record<string, CameraValueSource>
  turbines: TurbineResult[]
  warnings: ApiWarning[]
  calibration: { applied: false }
  occlusion?: { dataset: 'nrw_dom1'; min_distance_m: number; elapsed_ms: number }
}

/* ---------- Error response (RFC 9457 Problem Details) ---------- */

export interface ValidationErrorEntry {
  /** JSON Pointer into the parameters; absent for multipart errors. */
  path?: string
  part?: 'image' | 'parameters'
  code: string
  message: string
}

export interface ProblemDetails {
  type: string
  title: string
  status: number
  detail: string
  request_id: string
  code: string
  errors: ValidationErrorEntry[]
}
