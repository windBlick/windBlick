import type { BBox, ProjectedCoordinates, Turbine, TurbineStatus } from '../types'
import { WFS_FEATURE_TYPES } from '../types/contract'
import { wgs84ToEpsg25832 } from '../lib/geo'

/**
 * Turbine source adapter (docs/api-contract.md §5).
 *
 * Queries the NRW Renewable Energies WFS for the two supported layers
 * (`erneuerbare_energien_wfs:Windenergieinbetrieb` and
 * `erneuerbare_energien_wfs:Windenergiegehnemigt` — exact provider spelling)
 * and maps each feature onto the strict contract `Turbine` schema in EPSG:25832.
 */
export const TURBINE_SOURCE_IS_DEMO = false

const DEFAULT_WFS_URL = import.meta.env.DEV
  ? '/wfs/umwelt/erneuerbare_energien_wfs'
  : 'https://www.wfs.nrw.de/umwelt/erneuerbare_energien_wfs'

export const NRW_WFS_URL: string = (import.meta.env.VITE_WFS_URL as string | undefined) || DEFAULT_WFS_URL

export interface RawWfsFeature {
  id?: string | number
  geometry?: {
    type?: string
    coordinates?: number[]
  } | null
  properties?: {
    nabenhoehe_m?: string | number | null
    durchmesser_m?: string | number | null
    name_einheit?: string | null
    anlagentyp?: string | null
    einheitennummer?: string | null
    stand?: string | null
    status?: string | null
    [key: string]: unknown
  } | null
}

const FEATURE_TYPE_TO_STATUS: Record<string, TurbineStatus> = {
  [WFS_FEATURE_TYPES.operating]: 'operating',
  [WFS_FEATURE_TYPES.approved]: 'approved',
}

const DEFAULT_RAW_STATUS: Record<TurbineStatus, string> = {
  operating: 'Windenergie - inbetrieb',
  approved: 'Windenergie - genehmigt',
}

function nonEmpty(value: unknown, maxLen: number): string | undefined {
  if (typeof value !== 'string') return undefined
  const trimmed = value.trim()
  if (!trimmed) return undefined
  return trimmed.slice(0, maxLen)
}

function parseDimensionM(value: unknown): number | null {
  if (typeof value === 'number') {
    return Number.isFinite(value) && value > 0 && value < 500 ? value : null
  }
  if (typeof value === 'string') {
    const normalized = value.trim().replace(',', '.')
    if (!normalized) return null
    const parsed = Number(normalized)
    return Number.isFinite(parsed) && parsed > 0 && parsed < 500 ? parsed : null
  }
  return null
}

/**
 * Normalize a raw NRW WFS feature to the contract `Turbine` schema.
 *
 * - Accepts only `erneuerbare_energien_wfs:Windenergieinbetrieb` ("operating")
 *   and `erneuerbare_energien_wfs:Windenergiegehnemigt` ("approved"); other
 *   layers (e.g. `Windenergiestillgelegt`) are filtered out (returns `null`).
 * - Ensures `position` is `{ easting_m, northing_m }` in EPSG:25832.
 * - Parses `nabenhoehe_m` and `durchmesser_m` strictly as numbers in `(0, 500)`.
 */
export function mapWfsFeatureToTurbine(
  feature: RawWfsFeature,
  featureType: string,
  options: { crs?: 'EPSG:25832' | 'EPSG:4326'; retrievedAt?: string } = {},
): Turbine | null {
  const status = FEATURE_TYPE_TO_STATUS[featureType]
  if (!status) return null

  const coords = feature.geometry?.coordinates
  if (!coords || coords.length < 2) return null
  const [c0, c1] = coords
  if (typeof c0 !== 'number' || typeof c1 !== 'number' || !Number.isFinite(c0) || !Number.isFinite(c1)) {
    return null
  }

  const crs = options.crs ?? (Math.abs(c0) <= 180 && Math.abs(c1) <= 90 ? 'EPSG:4326' : 'EPSG:25832')
  const position: ProjectedCoordinates =
    crs === 'EPSG:4326' ? wgs84ToEpsg25832({ lon: c0, lat: c1 }) : { easting_m: c0, northing_m: c1 }

  const props = feature.properties ?? {}
  const hubHeight = parseDimensionM(props.nabenhoehe_m)
  const rotorDiameter = parseDimensionM(props.durchmesser_m)
  if (hubHeight === null || rotorDiameter === null) return null

  const featureId = nonEmpty(feature.id !== undefined ? String(feature.id) : undefined, 256)
  if (!featureId) return null

  const name = nonEmpty(props.name_einheit, 200)
  const turbineType = nonEmpty(props.anlagentyp, 200)
  const unitId = nonEmpty(props.einheitennummer, 128)
  const dataAsOf = nonEmpty(props.stand, 128)
  const rawStatus = nonEmpty(props.status, 256) ?? DEFAULT_RAW_STATUS[status]

  return {
    id: `wfs-${status}-${featureId}`.slice(0, 128),
    ...(name ? { name } : {}),
    position,
    hub_height_m: hubHeight,
    rotor_diameter_m: rotorDiameter,
    ...(turbineType ? { turbine_type: turbineType } : {}),
    status,
    source: {
      dataset: 'nrw_renewable_energies_wfs',
      feature_type: WFS_FEATURE_TYPES[status],
      feature_id: featureId,
      retrieved_at: options.retrievedAt ?? new Date().toISOString(),
      raw_status: rawStatus,
      ...(unitId ? { unit_id: unitId } : {}),
      ...(dataAsOf ? { data_as_of: dataAsOf } : {}),
    },
  }
}

