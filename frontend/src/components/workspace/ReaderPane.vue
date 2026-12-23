<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import {
  AlignJustify, ArrowDownToLine, ArrowUpToLine, BookOpen, Bookmark, BookmarkPlus, Check, ChevronsDown, Eye, EyeOff, Flag,
  MessageSquare, Moon, PanelLeftOpen, PanelRightOpen, Plus, RotateCcw, Search, Sun, Type, UserRound, X,
} from 'lucide-vue-next'
import { api, ApiError, errorMessage } from '../../api'
import { appState, applyV3Theme, v3Toast } from '../../v3'
import { addSceneCustomColor, SCENE_COLOR_PRESETS, sceneCustomColors } from '../../sceneColors'
import type { BuiltScene, CustomScene, LineData, LineWindowResponse, ReaderGame, ReadingSnapshot, SceneMarker } from '../../types'
import LineText from '../LineText.vue'
import Modal from '../Modal.vue'
import { fitMenuPosition } from '../../menuPosition'

interface SearchResponse {
  tokens: string[]
  items: LineData[]
  total: number
  truncated: boolean
  search_by: string
}
interface RestoreSearch { q: string; searchBy: 'text' | 'character' }

const props = defineProps<{
  game: ReaderGame
  chapter: BuiltScene | null
  focusLineUid?: string | null
  focusNonce?: number
  progressByChapter?: Record<string, string>
  restoreState?: ReadingSnapshot | null
  restoreSearch?: RestoreSearch | null
  markersNonce?: number
  showRestoreLeft?: boolean
  showRestoreRight?: boolean
  showNarrationLabel?: boolean
  showSceneBackground?: boolean
}>()
const emit = defineEmits<{
  (e: 'select-chapter', chapterId: string): void
  (e: 'open-line', payload: { sceneId: string; lineUid: string; restoreSearch?: RestoreSearch }): void
  (e: 'scene-created'): void
  (e: 'bookmark-created'): void
  (e: 'text-updated'): void
  (e: 'view-character', payload: { gameId: string; characterId: string }): void
  (e: 'progress-changed', payload: { sceneId: string; lineUid: string }): void
  (e: 'reading-state-changed', payload: ReadingSnapshot): void
  (e: 'hidden-changed'): void
  (e: 'stale-progress', payload: { chapterId: string }): void
  (e: 'restore-left'): void
  (e: 'restore-right'): void
}>()

interface HiddenBlock {
  first_line_uid: string
  last_line_uid: string
  first_gidx: number
  last_gidx: number
  count: number
  line_uids: string[]
}

const CHUNK = 100
const lines = ref<LineData[]>([])
const totalLines = ref(0)
const startIndex = ref(0)
const hasBefore = ref(false)
const hasAfter = ref(false)
const loadingBefore = ref(false)
const loadingAfter = ref(false)
const loading = ref(false)
const error = ref('')
const scrollEl = ref<HTMLElement | null>(null)
const activeUid = ref('')
const selectionAnchorUid = ref('')
const flashUid = ref('')
const searchInput = ref('')
const searchBy = ref<'text' | 'character'>('text')
const searchResult = ref<SearchResponse | null>(null)
const searching = ref(false)
const searchError = ref('')
const showSearchResults = ref(false)
const lastSearch = ref<RestoreSearch | null>(null)
const fontSize = ref(Math.min(28, Math.max(13, Number(localStorage.getItem('mujian:v3:fontSize')) || 17)))
const lineHeight = ref(Math.min(2.6, Math.max(1.2, Number(localStorage.getItem('mujian:v3:lineHeight')) || 1.85)))
const fontPanel = ref<'font' | 'line' | null>(null)
const rangeStartUid = ref('')
const rangeEndUid = ref('')
const detachedSelection = ref<{ lines: LineData[]; afterUid: string | null } | null>(null)
const boxSelecting = ref(false)
const boxRect = ref({ left: 0, top: 0, width: 0, height: 0 })
const readerMenu = ref<{ x: number; y: number; lineUid: string; hiddenBlock?: HiddenBlock } | null>(null)
const readerMenuEl = ref<HTMLElement | null>(null)
const readerMenuReady = ref(false)
const hiddenBlocks = ref<HiddenBlock[]>([])
const showHiddenContent = ref(false)
const hiddenBusy = ref(false)
const textDialog = ref<null | {
  loading: boolean; saving: boolean; error: string; lineUid: string; speakerLabel: string; gidx: number
  rawText: string; rawSpeaker: string; sourcePath: string; sourceLineStart: number; sourceLineEnd: number
  rawContext: Array<{ line_no: number; text: string }>
  draft: string; current: string; standardText: string; canRestore: boolean
}>(null)
const sceneModalOpen = ref(false)
const sceneSaving = ref(false)
const sceneStart = ref<LineData | null>(null)
const sceneEndUid = ref<string | null>(null)
const sceneRangeText = ref('')
const sceneForm = reactive({ name: '', tags: '', note: '', color: '#7c5bd3' })
const bookmarkOpen = ref(false)
const bookmarkSaving = ref(false)
const bookmarkTarget = ref<LineData | null>(null)
const bookmarkExisting = ref<{ id: string; note: string; tags: string[] } | null>(null)
const bookmarkForm = reactive({ note: '', tags: '' })
const sceneMarkers = ref<SceneMarker[]>([])
const colors = [...SCENE_COLOR_PRESETS]
const scenePalette = computed(() => [...colors, ...sceneCustomColors.value])
function onSceneColorInput(e: Event) { sceneForm.color = (e.target as HTMLInputElement).value }
function onSceneColorChange(e: Event) {
  const color = (e.target as HTMLInputElement).value
  sceneForm.color = color
  // 原生取色器拖动时会持续触发 input；只有关闭取色器、颜色真正应用时的 change 才保存色槽。
  addSceneCustomColor(color)
}

let stateReportTimer: number | undefined
let searchTimer: number | undefined
let flashTimer: number | undefined
let searchSeq = 0
let hiddenBlocksSeq = 0
let loadSeq = 0
let suppressScroll = false
let raf = 0
let boxStart: { x: number; y: number } | null = null
let boxPotential = false
let suppressNextClick = false
let suppressClickTimer: number | undefined
let marqueeSpeed = 0
let marqueeRaf = 0

const chapter = computed(() => props.chapter)
const initialRestoreState: ReadingSnapshot | null = props.restoreState
  && props.restoreState.game_id === props.game.id
  && props.restoreState.chapter_id === props.chapter?.id
  ? props.restoreState : null
let restoreConsumed = false
const activeIndex = computed(() => lines.value.findIndex((l) => l.line_uid === activeUid.value))
const activePosition = computed(() => (activeIndex.value >= 0 ? startIndex.value + activeIndex.value + 1 : 0))
const activeLine = computed<LineData | null>(() => lines.value.find((l) => l.line_uid === activeUid.value) || null)
const rangeLo = computed(() => {
  if (!rangeStartUid.value || !rangeEndUid.value) return -1
  const a = lines.value.findIndex((l) => l.line_uid === rangeStartUid.value)
  const b = lines.value.findIndex((l) => l.line_uid === rangeEndUid.value)
  return a < 0 || b < 0 ? -1 : Math.min(a, b)
})
const rangeHi = computed(() => {
  if (!rangeStartUid.value || !rangeEndUid.value) return -1
  const a = lines.value.findIndex((l) => l.line_uid === rangeStartUid.value)
  const b = lines.value.findIndex((l) => l.line_uid === rangeEndUid.value)
  return a < 0 || b < 0 ? -1 : Math.max(a, b)
})
const visibleSelection = computed<LineData[]>(() => (rangeLo.value >= 0 ? lines.value.slice(rangeLo.value, rangeHi.value + 1) : []))
const selectionLines = computed<LineData[]>(() => (visibleSelection.value.length ? visibleSelection.value : (detachedSelection.value?.lines || [])))
const hasRange = computed(() => selectionLines.value.length > 0)
const selectedCount = computed(() => selectionLines.value.length)
const selectedCharCount = computed(() => selectionLines.value.reduce((sum, l) => sum + Number(l.char_count || 0), 0))
const selectedSingleLine = computed<LineData | null>(() => (hasRange.value && selectionLines.value.length === 1 ? selectionLines.value[0] : null))
const selectedVisibleLines = computed(() => selectionLines.value.filter((line) => !line.hidden))
const selectedHiddenLines = computed(() => selectionLines.value.filter((line) => line.hidden))
const canViewCharacter = computed(() => !!selectedSingleLine.value && !selectedSingleLine.value.speaker?.is_special)
const hiddenCount = computed(() => hiddenBlocks.value.reduce((sum, block) => sum + Number(block.count || 0), 0))
const visibleTotal = computed(() => Math.max(0, totalLines.value - hiddenCount.value))
const selectionAfterUid = computed<string | null>(() => {
  if (rangeLo.value >= 0) return lines.value[rangeHi.value + 1]?.line_uid || null
  return detachedSelection.value?.afterUid ?? null
})
const tokens = computed(() => searchInput.value.trim().split(/\s+/).filter(Boolean))
const searchVisible = computed(() => tokens.value.length > 0 && showSearchResults.value)

type DisplayRow =
  | { kind: 'line'; line: LineData; index: number }
  | { kind: 'hidden'; block: HiddenBlock; key: string }

/** Collapse consecutive hidden lines into one placeholder, unless revealed. */
const displayRows = computed<DisplayRow[]>(() => {
  if (showHiddenContent.value) return lines.value.map((line, index) => ({ kind: 'line', line, index }))
  const out: DisplayRow[] = []
  let i = 0
  while (i < lines.value.length) {
    const line = lines.value[i]
    if (!line.hidden) {
      out.push({ kind: 'line', line, index: i })
      i += 1
      continue
    }
    let j = i + 1
    while (j < lines.value.length && lines.value[j].hidden) j += 1
    const first = lines.value[i]
    const last = lines.value[j - 1]
    const known = hiddenBlocks.value.find((block) => block.first_gidx <= first.gidx && block.last_gidx >= last.gidx)
    const block: HiddenBlock = known || {
      first_line_uid: first.line_uid, last_line_uid: last.line_uid,
      first_gidx: first.gidx, last_gidx: last.gidx,
      count: j - i, line_uids: lines.value.slice(i, j).map((item) => item.line_uid),
    }
    out.push({ kind: 'hidden', block, key: `hidden:${block.first_line_uid}` })
    i = j
  }
  return out
})
const markersByUid = computed<Record<string, SceneMarker[]>>(() => {
  const out: Record<string, SceneMarker[]> = {}
  if (!sceneMarkers.value.length) return out
  for (const line of lines.value) {
    const found = sceneMarkers.value.filter((m) => m.start_gidx <= line.gidx && m.end_gidx >= line.gidx)
    if (found.length) out[line.line_uid] = found
  }
  return out
})
function sceneLineStyle(line: LineData): Record<string, string> {
  const m = markersByUid.value[line.line_uid]?.[0]
  if (!m) return {}
  const isStart = line.gidx === m.start_gidx
  const isEnd = line.gidx === m.end_gidx
  return {
    background: m.color,
    borderTopLeftRadius: isStart ? '3px' : '0',
    borderTopRightRadius: isStart ? '3px' : '0',
    borderBottomLeftRadius: isEnd ? '3px' : '0',
    borderBottomRightRadius: isEnd ? '3px' : '0',
  }
}
function speakerColor(line: LineData): string {
  if (line.kind === 'narration' || line.kind === 'system') return line.speaker?.color || '#8b929a'
  return line.speaker?.color || 'var(--muted)'
}
const sceneActionTitle = computed(() => {
  if (hasRange.value) return `为选中的 ${selectedCount.value} 句新建场景`
  return '先选择台词（点击 / Shift+点击 / 拖动框选），再创建场景'
})

