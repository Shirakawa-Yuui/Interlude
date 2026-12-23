<script setup lang="ts">
import { computed, reactive, ref } from 'vue'
import { ArrowUpDown, Bookmark, Check, ChevronDown, ChevronRight, Flag, PanelRightClose, Pencil, Pin, Plus, Search, Trash2, X } from 'lucide-vue-next'
import { api, errorMessage } from '../../api'
import { v3Toast } from '../../v3'
import { addSceneCustomColor, SCENE_COLOR_PRESETS, sceneCustomColors } from '../../sceneColors'
import type { BookmarkItem, CustomScene, ReaderGame } from '../../types'
import Modal from '../Modal.vue'

type Tab = 'scenes' | 'bookmarks'
type SortMode = 'work' | 'name-asc' | 'name-desc' | 'updated-desc' | 'created-desc'

const props = defineProps<{
  games: ReaderGame[]
  scenes: CustomScene[]
  bookmarks: BookmarkItem[]
  tab: Tab
  query: string
  sortMode: SortMode
  total: number
  hasMore: boolean
  loading: boolean
}>()
const emit = defineEmits<{
  (e: 'update:tab', value: Tab): void
  (e: 'update:query', value: string): void
  (e: 'update:sortMode', value: SortMode): void
  (e: 'load-more'): void
  (e: 'toggle-collapse'): void
  (e: 'scene-click', scene: CustomScene): void
  (e: 'bookmark-click', bookmark: BookmarkItem): void
  (e: 'changed'): void
  (e: 'reorder-pins', payload: { kind: 'scene' | 'bookmark'; ids: string[] }): void
}>()

const tab = computed<Tab>({ get: () => props.tab, set: (v) => emit('update:tab', v) })
const query = computed<string>({ get: () => props.query, set: (v) => emit('update:query', v) })
const sortMode = computed<SortMode>({ get: () => props.sortMode, set: (v) => emit('update:sortMode', v) })
const sortOpen = ref(false)
const editScene = ref<CustomScene | null>(null)
const editBookmark = ref<BookmarkItem | null>(null)
const saving = ref(false)
const form = reactive({ name: '', tags: '', note: '', color: '#7c5bd3' })
const bookmarkForm = reactive({ tags: '', note: '' })
const COLLAPSE_KEY = 'mujian:v3:railCollapsedGroups'
const collapsedGroups = reactive<Record<string, boolean>>((() => {
  try { const saved = JSON.parse(localStorage.getItem(COLLAPSE_KEY) || '{}'); return saved && typeof saved === 'object' ? saved : {} } catch { return {} }
})())
function collapseKey(tabName: string, group: string): string { return `${tabName}:${group}` }
function isCollapsed(key: string): boolean { return !!collapsedGroups[key] }
function toggleGroup(key: string) {
  collapsedGroups[key] = !collapsedGroups[key]
  try { localStorage.setItem(COLLAPSE_KEY, JSON.stringify(collapsedGroups)) } catch {}
}
const palette = [...SCENE_COLOR_PRESETS]
const scenePalette = computed(() => [...palette, ...sceneCustomColors.value])
function onSceneColorInput(e: Event) { form.color = (e.target as HTMLInputElement).value }
function onSceneColorChange(e: Event) {
  const color = (e.target as HTMLInputElement).value
  form.color = color
  addSceneCustomColor(color)
}
const sortOptions: Array<{ value: SortMode; label: string }> = [
  { value: 'work', label: '按作品分组' }, { value: 'name-asc', label: '名称 A–Z' }, { value: 'name-desc', label: '名称 Z–A' },
  { value: 'updated-desc', label: '最近更新' }, { value: 'created-desc', label: '最近创建' },
]
const gameNames = computed(() => Object.fromEntries(props.games.map((g) => [g.id, g.display_name])))

