<script setup lang="ts">
import { CheckCircle2, Info, TriangleAlert, X } from 'lucide-vue-next'
import { appState, dismissV3Toast } from '../../v3'
</script>

<template>
  <div class="toast-host" aria-live="polite">
    <div v-for="t in appState.toasts" :key="t.id" class="toast" :class="{ 'is-error': t.type === 'error', 'is-info': t.type === 'info' }">
      <TriangleAlert v-if="t.type === 'error'" :size="15" />
      <Info v-else-if="t.type === 'info'" :size="15" />
      <CheckCircle2 v-else :size="15" />
      <span>{{ t.message }}</span>
      <button type="button" aria-label="关闭提示" @click="dismissV3Toast(t.id)"><X :size="13" /></button>
    </div>
  </div>
</template>