function parseGmlFeatures(xmlText: string, featureType: string, retrievedAt: string): Turbine[] {
  const doc = new DOMParser().parseFromString(xmlText, 'application/xml')
  if (doc.querySelector('parsererror')) {
    throw new Error('Could not parse WFS GML response.')
  }
  const exceptionText = Array.from(doc.getElementsByTagName('*')).find((el) => el.localName === 'ExceptionText')
  if (exceptionText) {
    throw new Error(exceptionText.textContent?.trim() || 'WFS service returned an error.')
  }

  const localName = featureType.includes(':') ? featureType.split(':')[1]! : featureType
  const elements = Array.from(doc.getElementsByTagName('*')).filter((el) => el.localName === localName)

  const textOf = (parent: Element, tag: string): string | null => {
    const found = Array.from(parent.getElementsByTagName('*')).find((el) => el.localName === tag)
    return found?.textContent?.trim() || null
  }

  const turbines: Turbine[] = []
  for (const el of elements) {
    const posText = textOf(el, 'pos') ?? textOf(el, 'coordinates')
    if (!posText) continue
    const parts = posText
      .trim()
      .split(/[\s,]+/)
      .map(Number)
    if (parts.length < 2 || !Number.isFinite(parts[0]) || !Number.isFinite(parts[1])) continue

    const featureId = el.getAttribute('gml:id') ?? el.getAttribute('fid') ?? textOf(el, 'einheitennummer')
    if (!featureId) continue

    const mapped = mapWfsFeatureToTurbine(
      {
        id: featureId,
        geometry: { type: 'Point', coordinates: [parts[0]!, parts[1]!] },
        properties: {
          nabenhoehe_m: textOf(el, 'nabenhoehe_m'),
          durchmesser_m: textOf(el, 'durchmesser_m'),
          name_einheit: textOf(el, 'name_einheit'),
          anlagentyp: textOf(el, 'anlagentyp'),
          einheitennummer: textOf(el, 'einheitennummer'),
          stand: textOf(el, 'stand'),
          status: textOf(el, 'status'),
        },
      },
      featureType,
      { crs: 'EPSG:25832', retrievedAt },
    )
    if (mapped) turbines.push(mapped)
  }
  return turbines
}

async function fetchWfsLayer(
  featureType: (typeof WFS_FEATURE_TYPES)[TurbineStatus],
  bbox: BBox,
  retrievedAt: string,
  signal?: AbortSignal,
): Promise<Turbine[]> {
  const sw = wgs84ToEpsg25832({ lat: bbox.south, lon: bbox.west })
  const ne = wgs84ToEpsg25832({ lat: bbox.north, lon: bbox.east })

  const params = new URLSearchParams({
    SERVICE: 'WFS',
    VERSION: '2.0.0',
    REQUEST: 'GetFeature',
    TYPENAMES: featureType,
    SRSNAME: 'EPSG:25832',
    BBOX: `${sw.easting_m},${sw.northing_m},${ne.easting_m},${ne.northing_m},EPSG:25832`,
    COUNT: '500',
  })

  const res = await fetch(`${NRW_WFS_URL}?${params.toString()}`, { signal })
  if (!res.ok) {
    throw new Error(`WFS request failed with HTTP ${res.status}`)
  }

  const contentType = res.headers.get('content-type') ?? ''
  const text = await res.text()
  if (contentType.includes('json') || text.trimStart().startsWith('{')) {
    const json = JSON.parse(text) as { features?: RawWfsFeature[] }
    const out: Turbine[] = []
    for (const f of json.features ?? []) {
      const mapped = mapWfsFeatureToTurbine(f, featureType, { crs: 'EPSG:25832', retrievedAt })
      if (mapped) out.push(mapped)
    }
    return out
  }

  return parseGmlFeatures(text, featureType, retrievedAt)
}

export async function getTurbinesInBbox(bbox: BBox, signal?: AbortSignal): Promise<Turbine[]> {
  const retrievedAt = new Date().toISOString()
  const [operating, approved] = await Promise.all([
    fetchWfsLayer(WFS_FEATURE_TYPES.operating, bbox, retrievedAt, signal),
    fetchWfsLayer(WFS_FEATURE_TYPES.approved, bbox, retrievedAt, signal),
  ])
  return [...operating, ...approved]
}