function spansFor(text: string, words: string[]): number[][] {
  const spans: number[][] = []
  for (const w of words) {
    if (!w) continue
    const low = text.toLowerCase()
    const needle = w.toLowerCase()
    let pos = 0
    while (pos < text.length) {
      const i = low.indexOf(needle, pos)
      if (i < 0) break
      spans.push([i, i + w.length])
      pos = i + Math.max(1, w.length)
    }
  }
  spans.sort((a, b) => a[0] - b[0] || a[1] - b[1])
  const merged: number[][] = []
  for (const s of spans) {
    if (merged.length && s[0] <= merged[merged.length - 1][1]) merged[merged.length - 1][1] = Math.max(merged[merged.length - 1][1], s[1])
    else merged.push([...s])
  }
  return merged
}

function toggleTheme() { applyV3Theme(appState.theme === 'light' ? 'dark' : 'light') }
function toggleFontPanel(panel: 'font' | 'line') { fontPanel.value = fontPanel.value === panel ? null : panel }
function onDocumentClick(e: MouseEvent) {
  const target = e.target as HTMLElement | null
  if (!target?.closest('.slider-popover, button[aria-label="字号"], button[aria-label="行距"]')) fontPanel.value = null
  if (!target || suppressNextClick || boxSelecting.value) return
  if (target.closest('.reader-context-menu, .reader-line, .modal-panel')) return
  if (target.closest('button, a, input, textarea, select, label, [role="button"], [contenteditable="true"]')) return
  // 点击对白正文的空白处（行与行下方 / 两侧）或工作台其他空白区域取消选区。
  cancelSelection()
}
watch([fontSize, lineHeight], () => {
  try {
    localStorage.setItem('mujian:v3:fontSize', String(fontSize.value))
    localStorage.setItem('mujian:v3:lineHeight', String(lineHeight.value))
  } catch {}
})

async function loadMarkers() {
  if (!props.chapter) { sceneMarkers.value = []; return }
  try {
    const res = await api.get<{ items: SceneMarker[] }>(`/api/games/${props.game.id}/chapters/${encodeURIComponent(props.chapter.id)}/scene-markers`)
    if (props.chapter) sceneMarkers.value = res.items
  } catch { sceneMarkers.value = [] }
}
async function refreshBookmarkFlags() {
  if (!props.chapter) return
  try {
    const res = await api.get<{ line_uids: string[] }>(`/api/games/${props.game.id}/chapters/${encodeURIComponent(props.chapter.id)}/bookmarked-lines`)
    const marked = new Set(res.line_uids)
    for (const line of lines.value) line.bookmarked = marked.has(line.line_uid)
  } catch { /* 保持当前横幅显示，下次窗口载入会再取 */ }
}

async function loadHiddenBlocks() {
  const chapter = props.chapter
  if (!chapter) { hiddenBlocks.value = []; return }
  const seq = ++hiddenBlocksSeq
  try {
    const res = await api.get<{ blocks: HiddenBlock[] }>(`/api/games/${props.game.id}/hidden-lines`, { chapter_id: chapter.id })
    if (seq !== hiddenBlocksSeq || !props.chapter || props.chapter.id !== chapter.id) return
    hiddenBlocks.value = Array.isArray(res.blocks) ? res.blocks : []
  } catch { /* 占位行仍按已加载隐藏行显示；跳转与全部显示保持可用 */ }
}

function toggleHiddenContent() {
  showHiddenContent.value = !showHiddenContent.value
  readerMenu.value = null
}

function openHiddenBlockMenu(e: MouseEvent, block: HiddenBlock) {
  readerMenuReady.value = false
  readerMenu.value = { x: e.clientX, y: e.clientY, lineUid: '', hiddenBlock: block }
  void nextTick(() => {
    if (!readerMenu.value?.hiddenBlock) return
    const pos = fitMenuPosition(readerMenuEl.value, e.clientX, e.clientY)
    readerMenu.value = { ...readerMenu.value, ...pos }
    readerMenuReady.value = true
  })
}

function unhideHiddenBlockFromMenu() {
  const block = readerMenu.value?.hiddenBlock
  if (block) void unhideHiddenBlock(block)
}

async function hideSelectedLines() {
  if (hiddenBusy.value || !props.chapter) return
  const targets = selectedVisibleLines.value
  if (!targets.length) return
  const uids = targets.map((line) => line.line_uid)
  readerMenu.value = null
  hiddenBusy.value = true
  try {
    await api.post('/api/hidden-lines', { game_id: props.game.id, line_uids: uids, hidden: true })
    const hiddenSet = new Set(uids)
    lines.value = lines.value.map((line) => hiddenSet.has(line.line_uid) ? { ...line, hidden: true } : line)
    showHiddenContent.value = false
    cancelSelection(false)
    await loadHiddenBlocks()
    scheduleReadingStateReport(0)
    emit('hidden-changed')
    v3Toast(`已隐藏 ${uids.length} 句台词`)
  } catch (e) { v3Toast(errorMessage(e), 'error') }
  finally { hiddenBusy.value = false }
}

async function unhideLines(uids: string[]) {
  if (hiddenBusy.value || !props.chapter || !uids.length) return
  readerMenu.value = null
  hiddenBusy.value = true
  try {
    await api.post('/api/hidden-lines', { game_id: props.game.id, line_uids: uids, hidden: false })
    const shown = new Set(uids)
    lines.value = lines.value.map((line) => shown.has(line.line_uid) ? { ...line, hidden: false } : line)
    await loadHiddenBlocks()
    emit('hidden-changed')
    v3Toast(`已显示 ${uids.length} 句台词`, 'info')
  } catch (e) { v3Toast(errorMessage(e), 'error') }
  finally { hiddenBusy.value = false }
}

async function unhideHiddenBlock(block: HiddenBlock) {
  await unhideLines(block.line_uids)
}

async function unhideSelectedLines() {
  await unhideLines(selectedHiddenLines.value.map((line) => line.line_uid))
}

async function showAllHiddenLines() {
  if (hiddenBusy.value || !props.chapter) return
  hiddenBusy.value = true
  readerMenu.value = null
  try {
    const res = await api.post<{ shown: number }>('/api/hidden-lines/show-all', { game_id: props.game.id })
    lines.value = lines.value.map((line) => line.hidden ? { ...line, hidden: false } : line)
    hiddenBlocks.value = []
    await nextTick()
    scheduleReadingStateReport(0)
    emit('hidden-changed')
    v3Toast(res.shown ? `已显示 ${res.shown} 句台词` : '没有需要显示的隐藏台词', 'info')
  } catch (e) { v3Toast(errorMessage(e), 'error') }
  finally { hiddenBusy.value = false }
}

function currentViewportGidx(): number {
  const el = scrollEl.value
  if (!el) return -1
  const top = el.getBoundingClientRect().top
  for (const node of Array.from(el.querySelectorAll<HTMLElement>('.reader-line, .hidden-lines-placeholder'))) {
    const rect = node.getBoundingClientRect()
    if (rect.bottom <= top + 1) continue
    const gidx = Number(node.dataset.gidx)
    if (Number.isFinite(gidx)) return gidx
  }
  return lines.value.length ? lines.value[lines.value.length - 1].gidx : -1
}

async function jumpToNextHidden() {
  if (hiddenBusy.value || !props.chapter) return
  const blocks = hiddenBlocks.value
  if (!blocks.length) { v3Toast('本章没有隐藏台词', 'info'); return }
  const current = currentViewportGidx()
  const target = blocks.find((block) => block.first_gidx > current) || blocks[0]
  hiddenBusy.value = true
  try {
    if (!lines.value.some((line) => line.line_uid === target.first_line_uid)) {
      await loadLines(target.first_line_uid)
      applyRestoredCursor(null)
      await nextTick()
    }
    let el: HTMLElement | null = null
    if (showHiddenContent.value) {
      el = document.getElementById(`ws-line-${target.first_line_uid}`)
    } else {
      const candidates = Array.from(scrollEl.value?.querySelectorAll<HTMLElement>('[data-hidden-first]') || [])
      el = candidates.find((node) => node.dataset.hiddenFirst === target.first_line_uid) || null
    }
    if (el) {
      suppressScroll = true
      el.scrollIntoView({ block: 'center', behavior: 'smooth' })
      window.setTimeout(() => { suppressScroll = false }, 520)
    }
    if (showHiddenContent.value) flash(target.first_line_uid)
  } catch (e) { v3Toast(errorMessage(e), 'error') }
  finally { hiddenBusy.value = false }
}

async function loadLines(target?: string, preserveSelection = false, forceTop = false) {
  if (!props.chapter) {
    lines.value = []; totalLines.value = 0; startIndex.value = 0; hasBefore.value = false; hasAfter.value = false; loading.value = false; hiddenBlocks.value = []; return
  }
  if (!preserveSelection) cancelSelection(false)
  const seq = ++loadSeq
  loading.value = true
  error.value = ''
  hasBefore.value = false; hasAfter.value = false; loadingBefore.value = false; loadingAfter.value = false
  try {
    const explicitTarget = !forceTop && !!(target || props.focusLineUid)
    const restore = !forceTop && !restoreConsumed ? initialRestoreState : null
    const restoreScrollUid = restore?.scroll_line_uid || ''
    const wanted = forceTop ? '' : (target || props.focusLineUid || restoreScrollUid || props.progressByChapter?.[props.chapter.id] || '')
    const params: Record<string, string | number> = { scene_id: props.chapter.id, before: 60, after: 120 }
    if (wanted) params.around_uid = wanted
    else params.limit = 120
    let res: LineWindowResponse
    try {
      res = await api.get<LineWindowResponse>(`/api/games/${props.game.id}/lines/window`, params)
    } catch (e) {
      // A reimported textpack may have different line UIDs. Ignore an old
      // progress anchor instead of blocking the whole chapter.
      if (wanted && !explicitTarget && e instanceof ApiError && e.status === 422 && e.message === '目标台词不在本章内') {
        const fallbackParams: Record<string, string | number> = { scene_id: props.chapter.id, before: 60, after: 120, limit: 120 }
        res = await api.get<LineWindowResponse>(`/api/games/${props.game.id}/lines/window`, fallbackParams)
        emit('stale-progress', { chapterId: props.chapter.id })
      } else {
        throw e
      }
    }
    if (seq !== loadSeq) return
    lines.value = res.items
    totalLines.value = res.total
    startIndex.value = res.start_index
    hasBefore.value = res.has_more_before
    hasAfter.value = res.has_more_after
    void loadHiddenBlocks()
    const found = lines.value.find((l) => l.line_uid === wanted)
    const targetLine = found || lines.value[0] || null
    if (!preserveSelection) {
      if (explicitTarget && targetLine) {
        activeUid.value = targetLine.line_uid
        selectionAnchorUid.value = targetLine.line_uid
        rangeStartUid.value = targetLine.line_uid
        rangeEndUid.value = targetLine.line_uid
        detachedSelection.value = null
      } else {
        // 首次进入 / 回到顶部：只恢复滚动位置，不自动把任何一句当作选区。
        activeUid.value = ''
        selectionAnchorUid.value = ''
        rangeStartUid.value = ''
        rangeEndUid.value = ''
        detachedSelection.value = null
      }
      if (restore) {
        restoreConsumed = true
        applyRestoredCursor(restore.cursor_line_uid)
      }
      await nextTick()
      if (targetLine) {
        window.setTimeout(() => {
          if (restore && !explicitTarget) {
            const restoreAnchor = restore.scroll_line_uid
              && lines.value.some((l) => l.line_uid === restore.scroll_line_uid) ? restore.scroll_line_uid : ''
            if (restoreAnchor) scrollToReadingAnchor(restoreAnchor, restore.scroll_line_ratio)
            else if (restore.scroll_top !== null && restore.scroll_top !== undefined && scrollEl.value) {
              suppressScroll = true
              scrollEl.value.scrollTop = restore.scroll_top
              window.setTimeout(() => { suppressScroll = false }, 180)
            } else if (wanted) scrollToReadingAnchor(targetLine.line_uid)
            else scrollToUid(targetLine.line_uid, false)
          // 进度保存的是固定阅读锚点（视口顶部+135px）下的台词；恢复时应放回同一位置。
          } else if (wanted && !explicitTarget) scrollToReadingAnchor(targetLine.line_uid)
          else scrollToUid(targetLine.line_uid, false)
        }, 60)
      }
      scheduleReadingStateReport(220)
    }
  } catch (e) { if (seq === loadSeq) error.value = errorMessage(e) }
  finally { if (seq === loadSeq) loading.value = false }
}