interface SceneGroup { key: string; gameId: string; name: string; scenes: CustomScene[]; pinnedGroup?: boolean }
type RailPinKind = 'scene' | 'bookmark'
const pinDrag = ref<{ kind: RailPinKind; id: string } | null>(null)
const pinDrop = ref<{ id: string; half: 'before' | 'after' } | null>(null)
function sortPinnedItems<T extends { pin_order?: number | null }>(items: T[]): T[] {
  return [...items].sort((a, b) => Number(a.pin_order || 0) - Number(b.pin_order || 0))
}
const sceneGroups = computed<SceneGroup[]>(() => {
  const sections: SceneGroup[] = []
  const pinned = sortPinnedItems(props.scenes.filter((sc) => sc.pinned))
  if (pinned.length) sections.push({ key: 'pinned', gameId: '', name: '置顶', scenes: pinned, pinnedGroup: true })
  const groups = new Map<string, SceneGroup>()
  for (const sc of props.scenes.filter((x) => !x.pinned)) {
    const g = groups.get(sc.game_id) || { key: sc.game_id, gameId: sc.game_id, name: gameNames.value[sc.game_id] || '已移除的作品', scenes: [] }
    g.scenes.push(sc); groups.set(sc.game_id, g)
  }
  return [...sections, ...groups.values()]
})

interface BookmarkGroup { key: string; gameId: string; name: string; bookmarks: BookmarkItem[]; pinnedGroup?: boolean }
const bookmarkGroups = computed<BookmarkGroup[]>(() => {
  const sections: BookmarkGroup[] = []
  const pinned = sortPinnedItems(props.bookmarks.filter((bm) => bm.pinned))
  if (pinned.length) sections.push({ key: 'pinned', gameId: '', name: '置顶', bookmarks: pinned, pinnedGroup: true })
  const groups = new Map<string, BookmarkGroup>()
  for (const bm of props.bookmarks.filter((x) => !x.pinned)) {
    const line = bm.line
    const g = groups.get(bm.game_id) || { key: bm.game_id, gameId: bm.game_id, name: line?.game_name || gameNames.value[bm.game_id] || '已移除的作品', bookmarks: [] }
    g.bookmarks.push(bm); groups.set(bm.game_id, g)
  }
  return [...sections, ...groups.values()]
})
const loadedCount = computed(() => (tab.value === 'scenes' ? props.scenes.length : props.bookmarks.length))
const empty = computed(() => !props.loading && !loadedCount.value)

function switchTab(t: Tab) { tab.value = t; sortOpen.value = false }
function chooseSort(m: SortMode) { sortMode.value = m; sortOpen.value = false }
function clearQuery() { query.value = '' }
function rowDropHalf(kind: RailPinKind, id: string): 'before' | 'after' | null {
  const drop = pinDrop.value
  return pinDrag.value?.kind === kind && drop?.id === id ? drop.half : null
}
function pinnedRailIds(kind: RailPinKind): string[] {
  if (kind === 'scene') {
    return sortPinnedItems(props.scenes.filter((sc) => sc.pinned)).map((item) => item.id)
  }
  return sortPinnedItems(props.bookmarks.filter((bm) => bm.pinned)).map((item) => item.id)
}
function onPinDragStart(kind: RailPinKind, id: string, pinned: boolean, e: DragEvent) {
  if (!pinned || props.query.trim()) { e.preventDefault(); return }
  pinDrag.value = { kind, id }
  pinDrop.value = null
  if (e.dataTransfer) {
    e.dataTransfer.effectAllowed = 'move'
    e.dataTransfer.setData('text/plain', id)
  }
}
function onPinDragOver(kind: RailPinKind, id: string, pinned: boolean, e: DragEvent) {
  const drag = pinDrag.value
  if (!drag || drag.kind !== kind || !pinned || drag.id === id) {
    if (pinDrop.value?.id === id) pinDrop.value = null
    return
  }
  e.preventDefault()
  const rect = (e.currentTarget as HTMLElement).getBoundingClientRect()
  pinDrop.value = { id, half: e.clientY < rect.top + rect.height / 2 ? 'before' : 'after' }
  if (e.dataTransfer) {
    try { e.dataTransfer.dropEffect = 'move' } catch {}
  }
}
function onPinDragLeave(kind: RailPinKind, id: string, e: DragEvent) {
  const el = e.currentTarget as HTMLElement
  if (pinDrag.value?.kind === kind && pinDrop.value?.id === id && !el.contains(e.relatedTarget as Node | null)) pinDrop.value = null
}
function onPinDrop(kind: RailPinKind, id: string, pinned: boolean, e: DragEvent) {
  const drag = pinDrag.value
  const half = rowDropHalf(kind, id)
  if (!drag || drag.kind !== kind || drag.id === id || !pinned || !half) return
  e.preventDefault()
  e.stopPropagation()
  const current = pinnedRailIds(kind)
  const without = current.filter((itemId) => itemId !== drag.id)
  const targetIndex = without.indexOf(id)
  if (targetIndex < 0) { onPinDragEnd(); return }
  const next = [...without]
  next.splice(targetIndex + (half === 'after' ? 1 : 0), 0, drag.id)
  onPinDragEnd()
  if (next.join('\u0000') !== current.join('\u0000')) emit('reorder-pins', { kind, ids: next })
}
function onPinDragEnd() {
  pinDrag.value = null
  pinDrop.value = null
}
function onRailScroll(e: Event) {
  const el = e.target as HTMLElement
  if (el.scrollTop + el.clientHeight >= el.scrollHeight - 180 && props.hasMore && !props.loading) emit('load-more')
}

