<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  ArrowUpDown, ChevronDown, ChevronRight, ChevronsUp, FileText, Folder, FolderOpen,
  FolderPlus, PanelLeftClose, Pin, Search, UserRound, X,
} from 'lucide-vue-next'
import type { BuiltScene, CharacterData, ReaderGame } from '../../types'

type Mode = 'clean' | 'dialogue' | 'character' | 'analysis'
type SortMode = 'name-asc' | 'name-desc' | 'updated-desc' | 'updated-asc' | 'created-desc' | 'created-asc'
  | 'char-lines-desc' | 'char-lines-asc' | 'char-name-asc' | 'char-name-desc'
type PinEntityKind = 'game' | 'chapter' | 'character'
interface PinTarget { kind: PinEntityKind; gameId: string; id: string; name: string; pinned: boolean }

const props = defineProps<{
  mode: Mode
  games: ReaderGame[]
  charactersByGame: Record<string, CharacterData[]>
  expanded: string[]
  selectedGameId: string
  selectedChapterId: string | null
  selectedCharacterId: string | null
  progressByChapter: Record<string, string>
  selectedAnalysisChapterIds: string[]
  analysisAnchorId?: string | null
}>()
const emit = defineEmits<{
  (e: 'select-game', gameId: string): void
  (e: 'select-chapter', gameId: string, chapterId: string): void
  (e: 'select-character', gameId: string, characterId: string | null): void
  (e: 'toggle-expand', gameId: string): void
  (e: 'toggle-collapse'): void
  (e: 'add-game'): void
  (e: 'expand-all'): void
  (e: 'select-analysis-chapter', payload: { gameId: string; chapterId: string }): void
  (e: 'toggle-analysis-chapter', payload: { gameId: string; chapterId: string }): void
  (e: 'select-analysis-range', payload: { gameId: string; chapterIds: string[] }): void
  (e: 'context-menu', payload: { x: number; y: number; kind: 'game' | 'chapter'; gameId: string; chapterId?: string; name: string; pinned?: boolean }): void
  (e: 'rename-game', payload: { gameId: string; name: string }): void
  (e: 'rename-chapter', payload: { gameId: string; chapterId: string; name: string }): void
  (e: 'toggle-pin', target: PinTarget): void
  (e: 'reorder-pins', payload: { kind: PinEntityKind; gameId: string; ids: string[] }): void
}>()

const query = ref('')
const sortOpen = ref(false)
const sortMode = ref<SortMode>(props.mode === 'character' ? 'char-lines-desc' : 'name-asc')
const treeOpen = ref(false)
const normalSorts: Array<{ value: SortMode; label: string }> = [
  { value: 'name-asc', label: '文件名 A–Z' }, { value: 'name-desc', label: '文件名 Z–A' },
  { value: 'updated-desc', label: '编辑时间（新→旧）' }, { value: 'updated-asc', label: '编辑时间（旧→新）' },
  { value: 'created-desc', label: '创建时间（新→旧）' }, { value: 'created-asc', label: '创建时间（旧→新）' },
]
const charSorts: Array<{ value: SortMode; label: string }> = [
  { value: 'char-lines-desc', label: '台词数（多→少）' }, { value: 'char-lines-asc', label: '台词数（少→多）' },
  { value: 'char-name-asc', label: '名字 A–Z' }, { value: 'char-name-desc', label: '名字 Z–A' },
]
const sorts = computed(() => (props.mode === 'character' ? charSorts : normalSorts))
const currentSortLabel = computed(() => sorts.value.find((s) => s.value === sortMode.value)?.label || '')
watch(() => props.mode, (m) => {
  if (!sorts.value.some((o) => o.value === sortMode.value)) sortMode.value = m === 'character' ? 'char-lines-desc' : 'name-asc'
})
const q = computed(() => query.value.trim().toLowerCase())
const isChar = computed(() => props.mode === 'character')

function comparePinnedFirst<T extends { is_pinned?: number | boolean; pin_order?: number | null }>(
  a: T, b: T, fallback: () => number,
): number {
  const ap = a.is_pinned ? 1 : 0
  const bp = b.is_pinned ? 1 : 0
  if (ap !== bp) return bp - ap
  if (!ap) return fallback()
  const ao = Number(a.pin_order || 0)
  const bo = Number(b.pin_order || 0)
  if (ao !== bo) return ao - bo
  return fallback()
}

