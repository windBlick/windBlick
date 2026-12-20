<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import AppIcon from '../AppIcon.vue'
import type { CapturedSensorData } from '../../types'
import {
  computeCameraOrientation,
  formatCardinal,
  needsOrientationPermissionPrompt,
  requestOrientationPermission,
} from '../../lib/cameraSensors'

const emit = defineEmits<{
  close: []
  capture: [file: File, sensors: CapturedSensorData]
}>()

const videoEl = ref<HTMLVideoElement | null>(null)
const cameraError = ref<string | null>(null)
const cameraReady = ref(false)
const capturing = ref(false)

const gpsStatus = ref<'acquiring' | 'ready' | 'error' | 'unsupported'>('acquiring')
const gpsError = ref<string | null>(null)
const orientationPermission = ref<'unknown' | 'granted' | 'denied' | 'prompt'>('unknown')

const liveSensors = ref<CapturedSensorData>({
  latitude: null,
  longitude: null,
  accuracyM: null,
  altitudeM: null,
  headingDeg: null,
  headingSource: null,
  pitchDeg: null,
  rollDeg: null,
})

const captured = ref<{ file: File; previewUrl: string; sensors: CapturedSensorData } | null>(null)

let stream: MediaStream | null = null
let geoWatchId: number | null = null
let receivedAbsolute = false
let orientationListenersActive = false

const activeSensors = computed(() => captured.value?.sensors ?? liveSensors.value)

const gpsLabel = computed(() => {
  const s = activeSensors.value
  if (s.latitude !== null && s.longitude !== null) {
    const acc = s.accuracyM !== null ? ` (±${Math.round(s.accuracyM)} m)` : ''
    return `${s.latitude.toFixed(5)}, ${s.longitude.toFixed(5)}${acc}`
  }
  if (gpsStatus.value === 'error') return gpsError.value ?? 'GPS unavailable'
  if (gpsStatus.value === 'unsupported') return 'GPS not supported'
  return 'Acquiring GPS…'
})

const headingLabel = computed(() => {
  const s = activeSensors.value
  if (s.headingDeg === null) return 'No compass'
  const text = formatCardinal(s.headingDeg)
  return s.headingSource === 'relative' ? `${text} (rel.)` : text
})

const tiltLabel = computed(() => {
  const s = activeSensors.value
  if (s.pitchDeg === null && s.rollDeg === null) return 'No tilt sensor'
  const pitch = s.pitchDeg !== null ? `${s.pitchDeg >= 0 ? '+' : ''}${s.pitchDeg.toFixed(1)}°` : '–'
  const roll = s.rollDeg !== null ? `${s.rollDeg >= 0 ? '+' : ''}${s.rollDeg.toFixed(1)}°` : '–'
  return `Pitch ${pitch} · Roll ${roll}`
})

const horizonStyle = computed(() => {
  const roll = liveSensors.value.rollDeg ?? 0
  return { transform: `rotate(${-roll}deg)` }
})

function onAbsoluteOrientation(e: Event) {
  const oe = e as DeviceOrientationEvent
  const res = computeCameraOrientation(oe, true)
  if (res.headingDeg !== null) receivedAbsolute = true
  liveSensors.value = {
    ...liveSensors.value,
    headingDeg: res.headingDeg ?? liveSensors.value.headingDeg,
    headingSource: res.headingSource ?? liveSensors.value.headingSource,
    pitchDeg: res.pitchDeg ?? liveSensors.value.pitchDeg,
    rollDeg: res.rollDeg ?? liveSensors.value.rollDeg,
  }
}

function onOrientation(e: DeviceOrientationEvent) {
  const res = computeCameraOrientation(e, false)
  liveSensors.value = {
    ...liveSensors.value,
    // Keep absolute heading if we already receive deviceorientationabsolute
    headingDeg: receivedAbsolute ? liveSensors.value.headingDeg : (res.headingDeg ?? liveSensors.value.headingDeg),
    headingSource: receivedAbsolute ? liveSensors.value.headingSource : (res.headingSource ?? liveSensors.value.headingSource),
    pitchDeg: res.pitchDeg ?? liveSensors.value.pitchDeg,
    rollDeg: res.rollDeg ?? liveSensors.value.rollDeg,
  }
}

function startOrientationListeners() {
  if (orientationListenersActive) return
  window.addEventListener('deviceorientationabsolute', onAbsoluteOrientation, true)
  window.addEventListener('deviceorientation', onOrientation, true)
  orientationListenersActive = true
}

