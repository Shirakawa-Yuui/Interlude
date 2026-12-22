<script setup lang="ts">
import { onBeforeUnmount, onMounted } from 'vue'
import { X } from 'lucide-vue-next'

const props = withDefaults(
  defineProps<{ title: string; subtitle?: string; width?: string; closeOnBackdrop?: boolean; maxHeight?: string; scrollBody?: boolean }>(),
  { width: '540px', closeOnBackdrop: true },
)
const emit = defineEmits<{ (e: 'close'): void }>()

function onKey(e: KeyboardEvent) {
  if (e.key === 'Escape') emit('close')
}
function backdrop() {
  if (props.closeOnBackdrop) emit('close')
}
onMounted(() => {
  window.addEventListener('keydown', onKey)
  document.body.style.overflow = 'hidden'
})
onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKey)
  document.body.style.overflow = ''
})
</script>

<template>
  <Teleport to="body">
    <div class="modal-backdrop" @mousedown.self="backdrop">
      <section class="modal-panel" :class="{ 'modal-panel-scroll-body': props.scrollBody }" :style="{ width: `min(100%, ${props.width})`, ...(props.maxHeight ? { maxHeight: props.maxHeight } : {}) }" role="dialog" aria-modal="true" :aria-label="props.title">
        <header class="modal-head">
          <div>
            <h2 class="modal-title">{{ props.title }}</h2>
            <p v-if="props.subtitle" class="modal-sub">{{ props.subtitle }}</p>
          </div>
          <button type="button" class="icon-btn" aria-label="关闭" @click="emit('close')"><X :size="18" /></button>
        </header>
        <div class="modal-body">
          <slot />
        </div>
        <footer v-if="$slots.footer" class="modal-foot">
          <slot name="footer" />
        </footer>
      </section>
    </div>
  </Teleport>
</template>