function sortChars(list: CharacterData[]): CharacterData[] {
  const arr = [...list]
  arr.sort((a, b) => comparePinnedFirst(a, b, () => {
    if (sortMode.value === 'char-lines-desc') return b.line_count - a.line_count || a.name.localeCompare(b.name, 'zh-CN')
    if (sortMode.value === 'char-lines-asc') return a.line_count - b.line_count || a.name.localeCompare(b.name, 'zh-CN')
    if (sortMode.value === 'char-name-desc') return b.name.localeCompare(a.name, 'zh-CN')
    return a.name.localeCompare(b.name, 'zh-CN')
  }))
  return arr
}
function sortChapters(list: BuiltScene[]): BuiltScene[] {
  const arr = [...list]
  arr.sort((a, b) => comparePinnedFirst(a, b, () => {
    if (sortMode.value === 'name-desc') return b.name.localeCompare(a.name, 'zh-CN', { numeric: true })
    if (sortMode.value === 'updated-desc') return (b.updated_at || '').localeCompare(a.updated_at || '') || a.ord - b.ord
    if (sortMode.value === 'updated-asc') return (a.updated_at || '').localeCompare(b.updated_at || '') || a.ord - b.ord
    if (sortMode.value === 'created-desc') return (b.created_at || '').localeCompare(a.created_at || '') || a.ord - b.ord
    if (sortMode.value === 'created-asc') return (a.created_at || '').localeCompare(b.created_at || '') || a.ord - b.ord
    return a.name.localeCompare(b.name, 'zh-CN', { numeric: true })
  }))
  return arr
}
function sortGames(list: ReaderGame[]): ReaderGame[] {
  return [...list].sort((a, b) => comparePinnedFirst(a, b, () => {
    if (sortMode.value === 'name-desc') return b.display_name.localeCompare(a.display_name, 'zh-CN', { numeric: true })
    if (sortMode.value === 'updated-desc') return (b.updated_at || '').localeCompare(a.updated_at || '')
    if (sortMode.value === 'updated-asc') return (a.updated_at || '').localeCompare(b.updated_at || '')
    if (sortMode.value === 'created-desc') return (b.created_at || '').localeCompare(a.created_at || '')
    if (sortMode.value === 'created-asc') return (a.created_at || '').localeCompare(b.created_at || '')
    return a.display_name.localeCompare(b.display_name, 'zh-CN', { numeric: true })
  }))
}
function expanded(gameId: string): boolean { return !!q.value || props.expanded.includes(gameId) }

type TreeRow =
  | { key: string; type: 'game'; game: ReaderGame }
  | { key: string; type: 'chapter'; game: ReaderGame; chapter: BuiltScene }
  | { key: string; type: 'char'; game: ReaderGame; char: CharacterData }
  | { key: string; type: 'empty'; game: ReaderGame; text: string }

/** 把当前展开的树扁平化；只计算已展开游戏的子项，不展开就不排序、不扫描。 */
const rows = computed<TreeRow[]>(() => {
  const needle = q.value
  const sortedGames = sortGames(props.games)
  const out: TreeRow[] = []
  for (const game of sortedGames) {
    const gameHit = !needle || game.display_name.toLowerCase().includes(needle)
    const open = expanded(game.id)
    if (isChar.value) {
      const raw = props.charactersByGame[game.id]
      let children: CharacterData[] = []
      if (open && raw) {
        // 人物卡只列真实角色；旁白 / 系统 / 选项等特殊桶不放进左栏人物名录。
        const sorted = sortChars(raw.filter((c) => !c.is_builtin))
        children = needle && !gameHit
          ? sorted.filter((c) => [c.name, c.canonical_name, ...c.aliases.map((a) => a.alias)].join(' ').toLowerCase().includes(needle))
          : sorted
      }
      if (needle && !gameHit && !children.length) continue
      out.push({ key: `game:${game.id}`, type: 'game', game })
      if (open) {
        for (const c of children) out.push({ key: `char:${game.id}:${c.id}`, type: 'char', game, char: c })
        if (!children.length) out.push({ key: `empty:${game.id}`, type: 'empty', game, text: raw ? '没有匹配的人物卡' : '正在加载…' })
      }
    } else {
      let children: BuiltScene[] = []
      if (open) {
        const sorted = sortChapters(game.scenes)
        children = needle && !gameHit ? sorted.filter((sc) => sc.name.toLowerCase().includes(needle)) : sorted
      }
      if (needle && !gameHit && !children.length) continue
      out.push({ key: `game:${game.id}`, type: 'game', game })
      if (open) {
        for (const sc of children) out.push({ key: `chapter:${game.id}:${sc.id}`, type: 'chapter', game, chapter: sc })
        if (!children.length) out.push({ key: `empty:${game.id}`, type: 'empty', game, text: needle ? '没有匹配的章节' : '正在加载…' })
      }
    }
  }
  return out
})

