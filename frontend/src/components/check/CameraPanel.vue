<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import AppIcon from '../AppIcon.vue'
import PhotoTipsModal from '../tips/PhotoTipsModal.vue'
import type { CameraField, CameraOverrideForm, ExifHints } from '../../types'
import { SMARTPHONE_LENS_PRESETS, approxHorizontalFov } from '../../lib/exif'
import { CAMERA_FIELD_PATHS } from '../../stores/session'

/**
 * Camera values. An empty field is NOT sent: the backend then takes that value
 * from the photo's EXIF data, or reports it as unresolved (contract §1).
 */
const props = defineProps<{
  overrides: CameraOverrideForm
  exif: ExifHints | null
  fieldErrors: Record<string, string>
  /** Displayed (upright) photo size, to turn the 35 mm-equivalent focal length into a horizontal FOV. */
  photoSize: { width: number; height: number } | null
  /** True when horizontalFovDeg is currently an estimated smartphone lens value (no EXIF focal length). */
  fovIsEstimated?: boolean
}>()

const emit = defineEmits<{
  update: [field: CameraField, value: number | null]
  applyLensPreset: [focalLength35mm: number]
  loadSample: []
}>()
const showTips = ref(false)
const isOpen = ref(false)

interface FieldDef {
  key: CameraField
  label: string
  unit: string
  step: number
  min?: number
  max?: number
  help?: string
}

const fields: FieldDef[] = [
  { key: 'latitude', label: 'Latitude', unit: '°', step: 0.0001, min: -90, max: 90 },
  { key: 'longitude', label: 'Longitude', unit: '°', step: 0.0001, min: -180, max: 180 },
  {
    key: 'elevationM',
    label: 'Camera elevation',
    unit: 'm NHN',
    step: 0.1,
    help: 'Height of the camera above sea level (NHN), e.g. ground height + 1.6 m when standing.',
  },
  { key: 'headingDeg', label: 'Heading', unit: '°', step: 1, min: 0, max: 359.9, help: 'Viewing direction, clockwise from true north (90 = east).' },
  { key: 'pitchDeg', label: 'Pitch', unit: '°', step: 0.5, min: -89, max: 89, help: 'Tilt up (+) or down (−). 0 = level.' },
  { key: 'rollDeg', label: 'Roll', unit: '°', step: 0.5, min: -180, max: 179.9, help: 'Sideways tilt. 0 = level.' },
  { key: 'horizontalFovDeg', label: 'Field of view', unit: '°', step: 1, min: 1, max: 179, help: 'Horizontal angle the photo covers. Typical phone main camera: 65–75°.' },
]

/** Placeholder text: what the photo provides, if anything (preview only). */
const placeholder = computed<Record<CameraField, string>>(() => {
  const e = props.exif
  const h = e?.heading
  return {
    latitude: e?.position ? `${e.position.lat.toFixed(5)} (from photo)` : 'Required',
    longitude: e?.position ? `${e.position.lon.toFixed(5)} (from photo)` : 'Required',
    elevationM: 'Auto (NRW DGM1 + 1.6 m)',
    headingDeg: h?.reference === 'true' ? `${Math.round(h.value)} (from photo)` : h ? `${Math.round(h.value)} (magnetic EXIF)` : 'Required',
    pitchDeg: 'From photo or enter (0 = level)',
    rollDeg: 'From photo or enter (0 = level)',
    horizontalFovDeg:
      e?.focalLength35mm && props.photoSize
        ? `≈ ${Math.round(approxHorizontalFov(e.focalLength35mm, props.photoSize))} (from photo)`
        : 'From photo or enter',
  }
})

/** Resolve any backend JSON Pointer error matching a given camera form field. */
function errorFor(key: CameraField): string | undefined {
  const errs = props.fieldErrors
  const direct = errs[CAMERA_FIELD_PATHS[key]]
  if (direct) return direct
  if (key === 'latitude') return errs['/camera/position/northing_m'] ?? errs['/camera/position']
  if (key === 'longitude') return errs['/camera/position/easting_m'] ?? errs['/camera/position']
  if (key === 'horizontalFovDeg') {
    const intrKey = Object.keys(errs).find((p) => p === '/camera/intrinsics' || p.startsWith('/camera/intrinsics/'))
    return intrKey ? errs[intrKey] : undefined
  }
  return undefined
}