function stopOrientationListeners() {
  if (!orientationListenersActive) return
  window.removeEventListener('deviceorientationabsolute', onAbsoluteOrientation, true)
  window.removeEventListener('deviceorientation', onOrientation, true)
  orientationListenersActive = false
}

async function enableOrientationSensors() {
  const status = await requestOrientationPermission()
  if (status === 'granted') {
    orientationPermission.value = 'granted'
    startOrientationListeners()
  } else {
    orientationPermission.value = 'denied'
  }
}

function startGeolocation() {
  if (!('geolocation' in navigator)) {
    gpsStatus.value = 'unsupported'
    return
  }
  gpsStatus.value = 'acquiring'
  geoWatchId = navigator.geolocation.watchPosition(
    (pos) => {
      gpsStatus.value = 'ready'
      gpsError.value = null
      liveSensors.value = {
        ...liveSensors.value,
        latitude: pos.coords.latitude,
        longitude: pos.coords.longitude,
        accuracyM: Number.isFinite(pos.coords.accuracy) ? pos.coords.accuracy : null,
        altitudeM: pos.coords.altitude !== null && Number.isFinite(pos.coords.altitude) ? pos.coords.altitude : null,
      }
    },
    (err) => {
      gpsStatus.value = 'error'
      gpsError.value = err.code === err.PERMISSION_DENIED ? 'Location permission denied' : 'Location unavailable'
    },
    { enableHighAccuracy: true, maximumAge: 0, timeout: 15000 },
  )
}

function stopGeolocation() {
  if (geoWatchId !== null) {
    navigator.geolocation.clearWatch(geoWatchId)
    geoWatchId = null
  }
}

async function startCamera() {
  cameraError.value = null
  cameraReady.value = false
  if (!navigator.mediaDevices?.getUserMedia) {
    cameraError.value =
      'Camera access is not available in this browser (note: live camera requires HTTPS or localhost).'
    return
  }
  try {
    stream = await navigator.mediaDevices.getUserMedia({
      video: {
        facingMode: { ideal: 'environment' },
        width: { ideal: 1920 },
        height: { ideal: 1080 },
      },
      audio: false,
    })
    if (videoEl.value) {
      videoEl.value.srcObject = stream
      await videoEl.value.play()
      cameraReady.value = true
    }
  } catch (err) {
    const name = err instanceof DOMException ? err.name : ''
    if (name === 'NotAllowedError' || name === 'PermissionDeniedError') {
      cameraError.value = 'Camera permission was denied. Please allow camera access in your browser settings.'
    } else if (name === 'NotFoundError' || name === 'DevicesNotFoundError') {
      cameraError.value = 'No camera was found on this device.'
    } else {
      cameraError.value = 'Could not open the camera. Please try again or select a photo from your device.'
    }
  }
}

function stopCamera() {
  if (stream) {
    for (const track of stream.getTracks()) track.stop()
    stream = null
  }
  if (videoEl.value) videoEl.value.srcObject = null
  cameraReady.value = false
}

interface ImageCaptureLike {
  takePhoto(): Promise<Blob>
}
type ImageCaptureCtor = new (track: MediaStreamTrack) => ImageCaptureLike

async function captureCanvasBlob(video: HTMLVideoElement): Promise<Blob> {
  const w = video.videoWidth || 1280
  const h = video.videoHeight || 720
  const canvas = document.createElement('canvas')
  canvas.width = w
  canvas.height = h
  const ctx = canvas.getContext('2d')
  if (!ctx) throw new Error('Canvas unavailable')
  ctx.drawImage(video, 0, 0, w, h)
  const blob = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, 'image/jpeg', 0.94))
  if (!blob) throw new Error('Could not encode photo')
  return blob
}

/**
 * Prefer the W3C ImageCapture API for full-resolution still capture (and a
 * chance of camera EXIF metadata), falling back to a video canvas snapshot on
 * browsers or devices where ImageCapture is unavailable or fails.
 */
async function capturePhotoBlob(video: HTMLVideoElement): Promise<Blob> {
  const ImageCaptureImpl = (window as unknown as { ImageCapture?: ImageCaptureCtor }).ImageCapture
  const track = stream?.getVideoTracks()[0]
  if (ImageCaptureImpl && track && track.readyState === 'live') {
    try {
      const blob = await new ImageCaptureImpl(track).takePhoto()
      if (blob.size > 0 && (!blob.type || blob.type.startsWith('image/'))) {
        return blob
      }
    } catch {
      // Fall back to canvas capture below.
    }
  }
  return captureCanvasBlob(video)
}