function hiddenAnchorElement(uid: string): HTMLElement | null {
  const line = lines.value.find((item) => item.line_uid === uid)
  if (!line?.hidden || showHiddenContent.value) return null
  const el = scrollEl.value
  if (!el) return null
  return Array.from(el.querySelectorAll<HTMLElement>('.hidden-lines-placeholder')).find((node) => {
    const first = Number(node.dataset.gidx)
    const last = Number(node.dataset.hiddenGidxEnd)
    return Number.isFinite(first) && Number.isFinite(last) && line.gidx >= first && line.gidx <= last
  }) || null
}

async function loadAfter() {
  if (!props.chapter || loadingAfter.value || loading.value || !hasAfter.value) return
  const seq = loadSeq
  loadingAfter.value = true
  try {
    const res = await api.get<LineWindowResponse>(`/api/games/${props.game.id}/lines/window`, {
      scene_id: props.chapter.id, offset: startIndex.value + lines.value.length, limit: CHUNK,
    })
    if (seq !== loadSeq) return
    const seen = new Set(lines.value.map((l) => l.line_uid))
    lines.value = [...lines.value, ...res.items.filter((l) => !seen.has(l.line_uid))]
    totalLines.value = res.total
    hasAfter.value = res.has_more_after
  } catch { /* 边缘加载失败时保持已加载正文，不打断阅读 */ }
  finally { loadingAfter.value = false }
}

async function loadBefore() {
  if (!props.chapter || loadingBefore.value || loading.value || !hasBefore.value) return
  const seq = loadSeq
  loadingBefore.value = true
  const el = scrollEl.value
  const oldHeight = el?.scrollHeight || 0
  const oldTop = el?.scrollTop || 0
  // 以前补载时用 scrollHeight 差值恢复滚动位置；字体换行 / 延迟排版时会漂移。
  // 直接以当前选中句（或最上方可见句）的屏幕位置为锚点，补载后把它放回原位。
  const anchorUid = activeUid.value || lines.value[0]?.line_uid || ''
  const anchorBefore = anchorUid ? document.getElementById(`ws-line-${anchorUid}`) : null
  const anchorTopBefore = anchorBefore ? anchorBefore.getBoundingClientRect().top : null
  try {
    const offset = Math.max(0, startIndex.value - CHUNK)
    const res = await api.get<LineWindowResponse>(`/api/games/${props.game.id}/lines/window`, {
      scene_id: props.chapter.id, offset, limit: startIndex.value - offset,
    })
    if (seq !== loadSeq) return
    const seen = new Set(lines.value.map((l) => l.line_uid))
    lines.value = [...res.items.filter((l) => !seen.has(l.line_uid)), ...lines.value]
    startIndex.value = res.start_index
    totalLines.value = res.total
    hasBefore.value = res.has_more_before
    await nextTick()
    if (seq === loadSeq && scrollEl.value) {
      const anchorAfter = anchorUid ? document.getElementById(`ws-line-${anchorUid}`) : null
      if (anchorTopBefore !== null && anchorAfter) {
        scrollEl.value.scrollTop += anchorAfter.getBoundingClientRect().top - anchorTopBefore
      } else {
        scrollEl.value.scrollTop = oldTop + (scrollEl.value.scrollHeight - oldHeight)
      }
    }
  } catch { /* ignore */ }
  finally { loadingBefore.value = false }
}

function scrollToUid(uid: string, smooth = true) {
  if (!uid) return
  suppressScroll = true
  nextTick(() => {
    const el = document.getElementById(`ws-line-${uid}`) || hiddenAnchorElement(uid)
    el?.scrollIntoView({ block: 'center', behavior: smooth ? 'smooth' : 'auto' })
    window.setTimeout(() => { suppressScroll = false }, smooth ? 520 : 180)
  })
}
function scrollToReadingAnchor(uid: string, ratio = 0.5) {
  if (!uid) return
  suppressScroll = true
  nextTick(() => {
    const el = scrollEl.value
    const row = document.getElementById(`ws-line-${uid}`) || hiddenAnchorElement(uid)
    if (el && row) {
      const box = el.getBoundingClientRect()
      const line = row.getBoundingClientRect()
      const anchorY = box.top + Math.min(135, box.height / 2)
      el.scrollTop += line.top + line.height * ratio - anchorY
    }
    window.setTimeout(() => { suppressScroll = false }, 180)
  })
}
function flash(uid: string) {
  flashUid.value = uid
  if (flashTimer) window.clearTimeout(flashTimer)
  flashTimer = window.setTimeout(() => { if (flashUid.value === uid) flashUid.value = '' }, 1600)
}
function applyRestoredCursor(uid: string | null | undefined) {
  activeUid.value = uid || ''
  selectionAnchorUid.value = uid || ''
  rangeStartUid.value = uid || ''
  rangeEndUid.value = uid || ''
  detachedSelection.value = null
}
function measureReadingState(): ReadingSnapshot | null {
  if (!props.chapter) return null
  const el = scrollEl.value
  let scrollTop: number | null = null
  let anchorUid: string | null = null
  let ratio = 0.5
  if (el) {
    scrollTop = Math.round(el.scrollTop * 10) / 10
    const box = el.getBoundingClientRect()
    const anchorY = box.top + Math.min(135, box.height / 2)
    const target = document.elementFromPoint(box.left + Math.min(110, box.width / 2), anchorY)
    let row = target?.closest?.('[data-line-uid]') as HTMLElement | null
    if (row && !el.contains(row)) row = null
    if (!row) {
      const rows = Array.from(el.querySelectorAll<HTMLElement>('.reader-line'))
      row = rows.find((r) => r.getBoundingClientRect().bottom > anchorY) || rows[rows.length - 1] || null
    }
    if (row) {
      anchorUid = row.getAttribute('data-line-uid')
      const rect = row.getBoundingClientRect()
      if (rect.height > 0) ratio = (anchorY - rect.top) / rect.height
    }
  }
  return {
    game_id: props.game.id,
    chapter_id: props.chapter.id,
    scroll_line_uid: anchorUid,
    scroll_line_ratio: Math.round(ratio * 10000) / 10000,
    scroll_top: scrollTop,
    cursor_line_uid: activeUid.value || null,
  }
}
function emitCurrentReadingState(): void {
  if (!props.chapter) return
  const state = measureReadingState()
  if (!state) return
  emit('reading-state-changed', state)
  if (state.scroll_line_uid) emit('progress-changed', { sceneId: state.chapter_id!, lineUid: state.scroll_line_uid })
}
function scheduleReadingStateReport(delay = 420): void {
  if (!props.chapter) return
  if (stateReportTimer) window.clearTimeout(stateReportTimer)
  stateReportTimer = window.setTimeout(() => {
    stateReportTimer = undefined
    emitCurrentReadingState()
  }, delay)
}

function onScroll() {
  if (raf) return
  raf = requestAnimationFrame(() => {
    raf = 0
    if (!props.chapter || searchVisible.value) return
    const el = scrollEl.value
    if (!el) return
    if (el.scrollTop < 240 && hasBefore.value && !loadingBefore.value) void loadBefore()
    else if (el.scrollTop + el.clientHeight > el.scrollHeight - 420 && hasAfter.value && !loadingAfter.value) void loadAfter()
    if (suppressScroll || boxSelecting.value) return
    // 滚动只更新时间轴位置（行内比例也变化）；选中的台词光标 activeUid 绝不随滚动移动。
    scheduleReadingStateReport(420)
  })
}

function selectLine(line: LineData, e: MouseEvent) {
  if (suppressNextClick) {
    suppressNextClick = false
    if (suppressClickTimer) window.clearTimeout(suppressClickTimer)
    return
  }
  if (boxSelecting.value) return
  readerMenu.value = null
  if (e.shiftKey && selectionAnchorUid.value && lines.value.some((l) => l.line_uid === selectionAnchorUid.value)) {
    const anchor = lines.value.find((l) => l.line_uid === selectionAnchorUid.value)!
    if (anchor.line_uid === line.line_uid) return
    detachedSelection.value = null
    rangeStartUid.value = anchor.line_uid
    rangeEndUid.value = line.line_uid
    activeUid.value = anchor.line_uid
    fontPanel.value = null
    scheduleReadingStateReport(0)
    return
  }
  activeUid.value = line.line_uid
  selectionAnchorUid.value = line.line_uid
  rangeStartUid.value = line.line_uid
  rangeEndUid.value = line.line_uid
  detachedSelection.value = null
  fontPanel.value = null
  scheduleReadingStateReport(0)
}

function cancelRange() { rangeStartUid.value = ''; rangeEndUid.value = '' }
function cancelSelection(report = true) {
  rangeStartUid.value = ''; rangeEndUid.value = ''; detachedSelection.value = null
  selectionAnchorUid.value = ''; activeUid.value = ''; readerMenu.value = null
  if (report) scheduleReadingStateReport(0)
}

function setBoxRect(x: number, y: number) {
  if (!boxStart) return
  boxRect.value = {
    left: Math.min(boxStart.x, x), top: Math.min(boxStart.y, y),
    width: Math.abs(x - boxStart.x), height: Math.abs(y - boxStart.y),
  }
}

function applyBoxSelection() {
  const el = scrollEl.value
  if (!el) return
  const { left, top, width, height } = boxRect.value
  const right = left + width, bottom = top + height
  let first = -1, last = -1
  for (const node of Array.from(el.querySelectorAll('.reader-line'))) {
    const r = node.getBoundingClientRect()
    if (r.right < left || r.left > right || r.bottom < top || r.top > bottom) continue
    const uid = node.getAttribute('data-line-uid')
    const i = lines.value.findIndex((l) => l.line_uid === uid)
    if (i < 0) continue
    if (first < 0 || i < first) first = i
    if (i > last) last = i
  }
  if (first >= 0 && last >= 0) {
    rangeStartUid.value = lines.value[first].line_uid
    rangeEndUid.value = lines.value[last].line_uid
    activeUid.value = rangeStartUid.value
    selectionAnchorUid.value = rangeStartUid.value
    detachedSelection.value = null
  } else {
    rangeStartUid.value = ''; rangeEndUid.value = ''; activeUid.value = ''; selectionAnchorUid.value = ''
  }
}

function tickMarquee() {
  if (!boxSelecting.value) return
  const el = scrollEl.value
  if (el && marqueeSpeed) {
    el.scrollTop += marqueeSpeed
    applyBoxSelection()
    onScroll()
  }
  marqueeRaf = requestAnimationFrame(tickMarquee)
}