const notes = computed(() => {
  const e = props.exif
  const list: string[] = []
  if (e?.heading && e.heading.reference !== 'true') {
    list.push(`The photo has a ${e.heading.reference} compass direction (${Math.round(e.heading.value)}°), which cannot be used as a true-north heading.`)
  }
  if (e?.gpsAltitudeM !== null && e?.gpsAltitudeM !== undefined) {
    list.push(`The photo's GPS altitude is ${Math.round(e.gpsAltitudeM)} m, but its height reference is unknown — check before entering it.`)
  }
  if (e?.focalLength35mm && props.photoSize) {
    const fov = Math.round(approxHorizontalFov(e.focalLength35mm, props.photoSize))
    list.push(`35 mm-equivalent focal length ${e.focalLength35mm} mm → horizontal field of view ≈ ${fov}° for this photo (if not cropped).`)
  } else if (props.fovIsEstimated) {
    list.push(
      'Field of view is estimated for a typical smartphone lens because the browser camera does not expose focal length. Choose 0.5×, 1×, or 2× above or enter a custom value if needed.',
    )
  } else if (props.photoSize && props.overrides.horizontalFovDeg === null) {
    list.push('No focal length was found in the photo. Select a lens preset above or enter the horizontal field of view.')
  }
  return list
})

const lensPresets = computed(() => {
  if (!props.photoSize || props.exif?.focalLength35mm) return []
  return SMARTPHONE_LENS_PRESETS.map((preset) => ({
    ...preset,
    fovDeg: Math.round(approxHorizontalFov(preset.focalLength35mm, props.photoSize!)),
  }))
})

const detected = computed(() => {
  const e = props.exif
  return { gps: !!e?.position, compass: e?.heading?.reference === 'true' }
})

function onInput(key: CameraField, e: Event) {
  const raw = (e.target as HTMLInputElement).value.trim()
  if (raw === '') return emit('update', key, null)
  const v = Number(raw)
  if (Number.isFinite(v)) emit('update', key, v)
}

const hasErrors = computed(() => fields.some((f) => !!errorFor(f.key)))
watch(hasErrors, (has) => {
  if (has) isOpen.value = true
})
</script>

<template>
  <section class="card panel">
    <h2 class="panel__heading">
      <button
        type="button"
        class="panel__toggle"
        :aria-expanded="isOpen"
        aria-controls="camera-panel-body"
        @click="isOpen = !isOpen"
      >
        <span>Camera &amp; Perspective</span>
        <AppIcon
          name="chevron-down"
          :size="18"
          class="panel__chevron"
          :class="{ 'panel__chevron--open': isOpen }"
        />
      </button>
    </h2>

    <div v-if="isOpen" id="camera-panel-body" class="panel__body">
      <div class="panel__status">
        <span v-if="detected.gps && detected.compass" class="badge badge-success">
          GPS &amp; Compass detected <AppIcon name="check" :size="12" />
        </span>
        <span v-else-if="detected.gps" class="badge badge-warning">
          <AppIcon name="warning" :size="13" /> GPS found, no true-north heading
        </span>
        <span v-else class="badge badge-warning"><AppIcon name="warning" :size="13" /> No location data in photo</span>
        <button type="button" class="link" @click="emit('loadSample')">Load sample</button>
      </div>

      <p class="panel__intro">Empty fields are taken from the photo where possible. Values you enter replace the photo’s values. <button type="button" class="link" aria-haspopup="dialog" @click="showTips = true">Which values should I use?</button></p>

      <div class="grid">
        <div
          v-for="f in fields"
          :key="f.key"
          class="field"
          :class="{ 'field--full': f.key === 'horizontalFovDeg' }"
          :title="f.help"
        >
          <label :for="`cam-${f.key}`" class="field-label">
            {{ f.label }} <span class="unit">({{ f.unit }})</span>
            <span v-if="f.key === 'horizontalFovDeg' && fovIsEstimated" class="est-tag">estimated</span>
          </label>
          <input
            :id="`cam-${f.key}`"
            class="input"
            type="number"
            inputmode="decimal"
            :step="f.step"
            :min="f.min"
            :max="f.max"
            :value="overrides[f.key] ?? ''"
            :placeholder="placeholder[f.key]"
            :aria-invalid="!!errorFor(f.key)"
            :aria-describedby="errorFor(f.key) ? `err-${f.key}` : undefined"
            @change="onInput(f.key, $event)"
          />
          <div v-if="f.key === 'horizontalFovDeg' && lensPresets.length" class="lens-presets" role="group" aria-label="Typical phone lens presets">
            <span class="lens-presets__label">Phone lens:</span>
            <button
              v-for="p in lensPresets"
              :key="p.id"
              type="button"
              class="lens-chip"
              :class="{ 'lens-chip--active': overrides.horizontalFovDeg === p.fovDeg }"
              :aria-pressed="overrides.horizontalFovDeg === p.fovDeg"
              @click="emit('applyLensPreset', p.focalLength35mm)"
            >
              {{ p.label }} <span class="lens-chip__deg">≈ {{ p.fovDeg }}°</span>
            </button>
          </div>
          <span v-if="errorFor(f.key)" :id="`err-${f.key}`" class="field-error">
            {{ errorFor(f.key) }}
          </span>
        </div>
      </div>

      <ul v-if="notes.length" class="notes">
        <li v-for="n in notes" :key="n"><AppIcon name="info" :size="14" /> {{ n }}</li>
      </ul>
    </div>
    <PhotoTipsModal v-if="showTips" initial-tab="values" @close="showTips = false" />
  </section>