const selectedPinTarget = computed<PinTarget | null>(() => {
  const game = props.games.find((g) => g.id === props.selectedGameId)
  if (!game) return null
  const gameTarget = (): PinTarget => ({
    kind: 'game', gameId: game.id, id: game.id, name: game.display_name, pinned: !!game.is_pinned,
  })
  if (props.mode === 'character') {
    if (props.selectedCharacterId) {
      const char = (props.charactersByGame[game.id] || []).find((c) => c.id === props.selectedCharacterId && !c.is_builtin)
      if (char) return { kind: 'character', gameId: game.id, id: char.id, name: char.name, pinned: !!char.is_pinned }
    }
    return gameTarget()
  }
  if (props.mode === 'analysis') {
    if (props.selectedAnalysisChapterIds.length === 1) {
      const chapter = game.scenes.find((sc) => sc.id === props.selectedAnalysisChapterIds[0])
      if (chapter) return { kind: 'chapter', gameId: game.id, id: chapter.id, name: chapter.name, pinned: !!chapter.is_pinned }
    }
    return props.selectedAnalysisChapterIds.length === 0 ? gameTarget() : null
  }
  if (props.selectedChapterId) {
    const chapter = game.scenes.find((sc) => sc.id === props.selectedChapterId)
    if (chapter) return { kind: 'chapter', gameId: game.id, id: chapter.id, name: chapter.name, pinned: !!chapter.is_pinned }
  }
  return gameTarget()
})
const selectedPinTitle = computed(() => {
  const target = selectedPinTarget.value
  if (!target) return '选择单个可置顶项目'
  return `${target.pinned ? '取消置顶' : '置顶'}：${target.name}`
})
function toggleSelectedPin() {
  if (selectedPinTarget.value) emit('toggle-pin', selectedPinTarget.value)
}

// 固定行高虚拟列表：无论展开多少目录，DOM 中只保留视口附近约 30 行。
const ROW_HEIGHT = 30
const OVERSCAN = 8
const treeScrollEl = ref<HTMLElement | null>(null)
const scrollTop = ref(0)
const viewportHeight = ref(600)
const virtualWindow = computed(() => {
  const total = rows.value.length
  const start = Math.max(0, Math.floor(scrollTop.value / ROW_HEIGHT) - OVERSCAN)
  const end = Math.min(total, Math.ceil((scrollTop.value + viewportHeight.value) / ROW_HEIGHT) + OVERSCAN)
  return { start, end, items: rows.value.slice(start, end) }
})
const virtualHeight = computed(() => rows.value.length * ROW_HEIGHT)
const visibleGames = computed(() => rows.value.filter((r) => r.type === 'game'))
let resizeObserver: ResizeObserver | null = null
function onTreeScroll() {
  const el = treeScrollEl.value
  if (!el) return
  scrollTop.value = el.scrollTop
  viewportHeight.value = el.clientHeight
}
function refreshViewport() {
  const el = treeScrollEl.value
  if (!el) return
  viewportHeight.value = el.clientHeight
  scrollTop.value = el.scrollTop
}
watch(() => rows.value.length, async () => {
  await nextTick()
  const el = treeScrollEl.value
  if (!el) return
  const maxTop = Math.max(0, virtualHeight.value - el.clientHeight)
  if (el.scrollTop > maxTop) el.scrollTop = maxTop
  refreshViewport()
})
onMounted(() => {
  refreshViewport()
  if (typeof ResizeObserver !== 'undefined' && treeScrollEl.value) {
    resizeObserver = new ResizeObserver(refreshViewport)
    resizeObserver.observe(treeScrollEl.value)
  }
})
onBeforeUnmount(() => { resizeObserver?.disconnect(); resizeObserver = null })