function onBoxMove(e: MouseEvent) {
  if (!boxPotential || !boxStart) return
  if (!boxSelecting.value) {
    if (Math.hypot(e.clientX - boxStart.x, e.clientY - boxStart.y) < 5) return
    boxSelecting.value = true
    readerMenu.value = null
    detachedSelection.value = null
    rangeStartUid.value = ''; rangeEndUid.value = ''; activeUid.value = ''; selectionAnchorUid.value = ''
    marqueeRaf = requestAnimationFrame(tickMarquee)
  }
  setBoxRect(e.clientX, e.clientY)
  applyBoxSelection()
  const el = scrollEl.value
  if (el) {
    const r = el.getBoundingClientRect()
    marqueeSpeed = e.clientY < r.top + 58 ? -Math.min(34, 8 + (r.top + 58 - e.clientY) / 2)
      : e.clientY > r.bottom - 58 ? Math.min(34, 8 + (e.clientY - (r.bottom - 58)) / 2) : 0
  }
}

function onBoxUp() {
  window.removeEventListener('mousemove', onBoxMove)
  window.removeEventListener('mouseup', onBoxUp)
  boxPotential = false
  marqueeSpeed = 0
  if (marqueeRaf) { cancelAnimationFrame(marqueeRaf); marqueeRaf = 0 }
  if (boxSelecting.value) {
    applyBoxSelection()
    boxSelecting.value = false
    suppressNextClick = true
    if (suppressClickTimer) window.clearTimeout(suppressClickTimer)
    suppressClickTimer = window.setTimeout(() => { suppressNextClick = false }, 100)
  }
  boxStart = null
  scheduleReadingStateReport(0)
}

function startBoxPotential(e: MouseEvent) {
  if (e.button !== 0 || !props.chapter || searchVisible.value || loading.value) return
  const el = scrollEl.value
  if (!el) return
  const target = e.target as HTMLElement | null
  if (target?.closest('button, a, input, textarea, select, .reader-context-menu')) return
  const r = el.getBoundingClientRect()
  if (e.clientX > r.right - 14) return // 滚动条区域让浏览器处理
  boxStart = { x: e.clientX, y: e.clientY }
  boxPotential = true
  window.addEventListener('mousemove', onBoxMove)
  window.addEventListener('mouseup', onBoxUp)
}

async function ensureSelectionBoundary() {
  if (rangeLo.value >= 0 && rangeHi.value === lines.value.length - 1 && hasAfter.value) await loadAfter()
}

function suggestSceneName(names: string[]): string {
  if (!names.includes('场景')) return '场景'
  let n = 1
  while (names.includes(`场景${String(n).padStart(2, '0')}`)) n++
  return `场景${String(n).padStart(2, '0')}`
}
async function openSceneModal(startLine: LineData, endUid: string | null, preview: string) {
  sceneStart.value = startLine
  sceneEndUid.value = endUid
  sceneRangeText.value = preview
  sceneForm.name = ''
  sceneForm.tags = ''
  sceneForm.note = ''
  sceneForm.color = colors[(lines.value.findIndex((x) => x.line_uid === startLine.line_uid) + 1) % colors.length]
  sceneModalOpen.value = true
  try {
    const res = await api.get<{ items: CustomScene[] }>('/api/custom-scenes', { game_id: props.game.id })
    if (sceneModalOpen.value && !sceneForm.name.trim()) sceneForm.name = suggestSceneName(res.items.map((sc) => sc.name))
  } catch {
    if (sceneModalOpen.value && !sceneForm.name.trim()) sceneForm.name = suggestSceneName([...new Set(sceneMarkers.value.map((m) => m.name))])
  }
}

async function handleSceneAction() {
  if (!chapter.value) return
  if (!hasRange.value) return
  await ensureSelectionBoundary()
  const selected = selectionLines.value
  const start = selected[0]
  if (!start) return
  const endUid = selectionAfterUid.value
  await openSceneModal(start, endUid, `${start.speaker_label}「${start.text.slice(0, 28)}${start.text.length > 28 ? '…' : ''}」${selected.length > 1 ? ` 等 ${selected.length} 句` : ''}`)
}

