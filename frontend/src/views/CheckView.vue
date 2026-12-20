<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import AppIcon from '../components/AppIcon.vue'
import TurbineMap from '../components/check/TurbineMap.vue'
import AnimationStyle from '../components/check/AnimationStyle.vue'
import CameraPanel from '../components/check/CameraPanel.vue'
import TurbineList from '../components/check/TurbineList.vue'
import { CAMERA_FIELD_PATHS, useSessionStore } from '../stores/session'
import { DEMO_AREA_CENTER } from '../lib/sample'

const session = useSessionStore()
const router = useRouter()
const map = ref<InstanceType<typeof TurbineMap> | null>(null)
const showAdvanced = ref(false)

const hasFieldErrors = computed(() => Object.keys(session.fieldErrors).length > 0)
watch(
  hasFieldErrors,
  (has) => {
    if (has) showAdvanced.value = true
  },
  { immediate: true },
)

// While the turbine layer is demo data, centre on it when the photo has no location.
const fallbackCenter = DEMO_AREA_CENTER

/** Errors not shown next to a specific field. */
const generalErrors = computed(() => {
  const shownPaths = new Set<string>([
    ...Object.values(CAMERA_FIELD_PATHS),
    '/camera/position',
    '/camera/position/easting_m',
    '/camera/position/northing_m',
    '/camera/intrinsics',
    '/turbines',
  ])
  return (session.problem?.problem.errors ?? []).filter(
    (e) =>
      !e.path ||
      !(shownPaths.has(e.path) || e.path.startsWith('/camera/intrinsics/') || /^\/turbines\/\d+/.test(e.path)),
  )
})

const bannerTitle = computed(() => {
  switch (session.problem?.code) {
    case 'CAMERA_PARAMETERS_UNRESOLVED':
      return 'Some camera values are missing'
    case 'VALIDATION_ERROR':
      return 'Some values need checking'
    case 'TERRAIN_NO_DATA':
      return 'No terrain elevation data available'
    case 'TERRAIN_SERVICE_UNAVAILABLE':
      return 'Terrain elevation service unavailable'
    case 'RENDER_CAPACITY_EXCEEDED':
      return 'Server is currently busy'
    case 'BLENDER_UNAVAILABLE':
      return 'Blender renderer is currently unavailable'
    case 'BLENDER_TIMEOUT':
      return 'Blender rendering timed out'
    case 'BLENDER_WORK_LIMIT':
      return 'Blender rendering limit exceeded'
    case 'INVALID_IMAGE':
    case 'UNSUPPORTED_IMAGE_TYPE':
    case 'IMAGE_TOO_LARGE':
    case 'PIXEL_LIMIT_EXCEEDED':
      return 'Photo could not be processed'
    case 'NETWORK_ERROR':
      return 'Server not reachable'
    default:
      return 'The preview could not be generated'
  }
})

async function loadSample() {
  await session.loadSample()
  await nextTick()
  map.value?.fitAll()
}

async function generate() {
  if (await session.generate()) router.push({ name: 'preview' })
}
</script>