function toggleGame(gameId: string) { emit('toggle-expand', gameId) }
function chooseSort(m: SortMode) { sortMode.value = m; sortOpen.value = false }
function onGameContext(e: MouseEvent, game: ReaderGame) {
  e.preventDefault(); sortOpen.value = false; treeOpen.value = false
  emit('context-menu', { x: e.clientX, y: e.clientY, kind: 'game', gameId: game.id, name: game.display_name, pinned: !!game.is_pinned })
}
function onChapterContext(e: MouseEvent, game: ReaderGame, sc: BuiltScene) {
  if (props.mode === 'character') return
  e.preventDefault(); sortOpen.value = false; treeOpen.value = false
  emit('context-menu', { x: e.clientX, y: e.clientY, kind: 'chapter', gameId: game.id, chapterId: sc.id, name: sc.name, pinned: !!sc.is_pinned })
}
function onGameDblClick(game: ReaderGame) { emit('rename-game', { gameId: game.id, name: game.display_name }) }
function onChapterDblClick(game: ReaderGame, sc: BuiltScene) { emit('rename-chapter', { gameId: game.id, chapterId: sc.id, name: sc.name }) }
function clickGame(game: ReaderGame) {
  emit('select-game', game.id)
}
function isChapterSelected(gameId: string, chapterId: string): boolean {
  if (props.mode === 'analysis') return props.selectedAnalysisChapterIds.includes(chapterId)
  return props.selectedGameId === gameId && props.selectedChapterId === chapterId
}
function isGameSelected(gameId: string): boolean {
  if (props.selectedGameId !== gameId) return false
  if (props.mode === 'character') return !props.selectedCharacterId
  if (props.mode === 'analysis') return props.selectedAnalysisChapterIds.length === 0
  return !props.selectedChapterId
}
function clickChapter(game: ReaderGame, sc: BuiltScene, e: MouseEvent) {
  if (props.mode === 'analysis') {
    const ordered = rows.value
      .filter((r) => r.type === 'chapter' && r.game.id === game.id)
      .map((r) => (r as Extract<TreeRow, { type: 'chapter' }>).chapter.id)
    if (e.shiftKey && props.analysisAnchorId) {
      const ai = ordered.indexOf(props.analysisAnchorId)
      const ti = ordered.indexOf(sc.id)
      if (ai >= 0 && ti >= 0) {
        emit('select-analysis-range', { gameId: game.id, chapterIds: ordered.slice(Math.min(ai, ti), Math.max(ai, ti) + 1) })
        return
      }
    }
    if (e.ctrlKey || e.metaKey) { emit('toggle-analysis-chapter', { gameId: game.id, chapterId: sc.id }); return }
    emit('select-analysis-chapter', { gameId: game.id, chapterId: sc.id })
    return
  }
  emit('select-chapter', game.id, sc.id)
}
function clickChar(game: ReaderGame, c: CharacterData) {
  emit('select-character', game.id, c.id)
}

type PinnedRowTarget = { kind: PinEntityKind; gameId: string; id: string }
const pinDrag = ref<PinnedRowTarget | null>(null)
const pinDrop = ref<{ key: string; half: 'before' | 'after' } | null>(null)

function pinTargetForRow(row: TreeRow): PinnedRowTarget | null {
  if (row.type === 'game') {
    // Games are one global pinned group; chapters and characters are scoped
    // to their owning game.
    return row.game.is_pinned ? { kind: 'game', gameId: '', id: row.game.id } : null
  }
  if (row.type === 'chapter') {
    return row.chapter.is_pinned ? { kind: 'chapter', gameId: row.game.id, id: row.chapter.id } : null
  }
  if (row.type === 'char') {
    return row.char.is_pinned ? { kind: 'character', gameId: row.game.id, id: row.char.id } : null
  }
  return null
}