async function openBookmarkDialog(lineArg?: LineData) {
  const line = lineArg || selectedSingleLine.value
  if (!line) return
  bookmarkTarget.value = line
  bookmarkExisting.value = null
  bookmarkForm.note = ''; bookmarkForm.tags = ''
  bookmarkOpen.value = true
  try {
    const res = await api.get<{ bookmark: { id: string; note: string; tags: string[] } | null }>(`/api/lines/${line.line_uid}`)
    if (bookmarkTarget.value?.line_uid === line.line_uid && res.bookmark) {
      bookmarkExisting.value = res.bookmark
      bookmarkForm.note = res.bookmark.note || ''
      bookmarkForm.tags = (res.bookmark.tags || []).join(' ')
    }
  } catch { /* 没有收藏或读取失败时仍可新建 */ }
}
async function submitBookmark() {
  const line = bookmarkTarget.value
  if (!line || bookmarkSaving.value) return
  bookmarkSaving.value = true
  try {
    const payload = {
      note: bookmarkForm.note.trim(),
      tags: bookmarkForm.tags.split(/[\s,，、]+/).map((s) => s.replace(/^#/, '').trim()).filter(Boolean).slice(0, 20),
    }
    if (bookmarkExisting.value) {
      await api.patch(`/api/bookmarks/${bookmarkExisting.value.id}`, payload)
      v3Toast('已保存')
    } else {
      await api.post('/api/bookmarks', { line_uid: line.line_uid, ...payload })
      v3Toast('已收藏')
    }
    line.bookmarked = true
    bookmarkOpen.value = false
    emit('bookmark-created')
  } catch (e) { v3Toast(errorMessage(e), 'error') }
  finally { bookmarkSaving.value = false }
}
async function removeBookmarkFromDialog() {
  if (!bookmarkExisting.value || bookmarkSaving.value) return
  bookmarkSaving.value = true
  try {
    await api.delete(`/api/bookmarks/${bookmarkExisting.value.id}`)
    if (bookmarkTarget.value) bookmarkTarget.value.bookmarked = false
    bookmarkOpen.value = false
    bookmarkExisting.value = null
    emit('bookmark-created')
    v3Toast('已取消收藏', 'info')
  } catch (e) { v3Toast(errorMessage(e), 'error') }
  finally { bookmarkSaving.value = false }
}

function dialogueCopyLabel(line: LineData): string {
  if (line.kind === 'narration') return '旁白'
  if (line.kind === 'system' || line.kind === 'choice') return line.speaker_label || '系统'
  return line.speaker_label || line.speaker?.name || ''
}
async function copyText(text: string) {
  try { await navigator.clipboard.writeText(text); return true }
  catch {
    try {
      const ta = document.createElement('textarea')
      ta.value = text; ta.style.position = 'fixed'; ta.style.opacity = '0'
      document.body.appendChild(ta); ta.select(); const ok = document.execCommand('copy'); ta.remove(); return ok
    } catch { return false }
  }
}
async function copySelectedDialogue() {
  const selected = selectionLines.value
  if (!selected.length) return
  const text = selected.map((l) => `${dialogueCopyLabel(l)}：${l.text}`).join('\n')
  readerMenu.value = null
  const ok = await copyText(text)
      if (ok) v3Toast(`已复制 ${selected.length} 句`)
      else v3Toast('复制失败', 'error')
}
function bookmarkSelectedLine() {
  const line = selectedSingleLine.value
  readerMenu.value = null
  if (line) void openBookmarkDialog(line)
}
async function createSceneFromMenu() {
  readerMenu.value = null
  await handleSceneAction()
}
function applyUpdatedLine(uid: string, updated: LineData) {
  const i = lines.value.findIndex((l) => l.line_uid === uid)
  if (i >= 0) lines.value[i] = { ...lines.value[i], ...updated }
}
async function openTextDialog(uid: string) {
  readerMenu.value = null
  fontPanel.value = null
  textDialog.value = {
    loading: true, saving: false, error: '', lineUid: uid, speakerLabel: '', gidx: 0,
    rawText: '', rawSpeaker: '', sourcePath: '', sourceLineStart: 0, sourceLineEnd: 0,
    rawContext: [],
    draft: '', current: '', standardText: '', canRestore: false,
  }
  try {
    const res = await api.get<{ line: LineData; standard_text: string; can_restore: boolean }>(`/api/lines/${encodeURIComponent(uid)}`)
    if (!textDialog.value || textDialog.value.lineUid !== uid) return
    const line = res.line
    const d = textDialog.value
    d.loading = false; d.speakerLabel = line.speaker_label; d.gidx = line.gidx
    d.rawText = line.raw_text || ''; d.rawSpeaker = line.raw_speaker || ''
    d.sourcePath = line.source_path || ''; d.sourceLineStart = line.source_line_start || 0; d.sourceLineEnd = line.source_line_end || 0
    d.rawContext = line.raw_context || []
    d.draft = line.text; d.current = line.text; d.standardText = res.standard_text || line.text
    d.canRestore = !!res.can_restore
  } catch (e) { textDialog.value = null; v3Toast(errorMessage(e), 'error') }
}
function openSelectedTextDialog() {
  if (selectedSingleLine.value) void openTextDialog(selectedSingleLine.value.line_uid)
}
function viewSelectedCharacter() {
  const line = selectedSingleLine.value
  if (!line || !canViewCharacter.value) return
  readerMenu.value = null
  emit('view-character', { gameId: props.game.id, characterId: line.speaker_id })
}
function viewCharacterFromMenu() {
  readerMenu.value = null
  viewSelectedCharacter()
}
function closeTextDialog() { if (!textDialog.value?.saving) textDialog.value = null }
async function saveLineText() {
  const d = textDialog.value
  if (!d || d.loading || d.saving) return
      if (!d.draft.trim()) { d.error = '内容不能为空。'; return }
  d.saving = true; d.error = ''
  try {
    const res = await api.patch<{ line: LineData; text: string; standard_text: string; can_restore: boolean }>(
      `/api/lines/${encodeURIComponent(d.lineUid)}/text`, { text: d.draft },
    )
    applyUpdatedLine(d.lineUid, res.line)
    d.draft = res.line.text; d.current = res.line.text
    d.standardText = res.standard_text || d.standardText; d.canRestore = !!res.can_restore
    emit('text-updated')
      v3Toast('已保存')
  } catch (e) { d.error = errorMessage(e) }
  finally { d.saving = false }
}
async function restoreLineText() {
  const d = textDialog.value
  if (!d || d.loading || d.saving || !d.canRestore) return
  d.saving = true; d.error = ''
  try {
    const res = await api.post<{ line: LineData; text: string; standard_text: string; can_restore: boolean }>(
      `/api/lines/${encodeURIComponent(d.lineUid)}/text/restore`,
    )
    applyUpdatedLine(d.lineUid, res.line)
    d.draft = res.line.text; d.current = res.line.text
    d.standardText = res.standard_text || res.line.text; d.canRestore = !!res.can_restore
    emit('text-updated')
      v3Toast('已恢复原文', 'info')
  } catch (e) { d.error = errorMessage(e) }
  finally { d.saving = false }
}
function onReaderContextMenu(e: MouseEvent) {
  const target = e.target as HTMLElement | null
  if (!target?.closest('.reader-scroll')) return
  e.preventDefault()
  fontPanel.value = null
  const row = target.closest('[data-line-uid]') as HTMLElement | null
  const uid = row?.dataset.lineUid || ''
  const idx = uid ? lines.value.findIndex((l) => l.line_uid === uid) : -1
  if (idx >= 0) {
    if (!(rangeLo.value >= 0 && idx >= rangeLo.value && idx <= rangeHi.value)) {
      detachedSelection.value = null
      activeUid.value = uid; selectionAnchorUid.value = uid
      rangeStartUid.value = uid; rangeEndUid.value = uid
    }
    readerMenuReady.value = false
    readerMenu.value = { x: e.clientX, y: e.clientY, lineUid: uid }
    void nextTick(() => {
      if (!readerMenu.value || readerMenu.value.lineUid !== uid) return
      const pos = fitMenuPosition(readerMenuEl.value, e.clientX, e.clientY)
      readerMenu.value = { ...readerMenu.value, ...pos }
      readerMenuReady.value = true
    })
  } else {
    cancelSelection()
  }
}
function onDocumentContextMenu(e: MouseEvent) {
  const target = e.target as HTMLElement | null
  if (target?.closest('.reader-scroll, .reader-context-menu')) return
  if (hasRange.value || readerMenu.value) cancelSelection()
}

async function submitScene() {
  if (!sceneStart.value || sceneSaving.value) return
  const name = sceneForm.name.trim()
      if (!name) { v3Toast('请输入场景名称。', 'info'); return }
      if (!/^#[0-9a-fA-F]{6}$/.test(sceneForm.color)) { v3Toast('请输入有效颜色。', 'error'); return }
  sceneSaving.value = true
  try {
    await api.post<CustomScene>('/api/custom-scenes', {
      game_id: props.game.id, name, note: sceneForm.note.trim(),
      tags: sceneForm.tags.split(/[\s,，、]+/).map((s) => s.replace(/^#/, '').trim()).filter(Boolean).slice(0, 20),
      color: sceneForm.color, start_line_uid: sceneStart.value.line_uid,
      end_line_uid: sceneEndUid.value, end_scope: 'scene',
    })
    sceneModalOpen.value = false
    cancelSelection()
    emit('scene-created')
    await loadMarkers()
      v3Toast('场景已创建')
  } catch (e) { v3Toast(errorMessage(e), 'error') }
  finally { sceneSaving.value = false }
}

async function jumpToUid(uid: string) {
  if (!uid) return
  if (!lines.value.some((l) => l.line_uid === uid)) await loadLines(uid)
  const target = lines.value.find((line) => line.line_uid === uid)
  if (target?.hidden && !showHiddenContent.value) {
    showHiddenContent.value = true
    await nextTick()
  }
  activeUid.value = uid
  selectionAnchorUid.value = uid
  rangeStartUid.value = uid
  rangeEndUid.value = uid
  detachedSelection.value = null
  fontPanel.value = null
  flash(uid)
  // 定位跳转直接落到目标句（长距离平滑滚动既慢又可能被误认为没跳）。
  scrollToUid(uid, false)
  scheduleReadingStateReport(120)
}

async function goToChapterTop() {
  if (!props.chapter) return
  if (hasRange.value) {
    await ensureSelectionBoundary()
    const selected = selectionLines.value
    if (selected.length) detachedSelection.value = { lines: selected, afterUid: selectionAfterUid.value }
  }
  // 保留选区与字符统计，只换回章节顶部窗口；不要把选区清掉。
  await loadLines(undefined, true, true)
  if (scrollEl.value) scrollEl.value.scrollTop = 0
  readerMenu.value = null
  scheduleReadingStateReport(120)
}

async function goToChapterEnd() {
  if (!props.chapter) return
  if (hasRange.value) {
    await ensureSelectionBoundary()
    const selected = selectionLines.value
    if (selected.length) detachedSelection.value = { lines: selected, afterUid: selectionAfterUid.value }
  }
  const targetUid = props.chapter.last_line_uid || undefined
  await loadLines(targetUid, true)
  await nextTick()
  const lastUid = targetUid || lines.value[lines.value.length - 1]?.line_uid
  if (lastUid) { scrollToUid(lastUid, false); scheduleReadingStateReport(120) }
  else if (scrollEl.value) scrollEl.value.scrollTop = scrollEl.value.scrollHeight
  readerMenu.value = null
}

async function runSearch() {
  const q = searchInput.value.trim()
  if (!q) { searchResult.value = null; searchError.value = ''; searching.value = false; return }
  const seq = ++searchSeq
  searching.value = true; searchError.value = ''
  try {
    const res = await api.get<SearchResponse>('/api/reader/search', {
      game_id: props.game.id, q, search_by: searchBy.value,
      scene_id: props.chapter ? props.chapter.id : undefined,
    })
    if (seq !== searchSeq) return
    searchResult.value = res
  } catch (e) {
    if (seq === searchSeq) { searchError.value = errorMessage(e); searchResult.value = null }
  } finally { if (seq === searchSeq) searching.value = false }
}

function scheduleSearch() {
  showSearchResults.value = true
  if (!searchInput.value.trim()) { searchResult.value = null; searchError.value = ''; searching.value = false; return }
  if (searchTimer) window.clearTimeout(searchTimer)
  searching.value = true
  searchTimer = window.setTimeout(runSearch, 160)
}
function setSearchBy(by: 'text' | 'character') {
  if (searchBy.value === by) return
  searchBy.value = by
  if (searchInput.value.trim()) { showSearchResults.value = true; void runSearch() }
}
function clearSearch() {
  searchInput.value = ''
  searchResult.value = null; searchError.value = ''; searching.value = false; showSearchResults.value = false
  if (searchTimer) window.clearTimeout(searchTimer)
}
function clickResult(line: LineData) {
  showSearchResults.value = false
  lastSearch.value = { q: searchInput.value.trim(), searchBy: searchBy.value }
  if (props.chapter && line.scene_id === props.chapter.id) void jumpToUid(line.line_uid)
  else emit('open-line', { sceneId: line.scene_id, lineUid: line.line_uid, restoreSearch: lastSearch.value })
}
function restoreSearch() {
  if (!lastSearch.value) return
  searchInput.value = lastSearch.value.q
  searchBy.value = lastSearch.value.searchBy
  showSearchResults.value = true
  void runSearch()
}
function selectChapter(chapterId: string) { emit('select-chapter', chapterId) }
function progressOf(chapterId: string): boolean { return !!props.progressByChapter?.[chapterId] }

function nextVisibleIndex(from: number, step: 1 | -1): number {
  for (let i = from; i >= 0 && i < lines.value.length; i += step) {
    if (showHiddenContent.value || !lines.value[i].hidden) return i
  }
  return -1
}

async function onKey(e: KeyboardEvent) {
  if (!props.chapter || searchVisible.value || sceneModalOpen.value || bookmarkOpen.value || textDialog.value) return
  const tag = (e.target as HTMLElement)?.tagName
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return
  if ((e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey) {
    const key = e.key.toLowerCase()
    if (key === 'v' && hasRange.value) { e.preventDefault(); void copySelectedDialogue(); return }
    if (key === 'e' && hasRange.value) { e.preventDefault(); void handleSceneAction(); return }
  }
  if (e.key === 'Escape') { cancelSelection(); fontPanel.value = null; return }
  if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
    // 方向键只滚动正文；不要调用 jumpToUid()，否则会连带移动 activeUid/选区光标。
    const el = scrollEl.value
    if (!el) return
    e.preventDefault()
    const step = Math.max(48, Math.round(el.clientHeight * 0.08))
    el.scrollTop += e.key === 'ArrowDown' ? step : -step
    return
  }
  if (e.key === ']') {
    const start = activeIndex.value < 0 ? 0 : activeIndex.value + 1
    let idx = nextVisibleIndex(start, 1)
    if (idx < 0 && hasAfter.value) {
      e.preventDefault()
      await loadAfter()
      idx = nextVisibleIndex(start, 1)
    }
    if (idx >= 0) { e.preventDefault(); await jumpToUid(lines.value[idx].line_uid) }
  } else if (e.key === '[') {
    const idx = nextVisibleIndex(activeIndex.value - 1, -1)
    if (idx >= 0) { e.preventDefault(); await jumpToUid(lines.value[idx].line_uid) }
  }
}

watch(searchInput, scheduleSearch)
watch(() => props.focusNonce, () => {
  if (props.chapter && props.focusLineUid) {
    lastSearch.value = props.restoreSearch ? { ...props.restoreSearch } : null
    void jumpToUid(props.focusLineUid)
  }
})
watch(() => props.markersNonce, () => { if (props.chapter) { void loadMarkers(); void refreshBookmarkFlags() } })

onMounted(() => {
  window.addEventListener('keydown', onKey)
  document.addEventListener('click', onDocumentClick)
  document.addEventListener('contextmenu', onDocumentContextMenu, true)
  if (props.restoreSearch) lastSearch.value = { ...props.restoreSearch }
  void loadLines()
  void loadMarkers()
})
defineExpose({ measureReadingState })
onBeforeUnmount(() => {
  loadSeq++
  hiddenBlocksSeq++
  window.removeEventListener('keydown', onKey)
  document.removeEventListener('click', onDocumentClick)
  document.removeEventListener('contextmenu', onDocumentContextMenu, true)
  window.removeEventListener('mousemove', onBoxMove)
  window.removeEventListener('mouseup', onBoxUp)
  if (marqueeRaf) cancelAnimationFrame(marqueeRaf)
  if (suppressClickTimer) window.clearTimeout(suppressClickTimer)
  if (stateReportTimer) {
    window.clearTimeout(stateReportTimer)
    stateReportTimer = undefined
    emitCurrentReadingState()
  }
  if (searchTimer) window.clearTimeout(searchTimer)
  if (flashTimer) window.clearTimeout(flashTimer)
  if (raf) cancelAnimationFrame(raf)
})
</script>

<template>
  <div class="reader-pane" :style="{ '--line-font-size': `${fontSize}px`, '--line-height': String(lineHeight) }">
    <header class="core-toolbar">
      <button v-if="showRestoreLeft" type="button" class="icon-btn reader-restore-btn" title="显示左侧栏" aria-label="显示左侧栏" @click="emit('restore-left')"><PanelLeftOpen :size="16" /></button>
      <span v-if="showRestoreLeft" class="toolbar-divider" />
      <template v-if="chapter">
        <button
          type="button" class="icon-btn"
          :title="sceneActionTitle" :aria-label="sceneActionTitle" :disabled="!hasRange"
          @click="handleSceneAction"
        ><Flag :size="17" /></button>
        <button type="button" class="icon-btn" :class="{ 'is-active': fontPanel === 'font' }" :title="`字号：${fontSize}px（点击打开滑条）`" aria-label="字号" @click="toggleFontPanel('font')"><Type :size="17" /></button>
        <button type="button" class="icon-btn" :class="{ 'is-active': fontPanel === 'line' }" :title="`行距：${lineHeight.toFixed(2)}（点击打开滑条）`" aria-label="行距" @click="toggleFontPanel('line')"><AlignJustify :size="17" /></button>
        <button type="button" class="icon-btn" :title="appState.theme === 'light' ? '切换夜间模式' : '切换浅色模式'" aria-label="夜间模式" @click="toggleTheme">
          <Moon v-if="appState.theme === 'light'" :size="17" /><Sun v-else :size="17" />
        </button>
        <button type="button" class="icon-btn" title="收藏" aria-label="收藏当前台词" :disabled="!selectedSingleLine" @click="openBookmarkDialog()"><BookmarkPlus :size="16" /></button>
        <button type="button" class="icon-btn" title="查看原句" aria-label="查看原句" :disabled="!selectedSingleLine" @click="openSelectedTextDialog"><BookOpen :size="17" /></button>
        <button type="button" class="icon-btn" title="查看角色" aria-label="查看角色" :disabled="!canViewCharacter" @click="viewSelectedCharacter"><UserRound :size="17" /></button>
        <button type="button" class="icon-btn" title="回到章节顶部" aria-label="回到章节顶部" @click="goToChapterTop"><ArrowUpToLine :size="17" /></button>
        <button type="button" class="icon-btn" title="前往章节末尾" aria-label="前往章节末尾" @click="goToChapterEnd"><ArrowDownToLine :size="17" /></button>
        <button type="button" class="icon-btn" :class="{ 'is-active': showHiddenContent }" :title="showHiddenContent ? '隐藏/显示：折叠隐藏台词' : '隐藏/显示：显示已隐藏台词'" aria-label="隐藏/显示" :disabled="hiddenBusy || !hiddenBlocks.length" @click="toggleHiddenContent"><Eye v-if="showHiddenContent" :size="17" /><EyeOff v-else :size="17" /></button>
        <button type="button" class="icon-btn" title="跳转到下一个隐藏位置" aria-label="跳转到下一个隐藏位置" :disabled="hiddenBusy || !hiddenBlocks.length" @click="jumpToNextHidden"><ChevronsDown :size="17" /></button>
        <button type="button" class="icon-btn" title="全部显示（本作品）" aria-label="全部显示" :disabled="hiddenBusy || !hiddenBlocks.length" @click="showAllHiddenLines"><RotateCcw :size="16" /></button>
        <span class="toolbar-divider" />
      </template>
      <span class="core-toolbar-spacer" />
      <div class="reader-search">
        <button type="button" class="icon-btn sm" :class="{ 'is-active': searchBy === 'character' }" title="按角色搜索（多个角色取并集）" aria-label="按角色搜索" @click="setSearchBy('character')"><UserRound :size="15" /></button>
        <button type="button" class="icon-btn sm" :class="{ 'is-active': searchBy === 'text' }" title="按台词搜索（多个关键词同时包含）" aria-label="按台词搜索" @click="setSearchBy('text')"><MessageSquare :size="15" /></button>
        <Search :size="14" class="search-lead" />
        <input v-model="searchInput" type="search" :placeholder="searchBy === 'character' ? '角色名或别名' : '台词关键词'" aria-label="在幕间中搜索" />
        <button v-if="searchInput" type="button" class="icon-btn sm" title="清空搜索" aria-label="清空搜索" @click="clearSearch"><X :size="13" /></button>
      </div>
      <span v-if="showRestoreRight" class="toolbar-divider" />
      <button v-if="showRestoreRight" type="button" class="icon-btn reader-restore-btn" title="显示右侧栏" aria-label="显示右侧栏" @click="emit('restore-right')"><PanelRightOpen :size="16" /></button>
    </header>

    <div v-if="fontPanel" class="slider-popover" @click.stop>
      <template v-if="fontPanel === 'font'">
        <div class="slider-head"><span>字号</span><b>{{ fontSize }} px</b></div>
        <input v-model.number="fontSize" type="range" min="13" max="28" step="1" aria-label="调整字号" />
        <div class="slider-ends"><span>13</span><span>28</span></div>
      </template>
      <template v-else>
        <div class="slider-head"><span>行距</span><b>{{ lineHeight.toFixed(2) }}</b></div>
        <input v-model.number="lineHeight" type="range" min="1.2" max="2.6" step="0.05" aria-label="调整行距" />
        <div class="slider-ends"><span>1.20</span><span>2.60</span></div>
      </template>
    </div>

    <div v-if="!chapter && !searchVisible" class="game-overview">
      <div class="overview-head">
        <div class="overview-mark"><BookOpen :size="24" /></div>
        <div>
          <p class="overview-kicker">GAME COLLECTION</p>
          <h1>{{ game.display_name }}</h1>
          <p>{{ game.scenes.length }} 个章节 · {{ game.line_count.toLocaleString() }} 行台词。</p>
        </div>
      </div>
      <div class="overview-chapters">
        <button v-for="(sc, i) in game.scenes" :key="sc.id" type="button" class="overview-chapter" @click="selectChapter(sc.id)">
          <span class="overview-no">{{ String(i + 1).padStart(2, '0') }}</span>
          <span class="overview-chapter-main"><strong>{{ sc.name }}</strong><small>{{ sc.source_path }} · {{ sc.line_count.toLocaleString() }} 句 · {{ sc.char_count.toLocaleString() }} 字</small></span>
          <span class="overview-open">打开章节 <span>→</span></span>
        </button>
      </div>
    </div>

    <div v-else-if="searchVisible" class="search-results-view" :aria-busy="searching">
      <div class="search-results-head">
        <div>
          <h2>{{ searching ? '正在搜索…' : searchError ? '搜索失败' : searchResult ? `找到 ${searchResult.total.toLocaleString()} 个结果` : '搜索结果' }}</h2>
          <p>{{ chapter ? `搜索范围：本章「${chapter.name}」` : `搜索范围：《${game.display_name}》全部章节` }}</p>
        </div>
        <button type="button" class="btn btn-sm btn-soft" @click="clearSearch"><X :size="13" /> 清除搜索</button>
      </div>
      <div v-if="searchError" class="search-error-box"><span>{{ searchError }}</span><button type="button" class="btn btn-sm btn-soft" @click="runSearch"><RotateCcw :size="13" /> 重试</button></div>
      <div v-else-if="searching && !searchResult" class="loading-block"><span class="spinner" /> 输入即搜，正在检索…</div>
      <div v-else-if="searchResult && !searchResult.items.length" class="empty-state search-empty">
        <div class="empty-icon"><Search :size="23" /></div>
        <h4>没有找到匹配的台词</h4>
        <p v-if="searchBy === 'character'">可尝试角色本名、别名或昵称。</p>
        <p v-else>试试减少关键词。</p>
      </div>
      <div v-else-if="searchResult" class="search-result-list" :class="{ 'is-busy': searching }">
        <button v-for="line in searchResult.items" :key="line.line_uid" type="button" class="search-result-row" @click="clickResult(line)">
          <span class="result-loc"><span class="result-chapter">{{ line.scene_name }}</span><span>#{{ String(line.gidx + 1).padStart(4, '0') }}</span></span>
          <span class="result-speaker"><span class="speaker-dot" :style="{ background: line.speaker.color }" />{{ line.speaker_label }}</span>
          <span class="result-text"><LineText :text="line.text" :highlights="spansFor(line.text, searchResult.tokens)" :ruby="line.ruby" :show-ruby="false" /></span>
          <span class="result-open">→</span>
        </button>
        <p v-if="searchResult.truncated" class="result-truncate-note">仅显示前 {{ searchResult.items.length }} 条结果。</p>
      </div>
    </div>

    <div v-else class="reader-core">
      <div v-if="loading" class="loading-block"><span class="spinner" /> 正在加载…</div>
      <div v-else-if="error" class="empty-state">
        <div class="empty-icon"><BookOpen :size="23" /></div>
        <h4>这一章暂时打不开</h4><p>{{ error }}</p>
        <button type="button" class="btn btn-sm btn-soft" @click="loadLines()"><RotateCcw :size="13" /> 重新加载</button>
      </div>
      <div v-else-if="!lines.length" class="empty-state"><div class="empty-icon"><BookOpen :size="23" /></div><h4>本章没有台词</h4><p>章节正文为空。</p></div>
      <div v-else ref="scrollEl" class="reader-scroll" @scroll.passive="onScroll" @mousedown="startBoxPotential" @contextmenu="onReaderContextMenu">
        <div class="reader-paper">
          <div class="chapter-heading">
            <p class="chapter-kicker">{{ game.display_name }}</p>
            <h1>{{ chapter?.name }}</h1>
          </div>
          <div class="line-list">
            <div v-if="hasBefore" class="edge-loader">{{ loadingBefore ? '正在加载上文…' : '' }}</div>
            <template v-for="row in displayRows" :key="row.kind === 'line' ? `line:${row.line.line_uid}` : row.key">
              <div
                v-if="row.kind === 'line'"
                :id="`ws-line-${row.line.line_uid}`" :data-line-uid="row.line.line_uid" :data-gidx="row.line.gidx"
                class="reader-line" :class="[`kind-${row.line.kind}`, { 'is-active': activeUid === row.line.line_uid, 'is-flash': flashUid === row.line.line_uid, 'in-range': rangeLo >= 0 && row.index >= rangeLo && row.index <= rangeHi, 'has-scene-bg': showSceneBackground && markersByUid[row.line.line_uid]?.length, 'is-hidden-line': row.line.hidden }]"
                :style="{ '--scene-color': markersByUid[row.line.line_uid]?.[0]?.color || 'transparent' }"
                @click="selectLine(row.line, $event)"
              >
                <span class="line-speaker" :style="{ color: speakerColor(row.line) }">
                  <template v-if="row.line.kind === 'narration'">{{ showNarrationLabel ? '旁白' : '' }}</template>
                  <template v-else-if="row.line.kind === 'system'">系统</template>
                  <template v-else>{{ row.line.speaker_label }}</template>
                </span>
                <span class="line-text"><LineText :text="row.line.text" :ruby="row.line.ruby" :show-ruby="false" :protagonist-name="game.protagonist_name" /></span>
                <span class="line-number"><span v-if="row.line.hidden" class="line-hidden-label">隐藏</span><Bookmark v-if="row.line.bookmarked" :size="11" class="line-bookmark-mark" fill="currentColor" aria-label="已收藏" /><span class="line-index">{{ row.line.gidx + 1 }}</span></span>
                <span v-if="markersByUid[row.line.line_uid]?.length" class="line-scene-line" :style="sceneLineStyle(row.line)" :title="`场景：${markersByUid[row.line.line_uid][0].name}`"></span>
              </div>
              <div v-else class="hidden-lines-placeholder" :data-hidden-first="row.block.first_line_uid" :data-gidx="row.block.first_gidx" :data-hidden-gidx-end="row.block.last_gidx" @contextmenu.stop.prevent="openHiddenBlockMenu($event, row.block)">
                <EyeOff :size="13" />
                <span>已隐藏 {{ row.block.count }} 句台词</span>
                <small>右键解除隐藏</small>
              </div>
            </template>
            <div v-if="hasAfter" class="edge-loader">{{ loadingAfter ? '正在加载下文…' : '' }}</div>
            <div v-if="!hasBefore && !hasAfter && lines.length" class="edge-end">已到本章末尾 · 共 {{ visibleTotal.toLocaleString() }} 句</div>
          </div>
        </div>
      </div>
    </div>

    <footer class="core-footer">
      <template v-if="searchVisible">
        <span class="footer-count">{{ searching ? '搜索中…' : `共 ${searchResult?.total?.toLocaleString() || 0} 个结果` }}</span>
        <span class="footer-hint">点击结果查看原文</span>
      </template>
      <template v-else-if="chapter">
        <span class="footer-hint">{{ activePosition ? `第 ${activePosition} 句` : '' }}</span>
        <span class="footer-count">{{ hasRange ? `已选 ${selectedCount} 句 · 共 ${selectedCharCount.toLocaleString()} 字（不含角色名）` : `本章共 ${(chapter?.char_count || 0).toLocaleString()} 字（不含角色名）` }}</span>
      </template>
      <template v-else><span class="footer-count">共 {{ game.scenes.length }} 个章节</span><span class="footer-hint">点击章节开始阅读</span></template>
    </footer>

    <Modal v-if="sceneModalOpen && sceneStart" title="新建场景" :subtitle="sceneRangeText" @close="sceneModalOpen = false">
      <label class="field"><span class="field-label">场景名称</span><input v-model="sceneForm.name" class="input" maxlength="80" placeholder="输入场景名称" autofocus @keyup.enter="submitScene" /></label>
      <div class="field"><span class="field-label">标记颜色</span><div class="scene-colors">
            <button v-for="c in scenePalette" :key="c" type="button" class="scene-color" :class="{ 'is-active': sceneForm.color === c }" :style="{ background: c }" @click="sceneForm.color = c"><Check v-if="sceneForm.color === c" :size="12" /></button>
            <label class="scene-color scene-color-custom" :class="{ 'is-active': !scenePalette.includes(sceneForm.color) }" :style="{ background: !scenePalette.includes(sceneForm.color) ? sceneForm.color : undefined }" title="自定义颜色（最多 6 个）">
              <input type="color" :value="sceneForm.color" aria-label="自定义场景颜色" @input="onSceneColorInput" @change="onSceneColorChange" />
              <Plus v-if="scenePalette.includes(sceneForm.color)" :size="15" /><Check v-else :size="12" />
        </label>
      </div><span class="field-hint">点击 + 可自定义颜色。</span></div>
      <label class="field"><span class="field-label">标签</span><input v-model="sceneForm.tags" class="input" placeholder="用空格分隔" /></label>
      <label class="field"><span class="field-label">备注</span><textarea v-model="sceneForm.note" class="textarea" placeholder="可选" maxlength="2000" /></label>
      <template #footer>
        <button type="button" class="btn" :disabled="sceneSaving" @click="sceneModalOpen = false">取消</button>
        <button type="button" class="btn btn-primary" :disabled="sceneSaving || !sceneForm.name.trim()" @click="submitScene"><Flag :size="14" /> {{ sceneSaving ? '创建中…' : '创建场景' }}</button>
      </template>
    </Modal>
    <Modal v-if="bookmarkOpen && bookmarkTarget" :title="bookmarkExisting ? '编辑收藏' : '收藏当前台词'" :subtitle="`${bookmarkTarget.speaker_label}「${bookmarkTarget.text.slice(0, 48)}${bookmarkTarget.text.length > 48 ? '…' : ''}」`" @close="bookmarkOpen = false">
      <label class="field"><span class="field-label">标签</span><input v-model="bookmarkForm.tags" class="input" placeholder="用空格分隔" /></label>
      <label class="field"><span class="field-label">笔记</span><textarea v-model="bookmarkForm.note" class="textarea" maxlength="2000" placeholder="可选" /></label>
      <template #footer>
        <button v-if="bookmarkExisting" type="button" class="btn btn-danger" :disabled="bookmarkSaving" @click="removeBookmarkFromDialog">取消收藏</button>
        <span class="grow" />
        <button type="button" class="btn" :disabled="bookmarkSaving" @click="bookmarkOpen = false">取消</button>
        <button type="button" class="btn btn-primary" :disabled="bookmarkSaving" @click="submitBookmark"><BookmarkPlus :size="14" /> {{ bookmarkSaving ? '保存中…' : bookmarkExisting ? '保存修改' : '加入书签' }}</button>
      </template>
    </Modal>
    <Modal v-if="textDialog" title="查看原句" :subtitle="`${textDialog.speakerLabel} · 第 ${textDialog.gidx + 1} 句`" width="780px" @close="closeTextDialog">
      <div v-if="textDialog.loading" class="loading-block"><span class="spinner" /> 正在读取…</div>
      <template v-else>
        <div class="original-grid">
          <div class="original-col">
            <p class="original-kicker">原文 <small>脏文本</small></p>
            <div class="original-context" aria-label="脏文本上下文">
              <div v-for="ln in textDialog.rawContext" :key="ln.line_no" class="original-context-line" :class="{ 'is-current': ln.line_no >= textDialog.sourceLineStart && ln.line_no <= (textDialog.sourceLineEnd || textDialog.sourceLineStart) }">
                <span class="original-line-no">{{ ln.line_no }}</span><span class="original-line-text">{{ ln.text || ' ' }}</span>
              </div>
              <p v-if="!textDialog.rawContext.length" class="original-empty">（无上下文）</p>
            </div>
            <p class="original-meta"><span>原说话人：{{ textDialog.rawSpeaker || '—' }}</span><span>{{ textDialog.sourcePath || '未知来源' }} · 第 {{ textDialog.sourceLineStart }}{{ textDialog.sourceLineEnd && textDialog.sourceLineEnd !== textDialog.sourceLineStart ? '–' + textDialog.sourceLineEnd : '' }} 行</span></p>
          </div>
          <div class="original-col">
            <p class="original-kicker">当前文本</p>
            <textarea v-model="textDialog.draft" class="textarea original-editor" maxlength="20000" aria-label="修改现在的句子"></textarea>
            <p class="original-meta"><span>原文：{{ textDialog.standardText }}</span></p>
          </div>
        </div>
        <p v-if="textDialog.error" class="form-error">{{ textDialog.error }}</p>
      </template>
      <template #footer>
        <button type="button" class="btn btn-soft" :disabled="textDialog.loading || textDialog.saving || !textDialog.canRestore" @click="restoreLineText">恢复原文</button>
        <span class="grow" />
        <button type="button" class="btn" :disabled="textDialog.saving" @click="closeTextDialog">取消</button>
        <button type="button" class="btn btn-primary" :disabled="textDialog.loading || textDialog.saving || !textDialog.draft.trim()" @click="saveLineText">{{ textDialog.saving ? '保存中…' : '保存修改' }}</button>
      </template>
    </Modal>
    <div v-if="readerMenu" class="reader-menu-backdrop" @click="readerMenu = null" @contextmenu.prevent="readerMenu = null"></div>
    <div v-if="readerMenu" ref="readerMenuEl" class="reader-context-menu" :style="{ left: `${readerMenu.x}px`, top: `${readerMenu.y}px`, visibility: readerMenuReady ? 'visible' : 'hidden' }" @click.stop>
      <template v-if="readerMenu.hiddenBlock">
        <button type="button" @click="unhideHiddenBlockFromMenu">显示这 {{ readerMenu.hiddenBlock.count }} 句台词</button>
      </template>
      <template v-else>
        <button type="button" @click="copySelectedDialogue">复制对话</button>
        <button type="button" @click="createSceneFromMenu">创建场景</button>
        <button v-if="selectedVisibleLines.length" type="button" @click="hideSelectedLines">隐藏所选 {{ selectedVisibleLines.length }} 句</button>
        <button v-if="selectedHiddenLines.length" type="button" @click="unhideSelectedLines">显示所选 {{ selectedHiddenLines.length }} 句</button>
        <button type="button" :disabled="!selectedSingleLine" @click="bookmarkSelectedLine">加入收藏</button>
        <button type="button" :disabled="!selectedSingleLine" @click="openSelectedTextDialog">查看原句</button>
        <button type="button" :disabled="!canViewCharacter" @click="viewCharacterFromMenu">查看角色</button>
      </template>
    </div>
    <div v-if="boxSelecting" class="marquee-box" :style="{ left: `${boxRect.left}px`, top: `${boxRect.top}px`, width: `${boxRect.width}px`, height: `${boxRect.height}px` }"></div>
  </div>
</template>

<style scoped>
.reader-pane { position: relative; display: flex; flex-direction: column; min-width: 0; min-height: 0; height: 100%; background: var(--surface); }
.core-toolbar { display: flex; align-items: center; gap: 3px; height: 46px; padding: 0 12px; border-bottom: 1px solid var(--border); background: var(--surface); flex: 0 0 auto; }
.toolbar-divider { width: 1px; height: 18px; background: var(--border); margin: 0 6px; flex: 0 0 auto; }
.reader-search { flex: 0 1 315px; width: 315px; min-width: 140px; max-width: 38%; display: flex; align-items: center; gap: 1px; height: 30px; padding: 0 4px; margin-left: 6px; border: 1px solid var(--border); border-radius: var(--radius); background: var(--bg); transition: border-color .15s, box-shadow .15s; }
.reader-search:focus-within { border-color: var(--accent); box-shadow: 0 0 0 2px color-mix(in srgb, var(--accent) 15%, transparent); }
.reader-search .search-lead { flex: 0 0 auto; margin: 0 4px 0 4px; color: var(--faint); }
.reader-search input { flex: 1; min-width: 0; height: 100%; border: 0; outline: 0; background: transparent; font-size: 11.5px; }
.reader-search input::placeholder { color: var(--faint); }
.core-toolbar-spacer { flex: 1; }
.restore-side-btn { flex: 0 0 auto; height: 28px; padding: 0 9px; font-size: 10.5px; }
.slider-backdrop { position: fixed; inset: 0; z-index: 55; }
.slider-popover { position: absolute; z-index: 56; top: 48px; left: 58px; width: 220px; padding: 11px 13px 9px; border: 1px solid var(--border); border-radius: 8px; background: var(--surface); box-shadow: var(--shadow); }
.slider-head { display: flex; justify-content: space-between; align-items: center; color: var(--muted); font-size: 10.5px; }
.slider-head b { color: var(--text); font-family: var(--font-mono); font-size: 10.5px; font-weight: 550; }
.slider-popover input[type='range'] { width: 100%; margin: 10px 0 2px; accent-color: var(--accent); cursor: pointer; }
.slider-ends { display: flex; justify-content: space-between; color: var(--faint); font-family: var(--font-mono); font-size: 8.5px; }
.scene-selection-bar, .return-search-bar { display: flex; align-items: center; gap: 6px; padding: 5px 15px; background: var(--accent-soft); color: var(--accent-2); font-size: 11px; flex: 0 0 auto; border-bottom: 1px solid var(--border); }
.scene-selection-bar b { font-weight: 600; }
.return-search-bar { background: var(--surface-2); }
.link-btn { border: 0; padding: 0 3px; background: transparent; color: var(--accent); font-size: 11px; font-weight: 500; cursor: pointer; }
.link-btn:hover { text-decoration: underline; }
.reader-core { flex: 1; min-height: 0; display: flex; flex-direction: column; }
.reader-scroll { flex: 1; min-height: 0; overflow-y: auto; scrollbar-gutter: stable; }
.reader-paper { max-width: 830px; margin: 0 auto; padding: 34px 32px 64px; }
.chapter-heading { padding: 0 14px 22px; border-bottom: 1px solid var(--border); margin-bottom: 13px; }
.chapter-kicker { color: var(--accent); font-size: 10.5px; font-weight: 600; letter-spacing: .08em; }
.chapter-heading h1 { margin-top: 5px; font-size: 27px; line-height: 1.35; font-weight: 650; letter-spacing: .01em; }
.chapter-heading > span { display: block; margin-top: 7px; color: var(--muted); font-size: 10.5px; line-height: 1.7; }
.line-list { display: flex; flex-direction: column; }
.reader-line { position: relative; display: grid; grid-template-columns: 82px minmax(0, 1fr) 38px; align-items: start; gap: 8px; padding: 10px 17px 11px 8px; border-radius: var(--radius); border-left: 2px solid transparent; cursor: default; user-select: none; transition: background .15s ease, border-color .15s ease; scroll-margin-top: 90px; }
.reader-line:hover { background-color: var(--surface-2); }
.reader-line.is-flash { animation: flash-line 1.5s ease both; }
.reader-line.is-hidden-line { opacity: .55; border-left: 1px dashed var(--accent); }
.reader-line.is-hidden-line:hover { opacity: .82; }
.hidden-lines-placeholder { display: flex; align-items: center; justify-content: center; gap: 6px; margin: 4px 17px 4px 8px; padding: 9px 12px; border: 1px dashed var(--border-strong); border-radius: 6px; color: var(--muted); font-size: 10px; user-select: none; }
.hidden-lines-placeholder:hover { background: var(--surface-2); color: var(--text-2); }
.hidden-lines-placeholder small { color: var(--faint); font-size: 9px; }
.reader-line.in-range { background-color: transparent; background-image: linear-gradient(var(--selection), var(--selection)); }
.reader-line.in-range:hover { background-color: transparent; }
.reader-line.has-scene-bg { background-color: color-mix(in srgb, var(--scene-color) 15%, transparent); }
.reader-line.has-scene-bg:hover { background-color: color-mix(in srgb, var(--scene-color) 23%, transparent); }
.reader-line.has-scene-bg.in-range { background-color: color-mix(in srgb, var(--scene-color) 15%, transparent); background-image: linear-gradient(var(--selection), var(--selection)); }
.reader-line.has-scene-bg.in-range:hover { background-color: color-mix(in srgb, var(--scene-color) 23%, transparent); }
.line-scene-line { position: absolute; right: 0; top: 0; bottom: 0; width: 4px; pointer-events: none; z-index: 1; }
.line-scene-bars { display: none; }
.line-speaker { margin-top: 3px; color: var(--muted); font-size: 11px; font-weight: 500; line-height: 1.7; overflow-wrap: anywhere; }
.kind-narration .line-speaker { color: var(--faint); font-weight: 400; }
.line-text { min-width: 0; color: var(--text); font-size: var(--line-font-size); line-height: var(--line-height); letter-spacing: .015em; white-space: pre-wrap; overflow-wrap: anywhere; user-select: none; }
.kind-narration .line-text { color: var(--text-2); }
.kind-system .line-text { color: var(--muted); font-size: 12px; letter-spacing: .08em; }
.line-number { display: flex; align-items: flex-start; justify-content: flex-end; gap: 4px; margin-top: 6px; }
.line-bookmark-mark { flex: 0 0 auto; margin-top: 1px; color: var(--accent); opacity: .9; }
.line-index { text-align: right; color: var(--faint); font-family: var(--font-mono); font-size: 9px; user-select: none; opacity: .65; }
.line-number { flex-wrap: wrap; row-gap: 1px; }
.line-hidden-label { flex: 0 0 100%; text-align: right; color: var(--accent); font-size: 8px; line-height: 1.3; }
.edge-loader { min-height: 22px; display: flex; align-items: center; justify-content: center; color: var(--faint); font-size: 9px; }
.edge-end { padding: 18px 0 2px; text-align: center; color: var(--faint); font-size: 9px; letter-spacing: .03em; }
.game-overview { flex: 1; min-height: 0; overflow-y: auto; padding: 38px clamp(24px, 5vw, 70px) 50px; }
.overview-head { max-width: 780px; margin: 0 auto; display: flex; gap: 17px; align-items: flex-start; padding-bottom: 22px; border-bottom: 1px solid var(--border); }
.overview-mark { flex: 0 0 auto; width: 49px; height: 49px; display: grid; place-items: center; border-radius: 12px; background: var(--accent-soft); color: var(--accent); }
.overview-kicker, .search-kicker { color: var(--accent); font-size: 9.5px; font-weight: 700; letter-spacing: .12em; }
.overview-head h1 { margin-top: 4px; font-size: clamp(21px, 2.4vw, 30px); font-weight: 650; line-height: 1.4; }
.overview-head p:not(.overview-kicker) { margin-top: 5px; color: var(--muted); font-size: 11.5px; }
.overview-chapters { max-width: 780px; margin: 19px auto 0; display: flex; flex-direction: column; gap: 7px; }
.overview-chapter { display: flex; align-items: center; gap: 12px; width: 100%; padding: 14px 14px; border: 1px solid var(--border); border-radius: 9px; background: var(--surface); text-align: left; transition: border-color .15s, background .15s, transform .15s; }
.overview-chapter:hover { border-color: var(--accent); background: var(--surface-2); transform: translateY(-1px); }
.overview-no { flex: 0 0 auto; width: 27px; color: var(--accent); font-family: var(--font-mono); font-size: 10px; font-weight: 600; }
.overview-chapter-main { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; }
.overview-chapter-main strong { font-size: 14px; font-weight: 600; }
.overview-chapter-main small { color: var(--muted); font-size: 10px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.overview-open { color: var(--muted); font-size: 10.5px; white-space: nowrap; }
.overview-chapter:hover .overview-open { color: var(--accent); }
.overview-hint { max-width: 780px; margin: 20px auto 0; display: flex; align-items: flex-start; gap: 5px; color: var(--faint); font-size: 10.5px; line-height: 1.7; }
.search-results-view { flex: 1; min-height: 0; overflow-y: auto; padding: 26px clamp(18px, 4vw, 50px) 36px; }
.search-results-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; max-width: 900px; margin: 0 auto 14px; padding-bottom: 15px; border-bottom: 1px solid var(--border); }
.search-results-head h2 { margin-top: 4px; font-size: 21px; font-weight: 650; }
.search-results-head p:not(.search-kicker) { margin-top: 4px; color: var(--muted); font-size: 11px; }
.search-result-list { max-width: 900px; margin: 0 auto; display: flex; flex-direction: column; gap: 3px; transition: opacity .15s; }
.search-result-list.is-busy { opacity: .55; pointer-events: none; }
.search-result-row { display: grid; grid-template-columns: 92px 95px minmax(0, 1fr) 20px; align-items: start; gap: 9px; width: 100%; padding: 11px 9px; border: 0; border-radius: var(--radius); background: transparent; text-align: left; transition: background .15s; }
.search-result-row:hover { background: var(--surface-2); }
.result-loc { display: flex; flex-direction: column; gap: 2px; color: var(--faint); font-family: var(--font-mono); font-size: 9px; line-height: 1.5; }
.result-chapter { color: var(--muted); font-family: var(--font); font-size: 10px; font-weight: 500; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.result-speaker { display: flex; align-items: center; gap: 5px; padding-top: 2px; color: var(--muted); font-size: 10.5px; font-weight: 500; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
.speaker-dot { flex: 0 0 auto; width: 5px; height: 5px; border-radius: 50%; }
.result-text { min-width: 0; color: var(--text); font-size: 13px; line-height: 1.8; overflow-wrap: anywhere; }
.result-open { padding-top: 2px; color: var(--faint); font-size: 11px; }
.search-result-row:hover .result-open { color: var(--accent); }
.result-truncate-note { color: var(--faint); font-size: 10px; text-align: center; padding: 14px; }
.search-error-box { max-width: 900px; margin: 10px auto; display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 11px 13px; background: var(--danger-soft); color: var(--danger); border-radius: var(--radius); font-size: 11.5px; }
.search-empty { padding-top: 55px; }
.core-footer { flex: 0 0 auto; display: flex; align-items: center; justify-content: space-between; gap: 12px; height: 30px; padding: 0 15px; border-top: 1px solid var(--border); background: var(--surface); color: var(--muted); font-size: 10px; white-space: nowrap; overflow: hidden; }
.footer-count { color: var(--text-2); font-weight: 500; }
.footer-hint { color: var(--faint); overflow: hidden; text-overflow: ellipsis; }
.scene-colors { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
.scene-color { width: 26px; height: 26px; display: grid; place-items: center; border: 2px solid transparent; border-radius: 50%; color: #fff; padding: 0; }
.scene-color.is-active { border-color: var(--text); }
.scene-color-custom { position: relative; overflow: hidden; background: var(--surface-2); border: 1px dashed var(--border-strong); color: var(--muted); cursor: pointer; }
.scene-color-custom.is-active { color: #fff; border-style: solid; border-color: var(--text); }
.scene-color-custom input[type='color'] { position: absolute; inset: 0; width: 100%; height: 100%; opacity: 0; cursor: pointer; padding: 0; border: 0; }
.reader-menu-backdrop { position: fixed; inset: 0; z-index: 90; }
.reader-context-menu { position: fixed; z-index: 91; min-width: 148px; padding: 5px; border: 1px solid var(--border); border-radius: 7px; background: var(--surface); box-shadow: var(--shadow); }
.reader-context-menu button { display: block; width: 100%; padding: 7px 9px; border: 0; border-radius: 5px; background: transparent; color: var(--text-2); font-size: 11px; text-align: left; }
.reader-context-menu button:hover { background: var(--surface-2); color: var(--text); }
.reader-context-menu button:disabled { color: var(--faint); opacity: .55; cursor: default; }
.reader-context-menu button:disabled:hover { background: transparent; color: var(--faint); }
.original-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 14px; align-items: stretch; }
.original-col { min-width: 0; display: flex; flex-direction: column; gap: 7px; padding: 12px; border: 1px solid var(--border); border-radius: 9px; background: var(--surface-2); }
.original-kicker { display: flex; align-items: center; gap: 6px; margin: 0; color: var(--accent-2); font-size: 10px; font-weight: 700; letter-spacing: .08em; }
.original-kicker small { padding: 1px 5px; border-radius: 99px; background: var(--accent-soft); color: var(--muted); font-size: 8.5px; font-weight: 400; letter-spacing: 0; }
.original-raw { flex: 1; min-height: 150px; max-height: 280px; margin: 0; padding: 12px; overflow: auto; border: 1px solid var(--border); border-radius: 7px; background: var(--surface); color: var(--text-2); font-family: var(--font-mono); font-size: 11px; line-height: 1.8; white-space: pre-wrap; overflow-wrap: anywhere; }
.original-context { flex: 1; min-height: 150px; max-height: 280px; overflow: auto; padding: 5px 0; border: 1px solid var(--border); border-radius: 7px; background: var(--surface); }
.original-context-line { display: flex; gap: 8px; padding: 3px 8px 3px 5px; border-left: 2px solid transparent; color: var(--muted); font-family: var(--font-mono); font-size: 10.5px; line-height: 1.75; }
.original-context-line.is-current { border-left-color: var(--accent); background: var(--accent-soft); color: var(--text); font-weight: 600; }
.original-line-no { flex: 0 0 30px; text-align: right; color: var(--faint); user-select: none; }
.original-line-text { flex: 1; min-width: 0; white-space: pre-wrap; overflow-wrap: anywhere; }
.original-empty { margin: 12px; color: var(--muted); font-size: 10.5px; }
.original-editor { flex: 1; min-height: 150px; max-height: 280px; resize: vertical; font-size: 12px; line-height: 1.8; background: var(--surface); }
.original-meta { display: flex; flex-direction: column; gap: 3px; margin: 0; color: var(--muted); font-size: 9px; line-height: 1.6; overflow-wrap: anywhere; }
.original-meta span { overflow-wrap: anywhere; }
@media (max-width: 720px) { .original-grid { grid-template-columns: 1fr; } }
.marquee-box { position: fixed; z-index: 85; pointer-events: none; border: 1px solid var(--accent); background: color-mix(in srgb, var(--accent) 16%, transparent); border-radius: 4px; }
@keyframes flash-line { 0% { background: color-mix(in srgb, var(--accent) 28%, transparent); } 100% { background: transparent; } }
@media (max-width: 760px) {
  .reader-paper { padding: 22px 10px 45px; }
  .reader-line { grid-template-columns: 58px minmax(0, 1fr) 21px; gap: 5px; padding-right: 15px; padding-left: 6px; }
  .line-speaker { font-size: 10px; }
  .line-index { font-size: 8px; }
  .core-toolbar { padding: 0 7px; gap: 1px; }
  .reader-search { max-width: 42%; }
  .search-result-row { grid-template-columns: 70px minmax(0, 1fr) 14px; }
  .result-loc { grid-column: 1 / -1; flex-direction: row; align-items: center; gap: 6px; }
  .result-speaker { grid-column: 1; grid-row: 2; }
  .result-text { grid-column: 2; grid-row: 2; }
  .result-open { grid-column: 3; grid-row: 2; }
  .footer-hint { display: none; }
}
</style>
