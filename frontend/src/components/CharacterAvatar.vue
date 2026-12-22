<script setup lang="ts">
const props = withDefaults(defineProps<{ name: string; color?: string; size?: number; muted?: boolean }>(), {
  color: '#7c8b82',
  size: 38,
  muted: false,
})
</script>

<template>
  <span
    class="avatar"
    :class="{ muted: props.muted }"
    :style="{ width: `${props.size}px`, height: `${props.size}px`, '--avatar-color': props.color }"
    aria-hidden="true"
  ></span>
</template>

<style scoped>
.avatar {
  flex: 0 0 auto;
  display: inline-grid;
  place-items: center;
  border-radius: 50%;
  background:
    radial-gradient(circle at 32% 25%, rgba(255, 255, 255, 0.25), transparent 48%),
    var(--avatar-color);
  line-height: 1;
  box-shadow: inset 0 0 0 1px rgba(255, 255, 255, 0.18), 0 3px 8px rgba(20, 30, 26, 0.12);
  user-select: none;
}
.avatar.muted {
  filter: saturate(0.55);
  opacity: 0.8;
}
</style>