function pinnedGroupIds(kind: PinEntityKind, gameId: string): string[] {
  if (kind === 'game') {
    return sortGames(props.games).filter((g) => !!g.is_pinned).map((g) => g.id)
  }
  const game = props.games.find((g) => g.id === gameId)
  if (!game) return []
  if (kind === 'chapter') {
    return sortChapters(game.scenes).filter((sc) => !!sc.is_pinned).map((sc) => sc.id)
  }
  const raw = (props.charactersByGame[gameId] || []).filter((c) => !c.is_builtin)
  return sortChars(raw).filter((c) => !!c.is_pinned).map((c) => c.id)
}

function rowDropHalf(row: TreeRow): 'before' | 'after' | null {
  const drop = pinDrop.value
  return drop && drop.key === row.key ? drop.half : null
}
function onPinDragStart(row: TreeRow, e: DragEvent) {
  const source = pinTargetForRow(row)
  const target = e.target as HTMLElement | null
  // Keep the expand/collapse button as a plain click target even though the
  // whole pinned game row is draggable.
  if (!source || (target && target.closest('button.chev'))) {
    e.preventDefault()
    return
  }
  pinDrag.value = source
  pinDrop.value = null
  if (e.dataTransfer) {
    e.dataTransfer.effectAllowed = 'move'
    e.dataTransfer.setData('text/plain', row.key)
  }
}
function onPinDragOver(row: TreeRow, e: DragEvent) {
  const drag = pinDrag.value
  const over = pinTargetForRow(row)
  if (!drag || !over || drag.kind !== over.kind || drag.gameId !== over.gameId || drag.id === over.id) {
    if (pinDrop.value?.key === row.key) pinDrop.value = null
    return
  }
  e.preventDefault()
  const rect = (e.currentTarget as HTMLElement).getBoundingClientRect()
  pinDrop.value = { key: row.key, half: e.clientY < rect.top + rect.height / 2 ? 'before' : 'after' }
  if (e.dataTransfer) {
    try { e.dataTransfer.dropEffect = 'move' } catch {}
  }
}
function onPinDragLeave(row: TreeRow, e: DragEvent) {
  const el = e.currentTarget as HTMLElement
  if (pinDrop.value?.key === row.key && !el.contains(e.relatedTarget as Node | null)) pinDrop.value = null
}
function onPinDrop(row: TreeRow, e: DragEvent) {
  const drag = pinDrag.value
  const over = pinTargetForRow(row)
  const half = rowDropHalf(row)
  if (!drag || !over || !half || drag.kind !== over.kind || drag.gameId !== over.gameId || drag.id === over.id) return
  e.preventDefault()
  e.stopPropagation()
  const current = pinnedGroupIds(drag.kind, drag.gameId)
  const without = current.filter((id) => id !== drag.id)
  const targetIndex = without.indexOf(over.id)
  if (targetIndex < 0) { onPinDragEnd(); return }
  const next = [...without]
  next.splice(targetIndex + (half === 'after' ? 1 : 0), 0, drag.id)
  pinDrag.value = null
  pinDrop.value = null
  if (next.join('\u0000') !== current.join('\u0000')) {
    emit('reorder-pins', { kind: drag.kind, gameId: drag.gameId, ids: next })
  }
}
function onPinDragEnd() {
  pinDrag.value = null
  pinDrop.value = null
}
watch([sortMode, () => props.mode], () => onPinDragEnd())
</script>

