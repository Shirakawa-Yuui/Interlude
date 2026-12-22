<script setup lang="ts">
import { computed, ref } from 'vue'
import { Download, Package, PanelLeftClose, Plus, Trash2 } from 'lucide-vue-next'
import type { CleaningPackItem } from '../../types'

const props = defineProps<{
  packs: CleaningPackItem[]
  selectedId: string
  loading?: boolean
}>()
const emit = defineEmits<{
  (e: 'select', id: string): void
  (e: 'add', payload: { fileName: string; contentBase64: string }): void
  (e: 'add-path', path: string): void
  (e: 'delete', id: string): void
  (e: 'reorder', ids: string[]): void
  (e: 'export-template'): void
  (e: 'toggle-collapse'): void
  (e: 'rename', payload: { id: string; name: string }): void
}>()

const fileInput = ref<HTMLInputElement | null>(null)
const draggingId = ref<string | null>(null)
const query = ref('')
const filteredPacks = computed(() => {
  const n = query.value.trim().toLowerCase()
  return n ? props.packs.filter((p) => p.name.toLowerCase().includes(n)) : props.packs
})

async function chooseFile() {
  if (window.mujian?.pickFile) {
    const picked = await window.mujian.pickFile('选择清洗包 (.scc)', [{ name: '幕间清洗包', extensions: ['scc'] }])
    if (picked) emit('add-path', picked)
    return
  }
  fileInput.value?.click()
}
async function onFile(e: Event) {
  const input = e.target as HTMLInputElement
  const f = input.files?.[0]
  if (!f) return
  const bytes = new Uint8Array(await f.arrayBuffer())
  let binary = ''
  for (let i = 0; i < bytes.length; i += 0x8000) binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000))
  emit('add', { fileName: f.name, contentBase64: btoa(binary) })
  input.value = ''
}
function onDragStart(id: string, e: DragEvent) {
  draggingId.value = id
  if (e.dataTransfer) { e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', id) }
}
function onDrop(id: string) {
  const dragged = draggingId.value
  draggingId.value = null
  if (!dragged || dragged === id) return
  const ids = props.packs.map((p) => p.id)
  const from = ids.indexOf(dragged)
  const to = ids.indexOf(id)
  if (from < 0 || to < 0) return
  ids.splice(from, 1)
  ids.splice(to, 0, dragged)
  emit('reorder', ids)
}
</script>

<template>
  <aside class="cleaning-sidebar">
    <header class="side-header">
      <div>
        <p class="side-kicker">CLEANING PACKS</p>
        <h3>清洗包</h3>
      </div>
      <div class="side-actions">
        <button type="button" class="icon-btn sm" title="导出基础模板" aria-label="导出基础模板" @click="emit('export-template')"><Download :size="15" /></button>
        <button type="button" class="icon-btn sm" title="添加清洗包" aria-label="添加清洗包" @click="chooseFile"><Plus :size="16" /></button>
        <button type="button" class="icon-btn sm" title="隐藏左侧栏" aria-label="隐藏左侧栏" @click="emit('toggle-collapse')"><PanelLeftClose :size="15" /></button>
      <input ref="fileInput" type="file" accept=".scc" hidden @change="onFile" />
      </div>
    </header>
    <div class="side-search">
      <input v-model="query" type="search" placeholder="搜索清洗包…" aria-label="搜索清洗包" />
    </div>
    <div v-if="loading && !packs.length" class="side-loading"><span class="spinner" /> 正在加载…</div>
    <div v-else-if="!packs.length" class="side-empty">
      <strong>还没有清洗包</strong>
      <p>点击右上角 + 添加 .scc，或下载模板。</p>
    </div>
    <div v-else class="pack-list">
      <div
        v-for="pack in filteredPacks" :key="pack.id"
        class="pack-row" :class="{ 'is-selected': pack.id === selectedId, 'is-dragging': pack.id === draggingId }"
        draggable="true" role="button" tabindex="0"
        @click="emit('select', pack.id)" @keyup.enter="emit('select', pack.id)"
        @dragstart="onDragStart(pack.id, $event)" @dragend="draggingId = null"
        @dragover.prevent @drop.prevent="onDrop(pack.id)"
      >
        <span class="pack-main">
          <span class="pack-name-line"><Package :size="13" class="pack-icon" aria-hidden="true" /><strong class="pack-name" :title="pack.name" @dblclick.stop="emit('rename', { id: pack.id, name: pack.name })">{{ pack.name }}</strong><span v-if="pack.is_new" class="pack-new" title="新添加" aria-label="新添加" role="status"></span></span>
          <small>{{ pack.steps_count }} 条规则</small>
        </span>
        <span class="pack-actions" @click.stop>
          <button type="button" class="icon-btn sm danger" title="删除清洗包" aria-label="删除清洗包" @click="emit('delete', pack.id)"><Trash2 :size="12" /></button>
        </span>
      </div>
      <div v-if="!filteredPacks.length" class="side-empty"><strong>没有匹配结果</strong><p>试试其他关键词。</p></div>
    </div>
  </aside>
</template>

<style scoped>
.cleaning-sidebar { position: relative; display: flex; flex-direction: column; min-width: 0; min-height: 0; border-right: 1px solid var(--border); background: var(--surface); }
.side-header { flex: 0 0 auto; display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 12px 12px 8px; }
.side-kicker { margin: 0 0 2px; color: var(--accent); font-size: 8px; font-weight: 700; letter-spacing: .14em; }
.side-header h3 { margin: 0; font-size: 15px; font-weight: 650; }
.side-actions { display: flex; align-items: center; gap: 1px; }
.side-search { flex: 0 0 auto; margin: 0 10px 8px; }
.side-search input { width: 100%; height: 31px; padding: 0 10px; border: 1px solid var(--border); border-radius: 6px; background: var(--bg); font-size: 10.5px; outline: 0; }
.side-search input:focus { border-color: var(--accent); }
.side-hint { flex: 0 0 auto; margin: 0; padding: 0 13px 10px; color: var(--muted); font-size: 9.5px; line-height: 1.65; }
.side-loading { display: flex; align-items: center; gap: 7px; padding: 18px 13px; color: var(--muted); font-size: 10px; }
.side-empty { margin: 6px 10px; padding: 16px 12px; border: 1px dashed var(--border-strong); border-radius: 8px; color: var(--muted); }
.side-empty strong { display: block; margin-bottom: 5px; color: var(--text-2); font-size: 11px; }
.side-empty p { margin: 0; font-size: 10px; line-height: 1.7; }
.pack-list { flex: 1; min-height: 0; display: flex; flex-direction: column; gap: 4px; padding: 3px 7px 12px; overflow-y: auto; }
.pack-row { position: relative; display: flex; align-items: center; gap: 7px; padding: 8px 3px 8px 7px; border: 1px solid transparent; border-radius: 7px; cursor: pointer; transition: background .15s, border-color .15s; }
.pack-row:hover { background: var(--surface-2); }
.pack-row.is-selected { background: var(--accent-soft); border-color: color-mix(in srgb, var(--accent) 34%, transparent); }
.pack-row.is-dragging { opacity: .5; }
.drag-handle { flex: 0 0 auto; display: grid; place-items: center; width: 17px; height: 24px; color: var(--faint); cursor: grab; }
.pack-main { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 3px; }
.pack-name-line { display: flex; align-items: center; gap: 5px; min-width: 0; width: 100%; }
.pack-icon { flex: 0 0 auto; color: var(--accent); opacity: .85; }
.pack-name { flex: 1; min-width: 0; color: var(--text); font-size: 11px; font-weight: 600; line-height: 1.45; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.pack-new { flex: 0 0 auto; width: 5px; height: 5px; margin-left: 1px; border-radius: 50%; background: var(--accent); box-shadow: 0 0 0 2px color-mix(in srgb, var(--accent) 16%, transparent); }
.pack-main small { color: var(--muted); font-size: 9px; }
.pack-desc { color: var(--faint); font-size: 9px; line-height: 1.5; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
.pack-actions { flex: 0 0 auto; display: flex; flex-direction: column; opacity: 0; transition: opacity .15s; }
.pack-row:hover .pack-actions, .pack-row:focus-within .pack-actions, .pack-row.is-selected .pack-actions { opacity: 1; }
.pack-actions .icon-btn { width: 20px; height: 19px; }
.pack-actions .icon-btn:disabled { opacity: .25; }
.pack-actions .icon-btn.danger:hover { background: var(--danger-soft); color: var(--danger); }
</style>