</template>

<style scoped>
.panel {
  overflow: hidden;
}
.panel__heading {
  margin: 0;
  font-size: 18px;
  font-weight: 600;
}
.panel__toggle {
  width: 100%;
  padding: 18px 20px;
  border: 0;
  background: transparent;
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  text-align: left;
  cursor: pointer;
  transition: background-color 0.15s;
}
.panel__toggle:hover {
  background: var(--surface-muted);
}
.panel__toggle:focus-visible {
  outline: 3px solid var(--green-300);
  outline-offset: -3px;
  border-radius: var(--radius-lg);
}
.panel__chevron {
  flex: none;
  color: var(--ink-500);
  transition: transform 0.2s ease;
}
.panel__chevron--open {
  transform: rotate(180deg);
}
.panel__body {
  padding: 0 20px 20px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.panel__status {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
.panel__intro {
  font-size: 12px;
  line-height: 1.5;
  color: var(--ink-500);
}
.link {
  border: 0;
  background: none;
  padding: 0;
  font-size: 12px;
  font-weight: 500;
  color: var(--green-900);
  text-decoration: underline;
  cursor: pointer;
}
.grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px 16px;
}
.field--full {
  grid-column: 1 / -1;
}
.est-tag {
  margin-left: 6px;
  padding: 1px 6px;
  border-radius: 999px;
  background: #fef3c7;
  color: #92400e;
  font-size: 10px;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.03em;
  vertical-align: middle;
}
.lens-presets {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  margin-top: 8px;
}
.lens-presets__label {
  font-size: 11px;
  color: var(--ink-500);
}
.lens-chip {
  padding: 4px 9px;
  border-radius: 999px;
  border: 1px solid var(--border);
  background: var(--surface);
  color: var(--ink-700);
  font-size: 11px;
  font-weight: 500;
  cursor: pointer;
  transition: background-color 0.12s, border-color 0.12s, color 0.12s;
}
.lens-chip:hover {
  border-color: var(--green-700, #2f7d57);
  color: var(--green-900);
}
.lens-chip--active {
  background: var(--green-100, #e6f4ec);
  border-color: var(--green-700, #2f7d57);
  color: var(--green-900);
  font-weight: 600;
}
.lens-chip__deg {
  opacity: 0.75;
}
.unit {
  color: var(--ink-400);
}
.input::placeholder {
  color: var(--ink-400);
}
.field-error {
  display: block;
  margin-top: 4px;
  font-size: 11px;
  line-height: 1.4;
  color: var(--danger);
}
.notes {
  list-style: none;
  margin: 0;
  padding: 10px 12px;
  border-radius: var(--radius-sm);
  background: var(--surface-muted);
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: 12px;
  line-height: 1.45;
  color: var(--ink-700);
}
.notes li {
  display: flex;
  gap: 8px;
}
.notes svg {
  flex: none;
  margin-top: 2px;
}
</style>