<template>
  <aside class="left-sidebar">
    <div class="side-head">
      <div class="side-title"><span>{{ mode === 'dialogue' ? '对白目录' : mode === 'character' ? '角色列表' : '分析范围' }}</span></div>
      <div class="side-actions">
        <button v-if="mode === 'dialogue'" type="button" class="icon-btn sm" title="添加作品" aria-label="添加作品" @click="emit('add-game')"><FolderPlus :size="15" /></button>
        <button type="button" class="icon-btn sm" title="全部展开 / 折叠" aria-label="全部展开" @click="emit('expand-all')"><ChevronsUp :size="15" /></button>
        <button type="button" class="icon-btn sm" :class="{ 'is-active': sortOpen }" :title="`排序：${currentSortLabel}`" aria-label="排序" @click="sortOpen = !sortOpen; treeOpen = false"><ArrowUpDown :size="15" /></button>
        <button type="button" class="icon-btn sm" :class="{ 'is-active': selectedPinTarget?.pinned }" :disabled="!selectedPinTarget" :title="selectedPinTitle" :aria-label="selectedPinTitle" @click="toggleSelectedPin"><Pin :size="15" :fill="selectedPinTarget?.pinned ? 'currentColor' : 'none'" /></button>
        <button type="button" class="icon-btn sm" title="隐藏左侧栏" aria-label="隐藏左侧栏" @click="emit('toggle-collapse')"><PanelLeftClose :size="15" /></button>
      </div>
    </div>
    <div v-if="sortOpen" class="sort-menu">
      <button v-for="o in sorts" :key="o.value" type="button" :class="{ 'is-active': sortMode === o.value }" @click="chooseSort(o.value)"><span>{{ o.label }}</span><span v-if="sortMode === o.value">✓</span></button>
    </div>
    <div class="side-search">
      <Search :size="13" />
      <input v-model="query" type="search" :placeholder="mode === 'character' ? '搜索角色或别名' : '搜索作品或章节'" aria-label="搜索左侧栏" />
      <button v-if="query" type="button" class="icon-btn sm" title="清空" aria-label="清空左侧栏搜索" @click="query = ''"><X :size="12" /></button>
    </div>
    <div ref="treeScrollEl" class="tree-scroll" @scroll.passive="onTreeScroll" @click="sortOpen = false; treeOpen = false">
      <div v-if="rows.length" class="tree-virtual" :style="{ height: `${virtualHeight}px` }">
        <div class="tree-slice" :style="{ transform: `translateY(${virtualWindow.start * ROW_HEIGHT}px)` }">
          <template v-for="row in virtualWindow.items" :key="row.key">
            <div
              v-if="row.type === 'game'" class="game-row virtual-row"
              :class="{ 'is-selected': isGameSelected(row.game.id), 'is-open': expanded(row.game.id), 'is-drop-before': rowDropHalf(row) === 'before', 'is-drop-after': rowDropHalf(row) === 'after' }"
              :draggable="!!row.game.is_pinned"
              @click="clickGame(row.game)" @contextmenu.stop="onGameContext($event, row.game)"
              @dragstart="onPinDragStart(row, $event)" @dragend="onPinDragEnd"
              @dragover="onPinDragOver(row, $event)" @dragleave="onPinDragLeave(row, $event)" @drop="onPinDrop(row, $event)"
            >
              <button type="button" class="chev" :title="expanded(row.game.id) ? '折叠' : '展开'" :aria-label="expanded(row.game.id) ? '折叠游戏' : '展开游戏'" @click.stop="toggleGame(row.game.id)">
                <ChevronDown v-if="expanded(row.game.id)" :size="13" /><ChevronRight v-else :size="13" />
              </button>
              <FolderOpen v-if="expanded(row.game.id)" :size="15" class="game-folder" /><Folder v-else :size="15" class="game-folder" />
              <span class="game-name truncate" @dblclick.stop="onGameDblClick(row.game)">{{ row.game.display_name }}</span>
              <Pin v-if="row.game.is_pinned" :size="11" fill="currentColor" class="tree-pin" />
              <span v-if="mode !== 'character'" class="game-count">{{ row.game.chapter_count }}</span>
              <span v-if="rowDropHalf(row)" class="pin-drop-line" :class="rowDropHalf(row)" aria-hidden="true" />
            </div>
            <button
              v-else-if="row.type === 'chapter'" type="button" class="chapter-row virtual-row virtual-child"
              :class="{ 'is-selected': isChapterSelected(row.game.id, row.chapter.id), 'is-drop-before': rowDropHalf(row) === 'before', 'is-drop-after': rowDropHalf(row) === 'after' }"
              :draggable="!!row.chapter.is_pinned"
              :title="`${row.chapter.source_path}\n${row.chapter.line_count} 句 · ${row.chapter.char_count} 字`"
              @click="clickChapter(row.game, row.chapter, $event)" @contextmenu.stop="onChapterContext($event, row.game, row.chapter)" @dblclick.stop="onChapterDblClick(row.game, row.chapter)"
              @dragstart="onPinDragStart(row, $event)" @dragend="onPinDragEnd"
              @dragover="onPinDragOver(row, $event)" @dragleave="onPinDragLeave(row, $event)" @drop="onPinDrop(row, $event)"
            >
              <span class="tree-guide" /><FileText :size="13" class="chapter-icon" />
              <span class="chapter-name truncate">{{ row.chapter.name }}</span>
              <Pin v-if="row.chapter.is_pinned" :size="11" fill="currentColor" class="tree-pin" />
              <span class="chapter-lines">{{ row.chapter.line_count }}</span>
              <span v-if="rowDropHalf(row)" class="pin-drop-line" :class="rowDropHalf(row)" aria-hidden="true" />
            </button>
            <button
              v-else-if="row.type === 'char'" type="button" class="chapter-row char-row virtual-row virtual-child"
              :class="{ 'is-selected': selectedCharacterId === row.char.id, 'is-pinned': row.char.is_pinned, 'is-drop-before': rowDropHalf(row) === 'before', 'is-drop-after': rowDropHalf(row) === 'after' }"
              :draggable="!!row.char.is_pinned" @click="clickChar(row.game, row.char)"
              @dragstart="onPinDragStart(row, $event)" @dragend="onPinDragEnd"
              @dragover="onPinDragOver(row, $event)" @dragleave="onPinDragLeave(row, $event)" @drop="onPinDrop(row, $event)"
            >
              <span class="tree-guide" /><UserRound :size="13" class="chapter-icon" />
              <span class="chapter-name truncate">{{ row.char.name }}</span>
              <Pin v-if="row.char.is_pinned" :size="12" fill="currentColor" class="char-fav" />
              <span class="chapter-lines">{{ row.char.line_count }}</span>
              <span v-if="rowDropHalf(row)" class="pin-drop-line" :class="rowDropHalf(row)" aria-hidden="true" />
            </button>
            <div v-else class="tree-empty virtual-row tree-empty-row">{{ row.text }}</div>
          </template>
        </div>
      </div>
      <div v-if="!visibleGames.length && games.length" class="tree-empty large">没有匹配的目录项</div>
      <div v-if="!games.length" class="side-empty"><Folder :size="26" /><strong>还没有作品</strong><p>点击上方 + 导入作品。</p></div>
    </div>
    <div class="side-foot"><span>{{ isChar ? '角色' : '作品 / 章节' }}</span><span>{{ games.length }} 部作品</span></div>
  </aside>