function startEdit(sc: CustomScene) {
  editScene.value = sc
  form.name = sc.name; form.tags = sc.tags.join(' '); form.note = sc.note; form.color = sc.color || '#7c5bd3'
}
async function saveEdit() {
  const sc = editScene.value
  if (!sc || saving.value) return
  if (!form.name.trim()) { v3Toast('请输入场景名称。', 'info'); return }
  saving.value = true
  try {
    await api.patch(`/api/custom-scenes/${sc.id}`, {
      name: form.name.trim(), note: form.note.trim(), color: form.color,
      tags: form.tags.split(/[\s,，、]+/).map((s) => s.replace(/^#/, '').trim()).filter(Boolean).slice(0, 20),
    })
    editScene.value = null
    emit('changed')
    v3Toast('场景已更新')
  } catch (e) { v3Toast(errorMessage(e), 'error') }
  finally { saving.value = false }
}
async function removeScene(sc: CustomScene) {
  try { await api.delete(`/api/custom-scenes/${sc.id}`); emit('changed'); v3Toast('场景已删除', 'info') }
  catch (e) { v3Toast(errorMessage(e), 'error') }
}
async function removeBookmark(bm: BookmarkItem) {
  try { await api.delete(`/api/bookmarks/${bm.id}`); emit('changed'); v3Toast('书签已移除', 'info') }
  catch (e) { v3Toast(errorMessage(e), 'error') }
}
async function togglePin(sc: CustomScene) {
  try { await api.patch(`/api/custom-scenes/${sc.id}`, { pinned: !sc.pinned }); emit('changed') }
  catch (e) { v3Toast(errorMessage(e), 'error') }
}
function startEditBookmark(bm: BookmarkItem) {
  editBookmark.value = bm
  bookmarkForm.tags = (bm.tags || []).join(' ')
  bookmarkForm.note = bm.note || ''
}
async function saveEditBookmark() {
  const bm = editBookmark.value
  if (!bm || saving.value) return
  saving.value = true
  try {
    await api.patch(`/api/bookmarks/${bm.id}`, {
      note: bookmarkForm.note.trim(),
      tags: bookmarkForm.tags.split(/[\s,，、]+/).map((s) => s.replace(/^#/, '').trim()).filter(Boolean).slice(0, 20),
    })
    editBookmark.value = null
    emit('changed')
    v3Toast('书签已更新')
  } catch (e) { v3Toast(errorMessage(e), 'error') }
  finally { saving.value = false }
}
async function togglePinBookmark(bm: BookmarkItem) {
  try { await api.patch(`/api/bookmarks/${bm.id}`, { pinned: !bm.pinned }); emit('changed') }
  catch (e) { v3Toast(errorMessage(e), 'error') }
}
</script>

<template>
  <aside class="right-rail">
    <div class="rail-tabs">
      <button type="button" :class="{ 'is-active': tab === 'scenes' }" title="场景栏：所有自定义场景" @click="switchTab('scenes')"><Flag :size="14" /><span>场景</span></button>
      <button type="button" :class="{ 'is-active': tab === 'bookmarks' }" title="书签栏：收藏的对白；再点回到场景栏" @click="switchTab('bookmarks')"><Bookmark :size="14" /><span>书签</span></button>
      <span class="grow" />
      <button type="button" class="icon-btn sm" :class="{ 'is-active': sortOpen }" title="排序" @click="sortOpen = !sortOpen"><ArrowUpDown :size="14" /></button>
      <button type="button" class="icon-btn sm" title="隐藏右侧栏" aria-label="隐藏右侧栏" @click="emit('toggle-collapse')"><PanelRightClose :size="15" /></button>
    </div>
    <div class="rail-search">
      <Search :size="13" />
      <input v-model="query" type="search" :placeholder="tab === 'scenes' ? '搜索场景' : '搜索书签'" aria-label="在右侧栏中搜索" />
      <button v-if="query" type="button" class="icon-btn sm" title="清空" aria-label="清空右侧栏搜索" @click="clearQuery"><X :size="12" /></button>
    </div>
    <div v-if="sortOpen" class="sort-menu">
      <button v-for="o in sortOptions" :key="o.value" type="button" :class="{ 'is-active': sortMode === o.value }" @click="chooseSort(o.value)"><span>{{ o.label }}</span><Check v-if="sortMode === o.value" :size="13" /></button>
    </div>
    <div class="rail-scroll" @click="sortOpen = false" @scroll.passive="onRailScroll">
      <div v-if="loading && !loadedCount" class="rail-loading"><span class="spinner" /> 正在加载…</div>
      <template v-if="tab === 'scenes'">
        <template v-for="g in sceneGroups" :key="g.key">
          <div class="work-group" :class="{ 'is-collapsed': isCollapsed(collapseKey('scene', g.key)), 'pinned-group': g.pinnedGroup }" @click.stop="toggleGroup(collapseKey('scene', g.key))">
            <ChevronRight v-if="isCollapsed(collapseKey('scene', g.key))" :size="12" /><ChevronDown v-else :size="12" />
            <Pin v-if="g.pinnedGroup" :size="10" fill="currentColor" class="work-pin" /><span v-else class="work-dot" />
            <span class="truncate">{{ g.name }}</span><small>{{ g.scenes.length }}</small>
          </div>
          <template v-if="!isCollapsed(collapseKey('scene', g.key))">
          <div v-for="sc in g.scenes" :key="sc.id" class="scene-item"
            :class="{ 'is-invalid': !sc.valid, 'is-pinned': sc.pinned, 'is-drop-before': rowDropHalf('scene', sc.id) === 'before', 'is-drop-after': rowDropHalf('scene', sc.id) === 'after' }"
            :style="{ '--scene-color': sc.color }"
            :draggable="sc.pinned && !query.trim()"
            @dragstart="onPinDragStart('scene', sc.id, sc.pinned, $event)" @dragend="onPinDragEnd"
            @dragover="onPinDragOver('scene', sc.id, sc.pinned, $event)" @dragleave="onPinDragLeave('scene', sc.id, $event)" @drop="onPinDrop('scene', sc.id, sc.pinned, $event)"
          >
            <button type="button" class="item-main" :title="`跳到「${sc.name}」起点\n${sc.range_label}`" @click="emit('scene-click', sc)">
              <span class="scene-bar" />
              <span class="scene-copy">
                <span class="item-title"><Pin v-if="sc.pinned" :size="10" fill="currentColor" /><strong class="truncate">{{ sc.name }}</strong></span>
                <span class="item-sub">{{ sc.valid ? `${sc.range_label} · ${sc.line_count} 句` : '原句不可用' }}</span>
                <span v-if="sc.tags.length" class="item-tags">{{ sc.tags.slice(0, 3).map((t) => `#${t}`).join(' ') }}</span>
              </span>
            </button>
            <div class="item-actions">
              <button type="button" class="icon-btn sm" title="编辑场景" aria-label="编辑场景" @click.stop="startEdit(sc)"><Pencil :size="12" /></button>
              <button type="button" class="icon-btn sm" :title="sc.pinned ? '取消置顶' : '置顶'" aria-label="置顶场景" @click.stop="togglePin(sc)"><Pin :size="12" /></button>
              <button type="button" class="icon-btn sm danger" title="删除场景" aria-label="删除场景" @click.stop="removeScene(sc)"><Trash2 :size="12" /></button>
            </div>
            <span v-if="rowDropHalf('scene', sc.id)" class="pin-drop-line" :class="rowDropHalf('scene', sc.id)" aria-hidden="true" />
          </div>
          </template>
        </template>
        <div v-if="empty" class="rail-empty"><div class="rail-empty-icon"><Flag :size="20" /></div><strong>{{ query.trim() ? '没有匹配的场景' : '还没有场景' }}</strong><p>{{ query.trim() ? '试试其他关键词。' : '在台词右键菜单中选择「创建场景」。' }}</p></div>
      </template>
      <template v-else>
        <template v-for="g in bookmarkGroups" :key="g.key">
          <div class="work-group" :class="{ 'is-collapsed': isCollapsed(collapseKey('bookmark', g.key)), 'pinned-group': g.pinnedGroup }" @click.stop="toggleGroup(collapseKey('bookmark', g.key))">
            <ChevronRight v-if="isCollapsed(collapseKey('bookmark', g.key))" :size="12" /><ChevronDown v-else :size="12" />
            <Pin v-if="g.pinnedGroup" :size="10" fill="currentColor" class="work-pin" /><span v-else class="work-dot bookmark-dot" />
            <span class="truncate">{{ g.name }}</span><small>{{ g.bookmarks.length }}</small>
          </div>
          <template v-if="!isCollapsed(collapseKey('bookmark', g.key))">
          <div v-for="bm in g.bookmarks" :key="bm.id" class="bookmark-item"
            :class="{ 'is-pending': !bm.line || bm.anchor_status === 'pending', 'is-pinned': bm.pinned, 'is-drop-before': rowDropHalf('bookmark', bm.id) === 'before', 'is-drop-after': rowDropHalf('bookmark', bm.id) === 'after' }"
            :draggable="bm.pinned && !query.trim()"
            @dragstart="onPinDragStart('bookmark', bm.id, bm.pinned, $event)" @dragend="onPinDragEnd"
            @dragover="onPinDragOver('bookmark', bm.id, bm.pinned, $event)" @dragleave="onPinDragLeave('bookmark', bm.id, $event)" @drop="onPinDrop('bookmark', bm.id, bm.pinned, $event)"
          >
            <button type="button" class="item-main" :title="bm.line ? '跳到收藏的台词' : '锚点待确认'" @click="emit('bookmark-click', bm)">
              <span class="bookmark-mark"><Bookmark :size="12" /></span>
              <span v-if="bm.pinned" class="bookmark-pinned" title="置顶书签"><Pin :size="11" fill="currentColor" /></span>
              <span class="bookmark-copy">
                <template v-if="bm.line"><strong class="bookmark-text">{{ bm.line.text }}</strong><span class="item-sub">{{ bm.line.speaker_label }}<template v-if="bm.tags.length"> · {{ bm.tags.map((t) => '#' + t).join(' ') }}</template></span></template>
                <template v-else><strong class="bookmark-text">{{ bm.fallback?.text_prefix || '锚点待确认' }}</strong><span class="item-sub">原句不可用，收藏已保留。</span></template>
                <span v-if="bm.note" class="bookmark-note">{{ bm.note }}</span>
              </span>
            </button>
            <div class="item-actions">
              <button type="button" class="icon-btn sm" title="编辑书签" aria-label="编辑书签" @click.stop="startEditBookmark(bm)"><Pencil :size="12" /></button>
              <button type="button" class="icon-btn sm" :title="bm.pinned ? '取消置顶' : '置顶书签'" aria-label="置顶书签" @click.stop="togglePinBookmark(bm)"><Pin :size="12" /></button>
              <button type="button" class="icon-btn sm danger" title="移除书签" aria-label="移除书签" @click.stop="removeBookmark(bm)"><Trash2 :size="12" /></button>
            </div>
            <span v-if="rowDropHalf('bookmark', bm.id)" class="pin-drop-line" :class="rowDropHalf('bookmark', bm.id)" aria-hidden="true" />
          </div>
          </template>
        </template>
        <div v-if="empty" class="rail-empty"><div class="rail-empty-icon"><Bookmark :size="20" /></div><strong>{{ query.trim() ? '没有匹配的书签' : '书签栏还是空的' }}</strong><p>{{ query.trim() ? '试试其他关键词。' : '收藏喜欢的台词，会显示在这里。' }}</p></div>
      </template>
      <div v-if="loading && loadedCount" class="rail-more"><span class="spinner" /> 加载中…</div>
      <button v-else-if="hasMore" type="button" class="rail-more rail-more-btn" @click.stop="emit('load-more')">加载更多（{{ loadedCount }} / {{ total }}）</button>
      <div v-else-if="loadedCount" class="rail-all-loaded">已全部加载</div>
    </div>
    <div v-if="tab === 'bookmarks'" class="rail-foot"><span>所有作品的收藏台词</span><span>{{ total }} 项</span></div>
    <Modal v-if="editScene" title="编辑场景" :subtitle="editScene.range_label" @close="editScene = null">
      <label class="field"><span class="field-label">场景名称</span><input v-model="form.name" class="input" maxlength="80" /></label>
      <div class="field"><span class="field-label">标记颜色</span><div class="edit-colors">
            <button v-for="c in scenePalette" :key="c" type="button" :class="{ 'is-active': form.color === c }" :style="{ background: c }" @click="form.color = c"><Check v-if="form.color === c" :size="12" /></button>
            <label class="edit-color-custom" :class="{ 'is-active': !scenePalette.includes(form.color) }" :style="{ background: !scenePalette.includes(form.color) ? form.color : undefined }" title="自定义颜色（最多 6 个）"><input type="color" :value="form.color" aria-label="自定义场景颜色" @input="onSceneColorInput" @change="onSceneColorChange" /><Plus v-if="scenePalette.includes(form.color)" :size="15" /><Check v-else :size="12" /></label>
      </div></div>
      <label class="field"><span class="field-label">标签</span><input v-model="form.tags" class="input" placeholder="用空格分隔" /></label>
      <label class="field"><span class="field-label">备注</span><textarea v-model="form.note" class="textarea" maxlength="2000" /></label>
      <template #footer><button type="button" class="btn" @click="editScene = null">取消</button><button type="button" class="btn btn-primary" :disabled="saving || !form.name.trim()" @click="saveEdit">{{ saving ? '保存中…' : '保存场景' }}</button></template>
    </Modal>
    <Modal v-if="editBookmark" title="编辑书签" :subtitle="editBookmark.line?.text || editBookmark.fallback?.text_prefix || ''" @close="editBookmark = null">
      <label class="field"><span class="field-label">标签</span><input v-model="bookmarkForm.tags" class="input" placeholder="用空格分隔" /></label>
      <label class="field"><span class="field-label">笔记</span><textarea v-model="bookmarkForm.note" class="textarea" maxlength="2000" /></label>
      <template #footer><button type="button" class="btn" @click="editBookmark = null">取消</button><button type="button" class="btn btn-primary" :disabled="saving" @click="saveEditBookmark">{{ saving ? '保存中…' : '保存书签' }}</button></template>
    </Modal>
  </aside>
</template>

<style scoped>
.right-rail { position: relative; display: flex; flex-direction: column; min-width: 0; min-height: 0; border-left: 1px solid var(--border); background: var(--surface); }
.rail-tabs { display: flex; align-items: center; gap: 1px; height: 46px; padding: 0 9px; border-bottom: 1px solid var(--border); flex: 0 0 auto; }
.rail-tabs > button:not(.icon-btn) { display: inline-flex; align-items: center; gap: 5px; height: 29px; padding: 0 9px; border: 0; border-radius: 6px; background: transparent; color: var(--muted); font-size: 11px; font-weight: 500; }
.rail-tabs > button:not(.icon-btn):hover { color: var(--text); background: var(--surface-2); }
.rail-tabs > button.is-active { color: var(--accent); background: var(--accent-soft); }
.rail-search { flex: 0 0 auto; display: flex; align-items: center; gap: 5px; height: 32px; margin: 9px 10px 6px; padding: 0 4px 0 8px; border: 1px solid var(--border); border-radius: 6px; background: var(--bg); transition: border-color .15s; }
.rail-search:focus-within { border-color: var(--accent); }
.rail-search > svg { flex: 0 0 auto; color: var(--faint); }
.rail-search input { flex: 1; min-width: 0; height: 100%; border: 0; outline: 0; background: transparent; font-size: 10.5px; }
.rail-search input::placeholder { color: var(--faint); }
.sort-menu { position: absolute; z-index: 30; top: 80px; right: 10px; width: 150px; padding: 5px; border: 1px solid var(--border); border-radius: 7px; background: var(--surface); box-shadow: var(--shadow); }
.sort-menu button { display: flex; align-items: center; justify-content: space-between; width: 100%; padding: 6px 8px; border: 0; border-radius: 5px; background: transparent; color: var(--text-2); font-size: 10.5px; text-align: left; }
.sort-menu button:hover { background: var(--surface-2); }
.sort-menu button.is-active { color: var(--accent); }
.rail-scroll { flex: 1; min-height: 0; overflow-y: auto; padding: 3px 8px 18px; }
.rail-loading { display: flex; align-items: center; justify-content: center; gap: 7px; padding: 38px 10px; color: var(--muted); font-size: 10.5px; }
.rail-loading .spinner, .rail-more .spinner { width: 13px; height: 13px; border-width: 1.5px; }
.rail-more { display: flex; align-items: center; justify-content: center; gap: 6px; width: 100%; margin-top: 8px; padding: 9px 8px; color: var(--muted); font-size: 10px; }
.rail-more-btn { border: 1px dashed var(--border-strong); border-radius: 7px; background: var(--surface-2); }
.rail-more-btn:hover { color: var(--accent); border-color: var(--accent); }
.rail-all-loaded { padding: 13px 8px 4px; text-align: center; color: var(--faint); font-size: 9px; }
.work-group { display: flex; align-items: center; gap: 4px; padding: 12px 5px 5px; color: var(--muted); font-size: 10px; font-weight: 600; letter-spacing: .01em; cursor: pointer; user-select: none; }
.work-group:hover { color: var(--text-2); }
.work-group.pinned-group { color: var(--accent-2); }
.work-pin { flex: 0 0 auto; color: var(--accent); }
.work-dot { width: 5px; height: 5px; border-radius: 50%; background: var(--accent); flex: 0 0 auto; }
.work-dot.bookmark-dot { background: var(--success); }
.work-group small { margin-left: auto; color: var(--faint); font-size: 8.5px; font-weight: 400; }
.scene-item, .bookmark-item { position: relative; display: flex; align-items: stretch; border-radius: 6px; transition: background .15s; }
.pin-drop-line { position: absolute; z-index: 8; left: 5px; right: 5px; height: 9px; display: block; pointer-events: none; background: var(--accent); clip-path: polygon(0 50%, 8px 0, 8px 40%, 100% 40%, 100% 60%, 8px 60%, 8px 100%); }
.pin-drop-line.before { top: -4px; }
.pin-drop-line.after { bottom: -4px; }
.scene-item:hover, .bookmark-item:hover { background: var(--surface-2); }
.scene-item.is-invalid { opacity: .65; }
.item-main { flex: 1; min-width: 0; display: flex; align-items: stretch; gap: 0; padding: 7px 4px 7px 2px; border: 0; border-radius: 6px; background: transparent; text-align: left; }
.scene-bar { flex: 0 0 auto; width: 3px; border-radius: 99px; background: var(--scene-color); margin: 2px 7px 2px 2px; opacity: .9; }
.scene-copy, .bookmark-copy { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; }
.item-title { display: flex; align-items: center; gap: 3px; color: var(--text); }
.item-title svg { color: #b88a2e; flex: 0 0 auto; }
.item-title strong, .bookmark-text { font-size: 11px; font-weight: 550; line-height: 1.55; }
.item-sub { color: var(--faint); font-size: 9px; line-height: 1.55; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.item-tags { color: var(--accent); font-size: 8.5px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.item-actions { display: flex; align-items: center; gap: 0; padding-right: 2px; opacity: 0; transition: opacity .15s; }
.scene-item:hover .item-actions, .bookmark-item:hover .item-actions, .item-actions:focus-within { opacity: 1; }
.item-actions .icon-btn { width: 23px; height: 23px; }
.item-actions .icon-btn.danger:hover { background: var(--danger-soft); color: var(--danger); }
.bookmark-mark { flex: 0 0 auto; width: 24px; display: grid; place-items: center; color: var(--success); padding-top: 1px; }
.bookmark-pinned { flex: 0 0 auto; display: grid; place-items: center; width: 16px; color: var(--accent); }
.bookmark-item.is-pinned:not(:hover) { background: color-mix(in srgb, var(--accent-soft) 55%, transparent); }
.bookmark-copy .bookmark-text { color: var(--text); font-size: 11px; font-weight: 450; line-height: 1.65; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
.bookmark-note { color: var(--muted); font-size: 9.5px; line-height: 1.55; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.bookmark-item.is-pending .bookmark-mark { color: var(--warn); }
.rail-empty { display: flex; flex-direction: column; align-items: center; text-align: center; gap: 5px; padding: 44px 16px 20px; color: var(--muted); }
.rail-empty-icon { width: 38px; height: 38px; display: grid; place-items: center; border-radius: 10px; background: var(--surface-2); color: var(--faint); margin-bottom: 2px; }
.rail-empty strong { font-size: 11.5px; font-weight: 550; color: var(--text-2); }
.rail-empty p { font-size: 10px; line-height: 1.8; color: var(--muted); }
.rail-foot { flex: 0 0 auto; display: flex; justify-content: space-between; gap: 8px; height: 28px; padding: 0 12px; border-top: 1px solid var(--border); align-items: center; color: var(--faint); font-size: 9px; white-space: nowrap; overflow: hidden; }
.edit-colors { display: flex; gap: 7px; flex-wrap: wrap; }
.edit-colors button { width: 25px; height: 25px; display: grid; place-items: center; border: 2px solid transparent; border-radius: 50%; color: #fff; padding: 0; }
.edit-colors button.is-active { border-color: var(--text); }
.edit-color-custom { position: relative; width: 25px; height: 25px; display: grid; place-items: center; border: 1px dashed var(--border-strong); border-radius: 50%; color: var(--muted); overflow: hidden; cursor: pointer; background: var(--surface-2); }
.edit-color-custom.is-active { color: #fff; border-style: solid; border-color: var(--text); }
.edit-color-custom input[type='color'] { position: absolute; inset: 0; width: 100%; height: 100%; opacity: 0; cursor: pointer; padding: 0; border: 0; }
</style>
