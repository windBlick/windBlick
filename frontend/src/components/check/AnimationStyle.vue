<script setup lang="ts">
import AppIcon from '../AppIcon.vue'
import type { AnimationStyleOption } from '../../types'

defineProps<{
  modelValue: AnimationStyleOption
  occlusionEnabled: boolean
}>()

const emit = defineEmits<{
  'update:modelValue': [value: AnimationStyleOption]
  'update:occlusionEnabled': [value: boolean]
}>()

interface StyleChoice {
  id: AnimationStyleOption
  label: string
  description: string
  preview: string
}

const options: StyleChoice[] = [
  {
    id: 'schematic',
    label: 'Schematic',
    description: 'Static blue turbine silhouette (PNG)',
    preview: '/sample/windturbine_schemantic.jpeg',
  },
  {
    id: 'schematic-animated',
    label: 'Schematic Animated',
    description: 'Looped blue silhouette with rotating blades (GIF)',
    preview: '/sample/windturbine_schemantic_animated.gif',
  },
  {
    id: 'blender',
    label: 'Blender',
    description: 'Realistic 3D turbine render with solar lighting (PNG) Note: This can take a few minutes to generate!',
    preview: '/sample/windturbine_blender.jpeg',
  },
]

function onOcclusionChange(e: Event) {
  emit('update:occlusionEnabled', (e.target as HTMLInputElement).checked)
}
</script>

<template>
  <section class="card panel">
    <h2 id="animation-style-heading">Visualisation Style</h2>
    <div class="options" role="radiogroup" aria-labelledby="animation-style-heading">
      <button
        v-for="opt in options"
        :key="opt.id"
        type="button"
        role="radio"
        class="option"
        :class="{ 'option--selected': modelValue === opt.id }"
        :aria-checked="modelValue === opt.id"
        @click="emit('update:modelValue', opt.id)"
      >
        <img :src="opt.preview" :alt="`${opt.label} preview`" class="option__thumb" />
        <span class="option__info">
          <span class="option__label">{{ opt.label }}</span>
          <span class="option__desc">{{ opt.description }}</span>
        </span>
        <span class="option__check" aria-hidden="true">
          <AppIcon v-if="modelValue === opt.id" name="check" :size="12" />
        </span>
      </button>
    </div>

    <label class="occlusion">
      <input
        type="checkbox"
        class="occlusion__input"
        :checked="occlusionEnabled"
        @change="onOcclusionChange"
      />
      <span class="occlusion__text">
        <span class="occlusion__label">DSM foreground occlusion</span>
        <span class="occlusion__desc">Masks turbines behind trees, buildings, and terrain using NRW surface model (DOM1) data.</span>
      </span>
    </label>
  </section>
</template>

<style scoped>
.panel {
  height: 100%;
  padding: 20px;
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.panel h2 {
  font-size: 18px;
  font-weight: 600;
}
.options {
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.option {
  flex: 1;
  width: 100%;
  padding: 10px 14px 10px 10px;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--surface);
  display: flex;
  align-items: center;
  gap: 16px;
  text-align: left;
  cursor: pointer;
  transition: background-color 0.15s, border-color 0.15s, box-shadow 0.15s;
}
.option:hover {
  border-color: var(--green-300);
  background: var(--surface-muted);
}
.option:focus-visible {
  outline: 3px solid var(--green-300);
  outline-offset: 2px;
}
.option--selected {
  border-color: var(--green-600);
  background: var(--green-50);
  box-shadow: 0 0 0 1px var(--green-600);
}
.option--selected:hover {
  background: var(--green-50);
  border-color: var(--green-600);
}
.option__thumb {
  width: clamp(136px, 45%, 260px);
  aspect-ratio: 4 / 3;
  height: auto;
  flex: none;
  object-fit: cover;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border);
  background: var(--surface-muted);
}
.option__info {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.option__label {
  font-size: 15px;
  font-weight: 600;
  color: var(--ink-900);
}
.option__desc {
  font-size: 13px;
  line-height: 1.45;
  color: var(--ink-500);
}
.option__check {
  width: 20px;
  height: 20px;
  flex: none;
  border-radius: 999px;
  border: 1.5px solid var(--border-strong);
  background: var(--surface);
  display: grid;
  place-items: center;
  color: #fff;
  transition: background-color 0.15s, border-color 0.15s;
}
.option--selected .option__check {
  border-color: var(--green-900);
  background: var(--green-900);
}
.occlusion {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding-top: 12px;
  border-top: 1px solid var(--border);
  cursor: pointer;
}
.occlusion__input {
  width: 16px;
  height: 16px;
  margin: 2px 0 0;
  flex: none;
  accent-color: var(--green-900);
  cursor: pointer;
}
.occlusion__text {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.occlusion__label {
  font-size: 13px;
  font-weight: 600;
  color: var(--ink-900);
}
.occlusion__desc {
  font-size: 12px;
  line-height: 1.45;
  color: var(--ink-500);
}
</style>
