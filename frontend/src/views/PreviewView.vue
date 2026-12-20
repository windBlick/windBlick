<script setup lang="ts">
import { computed } from 'vue'
import AppIcon from '../components/AppIcon.vue'
import CompareSlider from '../components/preview/CompareSlider.vue'
import { useSessionStore } from '../stores/session'
import { resultImageUrl } from '../api/visualizations'
import { epsg25832ToWgs84 } from '../lib/geo'
import type { CameraValueSource, TurbineOutcome } from '../types'

const session = useSessionStore()
const res = computed(() => session.result!)
const renderedUrl = computed(() => resultImageUrl(res.value))

/** Turbines not drawn in the photo (outside the frame or behind the camera). */
const notDrawn = computed(() => res.value.turbines.filter((t) => t.outcome !== 'drawn'))

const warning = computed(() => {
  const n = notDrawn.value.length
  const total = res.value.turbines.length
  if (n === 0) return null
  if (n === total) return 'None of the selected turbines is within this photo’s field of view.'
  return `Note: ${n} of ${total} selected turbines ${n === 1 ? 'is' : 'are'} outside your camera’s field of view.`
})

/** Warnings worth showing as text (outcome-related ones are summarised above). */
const otherWarnings = computed(() =>
  res.value.warnings.filter(
    (w) => !['TURBINE_OUTSIDE_FRAME', 'TURBINE_BEHIND_CAMERA', 'NO_TURBINES_DRAWN', 'PINHOLE_APPROXIMATION', 'SCHEMATIC_ROTOR_ORIENTATION'].includes(w.code),
  ),
)

const sourceLabel = (s: CameraValueSource | undefined) => {
  if (!s) return '—'
  if (s.dataset === 'nrw_dgm1') return 'NRW DGM1 (+1.6 m)'
  if (s.source === 'exif') return 'from photo (EXIF)'
  if (s.source === 'override') return 'entered'
  if (s.source === 'derived') return 'calculated'
  return '—'
}

const outcomeLabel: Record<TurbineOutcome, string> = {
  drawn: 'Drawn in photo',
  outside_frame: 'Outside frame',
  behind_camera: 'Behind camera',
  occluded: 'Occluded',
}

const cameraRows = computed(() => {
  const c = res.value.camera_used
  const src = res.value.camera_value_sources
  const wgs = epsg25832ToWgs84(c.position)
  const sourceWidth = res.value.animation?.source_width_px ?? res.value.image.width_px
  const hfov = (2 * Math.atan(sourceWidth / (2 * c.intrinsics.fx_px)) * 180) / Math.PI
  return [
    {
      label: 'Position (WGS84)',
      value: `${wgs.lat.toFixed(5)}, ${wgs.lon.toFixed(5)}`,
      source: sourceLabel(src['/position/easting_m'] ?? src['/position/northing_m']),
    },
    {
      label: 'Position (EPSG:25832)',
      value: `E ${c.position.easting_m.toFixed(1)} m, N ${c.position.northing_m.toFixed(1)} m`,
      source: sourceLabel(src['/position/easting_m'] ?? src['/position/northing_m']),
    },
    {
      label: 'Elevation',
      value: `${c.position.elevation.value_m.toFixed(1)} m NHN`,
      source: sourceLabel(src['/position/elevation/value_m']),
    },
    {
      label: 'Heading',
      value: `${c.orientation.heading_deg.toFixed(1)}°`,
      source: sourceLabel(src['/orientation/heading_deg']),
    },
    {
      label: 'Pitch / roll',
      value: `${c.orientation.pitch_deg.toFixed(1)}° / ${c.orientation.roll_deg.toFixed(1)}°`,
      source: sourceLabel(src['/orientation/pitch_deg'] ?? src['/orientation/roll_deg']),
    },
    {
      label: 'Field of view',
      value: `${hfov.toFixed(1)}°`,
      source: sourceLabel(src['/intrinsics/fx_px']),
    },
  ]
})

function download() {
  const ext = res.value.image.mime_type === 'image/gif' ? 'gif' : 'png'
  const a = document.createElement('a')
  a.href = renderedUrl.value
  a.download = `windblick-${(session.photo?.name ?? 'preview').replace(/\.[^.]+$/, '')}.${ext}`
  a.click()
}
</script>