function extensionForMime(mime: string): string {
  if (mime === 'image/png') return 'png'
  if (mime === 'image/webp') return 'webp'
  return 'jpg'
}

async function takePhoto() {
  const video = videoEl.value
  if (!video || !cameraReady.value || capturing.value) return
  capturing.value = true
  try {
    // Freeze the exact real-time sensor snapshot at shutter press
    const snapshot: CapturedSensorData = { ...liveSensors.value }
    const blob = await capturePhotoBlob(video)
    const mime = blob.type || 'image/jpeg'

    const stamp = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19)
    const file = new File([blob], `windblick-${stamp}.${extensionForMime(mime)}`, { type: mime })
    const previewUrl = URL.createObjectURL(blob)

    if (captured.value) URL.revokeObjectURL(captured.value.previewUrl)
    captured.value = { file, previewUrl, sensors: snapshot }
  } catch {
    cameraError.value = 'Could not capture the photo. Please try again.'
  } finally {
    capturing.value = false
  }
}

function retake() {
  if (captured.value) {
    URL.revokeObjectURL(captured.value.previewUrl)
    captured.value = null
  }
}

function confirmUse() {
  if (!captured.value) return
  const { file, sensors } = captured.value
  emit('capture', file, sensors)
}

function onKey(e: KeyboardEvent) {
  if (e.key === 'Escape') emit('close')
}

onMounted(async () => {
  document.addEventListener('keydown', onKey)
  document.body.style.overflow = 'hidden'
  startGeolocation()

  if (needsOrientationPermissionPrompt()) {
    // Listeners may already work if permission was granted in the opening click gesture
    startOrientationListeners()
    orientationPermission.value = 'prompt'
  } else {
    orientationPermission.value = 'granted'
    startOrientationListeners()
  }

  await startCamera()
})

onBeforeUnmount(() => {
  document.removeEventListener('keydown', onKey)
  document.body.style.overflow = ''
  stopCamera()
  stopGeolocation()
  stopOrientationListeners()
  if (captured.value) URL.revokeObjectURL(captured.value.previewUrl)
})
</script>