<template>
  <section>
    <h1 class="page-title">Check perspective &amp; place turbines</h1>
    <p class="page-lead">
      Verify your camera location and viewing direction, select turbines on the map, and check their hub height and
      rotor diameter.
    </p>

    <div class="layout">
      <div class="card map-card">
        <TurbineMap
          ref="map"
          :camera="session.mapCamera"
          :selected="session.turbines"
          :fallback-center="session.exif?.position ?? fallbackCenter"
          @toggle-turbine="session.toggleTurbine"
          @move-camera="
            (p) => {
              session.setOverride('latitude', Number(p.lat.toFixed(6)))
              session.setOverride('longitude', Number(p.lon.toFixed(6)))
            }
          "
        />
      </div>
      <AnimationStyle
        :model-value="session.animationStyle"
        :occlusion-enabled="session.occlusionEnabled"
        @update:model-value="session.setAnimationStyle"
        @update:occlusion-enabled="session.setOcclusionEnabled"
      />
    </div>

    <section class="card advanced">
      <h2 class="advanced__heading">
        <button
          type="button"
          class="advanced__toggle"
          :aria-expanded="showAdvanced"
          aria-controls="advanced-settings-body"
          @click="showAdvanced = !showAdvanced"
        >
          <span>Advanced Settings</span>
          <AppIcon
            name="chevron-down"
            :size="18"
            class="advanced__chevron"
            :class="{ 'advanced__chevron--open': showAdvanced }"
          />
        </button>
      </h2>

      <div v-if="showAdvanced" id="advanced-settings-body" class="advanced__body">
        <CameraPanel
          :overrides="session.overrides"
          :exif="session.exif"
          :field-errors="session.fieldErrors"
          :photo-size="session.photo"
          :fov-is-estimated="session.fovIsEstimated"
          @update="session.setOverride"
          @apply-lens-preset="session.applyLensPreset"
          @load-sample="loadSample"
        />
        <TurbineList
          :turbines="session.turbines"
          :camera="session.mapCamera"
          :field-errors="session.fieldErrors"
          @remove="session.removeTurbine"
        />
      </div>
    </section>

    <div v-if="session.problem" class="banner" role="alert">
      <AppIcon name="warning" :size="18" />
      <div>
        <strong>{{ bannerTitle }}</strong>
        <p>{{ session.problem.message }}</p>
        <ul v-if="generalErrors.length">
          <li v-for="e in generalErrors" :key="(e.path ?? e.part ?? '') + e.code">{{ e.message }}</li>
        </ul>
        <p v-if="session.problem.code === 'CAMERA_PARAMETERS_UNRESOLVED'" class="banner__hint">
          The highlighted fields could not be read from the photo. Please fill them in above.
        </p>
      </div>
    </div>

    <div class="actions">
      <RouterLink to="/" class="btn btn-secondary btn-lg"><AppIcon name="arrow-left" :size="16" /> Back</RouterLink>
      <button
        type="button"
        class="btn btn-primary btn-lg"
        :disabled="!session.canGenerate || session.loading"
        :title="session.canGenerate ? undefined : 'Select at least one turbine on the map'"
        @click="generate"
      >
        {{ session.loading ? 'Generating…' : 'Generate preview' }}
        <AppIcon v-if="!session.loading" name="arrow-right" :size="16" />
      </button>
    </div>
  </section>
</template>

<style scoped>
.layout {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 24px;
  margin-top: 28px;
  align-items: stretch;
}
.map-card {
  padding: 14px;
  height: clamp(520px, calc(100vh - 120px), 780px);
}
.advanced {
  margin-top: 20px;
  overflow: hidden;
}
.advanced__heading {
  margin: 0;
  font-size: 18px;
  font-weight: 600;
}
.advanced__toggle {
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
.advanced__toggle:hover {
  background: var(--surface-muted);
}
.advanced__toggle:focus-visible {
  outline: 3px solid var(--green-300);
  outline-offset: -3px;
  border-radius: var(--radius-lg);
}
.advanced__chevron {
  flex: none;
  color: var(--ink-500);
  transition: transform 0.2s ease;
}
.advanced__chevron--open {
  transform: rotate(180deg);
}
.advanced__body {
  padding: 0 20px 20px;
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 20px;
  align-items: start;
}
.banner {
  display: flex;
  gap: 12px;
  margin-top: 20px;
  padding: 14px 16px;
  border-radius: var(--radius);
  background: #fdecea;
  color: #7a1f17;
  font-size: 14px;
  line-height: 1.5;
}
.banner svg {
  flex: none;
  margin-top: 2px;
}
.banner ul {
  margin: 6px 0 0;
  padding-left: 18px;
}
.banner__hint {
  margin-top: 4px;
}
.actions {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
  margin-top: 20px;
}
@media (max-width: 960px) {
  .layout {
    grid-template-columns: 1fr;
  }
  .map-card {
    height: 520px;
  }
  .advanced__body {
    grid-template-columns: 1fr;
  }
}
@media (max-width: 600px) {
  .layout {
    margin-top: 20px;
  }
  .map-card {
    padding: 6px;
    min-height: 0;
  }
  .actions {
    gap: 12px;
  }
  .actions .btn {
    padding: 0 14px;
  }
}
</style>