<template>
  <section>
    <h1 class="page-title">Compare your simulated view</h1>
    <p class="page-lead">
      Drag the slider to compare your original photo with the calculated wind turbine outlines, or go back to adjust
      positions and dimensions.
    </p>

    <div class="card panel">
      <div v-if="warning" class="warning" role="status">
        <AppIcon name="warning" :size="18" />
        <span>
          {{ warning }}
          <template v-if="notDrawn.length">({{ notDrawn.map((t) => t.label).join(', ') }})</template>
        </span>
      </div>

      <CompareSlider
        v-if="session.photo"
        :original-url="session.photo.url"
        :rendered-url="renderedUrl"
        :width="res.image.width_px"
        :height="res.image.height_px"
      />

      <p class="note">
        <AppIcon name="info" :size="16" />
        Geometric approximation only. Rotor orientation is schematic, and foreground trees, terrain, or buildings may
        still obstruct the real view.
      </p>
      <p v-for="w in otherWarnings" :key="w.code + (w.turbine_id ?? '')" class="note">
        <AppIcon name="info" :size="16" /> {{ w.message }}
      </p>

      <details class="used" open>
        <summary>Turbine results ({{ res.turbines.length }})</summary>
        <table>
          <tbody>
            <tr v-for="t in res.turbines" :key="t.id">
              <th scope="row">{{ t.label }}</th>
              <td>
                <span class="outcome" :class="`outcome--${t.outcome}`">{{ outcomeLabel[t.outcome] }}</span>
              </td>
              <td class="used__src">
                {{ t.status === 'operating' ? 'Operating' : 'Approved' }}
                <template v-if="t.base_elevation"> · base {{ t.base_elevation.value_m.toFixed(1) }} m NHN</template>
              </td>
            </tr>
          </tbody>
        </table>
      </details>

      <details class="used">
        <summary>Camera values used for this preview</summary>
        <table>
          <tbody>
            <tr v-for="row in cameraRows" :key="row.label">
              <th scope="row">{{ row.label }}</th>
              <td>{{ row.value }}</td>
              <td class="used__src">{{ row.source }}</td>
            </tr>
          </tbody>
        </table>
      </details>

      <div class="actions">
        <RouterLink to="/check" class="btn btn-secondary"><AppIcon name="arrow-left" :size="16" /> Adjust turbines</RouterLink>
        <button type="button" class="btn" disabled title="Coming soon">Calibrate horizon (coming soon)</button>
        <button type="button" class="btn btn-primary actions__download" @click="download">
          <AppIcon name="download" :size="18" /> Download image
        </button>
      </div>
    </div>
  </section>
</template>

<style scoped>
.panel {
  margin-top: 28px;
  padding: 24px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.warning {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 12px 16px;
  border-radius: var(--radius);
  background: var(--warning-bg);
  color: var(--warning-ink);
  font-size: 13px;
  font-weight: 500;
}
.warning svg {
  flex: none;
}
.note {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 14px;
  border-radius: var(--radius);
  background: var(--surface-muted);
  font-size: 12px;
  color: var(--ink-700);
}
.note svg {
  flex: none;
}
.used {
  font-size: 13px;
  color: var(--ink-700);
}
.used summary {
  cursor: pointer;
  font-weight: 500;
  padding: 4px 0;
}
.used table {
  margin-top: 8px;
  border-collapse: collapse;
}
.used th,
.used td {
  padding: 4px 16px 4px 0;
  text-align: left;
}
.used th {
  font-weight: 500;
}
.used__src {
  color: var(--ink-500);
}
.outcome {
  display: inline-block;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 500;
}
.outcome--drawn {
  background: var(--green-50, #e6f4ec);
  color: var(--green-900);
}
.outcome--outside_frame,
.outcome--behind_camera,
.outcome--occluded {
  background: var(--warning-bg);
  color: var(--warning-ink);
}
.actions {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  margin-top: 4px;
}
.actions__download {
  margin-left: auto;
}
@media (max-width: 600px) {
  .actions {
    flex-direction: column;
  }
  .actions .btn {
    width: 100%;
  }
  .actions__download {
    margin-left: 0;
  }
}
</style>