</template>

<style scoped>
.left-sidebar { position: relative; display: flex; flex-direction: column; min-width: 0; min-height: 0; border-right: 1px solid var(--border); background: var(--surface); }
.side-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; height: 43px; padding: 0 7px 0 14px; flex: 0 0 auto; }
.side-title { min-width: 0; overflow: hidden; }
.side-title span { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 12px; font-weight: 600; color: var(--text-2); }
.side-actions { flex: 0 0 auto; display: flex; align-items: center; gap: 0; }
.side-actions .icon-btn { width: 26px; height: 26px; }
.sort-menu { position: absolute; z-index: 40; top: 39px; right: 8px; width: 178px; padding: 5px; border: 1px solid var(--border); border-radius: 7px; background: var(--surface); box-shadow: var(--shadow); }
.sort-menu button { display: flex; align-items: center; justify-content: space-between; width: 100%; padding: 6px 8px; border: 0; border-radius: 5px; background: transparent; color: var(--text-2); font-size: 10.5px; text-align: left; }
.sort-menu button:hover { background: var(--surface-2); }
.sort-menu button.is-active { color: var(--accent); }
.side-search { flex: 0 0 auto; display: flex; align-items: center; gap: 5px; height: 31px; margin: 3px 10px 7px; padding: 0 4px 0 8px; border: 1px solid var(--border); border-radius: 6px; background: var(--bg); }
.side-search:focus-within { border-color: var(--accent); }
.side-search > svg { flex: 0 0 auto; color: var(--faint); }
.side-search input { flex: 1; min-width: 0; height: 100%; border: 0; outline: 0; background: transparent; font-size: 10.5px; }
.side-search input::placeholder { color: var(--faint); }
.tree-scroll { flex: 1; min-height: 0; overflow-y: auto; padding: 0 6px 30px; }
.tree-virtual { position: relative; width: 100%; }
.tree-slice { position: absolute; top: 0; left: 0; right: 0; will-change: transform; }
.virtual-row { height: 30px; }
.virtual-child { margin-left: 2px; width: calc(100% - 2px); padding-left: 10px; border-left: 1px solid var(--border); border-radius: 0 5px 5px 0; }
.virtual-child .tree-guide { margin-left: -10px; width: 7px; }
.tree-empty-row { display: flex; align-items: center; padding: 0 10px 0 32px; }
.game-row { position: relative; display: flex; align-items: center; gap: 5px; height: 30px; padding: 0 6px 0 2px; border-radius: 5px; color: var(--text-2); cursor: pointer; user-select: none; transition: background .12s, color .12s; }
.pin-drop-line { position: absolute; z-index: 8; left: 2px; right: 2px; height: 9px; display: block; pointer-events: none; background: var(--accent); clip-path: polygon(0 50%, 8px 0, 8px 40%, 100% 40%, 100% 60%, 8px 60%, 8px 100%); }
.pin-drop-line.before { top: -4px; }
.pin-drop-line.after { bottom: -4px; }
.chapter-row .pin-drop-line { left: 4px; right: 4px; }
.game-row:hover { background: var(--surface-2); color: var(--text); }
.game-row.is-selected { background: var(--accent-soft); color: var(--accent); }
.tree-pin { flex: 0 0 auto; color: var(--accent); opacity: .85; }
.chev { flex: 0 0 auto; width: 20px; height: 24px; display: grid; place-items: center; padding: 0; border: 0; border-radius: 4px; background: transparent; color: var(--faint); }
.chev:hover { background: color-mix(in srgb, var(--muted) 15%, transparent); color: var(--text); }
.game-folder { flex: 0 0 auto; color: var(--muted); }
.game-row.is-selected .game-folder { color: var(--accent); }
.game-name { flex: 1; min-width: 0; font-size: 11px; font-weight: 550; }
.game-count { flex: 0 0 auto; color: var(--faint); font-size: 9px; padding-right: 2px; }
.children { margin-left: 16px; border-left: 1px solid var(--border); padding-left: 4px; }
.chapter-row { position: relative; display: flex; align-items: center; gap: 5px; width: 100%; height: 28px; padding: 0 7px 0 4px; border: 0; border-radius: 5px; background: transparent; color: var(--text-2); text-align: left; font-size: 10.5px; transition: background .12s, color .12s; }
.chapter-row[draggable='true'] { user-select: none; }
.chapter-row:hover { background: var(--surface-2); color: var(--text); }
.chapter-row.is-selected { background: var(--accent-soft); color: var(--accent); }
.chapter-row.is-pinned:not(.is-selected) { background: color-mix(in srgb, var(--accent-soft) 65%, transparent); color: var(--accent-2); font-weight: 550; }
.tree-guide { width: 8px; height: 1px; flex: 0 0 auto; background: var(--border); margin-left: -4px; }
.chapter-icon { flex: 0 0 auto; color: var(--faint); }
.chapter-row.is-selected .chapter-icon { color: var(--accent); }
.chapter-name { flex: 1; min-width: 0; }
.chapter-lines { flex: 0 0 auto; color: var(--faint); font-family: var(--font-mono); font-size: 8px; }
.read-dot { flex: 0 0 auto; width: 5px; height: 5px; border-radius: 50%; background: var(--accent); box-shadow: 0 0 0 2px var(--accent-soft); }
.char-fav { flex: 0 0 auto; color: var(--accent); }
.char-row .chapter-lines { min-width: 24px; text-align: right; }
.tree-empty { padding: 12px 10px; color: var(--faint); font-size: 10px; }
.tree-empty.large { text-align: center; padding-top: 35px; }
.side-empty { display: flex; flex-direction: column; align-items: center; text-align: center; gap: 6px; padding: 45px 15px 20px; color: var(--muted); }
.side-empty svg { color: var(--faint); margin-bottom: 3px; }
.side-empty strong { font-size: 11.5px; font-weight: 550; color: var(--text); }
.side-empty p { font-size: 10px; line-height: 1.8; }
.side-foot { flex: 0 0 auto; display: flex; justify-content: space-between; align-items: center; height: 28px; padding: 0 12px; border-top: 1px solid var(--border); color: var(--faint); font-size: 9px; }
</style>