<template>
  <Teleport to="body">
    <div class="cam-backdrop" @click.self="emit('close')">
      <div class="cam-modal" role="dialog" aria-modal="true" aria-label="Take photo with live sensors">
        <header class="cam-header">
          <div class="cam-header__title">
            <AppIcon name="camera" :size="18" />
            <span>{{ captured ? 'Review photo & sensor data' : 'Take photo' }}</span>
          </div>
          <button type="button" class="cam-close" aria-label="Close camera" @click="emit('close')">
            <AppIcon name="close" :size="20" />
          </button>
        </header>

        <div class="cam-stage">
          <video v-show="!captured && !cameraError" ref="videoEl" class="cam-video" autoplay playsinline muted />

          <img v-if="captured" :src="captured.previewUrl" alt="Captured photo preview" class="cam-preview" />

          <div v-if="cameraError" class="cam-error" role="alert">
            <AppIcon name="warning" :size="28" />
            <p>{{ cameraError }}</p>
            <button type="button" class="btn btn-secondary" @click="emit('close')">Close</button>
          </div>

          <div v-if="!captured && !cameraError && cameraReady" class="cam-reticle" aria-hidden="true">
            <div class="cam-horizon" :style="horizonStyle" />
          </div>

          <div v-if="!cameraError" class="cam-hud" aria-live="polite">
            <span class="hud-pill" :class="{ 'hud-pill--ok': activeSensors.latitude !== null }">
              <strong>GPS</strong> {{ gpsLabel }}
            </span>
            <span class="hud-pill" :class="{ 'hud-pill--ok': activeSensors.headingDeg !== null }">
              <strong>Heading</strong> {{ headingLabel }}
            </span>
            <span class="hud-pill" :class="{ 'hud-pill--ok': activeSensors.pitchDeg !== null }">
              <strong>Tilt</strong> {{ tiltLabel }}
            </span>
            <button
              v-if="
                !captured &&
                orientationPermission === 'prompt' &&
                liveSensors.headingDeg === null &&
                liveSensors.pitchDeg === null
              "
              type="button"
              class="hud-btn"
              @click="enableOrientationSensors"
            >
              Enable compass &amp; tilt
            </button>
          </div>
        </div>

        <footer class="cam-footer">
          <template v-if="captured">
            <button type="button" class="btn btn-secondary" @click="retake">Retake</button>
            <button type="button" class="btn btn-primary" @click="confirmUse">
              Use photo <AppIcon name="arrow-right" :size="16" />
            </button>
          </template>
          <template v-else>
            <button type="button" class="btn btn-ghost cam-cancel" @click="emit('close')">Cancel</button>
            <button
              type="button"
              class="shutter"
              aria-label="Capture photo"
              :disabled="!cameraReady || capturing || !!cameraError"
              @click="takePhoto"
            >
              <span class="shutter__inner" />
            </button>
            <span class="cam-spacer" aria-hidden="true" />
          </template>
        </footer>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.cam-backdrop {
  position: fixed;
  inset: 0;
  z-index: 2100;
  display: grid;
  place-items: center;
  padding: 16px;
  background: rgba(15, 23, 20, 0.72);
}
.cam-modal {
  width: min(760px, 100%);
  height: min(680px, calc(100vh - 32px));
  height: min(680px, calc(100dvh - 32px));
  display: flex;
  flex-direction: column;
  overflow: hidden;
  border-radius: var(--radius-lg);
  background: #111614;
  color: #fff;
  box-shadow: var(--shadow-modal);
}
.cam-header {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 14px 18px;
  background: #171e1b;
  border-bottom: 1px solid rgba(255, 255, 255, 0.1);
}
.cam-header__title {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 15px;
  font-weight: 600;
}
.cam-close {
  display: grid;
  place-items: center;
  width: 34px;
  height: 34px;
  border: 0;
  border-radius: 50%;
  background: transparent;
  color: rgba(255, 255, 255, 0.8);
  cursor: pointer;
}
.cam-close:hover {
  background: rgba(255, 255, 255, 0.12);
  color: #fff;
}
.cam-stage {
  position: relative;
  flex: 1;
  min-height: 0;
  background: #000;
  display: grid;
  place-items: center;
  overflow: hidden;
}
.cam-video,
.cam-preview {
  width: 100%;
  height: 100%;
  object-fit: cover;
}
.cam-preview {
  object-fit: contain;
}
.cam-error {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 14px;
  max-width: 380px;
  padding: 24px;
  text-align: center;
  color: rgba(255, 255, 255, 0.9);
  font-size: 14px;
  line-height: 1.5;
}
.cam-reticle {
  position: absolute;
  inset: 0;
  display: grid;
  place-items: center;
  pointer-events: none;
}
.cam-horizon {
  width: 96px;
  height: 2px;
  background: rgba(255, 255, 255, 0.75);
  box-shadow: 0 0 6px rgba(0, 0, 0, 0.55);
  transition: transform 0.08s linear;
}
.cam-hud {
  position: absolute;
  top: 12px;
  left: 12px;
  right: 12px;
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  pointer-events: none;
}
.hud-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 10px;
  border-radius: 999px;
  background: rgba(15, 23, 20, 0.72);
  backdrop-filter: blur(6px);
  border: 1px solid rgba(255, 255, 255, 0.14);
  font-size: 12px;
  color: rgba(255, 255, 255, 0.85);
}
.hud-pill strong {
  font-weight: 600;
  color: rgba(255, 255, 255, 0.65);
}
.hud-pill--ok {
  border-color: rgba(124, 195, 154, 0.55);
}
.hud-pill--ok strong {
  color: #8ee0b0;
}
.hud-btn {
  pointer-events: auto;
  padding: 5px 12px;
  border-radius: 999px;
  border: 1px solid #8ee0b0;
  background: rgba(23, 81, 58, 0.9);
  color: #fff;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
}
.cam-footer {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 14px 20px;
  background: #171e1b;
  border-top: 1px solid rgba(255, 255, 255, 0.1);
}
.cam-cancel {
  color: rgba(255, 255, 255, 0.85);
}
.cam-cancel:hover {
  background: rgba(255, 255, 255, 0.1);
  color: #fff;
}
.cam-spacer {
  width: 72px;
}
.shutter {
  width: 64px;
  height: 64px;
  padding: 4px;
  border-radius: 50%;
  border: 3px solid #fff;
  background: transparent;
  cursor: pointer;
  display: grid;
  place-items: center;
  transition: transform 0.1s;
}
.shutter:active:not(:disabled) {
  transform: scale(0.94);
}
.shutter:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}
.shutter__inner {
  width: 100%;
  height: 100%;
  border-radius: 50%;
  background: #fff;
}

@media (max-width: 600px) {
  .cam-backdrop {
    padding: 0;
  }
  .cam-modal {
    width: 100%;
    height: 100vh;
    height: 100dvh;
    border-radius: 0;
  }
  .cam-footer {
    padding: 14px 16px max(16px, env(safe-area-inset-bottom));
  }
}
</style>
