<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  BarChart3, BookOpen, Download, FolderPlus, Info, MessageSquare, Moon, PanelLeftOpen, PanelRightOpen,
  RefreshCw, Settings, Sparkles, Sun, TriangleAlert, Users, X,
} from 'lucide-vue-next'
import { api, ApiError, errorMessage } from '../api'
import { appState, applyV3Theme, resetAppearanceColors, setNightColor, setThemeAccent, v3Toast } from '../v3'
import type { BookmarkItem, BuiltScene, CharacterData, CleaningPackItem, CustomScene, GameTreeItem, LineData, ReaderGame, ReadingSnapshot } from '../types'
import WsLeftSidebar from '../components/workspace/WsLeftSidebar.vue'
import WsRightRail from '../components/workspace/WsRightRail.vue'
import ReaderPane from '../components/workspace/ReaderPane.vue'
import CharacterPane from '../components/workspace/CharacterPane.vue'
import AnalysisPane from '../components/workspace/AnalysisPane.vue'
import CleaningSidebar from '../components/workspace/CleaningSidebar.vue'
import CleaningPane from '../components/workspace/CleaningPane.vue'
import Modal from '../components/Modal.vue'
import { fitMenuPosition } from '../menuPosition'

type Mode = 'clean' | 'dialogue' | 'character' | 'analysis'
type RailTab = 'scenes' | 'bookmarks'
type RailSort = 'work' | 'name-asc' | 'name-desc' | 'updated-desc' | 'created-desc'
type PinEntityKind = 'game' | 'chapter' | 'character' | 'scene' | 'bookmark'
interface PinTarget { kind: 'game' | 'chapter' | 'character'; gameId: string; id: string; name: string; pinned: boolean }
interface PinOrderPayload { kind: PinEntityKind; gameId?: string; ids: string[] }
interface ContextMenuState { x: number; y: number; kind: 'game' | 'chapter'; gameId: string; chapterId?: string; name: string; pinned?: boolean }
interface ImportState { open: boolean; path: string; loading: boolean; error: string; issues: any[]; result: any }
const RAIL_PAGE_SIZE = 40

const mode = ref<Mode>('dialogue')
const treeGames = ref<GameTreeItem[]>([])
const chaptersByGame = ref<Record<string, BuiltScene[]>>({})
const games = computed<ReaderGame[]>(() => treeGames.value.map((g) => ({ ...g, scenes: chaptersByGame.value[g.id] || [] })))
const charactersByGame = ref<Record<string, CharacterData[]>>({})
const expanded = ref<string[]>([])
const selectedGameId = ref('')
const selectedChapterId = ref<string | null>(null)
const selectedCharacterId = ref<string | null>(null)
const activeSceneId = ref<string | null>(null)
const progressByChapter = ref<Record<string, string>>({})
const readerPaneRef = ref<any>(null)
const pendingRestoreState = ref<ReadingSnapshot | null>(null)
const focusLineUid = ref<string | null>(null)
const focusNonce = ref(0)
const restoreSearch = ref<{ q: string; searchBy: 'text' | 'character' } | null>(null)
const readerNonce = ref(0)
const markersNonce = ref(0)
const leftCollapsed = ref(false)
const rightCollapsed = ref(false)
const selectedAnalysisChapterIds = ref<string[]>([])
const analysisAnchorId = ref<string | null>(null)
const cleaningPacks = ref<CleaningPackItem[]>([])
const selectedCleaningPackId = ref('')
const cleaningPacksLoading = ref(false)
const selectedCleaningPack = computed(() => cleaningPacks.value.find((p) => p.id === selectedCleaningPackId.value) || null)
const sidebarFileDragActive = ref(false)
let sidebarFileDragDepth = 0
const settingsOpen = ref(false)
const showNarrationLabel = ref(localStorage.getItem('mujian:v3:showNarrationLabel') === '1')
const showSceneBackground = ref(localStorage.getItem('mujian:v3:showSceneBackground') === '1')
watch(showNarrationLabel, (v) => { try { localStorage.setItem('mujian:v3:showNarrationLabel', v ? '1' : '0') } catch {} })
watch(showSceneBackground, (v) => { try { localStorage.setItem('mujian:v3:showSceneBackground', v ? '1' : '0') } catch {} })
const booting = ref(true)
const appVersion = ref('—')
const updateInfo = ref<{ currentVersion: string; latestVersion: string; available: boolean; channel: string } | null>(null)
const updateBusy = ref(false)
const updateMessage = ref('')
const desktopUpdateSupported = computed(() => !!window.mujian?.checkUpdate)
let startupWatchStopped = false
let stateSaveTimer: number | undefined
let pendingStateWrite: ReadingSnapshot | null = null
let stateWriteChain: Promise<void> = Promise.resolve()
let pinToggleBusy = false
const bootError = ref('')
const contextMenu = ref<ContextMenuState | null>(null)
const ctxMenuEl = ref<HTMLElement | null>(null)
const ctxMenuReady = ref(false)
const renameDialog = ref<{ kind: 'game' | 'chapter'; gameId: string; chapterId?: string; value: string; saving: boolean; error: string } | null>(null)
const deleteDialog = ref<{ kind: 'game' | 'chapter'; gameId: string; chapterId?: string; name: string; detail: string; deleteUserData: boolean; saving: boolean; error: string } | null>(null)
const importDialog = ref<ImportState>({ open: false, path: '', loading: false, error: '', issues: [], result: null })
const exportDialog = ref<{ gameId: string; name: string; path: string; saving: boolean; error: string } | null>(null)
const cleaningRenameDialog = ref<{ id: string; value: string; saving: boolean; error: string } | null>(null)

const railTab = ref<RailTab>('scenes')
const railQuery = ref('')
const railSort = ref<RailSort>('work')
const scenes = ref<CustomScene[]>([])
const bookmarks = ref<BookmarkItem[]>([])
const railTotals = ref<Record<RailTab, number>>({ scenes: 0, bookmarks: 0 })
const railHasMore = ref<Record<RailTab, boolean>>({ scenes: false, bookmarks: false })
const railLoading = ref(false)
const charLoading = ref<Record<string, boolean>>({})
const chapterLoading = ref<Record<string, boolean>>({})
const chapterPromises = new Map<string, Promise<void>>()
const charPromises = new Map<string, Promise<void>>()
let railSeq = 0
let railDebounce: number | undefined

const selectedGame = computed(() => games.value.find((g) => g.id === selectedGameId.value) || null)
const selectedChapter = computed(() => selectedGame.value?.scenes.find((s) => s.id === selectedChapterId.value) || null)
const readerKey = computed(() => `${selectedGameId.value}:${selectedChapterId.value || 'overview'}:${readerNonce.value}`)
const analysisScopeType = computed<'game' | 'scene' | 'chapters' | 'custom_scene'>(() => {
  if (activeSceneId.value) return 'custom_scene'
  const n = selectedAnalysisChapterIds.value.length
  if (n > 1) return 'chapters'
  if (n === 1) return 'scene'
  return selectedChapterId.value ? 'scene' : 'game'
})
const analysisScopeId = computed(() => {
  if (activeSceneId.value) return activeSceneId.value
  const n = selectedAnalysisChapterIds.value.length
  if (n === 1) return selectedAnalysisChapterIds.value[0]
  if (n > 1) return selectedAnalysisChapterIds.value.join(',')
  return selectedChapterId.value || selectedGameId.value
})
const currentModeLabel = computed(() => mode.value === 'dialogue' ? '对白' : mode.value === 'character' ? '角色' : '分析')
const breadcrumb = computed(() => {
  if (!selectedGame.value) return '幕间'
  const bits = [selectedGame.value.display_name]
  if (mode.value === 'dialogue' && selectedChapter.value) bits.push(selectedChapter.value.name)
  if (mode.value === 'character') bits.push(selectedCharacterId.value ? (charactersByGame.value[selectedGameId.value]?.find((c) => c.id === selectedCharacterId.value)?.name || '人物') : '角色总览')
  if (mode.value === 'analysis') bits.push(activeSceneId.value ? (scenes.value.find((s) => s.id === activeSceneId.value)?.name || '场景分析') : selectedChapter.value ? selectedChapter.value.name : '整部作品')
  return bits.join(' / ')
})
const hasDesktopBridge = computed(() => typeof window !== 'undefined' && !!window.mujian?.pickFolder)

async function ensureChapters(gid: string, force = false): Promise<void> {
  if (!gid) return
  if (!force && chaptersByGame.value[gid]) return
  if (!force && chapterPromises.has(gid)) return chapterPromises.get(gid)!
  chapterLoading.value = { ...chapterLoading.value, [gid]: true }
  const promise = (async () => {
    try {
      const res = await api.get<{ items: BuiltScene[] }>(`/api/games/${gid}/chapters`)
      chaptersByGame.value = { ...chaptersByGame.value, [gid]: res.items }
      const next = { ...progressByChapter.value }
      for (const ch of res.items) {
        if (ch.progress_line_uid) next[ch.id] = ch.progress_line_uid
        else delete next[ch.id]
      }
      progressByChapter.value = next
    } catch (e) { v3Toast(errorMessage(e), 'error') }
    finally {
      chapterPromises.delete(gid)
      chapterLoading.value = { ...chapterLoading.value, [gid]: false }
    }
  })()
  chapterPromises.set(gid, promise)
  return promise
}
function invalidateChapters(gid: string) {
  if (chaptersByGame.value[gid]) {
    const next = { ...chaptersByGame.value }
    delete next[gid]
    chaptersByGame.value = next
  }
}
async function loadCharacters(gid: string, force = false): Promise<void> {
  if (!gid) return
  if (!force && charactersByGame.value[gid]) return
  if (!force && charPromises.has(gid)) return charPromises.get(gid)!
  charLoading.value = { ...charLoading.value, [gid]: true }
  const promise = (async () => {
    try {
      const res = await api.get<{ items: CharacterData[] }>(`/api/games/${gid}/characters`)
      charactersByGame.value = { ...charactersByGame.value, [gid]: res.items }
    } catch (e) { v3Toast(errorMessage(e), 'error') }
    finally {
      charPromises.delete(gid)
      charLoading.value = { ...charLoading.value, [gid]: false }
    }
  })()
  charPromises.set(gid, promise)
  return promise
}
async function loadRail(reset = true): Promise<void> {
  const tab = railTab.value
  const seq = ++railSeq
  if (reset) {
    if (tab === 'scenes') scenes.value = []
    else bookmarks.value = []
    railTotals.value = { ...railTotals.value, [tab]: 0 }
    railHasMore.value = { ...railHasMore.value, [tab]: false }
  }
  railLoading.value = true
  try {
    const offset = reset ? 0 : (tab === 'scenes' ? scenes.value.length : bookmarks.value.length)
    const res = await api.get<{ items: any[]; total: number; has_more: boolean }>(`/api/library/rail/${tab}`, {
      q: railQuery.value.trim(), sort: railSort.value, offset, limit: RAIL_PAGE_SIZE,
    })
    if (seq !== railSeq || tab !== railTab.value) return
    if (tab === 'scenes') scenes.value = reset ? res.items : [...scenes.value, ...res.items]
    else bookmarks.value = reset ? res.items : [...bookmarks.value, ...res.items]
    railTotals.value = { ...railTotals.value, [tab]: res.total }
    railHasMore.value = { ...railHasMore.value, [tab]: res.has_more }
  } catch (e) { if (seq === railSeq) v3Toast(errorMessage(e), 'error') }
  finally { if (seq === railSeq) railLoading.value = false }
}
function scheduleRailReload() {
  if (railDebounce) window.clearTimeout(railDebounce)
  railDebounce = window.setTimeout(() => { void loadRail(true) }, 220)
}
async function onRailLoadMore() {
  if (railLoading.value || !railHasMore.value[railTab.value]) return
  await loadRail(false)
}
watch(railQuery, scheduleRailReload)
watch([railTab, railSort], () => {
  if (railDebounce) window.clearTimeout(railDebounce)
  void loadRail(true)
})

async function loadCleaningPacks() {
  cleaningPacksLoading.value = true
  try {
    const res = await api.get<{ items: CleaningPackItem[] }>('/api/cleaning/packs')
    cleaningPacks.value = res.items
    if (!res.items.some((p) => p.id === selectedCleaningPackId.value)) selectedCleaningPackId.value = res.items[0]?.id || ''
  } catch (e) { v3Toast(errorMessage(e), 'error') }
  finally { cleaningPacksLoading.value = false }
}
async function selectCleaningPack(id: string) {
  selectedCleaningPackId.value = id
  const item = cleaningPacks.value.find((p) => p.id === id)
  if (!item?.is_new) return
  try {
    const res = await api.patch<{ pack: CleaningPackItem; items: CleaningPackItem[] }>(`/api/cleaning/packs/${encodeURIComponent(id)}`, { seen: true })
    cleaningPacks.value = res.items
  } catch { /* 标记失败不影响选择 */ }
}
async function addCleaningPack(payload: { fileName: string; contentBase64: string }) {
  try {
    const res = await api.post<{ pack: CleaningPackItem; items: CleaningPackItem[] }>('/api/cleaning/packs', { content_base64: payload.contentBase64 })
    cleaningPacks.value = res.items
    selectedCleaningPackId.value = res.pack.id
    v3Toast('已添加清洗包')
  } catch (e) { v3Toast(errorMessage(e), 'error', 5200) }
}
async function addCleaningPackFromPath(path: string) {
  try {
    const res = await api.post<{ pack: CleaningPackItem; items: CleaningPackItem[] }>('/api/cleaning/packs', { source_path: path })
    cleaningPacks.value = res.items
    selectedCleaningPackId.value = res.pack.id
    v3Toast('已添加清洗包')
  } catch (e) { v3Toast(errorMessage(e), 'error', 5200) }
}
async function deleteCleaningPack(id: string) {
  try {
    const res = await api.delete<{ items: CleaningPackItem[] }>(`/api/cleaning/packs/${encodeURIComponent(id)}`)
    cleaningPacks.value = res.items
    if (selectedCleaningPackId.value === id) selectedCleaningPackId.value = res.items[0]?.id || ''
    v3Toast('清洗包已删除', 'info')
  } catch (e) { v3Toast(errorMessage(e), 'error') }
}
function openCleaningRename(payload: { id: string; name: string }) {
  cleaningRenameDialog.value = { id: payload.id, value: payload.name, saving: false, error: '' }
}
async function submitCleaningRename() {
  const d = cleaningRenameDialog.value
  if (!d || d.saving) return
  const value = d.value.trim()
  if (!value) { d.error = '清洗包名称不能为空。'; return }
  d.saving = true; d.error = ''
  try {
    const res = await api.patch<{ pack: CleaningPackItem; items: CleaningPackItem[] }>(`/api/cleaning/packs/${encodeURIComponent(d.id)}`, { name: value })
    cleaningPacks.value = res.items
    cleaningRenameDialog.value = null
    v3Toast('清洗包已重命名')
  } catch (e) { d.error = errorMessage(e) }
  finally { if (cleaningRenameDialog.value) cleaningRenameDialog.value.saving = false }
}
async function reorderCleaningPacks(ids: string[]) {
  try {
    const res = await api.put<{ items: CleaningPackItem[] }>('/api/cleaning/packs/order', { ids })
    cleaningPacks.value = res.items
  } catch (e) { v3Toast(errorMessage(e), 'error'); void loadCleaningPacks() }
}
async function exportCleaningTemplate() {
  let target = ''
  try {
    if (window.mujian?.pickFolder) target = await window.mujian.pickFolder('选择导出基础模板的文件夹') || ''
    else target = window.prompt('导出基础模板到哪个文件夹？') || ''
  } catch { target = '' }
  if (!target.trim()) return
  try {
    const res = await api.post<{ export_path: string }>('/api/cleaning/templates/export', { target_dir: target.trim() })
    v3Toast('基础模板已导出', 'success')
  } catch (e) { v3Toast(errorMessage(e), 'error', 5200) }
}
async function onCleaningLoaded(payload: { gameId: string; displayName: string }) {
  try {
    await reloadAll(payload.gameId, true)
    mode.value = 'dialogue'
    selectedGameId.value = payload.gameId
    selectedChapterId.value = null
    selectedCharacterId.value = null
    activeSceneId.value = null
    selectedAnalysisChapterIds.value = []
    analysisAnchorId.value = null
    focusLineUid.value = null
    restoreSearch.value = null
    readerNonce.value++
    if (!expanded.value.includes(payload.gameId)) expanded.value = [...expanded.value, payload.gameId]
    persistLast()
  } catch (e) { v3Toast(errorMessage(e), 'error') }
}

async function reloadGames(preferGameId?: string, forceChapterReload = false): Promise<void> {
  const res = await api.get<{ items: GameTreeItem[] }>('/api/library/tree')
  treeGames.value = res.items
  const ids = new Set(res.items.map((g) => g.id))
  // 删除 / 重导作品后，已展开列表里可能残留旧 id；切模式时遍历它会请求不存在的作品。
  expanded.value = expanded.value.filter((id) => ids.has(id))
  const nextCh = { ...chaptersByGame.value }
  for (const key of Object.keys(nextCh)) if (!ids.has(key)) delete nextCh[key]
  chaptersByGame.value = nextCh
  const nextChars = { ...charactersByGame.value }
  for (const key of Object.keys(nextChars)) if (!ids.has(key)) delete nextChars[key]
  charactersByGame.value = nextChars
  const oldSelected = selectedGameId.value
  if (preferGameId && ids.has(preferGameId)) {
    selectedGameId.value = preferGameId; selectedChapterId.value = null; selectedCharacterId.value = null
    activeSceneId.value = null; focusLineUid.value = null; restoreSearch.value = null; readerNonce.value++
  } else if (!ids.has(oldSelected)) {
    selectedGameId.value = res.items[0]?.id || ''
    selectedChapterId.value = null; selectedCharacterId.value = null; activeSceneId.value = null
    focusLineUid.value = null; restoreSearch.value = null; readerNonce.value++
  }
  if (selectedGameId.value && !expanded.value.includes(selectedGameId.value)) expanded.value = [...expanded.value, selectedGameId.value]
  if (selectedGameId.value) {
    await ensureChapters(selectedGameId.value, forceChapterReload)
    if (mode.value === 'character') await loadCharacters(selectedGameId.value)
  }
  if (mode.value === 'character') {
    for (const gid of expanded.value) void loadCharacters(gid)
  }
  if (selectedChapterId.value && !chaptersByGame.value[selectedGameId.value]?.some((s) => s.id === selectedChapterId.value)) {
    selectedChapterId.value = null; focusLineUid.value = null
  }
  if (selectedCharacterId.value && !(charactersByGame.value[selectedGameId.value] || []).some((c) => c.id === selectedCharacterId.value)) selectedCharacterId.value = null
  if (selectedAnalysisChapterIds.value.length) {
    const valid = new Set((chaptersByGame.value[selectedGameId.value] || []).map((s) => s.id))
    const filtered = selectedAnalysisChapterIds.value.filter((id) => valid.has(id))
    if (filtered.length !== selectedAnalysisChapterIds.value.length) selectedAnalysisChapterIds.value = filtered
    if (analysisAnchorId.value && !valid.has(analysisAnchorId.value)) analysisAnchorId.value = filtered[0] || null
  }
}
async function reloadAll(preferGameId?: string, forceChapterReload = false): Promise<void> {
  try {
    await Promise.all([reloadGames(preferGameId, forceChapterReload), loadRail(true)])
    if (activeSceneId.value) {
      try { await api.get(`/api/custom-scenes/${activeSceneId.value}`) }
      catch { activeSceneId.value = null }
    }
    bootError.value = ''
  } catch (e) { bootError.value = errorMessage(e); v3Toast(bootError.value, 'error') }
}
type LastReadingPoint = { game_id?: string; scene_id?: string | null; line_uid?: string | null }
function baseReadingSnapshot(gameId: string, chapterId: string | null): ReadingSnapshot {
  return {
    game_id: gameId, chapter_id: chapterId,
    scroll_line_uid: null, scroll_line_ratio: 0.5, scroll_top: null, cursor_line_uid: null,
  }
}
function queueReadingSnapshot(snapshot: ReadingSnapshot): void {
  pendingStateWrite = snapshot
  if (stateSaveTimer) window.clearTimeout(stateSaveTimer)
  stateSaveTimer = window.setTimeout(() => {
    stateSaveTimer = undefined
    const pending = pendingStateWrite
    pendingStateWrite = null
    if (pending) void writeReadingSnapshot(pending)
  }, 80)
}
function writeReadingSnapshot(snapshot: ReadingSnapshot): Promise<void> {
  stateWriteChain = stateWriteChain.catch(() => {}).then(async () => {
    try { await api.put('/api/reading/state', snapshot) } catch { /* 下次状态变化或关闭前再次尝试 */ }
  })
  return stateWriteChain
}
function onReadingStateChanged(snapshot: ReadingSnapshot): void {
  if (snapshot.game_id !== selectedGameId.value || snapshot.chapter_id !== selectedChapterId.value) return
  if (pendingRestoreState.value && pendingRestoreState.value.game_id === snapshot.game_id
    && pendingRestoreState.value.chapter_id === snapshot.chapter_id) pendingRestoreState.value = null
  if (snapshot.chapter_id && snapshot.scroll_line_uid) {
    progressByChapter.value = { ...progressByChapter.value, [snapshot.chapter_id]: snapshot.scroll_line_uid }
  }
  queueReadingSnapshot(snapshot)
}
async function flushReadingState(): Promise<void> {
  if (stateSaveTimer) { window.clearTimeout(stateSaveTimer); stateSaveTimer = undefined }
  if (pendingStateWrite) {
    const pending = pendingStateWrite
    pendingStateWrite = null
    void writeReadingSnapshot(pending)
  }
  let current: ReadingSnapshot | null = null
  if (mode.value === 'dialogue' && selectedGameId.value) {
    if (selectedChapterId.value) {
      const measured = readerPaneRef.value?.measureReadingState?.() as ReadingSnapshot | null | undefined
      current = measured && measured.game_id === selectedGameId.value && measured.chapter_id === selectedChapterId.value
        ? measured : baseReadingSnapshot(selectedGameId.value, selectedChapterId.value)
    } else {
      current = baseReadingSnapshot(selectedGameId.value, null)
    }
  }
  if (current) await writeReadingSnapshot(current)
  else await stateWriteChain
}
async function loadReadingSnapshot(): Promise<ReadingSnapshot | null> {
  try {
    const res = await api.get<{ state?: ReadingSnapshot | null }>('/api/reading/state/latest')
    if (res.state) return res.state
  } catch { /* 旧后端或未迁移数据库：退回旧阅读进度 */ }
  try {
    const res = await api.get<{ progress?: LastReadingPoint | null }>('/api/reading/latest')
    const progress = res.progress
    if (progress?.game_id && progress.scene_id && progress.line_uid) {
      return {
        ...baseReadingSnapshot(progress.game_id, progress.scene_id),
        scroll_line_uid: progress.line_uid,
      }
    }
  } catch { /* 没有阅读记录 */ }
  return null
}
async function resumeLastReading(snapshot: ReadingSnapshot | null): Promise<void> {
  const gid = selectedGameId.value
  if (!gid || selectedChapterId.value || activeSceneId.value) return
  try {
    let restore = snapshot && snapshot.game_id === gid ? snapshot : null
    if (!restore) {
      const res = await api.get<{ progress?: { scene_id?: string | null; line_uid?: string | null } | null }>(`/api/games/${gid}/progress`)
      const progress = res.progress
      if (progress?.scene_id && progress.line_uid) {
        restore = { ...baseReadingSnapshot(gid, progress.scene_id), scroll_line_uid: progress.line_uid }
      }
    }
    if (!restore?.chapter_id) return
    const chapters = chaptersByGame.value[gid] || []
    if (!chapters.some((ch) => ch.id === restore.chapter_id)) return
    if (restore.scroll_line_uid) {
      progressByChapter.value = { ...progressByChapter.value, [restore.chapter_id]: restore.scroll_line_uid }
    }
    pendingRestoreState.value = restore
    selectedChapterId.value = restore.chapter_id
    selectedCharacterId.value = null
    readerNonce.value++
  } catch { /* 没有进度或接口失败时保持作品总览 */ }
}
async function boot() {
  booting.value = true; bootError.value = ''
  try {
    const snapshot = await loadReadingSnapshot()
    await reloadAll(snapshot?.game_id)
    await resumeLastReading(snapshot)
  }
  catch (e) { bootError.value = errorMessage(e) }
  finally { booting.value = false }
}
async function watchStartupRefresh() {
  try {
    const first = await api.get<{ startup_phase?: string }>('/api/health')
    if (!first.startup_phase || first.startup_phase === 'done') return
    while (!startupWatchStopped) {
      await new Promise((resolve) => window.setTimeout(resolve, 500))
      if (startupWatchStopped) return
      let status: { phase?: string; errors?: string[] }
      try { status = await api.get<{ phase?: string; errors?: string[] }>('/api/startup-status') }
      catch { return }
      if (status.phase === 'done') {
        // 不传 preferGameId：启动维护完成后只刷新数据，不清掉已恢复的章节/阅读点。
        await reloadAll(undefined, true)
        if (status.errors?.length) v3Toast('后台整理完成，但有部分数据未能载入', 'error', 5200)
        return
      }
    }
  } catch { /* 老版本后端没有启动状态接口时保持静默 */ }
}
function persistLast() { try { if (selectedGameId.value) localStorage.setItem('mujian:v3:last-game', selectedGameId.value) } catch {} }

function captureReadingReturnState() {
  const live = readerPaneRef.value?.measureReadingState?.() as ReadingSnapshot | null
  if (live && live.game_id === selectedGameId.value && live.chapter_id) pendingRestoreState.value = live
}

function setMode(m: Mode) {
  if (mode.value === m) return
  if (mode.value === 'dialogue' && m !== 'dialogue') captureReadingReturnState()
  if (m === 'analysis') {
    if (selectedChapterId.value && chaptersByGame.value[selectedGameId.value]?.some((s) => s.id === selectedChapterId.value)) {
      selectedAnalysisChapterIds.value = [selectedChapterId.value]
      analysisAnchorId.value = selectedChapterId.value
    } else if (selectedAnalysisChapterIds.value.some((id) => !chaptersByGame.value[selectedGameId.value]?.some((s) => s.id === id))) {
      selectedAnalysisChapterIds.value = []
      analysisAnchorId.value = null
    }
  } else if (m === 'dialogue') {
    if (pendingRestoreState.value && pendingRestoreState.value.game_id === selectedGameId.value && pendingRestoreState.value.chapter_id) {
      selectedChapterId.value = pendingRestoreState.value.chapter_id
    } else if (selectedAnalysisChapterIds.value.length) {
      const ids = selectedAnalysisChapterIds.value
      selectedChapterId.value = selectedChapterId.value && ids.includes(selectedChapterId.value) ? selectedChapterId.value : ids[0]
    }
  }
  mode.value = m; contextMenu.value = null; restoreSearch.value = null; focusLineUid.value = null
  if (m === 'character') {
    selectedCharacterId.value = null
    void loadCharacters(selectedGameId.value)
    for (const gid of expanded.value) if (treeGames.value.some((g) => g.id === gid)) void loadCharacters(gid)
  } else if (m === 'clean') {
    activeSceneId.value = null
    void loadCleaningPacks()
  } else {
    activeSceneId.value = null
    void ensureChapters(selectedGameId.value)
    for (const gid of expanded.value) if (treeGames.value.some((g) => g.id === gid)) void ensureChapters(gid)
  }
}
function toggleTheme() { applyV3Theme(appState.theme === 'light' ? 'dark' : 'light') }
function onAccentInput(theme: 'light' | 'dark', e: Event) { setThemeAccent(theme, (e.target as HTMLInputElement).value) }
function onNightInput(e: Event) { setNightColor((e.target as HTMLInputElement).value) }
function resetColors() { resetAppearanceColors(); v3Toast('已恢复默认配色') }
function selectGame(gid: string) {
  selectedGameId.value = gid; selectedChapterId.value = null; selectedCharacterId.value = null; activeSceneId.value = null
  selectedAnalysisChapterIds.value = []; analysisAnchorId.value = null
  pendingRestoreState.value = null
  focusLineUid.value = null; restoreSearch.value = null; readerNonce.value++
  if (!expanded.value.includes(gid)) expanded.value = [...expanded.value, gid]
  if (mode.value === 'character') void loadCharacters(gid)
  else void ensureChapters(gid)
  persistLast()
  if (mode.value === 'dialogue') queueReadingSnapshot(baseReadingSnapshot(gid, null))
}
function selectChapter(gid: string, cid: string) {
  const sameChapter = selectedGameId.value === gid && selectedChapterId.value === cid && mode.value === 'dialogue'
  selectedGameId.value = gid; selectedChapterId.value = cid; selectedCharacterId.value = null; activeSceneId.value = null
  selectedAnalysisChapterIds.value = []; analysisAnchorId.value = null
  pendingRestoreState.value = null
  focusLineUid.value = null; restoreSearch.value = null
  if (sameChapter) readerNonce.value++
  if (!expanded.value.includes(gid)) expanded.value = [...expanded.value, gid]
  void ensureChapters(gid)
  persistLast()
  if (mode.value === 'dialogue') queueReadingSnapshot(baseReadingSnapshot(gid, cid))
}
function selectAnalysisChapter(payload: { gameId: string; chapterId: string }) {
  pendingRestoreState.value = null
  selectedGameId.value = payload.gameId; selectedChapterId.value = null; selectedCharacterId.value = null; activeSceneId.value = null
  selectedAnalysisChapterIds.value = [payload.chapterId]; analysisAnchorId.value = payload.chapterId
  if (!expanded.value.includes(payload.gameId)) expanded.value = [...expanded.value, payload.gameId]
  void ensureChapters(payload.gameId)
  persistLast()
}
function toggleAnalysisChapter(payload: { gameId: string; chapterId: string }) {
  pendingRestoreState.value = null
  if (selectedGameId.value !== payload.gameId) {
    selectedGameId.value = payload.gameId; selectedChapterId.value = null; selectedCharacterId.value = null; activeSceneId.value = null
    selectedAnalysisChapterIds.value = []
    if (!expanded.value.includes(payload.gameId)) expanded.value = [...expanded.value, payload.gameId]
    void ensureChapters(payload.gameId)
  }
  const set = new Set(selectedAnalysisChapterIds.value)
  if (set.has(payload.chapterId)) set.delete(payload.chapterId)
  else set.add(payload.chapterId)
  const order = new Map((chaptersByGame.value[payload.gameId] || []).map((s, i) => [s.id, i]))
  selectedAnalysisChapterIds.value = [...set].sort((a, b) => (order.get(a) ?? 9999) - (order.get(b) ?? 9999))
  analysisAnchorId.value = payload.chapterId
  activeSceneId.value = null; selectedChapterId.value = null; selectedCharacterId.value = null
  persistLast()
}
function selectAnalysisRange(payload: { gameId: string; chapterIds: string[] }) {
  pendingRestoreState.value = null
  selectedGameId.value = payload.gameId; selectedChapterId.value = null; selectedCharacterId.value = null; activeSceneId.value = null
  selectedAnalysisChapterIds.value = [...payload.chapterIds]
  if (!expanded.value.includes(payload.gameId)) expanded.value = [...expanded.value, payload.gameId]
  void ensureChapters(payload.gameId)
  persistLast()
}
function selectCharacter(gid: string, cid: string | null) {
  selectedGameId.value = gid; selectedCharacterId.value = cid
  if (!expanded.value.includes(gid)) expanded.value = [...expanded.value, gid]
  void loadCharacters(gid)
}
function onViewCharacter(payload: { gameId: string; characterId: string }) {
  if (mode.value === 'dialogue') captureReadingReturnState()
  selectedGameId.value = payload.gameId
  selectedCharacterId.value = payload.characterId
  activeSceneId.value = null
  selectedAnalysisChapterIds.value = []
  analysisAnchorId.value = null
  mode.value = 'character'
  contextMenu.value = null
  if (!expanded.value.includes(payload.gameId)) expanded.value = [...expanded.value, payload.gameId]
  void loadCharacters(payload.gameId)
  persistLast()
}
function toggleExpand(gid: string) {
  const opening = !expanded.value.includes(gid)
  expanded.value = opening ? [...expanded.value, gid] : expanded.value.filter((x) => x !== gid)
  if (!opening) return
  if (mode.value === 'character') void loadCharacters(gid)
  else void ensureChapters(gid)
}
function expandAll() {
  const all = treeGames.value.map((g) => g.id)
  if (all.every((id) => expanded.value.includes(id))) { expanded.value = []; return }
  expanded.value = all
  if (mode.value === 'character') { for (const gid of all) void loadCharacters(gid) }
  else { for (const gid of all) void ensureChapters(gid) }
}
function onCharacterUpdated(ch: CharacterData) {
  const gid = selectedGameId.value
  const list = [...(charactersByGame.value[gid] || [])]
  const i = list.findIndex((c) => c.id === ch.id)
  if (i >= 0) list[i] = ch; else list.push(ch)
  charactersByGame.value = { ...charactersByGame.value, [gid]: list }
}
async function onHiddenChanged() {
  try { await reloadGames(undefined, true) }
  catch (e) { v3Toast(errorMessage(e), 'error') }
}
function onStaleProgress(p: { chapterId: string }) {
  const next = { ...progressByChapter.value }
  if (!(p.chapterId in next)) return
  delete next[p.chapterId]
  progressByChapter.value = next
}
function onProgressChanged(p: { sceneId: string; lineUid: string }) {
  progressByChapter.value = { ...progressByChapter.value, [p.sceneId]: p.lineUid }
}
async function resolveLineScene(lineUid: string, sceneId?: string): Promise<{ sceneId: string; gameId: string } | null> {
  if (sceneId) return { sceneId, gameId: selectedGameId.value }
  try {
    const res = await api.get<{ line: LineData }>(`/api/lines/${lineUid}`)
    return { sceneId: res.line.scene_id, gameId: res.line.game_id }
  } catch { return null }
}
async function jumpToLine(lineUid: string, gameId: string, sceneId: string | null | undefined, restore?: { q: string; searchBy: 'text' | 'character' } | null) {
  const resolved = await resolveLineScene(lineUid, sceneId || undefined)
  const sid = resolved?.sceneId || sceneId || ''
  const gid = gameId || selectedGameId.value
    if (!gid || !sid) { v3Toast('未找到这句台词。', 'error'); return }
    if (!treeGames.value.some((g) => g.id === gid)) { v3Toast('作品已移除，重新导入后可恢复。', 'info'); return }
  await ensureChapters(gid)
  pendingRestoreState.value = null
  mode.value = 'dialogue'
  selectedGameId.value = gid; selectedChapterId.value = sid; selectedCharacterId.value = null; activeSceneId.value = null
  selectedAnalysisChapterIds.value = []; analysisAnchorId.value = null
  restoreSearch.value = restore || null
  focusLineUid.value = lineUid; focusNonce.value++
  if (!expanded.value.includes(gid)) expanded.value = [...expanded.value, gid]
  persistLast()
}
async function onReaderOpenLine(payload: { sceneId: string; lineUid: string; restoreSearch?: { q: string; searchBy: 'text' | 'character' } }) {
  await jumpToLine(payload.lineUid, selectedGameId.value, payload.sceneId, payload.restoreSearch || null)
}
async function onOtherOpenLine(payload: { sceneId?: string; lineUid: string }) {
  await jumpToLine(payload.lineUid, selectedGameId.value, payload.sceneId || null, null)
}
function onSceneClick(sc: CustomScene) {
  if (!sc.valid) { v3Toast(sc.anchor_message || '场景引用的台词已失效。', 'error'); return }
  if (mode.value === 'analysis') {
    if (!treeGames.value.some((g) => g.id === sc.game_id)) { v3Toast('作品已移除。', 'info'); return }
    selectedGameId.value = sc.game_id; selectedChapterId.value = null; selectedCharacterId.value = null
    selectedAnalysisChapterIds.value = []; analysisAnchorId.value = null
    activeSceneId.value = sc.id
    if (!expanded.value.includes(sc.game_id)) expanded.value = [...expanded.value, sc.game_id]
    void ensureChapters(sc.game_id)
    return
  }
  const sceneId = sc.start_scene_id || sc.range?.start_line?.scene_id
  if (!sceneId) { v3Toast('无法跳到这个场景。', 'error'); return }
  void jumpToLine(sc.start_line_uid, sc.game_id, sceneId, null)
}
function onBookmarkClick(bm: BookmarkItem) {
  if (!bm.line) { v3Toast('原句不可用，收藏已保留。', 'info'); return }
  void jumpToLine(bm.line_uid, bm.game_id, bm.line.scene_id, null)
}
async function onRightChanged() {
  markersNonce.value++
  await loadRail(true)
  if (activeSceneId.value) {
    try { await api.get(`/api/custom-scenes/${activeSceneId.value}`) }
    catch { activeSceneId.value = null }
  }
}
async function onSceneCreated() { await onRightChanged() }

function openContext(payload: ContextMenuState) {
  ctxMenuReady.value = false
  contextMenu.value = { ...payload, x: payload.x, y: payload.y }
  void nextTick(() => {
    if (!contextMenu.value) return
    const pos = fitMenuPosition(ctxMenuEl.value, payload.x, payload.y)
    contextMenu.value = { ...contextMenu.value, ...pos }
    ctxMenuReady.value = true
  })
}
function startRename() {
  const c = contextMenu.value; if (!c) return
  renameDialog.value = { kind: c.kind, gameId: c.gameId, chapterId: c.chapterId, value: c.name, saving: false, error: '' }
  contextMenu.value = null
}
function beginRenameFromSidebar(kind: 'game' | 'chapter', payload: { gameId: string; name: string; chapterId?: string }) {
  renameDialog.value = { kind, gameId: payload.gameId, chapterId: payload.chapterId, value: payload.name, saving: false, error: '' }
  contextMenu.value = null
}
function onSidebarRenameGame(payload: { gameId: string; name: string }) { beginRenameFromSidebar('game', payload) }
function onSidebarRenameChapter(payload: { gameId: string; chapterId: string; name: string }) { beginRenameFromSidebar('chapter', payload) }

async function togglePinnedTarget(target: PinTarget) {
  if (pinToggleBusy) return
  pinToggleBusy = true
  const pinned = !target.pinned
  try {
    const now = new Date().toISOString()
    if (target.kind === 'game') {
      await api.patch(`/api/games/${target.gameId}`, { is_pinned: pinned })
      treeGames.value = treeGames.value.map((g) => g.id === target.gameId
        ? { ...g, is_pinned: pinned ? 1 : 0, updated_at: now } : g)
    } else if (target.kind === 'chapter') {
      await api.patch(`/api/games/${target.gameId}/chapters/${encodeURIComponent(target.id)}`, { is_pinned: pinned })
      chaptersByGame.value = {
        ...chaptersByGame.value,
        [target.gameId]: (chaptersByGame.value[target.gameId] || []).map((sc) => sc.id === target.id
          ? { ...sc, is_pinned: pinned ? 1 : 0, updated_at: now } : sc),
      }
    } else {
      await api.patch(`/api/games/${target.gameId}/characters/${encodeURIComponent(target.id)}`, { is_pinned: pinned })
      charactersByGame.value = {
        ...charactersByGame.value,
        [target.gameId]: (charactersByGame.value[target.gameId] || []).map((ch) => ch.id === target.id
          ? { ...ch, is_pinned: pinned, updated_at: now } : ch),
      }
    }
    v3Toast(pinned ? `已置顶：${target.name}` : `已取消置顶：${target.name}`, 'info')
  } catch (e) { v3Toast(errorMessage(e), 'error') }
  finally { pinToggleBusy = false }
}

async function togglePinnedFromContext() {
  const c = contextMenu.value
  if (!c) return
  contextMenu.value = null
  await togglePinnedTarget({
    kind: c.kind, gameId: c.gameId, id: c.kind === 'game' ? c.gameId : (c.chapterId || ''),
    name: c.name, pinned: !!c.pinned,
  })
}

function applyPinOrder(payload: PinOrderPayload) {
  const rank = new Map(payload.ids.map((id, index) => [id, index + 1]))
  if (payload.kind === 'game') {
    treeGames.value = treeGames.value.map((g) => rank.has(g.id) ? { ...g, pin_order: rank.get(g.id) } : g)
  } else if (payload.kind === 'chapter') {
    const gameId = payload.gameId || ''
    chaptersByGame.value = {
      ...chaptersByGame.value,
      [gameId]: (chaptersByGame.value[gameId] || []).map((sc) => rank.has(sc.id) ? { ...sc, pin_order: rank.get(sc.id) } : sc),
    }
  } else if (payload.kind === 'character') {
    const gameId = payload.gameId || ''
    charactersByGame.value = {
      ...charactersByGame.value,
      [gameId]: (charactersByGame.value[gameId] || []).map((ch) => rank.has(ch.id) ? { ...ch, pin_order: rank.get(ch.id) } : ch),
    }
  } else if (payload.kind === 'scene') {
    scenes.value = scenes.value.map((sc) => rank.has(sc.id) ? { ...sc, pin_order: rank.get(sc.id) } : sc)
  } else if (payload.kind === 'bookmark') {
    bookmarks.value = bookmarks.value.map((bm) => rank.has(bm.id) ? { ...bm, pin_order: rank.get(bm.id) } : bm)
  }
}

async function reorderPins(payload: PinOrderPayload) {
  try {
    await api.put('/api/pin-order', { kind: payload.kind, game_id: payload.gameId, ids: payload.ids })
    applyPinOrder(payload)
  } catch (e) { v3Toast(errorMessage(e), 'error') }
}
async function submitRename() {
  const d = renameDialog.value; if (!d || d.saving) return
  const name = d.value.trim(); if (!name) { d.error = '名称不能为空'; return }
  d.saving = true; d.error = ''
  try {
    if (d.kind === 'game') await api.patch(`/api/games/${d.gameId}`, { display_name: name })
    else {
      await api.patch(`/api/games/${d.gameId}/chapters/${encodeURIComponent(d.chapterId || '')}`, { name })
      invalidateChapters(d.gameId)
    }
    renameDialog.value = null
    await reloadGames()
    await loadRail(true)
    markersNonce.value++
    v3Toast('名称已保存')
  } catch (e) { d.error = errorMessage(e) }
  finally { if (renameDialog.value) renameDialog.value.saving = false }
}
function startDelete() {
  const c = contextMenu.value; if (!c) return
  if (c.kind === 'game') {
    const g = treeGames.value.find((x) => x.id === c.gameId)
    deleteDialog.value = { kind: 'game', gameId: c.gameId, name: c.name, detail: `${g?.chapter_count || 0} 个章节 · ${g?.line_count.toLocaleString() || 0} 行台词\n将从库中移除，原标准包文件不受影响。`, deleteUserData: false, saving: false, error: '' }
  } else {
    const sc = chaptersByGame.value[c.gameId]?.find((s) => s.id === c.chapterId)
    deleteDialog.value = { kind: 'chapter', gameId: c.gameId, chapterId: c.chapterId, name: c.name, detail: `${sc?.line_count.toLocaleString() || 0} 行台词\n将删除该章节，原标准包文件不受影响。`, deleteUserData: false, saving: false, error: '' }
  }
  contextMenu.value = null
}
function openExportDialog() {
  const c = contextMenu.value
  if (!c || c.kind !== 'game') return
  exportDialog.value = { gameId: c.gameId, name: c.name, path: '', saving: false, error: '' }
  contextMenu.value = null
}
async function browseExportFolder() {
  if (!window.mujian?.pickFolder) return
  const path = await window.mujian.pickFolder('选择导出位置')
  if (path && exportDialog.value) exportDialog.value = { ...exportDialog.value, path, error: '' }
}
async function submitExport() {
  const d = exportDialog.value
  if (!d || d.saving) return
  const path = d.path.trim()
  if (!path) { d.error = '请选择保存位置。'; return }
  d.saving = true; d.error = ''
  try {
    await api.post<{ export_path: string; display_name: string }>(`/api/games/${d.gameId}/export`, { target_dir: path })
    exportDialog.value = null
    v3Toast('标准包已导出', 'success')
  } catch (e) { d.error = errorMessage(e) }
  finally { if (exportDialog.value) exportDialog.value.saving = false }
}
async function confirmDelete() {
  const d = deleteDialog.value; if (!d || d.saving) return
  d.saving = true; d.error = ''
  try {
    if (d.kind === 'game') {
      await api.delete(`/api/games/${d.gameId}`, { delete_user_data: d.deleteUserData })
      const gid = d.gameId
      deleteDialog.value = null
      if (selectedGameId.value === gid) { selectedGameId.value = ''; selectedChapterId.value = null; selectedCharacterId.value = null; activeSceneId.value = null }
      delete chaptersByGame.value[gid]; delete charactersByGame.value[gid]
      await reloadAll()
      markersNonce.value++
      if (!games.value.length) { mode.value = 'clean'; leftCollapsed.value = false }
      v3Toast(d.deleteUserData ? '已删除。原标准包未修改。' : '已删除。阅读记录已保留，重新导入后可恢复。', 'info')
    } else {
      const gid = d.gameId
      await api.delete(`/api/games/${gid}/chapters/${encodeURIComponent(d.chapterId || '')}`)
      deleteDialog.value = null
      if (selectedChapterId.value === d.chapterId) { selectedChapterId.value = null; focusLineUid.value = null; readerNonce.value++ }
      invalidateChapters(gid)
      await reloadAll()
      markersNonce.value++
      if (!games.value.length) { mode.value = 'clean'; leftCollapsed.value = false }
      v3Toast('章节已删除。', 'info')
    }
  } catch (e) { d.error = errorMessage(e) }
  finally { if (deleteDialog.value) deleteDialog.value.saving = false }
}

function openImportDialog() {
  importDialog.value = { open: true, path: importDialog.value.path, loading: false, error: '', issues: [], result: null }
}
async function browseImportFolder() {
  if (!window.mujian?.pickFile) return
  const path = await window.mujian.pickFile('选择标准文本包 (.sct)', [{ name: '幕间标准文本包', extensions: ['sct'] }])
  if (path) importDialog.value = { ...importDialog.value, path, error: '', issues: [] }
}
async function submitImport() {
  const d = importDialog.value; if (d.loading) return
  const path = d.path.trim()
  if (!path) { d.error = '请选择 .sct 文件。'; return }
  d.loading = true; d.error = ''; d.issues = []; d.result = null
  try {
    const res = await api.post<any>('/api/library/import', { source_path: path })
    d.result = res
    const gid = res.game_id
    importDialog.value = { open: false, path: '', loading: false, error: '', issues: [], result: null }
    await reloadAll(gid, true)
    selectedGameId.value = gid; selectedChapterId.value = null; selectedCharacterId.value = null; activeSceneId.value = null
    selectedAnalysisChapterIds.value = []; analysisAnchorId.value = null; focusLineUid.value = null; restoreSearch.value = null
    // 导入后立即展开并打开新作品的第一个章节，保证核心区有可见内容。
    const importedChapters = chaptersByGame.value[gid] || []
    if (importedChapters.length) { selectedChapterId.value = importedChapters[0].id; readerNonce.value++ }
    if (!expanded.value.includes(gid)) expanded.value = [...expanded.value, gid]
    markersNonce.value++
    const restored = res.restored_config?.restored ? `；已恢复 ${res.restored_config.counts.custom_scenes} 个场景与 ${res.restored_config.counts.bookmarks} 个书签等配置` : ''
    v3Toast(`已导入《${res.display_name}》：${res.lines.toLocaleString()} 行、${res.scenes} 章${restored}`)
  } catch (e: any) {
    d.error = errorMessage(e)
    const detail = e instanceof ApiError ? e.detail : null
    if (detail && Array.isArray(detail.issues)) d.issues = detail.issues
  } finally { d.loading = false }
}
function closeImport() { if (!importDialog.value.loading) importDialog.value = { ...importDialog.value, open: false } }

function hasDraggedFiles(event: DragEvent): boolean {
  return Array.from(event.dataTransfer?.types || []).includes('Files')
}
function resetSidebarFileDrag() {
  sidebarFileDragDepth = 0
  sidebarFileDragActive.value = false
}
function onSidebarDragEnter(event: DragEvent) {
  if (!hasDraggedFiles(event)) return
  event.preventDefault()
  sidebarFileDragDepth += 1
  sidebarFileDragActive.value = true
}
function onSidebarDragOver(event: DragEvent) {
  if (!hasDraggedFiles(event)) return
  event.preventDefault()
  if (event.dataTransfer) event.dataTransfer.dropEffect = 'copy'
}
function onSidebarDragLeave(event: DragEvent) {
  if (!hasDraggedFiles(event)) return
  sidebarFileDragDepth = Math.max(0, sidebarFileDragDepth - 1)
  if (sidebarFileDragDepth === 0) sidebarFileDragActive.value = false
}
async function addCleaningPackFile(file: File, path: string) {
  let res: { pack: CleaningPackItem; items: CleaningPackItem[] }
  if (path) {
    res = await api.post<{ pack: CleaningPackItem; items: CleaningPackItem[] }>('/api/cleaning/packs', { source_path: path })
  } else {
    const bytes = new Uint8Array(await file.arrayBuffer())
    let binary = ''
    for (let i = 0; i < bytes.length; i += 0x8000) binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000))
    res = await api.post<{ pack: CleaningPackItem; items: CleaningPackItem[] }>('/api/cleaning/packs', { content_base64: btoa(binary) })
  }
  cleaningPacks.value = res.items
  selectedCleaningPackId.value = res.pack.id
  return res.pack
}
async function onSidebarFileDrop(event: DragEvent) {
  if (!hasDraggedFiles(event)) return
  event.preventDefault()
  resetSidebarFileDrag()
  const files = Array.from(event.dataTransfer?.files || [])
  if (!files.length) { v3Toast('没有可载入的文件', 'error'); return }
  const loadedPacks: string[] = []
  const importedGames: any[] = []
  const errors: string[] = []
  try {
    for (const file of files) {
      const lower = file.name.toLowerCase()
      const path = window.mujian?.getPathForFile?.(file) || ''
      if (lower.endsWith('.scc')) {
        try { loadedPacks.push((await addCleaningPackFile(file, path)).name) }
        catch (e) { errors.push(`${file.name}：${errorMessage(e)}`) }
      } else if (lower.endsWith('.sct')) {
        if (!path) { errors.push(`${file.name}：无法读取文件路径`); continue }
        try { importedGames.push(await api.post<any>('/api/library/import', { source_path: path })) }
        catch (e) { errors.push(`${file.name}：${errorMessage(e)}`) }
      } else {
        errors.push(`${file.name}：仅支持 .scc 清洗包或 .sct 标准包`)
      }
    }
    if (importedGames.length) {
      const last = importedGames[importedGames.length - 1]
      const gid = last.game_id
      await reloadAll(gid, true)
      selectedGameId.value = gid; selectedChapterId.value = null; selectedCharacterId.value = null; activeSceneId.value = null
      selectedAnalysisChapterIds.value = []; analysisAnchorId.value = null; focusLineUid.value = null; restoreSearch.value = null
      const importedChapters = chaptersByGame.value[gid] || []
      if (importedChapters.length) { selectedChapterId.value = importedChapters[0].id; readerNonce.value++ }
      if (!expanded.value.includes(gid)) expanded.value = [...expanded.value, gid]
      markersNonce.value++
      mode.value = 'dialogue'; leftCollapsed.value = false
    } else if (loadedPacks.length) {
      await loadCleaningPacks()
      mode.value = 'clean'; leftCollapsed.value = false
    }
    const messages: string[] = []
    if (loadedPacks.length) messages.push(`已载入 ${loadedPacks.length} 个清洗包`)
    if (importedGames.length) messages.push(`已导入 ${importedGames.length} 个标准包`)
    if (messages.length) v3Toast(messages.join('，'))
    else v3Toast(errors[0] || '无法载入：请拖入 .scc 清洗包或 .sct 标准包', 'error', 5200)
  } catch (e) {
    v3Toast(errorMessage(e), 'error', 5200)
  }
}

function closeMenus() { contextMenu.value = null; ctxMenuReady.value = false }
async function onWorkspaceKey(e: KeyboardEvent) {
  if (mode.value !== 'analysis' || !(e.ctrlKey || e.metaKey) || e.key.toLowerCase() !== 'a') return
  const t = e.target as HTMLElement | null
  if (t && ['INPUT', 'TEXTAREA', 'SELECT'].includes(t.tagName)) return
  if (!selectedGameId.value) return
  e.preventDefault()
  await ensureChapters(selectedGameId.value)
  const ids = (chaptersByGame.value[selectedGameId.value] || []).map((s) => s.id)
  selectedAnalysisChapterIds.value = ids
  if (!analysisAnchorId.value || !ids.includes(analysisAnchorId.value)) analysisAnchorId.value = ids[0] || null
  activeSceneId.value = null; selectedChapterId.value = null
}
async function loadAppVersion() {
  try {
    if (window.mujian?.getAppInfo) {
      const info = await window.mujian.getAppInfo()
      if (info.version) appVersion.value = info.version
    } else {
      const info = await api.get<{ version: string }>('/api/health')
      if (info.version) appVersion.value = info.version
    }
  } catch { appVersion.value = '—' }
}
const updateStatusText = computed(() => {
  if (updateBusy.value) return updateMessage.value || '正在检查更新…'
  if (updateMessage.value) return updateMessage.value
  return '检查 GitHub Releases 是否有新版本'
})
async function checkForUpdates() {
  if (updateBusy.value || !window.mujian?.checkUpdate) return
  updateBusy.value = true; updateMessage.value = '正在检查更新…'; updateInfo.value = null
  try {
    const info = await window.mujian.checkUpdate()
    updateInfo.value = info
    updateMessage.value = info.available ? `发现新版本 ${info.latestVersion}` : '已是最新版本'
  } catch (e) { updateMessage.value = errorMessage(e) }
  finally { updateBusy.value = false }
}
async function openUpdateRepository() {
  if (window.mujian?.openRepository) {
    try { await window.mujian.openRepository(); return }
    catch (e) { updateMessage.value = errorMessage(e); return }
  }
  window.open('https://github.com/Shirakawa-Yuui/Interlude', '_blank', 'noopener,noreferrer')
}
onMounted(async () => {
  ;(window as any).__mujianFlushReadingState = flushReadingState
  window.addEventListener('click', closeMenus)
  window.addEventListener('keydown', onWorkspaceKey)
  window.addEventListener('dragend', resetSidebarFileDrag)
  void loadAppVersion()
  try {
    await boot()
    await loadCleaningPacks()
    // 没有作品时默认进入清洗；有作品（含历史阅览记录）则进入对白并选中恢复 / 首个作品。
    mode.value = games.value.length ? 'dialogue' : 'clean'
  } catch (e) { bootError.value = errorMessage(e) }
  finally { booting.value = false; performance.mark('mujian:booted'); void watchStartupRefresh() }
})
onBeforeUnmount(() => {
  startupWatchStopped = true
  window.removeEventListener('click', closeMenus)
  window.removeEventListener('keydown', onWorkspaceKey)
  window.removeEventListener('dragend', resetSidebarFileDrag)
  if (railDebounce) window.clearTimeout(railDebounce)
  if (stateSaveTimer) window.clearTimeout(stateSaveTimer)
  delete (window as any).__mujianFlushReadingState
  railSeq++
})
</script>

<template>
  <div class="workspace-shell">
    <aside class="ribbon" aria-label="工作栏">
    <div class="ribbon-brand" title="幕间"><span>间</span></div>
      <div class="ribbon-modes">
        <button type="button" class="ribbon-btn" :class="{ 'is-active': mode === 'clean' }" title="清洗" aria-label="清洗" @click="setMode('clean')"><Sparkles :size="19" /></button>
        <button type="button" class="ribbon-btn" :class="{ 'is-active': mode === 'dialogue' }" title="对白" aria-label="对白" @click="setMode('dialogue')"><MessageSquare :size="19" /></button>
        <button type="button" class="ribbon-btn" :class="{ 'is-active': mode === 'character' }" title="角色" aria-label="角色" @click="setMode('character')"><Users :size="19" /></button>
        <button type="button" class="ribbon-btn" :class="{ 'is-active': mode === 'analysis' }" title="分析" aria-label="分析" @click="setMode('analysis')"><BarChart3 :size="19" /></button>
      </div>
      <span class="grow" />
      <button type="button" class="ribbon-btn" :title="appState.theme === 'light' ? '切换深色主题' : '切换浅色主题'" aria-label="切换主题" @click="toggleTheme"><Moon v-if="appState.theme === 'light'" :size="17" /><Sun v-else :size="17" /></button>
      <button type="button" class="ribbon-btn" title="设置" aria-label="设置" @click="settingsOpen = true"><Settings :size="17" /></button>
    </aside>

    <section class="workspace-area">
      <div class="workspace-body" :class="{ 'left-collapsed': leftCollapsed, 'right-collapsed': rightCollapsed || mode === 'clean' }">
        <div
          v-if="!leftCollapsed"
          class="left-drop-zone" :class="{ 'is-file-drag': sidebarFileDragActive }"
          @dragenter="onSidebarDragEnter" @dragover="onSidebarDragOver"
          @dragleave="onSidebarDragLeave" @drop="onSidebarFileDrop"
        >
          <CleaningSidebar
            v-if="mode === 'clean'"
            :packs="cleaningPacks" :selected-id="selectedCleaningPackId" :loading="cleaningPacksLoading"
            @select="selectCleaningPack" @add="addCleaningPack" @delete="deleteCleaningPack"
            @add-path="addCleaningPackFromPath"
            @reorder="reorderCleaningPacks" @export-template="exportCleaningTemplate" @toggle-collapse="leftCollapsed = true"
            @rename="openCleaningRename"
          />
          <WsLeftSidebar
            v-else :mode="mode" :games="games" :characters-by-game="charactersByGame"
            :expanded="expanded" :selected-game-id="selectedGameId" :selected-chapter-id="selectedChapterId"
            :selected-character-id="selectedCharacterId" :progress-by-chapter="progressByChapter"
            :selected-analysis-chapter-ids="selectedAnalysisChapterIds" :analysis-anchor-id="analysisAnchorId"
            @select-game="selectGame" @select-chapter="selectChapter" @select-character="selectCharacter"
            @select-analysis-chapter="selectAnalysisChapter" @toggle-analysis-chapter="toggleAnalysisChapter" @select-analysis-range="selectAnalysisRange"
            @toggle-expand="toggleExpand" @toggle-collapse="leftCollapsed = true" @add-game="openImportDialog"
            @expand-all="expandAll" @context-menu="openContext"
            @toggle-pin="togglePinnedTarget" @reorder-pins="reorderPins"
            @rename-game="onSidebarRenameGame" @rename-chapter="onSidebarRenameChapter"
          />
        </div>
        <main class="center-wrap">
      <div v-if="booting" class="loading-block"><span class="spinner" /> 正在加载…</div>
      <div v-else-if="bootError" class="empty-state"><div class="empty-icon"><TriangleAlert :size="23" /></div><h4>加载失败</h4><p>{{ bootError }}</p><button type="button" class="btn btn-sm btn-soft" @click="boot()"><RefreshCw :size="13" /> 重试</button></div>
          <template v-else-if="mode === 'clean'">
            <div v-if="leftCollapsed" class="mode-restore-bar">
              <button type="button" class="icon-btn sm" title="显示左侧栏" aria-label="显示左侧栏" @click="leftCollapsed = false"><PanelLeftOpen :size="15" /></button>
              <span class="restore-divider" /><span class="grow" />
            </div>
            <CleaningPane :pack="selectedCleaningPack" @loaded="onCleaningLoaded" />
          </template>
          <div v-else-if="!games.length" class="empty-state welcome-empty">
            <div class="empty-icon"><BookOpen :size="25" /></div>
              <h4>还没有作品</h4>
              <p>导入 .sct 标准文本包即可开始阅读。</p>
              <button type="button" class="btn btn-primary" @click="openImportDialog"><FolderPlus :size="14" /> 导入作品</button>
          </div>
          <template v-else-if="selectedGame">
            <div v-if="(mode === 'character' || mode === 'analysis') && (leftCollapsed || rightCollapsed)" class="mode-restore-bar">
              <button v-if="leftCollapsed" type="button" class="icon-btn sm" title="显示左侧栏" aria-label="显示左侧栏" @click="leftCollapsed = false"><PanelLeftOpen :size="15" /></button>
              <span v-if="leftCollapsed" class="restore-divider" />
              <span class="grow" />
              <span v-if="rightCollapsed" class="restore-divider" />
              <button v-if="rightCollapsed" type="button" class="icon-btn sm" title="显示右侧栏" aria-label="显示右侧栏" @click="rightCollapsed = false"><PanelRightOpen :size="15" /></button>
            </div>
            <ReaderPane
              ref="readerPaneRef"
              v-if="mode === 'dialogue'" :key="readerKey" :game="selectedGame" :chapter="selectedChapter"
              :focus-line-uid="focusLineUid" :focus-nonce="focusNonce" :restore-search="restoreSearch"
              :restore-state="pendingRestoreState"
              :progress-by-chapter="progressByChapter" :markers-nonce="markersNonce" @select-chapter="(cid: string) => selectChapter(selectedGameId, cid)"
              :show-restore-left="leftCollapsed" :show-restore-right="rightCollapsed" :show-narration-label="showNarrationLabel" :show-scene-background="showSceneBackground"
              @restore-left="leftCollapsed = false" @restore-right="rightCollapsed = false"
              @open-line="onReaderOpenLine" @scene-created="onSceneCreated" @progress-changed="onProgressChanged"
              @reading-state-changed="onReadingStateChanged" @hidden-changed="onHiddenChanged" @stale-progress="onStaleProgress"
              @bookmark-created="onRightChanged" @text-updated="onRightChanged" @view-character="onViewCharacter"
            />
            <CharacterPane
              v-else-if="mode === 'character'" :key="selectedGameId" :game="selectedGame"
              :characters="charactersByGame[selectedGameId] || []" :character-id="selectedCharacterId"
              @select-character="(cid: string | null) => selectCharacter(selectedGameId, cid)"
              @character-updated="onCharacterUpdated" @open-line="onOtherOpenLine"
            />
            <AnalysisPane
              v-else :game-id="selectedGameId" :scope-type="analysisScopeType" :scope-id="analysisScopeId"
              @open-line="(uid: string) => jumpToLine(uid, selectedGameId, null, null)"
            />
          </template>
        </main>
        <WsRightRail
          v-if="!rightCollapsed && mode !== 'clean'" :games="games" :scenes="scenes" :bookmarks="bookmarks" :tab="railTab" :query="railQuery"
          :sort-mode="railSort" :total="railTotals[railTab]" :has-more="railHasMore[railTab]" :loading="railLoading"
          @update:tab="railTab = $event as RailTab" @update:query="railQuery = $event" @update:sort-mode="railSort = $event as RailSort"
          @load-more="onRailLoadMore" @toggle-collapse="rightCollapsed = true" @scene-click="onSceneClick" @bookmark-click="onBookmarkClick" @changed="onRightChanged"
          @reorder-pins="reorderPins"
        />
      </div>
    </section>

    <div v-if="contextMenu" ref="ctxMenuEl" class="ctx-menu" :style="{ left: `${contextMenu.x}px`, top: `${contextMenu.y}px`, visibility: ctxMenuReady ? 'visible' : 'hidden' }" @click.stop>
      <button type="button" @click="togglePinnedFromContext">{{ contextMenu.kind === 'game' ? (contextMenu.pinned ? '取消置顶文件夹' : '置顶文件夹') : (contextMenu.pinned ? '取消置顶章节' : '置顶章节') }}</button>
      <button v-if="contextMenu.kind === 'game'" type="button" @click="openExportDialog">导出标准包</button>
      <button type="button" @click="startRename">重命名</button>
      <button type="button" class="danger" @click="startDelete">删除…</button>
    </div>

    <Modal v-if="renameDialog" :title="renameDialog.kind === 'game' ? '重命名游戏' : '重命名章节'" subtitle="只修改显示名称。" @close="renameDialog = null">
      <label class="field"><span class="field-label">显示名称</span><input v-model="renameDialog.value" class="input" maxlength="120" autofocus @keyup.enter="submitRename" /></label>
      <p v-if="renameDialog.error" class="form-error">{{ renameDialog.error }}</p>
      <template #footer><button type="button" class="btn" :disabled="renameDialog.saving" @click="renameDialog = null">取消</button><button type="button" class="btn btn-primary" :disabled="renameDialog.saving || !renameDialog.value.trim()" @click="submitRename">{{ renameDialog.saving ? '保存中…' : '保存' }}</button></template>
    </Modal>

    <Modal v-if="deleteDialog" :title="deleteDialog.kind === 'game' ? '删除游戏' : '删除章节'" :subtitle="deleteDialog.name" @close="!deleteDialog.saving && (deleteDialog = null)">
      <div class="delete-warning"><TriangleAlert :size="18" /><div><strong>仅删除幕间中的副本，原文件不受影响。</strong><p>{{ deleteDialog.detail }}</p></div></div>
      <label v-if="deleteDialog.kind === 'game'" class="delete-checkbox"><input v-model="deleteDialog.deleteUserData" type="checkbox" /><span><strong>同时删除阅读记录与设置</strong><small>包括场景、收藏、角色设置和阅读进度。不勾选会保留，重新导入后可恢复。</small></span></label>
      <p v-if="deleteDialog.error" class="form-error">{{ deleteDialog.error }}</p>
      <template #footer><button type="button" class="btn" :disabled="deleteDialog.saving" @click="deleteDialog = null">取消</button><button type="button" class="btn btn-danger" :disabled="deleteDialog.saving" @click="confirmDelete">{{ deleteDialog.saving ? '正在删除…' : '删除' }}</button></template>
    </Modal>

    <Modal v-if="importDialog.open" title="导入作品" subtitle="选择 .sct 标准文本包。" width="600px" @close="closeImport">
      <label class="field"><span class="field-label">标准文本包</span>
        <div class="import-path-row"><input v-model="importDialog.path" class="input mono" :readonly="hasDesktopBridge" placeholder="选择 .sct 文件" @keyup.enter="submitImport" /><button v-if="hasDesktopBridge" type="button" class="btn btn-sm btn-soft" @click="browseImportFolder">选择文件…</button></div>
        <span class="field-hint">导入时会校验文件完整性。</span>
      </label>
      <div v-if="importDialog.error" class="import-error"><TriangleAlert :size="15" /><div><strong>{{ importDialog.error }}</strong><ul v-if="importDialog.issues.length"><li v-for="(it, i) in importDialog.issues.slice(0, 8)" :key="i"><code>{{ it.file }}<template v-if="it.line">:{{ it.line }}</template><template v-if="it.field"> [{{ it.field }}]</template></code> {{ it.message }}<span v-if="it.expected">（期望 {{ it.expected }}<template v-if="it.actual !== undefined && it.actual !== null">；实际 {{ it.actual }}</template>）</span></li></ul><small v-if="importDialog.issues.length > 8">…还有 {{ importDialog.issues.length - 8 }} 个问题。</small></div></div>
      <p class="import-note"><Info :size="13" /> 导入后会复制到本地库，原文件不受影响。</p>
      <template #footer><button type="button" class="btn" :disabled="importDialog.loading" @click="closeImport">取消</button><button type="button" class="btn btn-primary" :disabled="importDialog.loading || !importDialog.path.trim()" @click="submitImport"><FolderPlus :size="14" /> {{ importDialog.loading ? '正在导入…' : '导入' }}</button></template>
    </Modal>
    <Modal v-if="exportDialog" title="导出标准包" :subtitle="exportDialog.name" width="560px" @close="!exportDialog.saving && (exportDialog = null)">
      <label class="field"><span class="field-label">保存位置</span>
        <div class="import-path-row"><input v-model="exportDialog.path" class="input mono" :readonly="hasDesktopBridge" placeholder="选择保存位置" @keyup.enter="submitExport" /><button v-if="hasDesktopBridge" type="button" class="btn btn-sm btn-soft" @click="browseExportFolder">选择文件夹…</button></div>
        <span class="field-hint">将导出为 .sct 文件，不包含收藏、场景和个人设置。</span>
      </label>
      <p v-if="exportDialog.error" class="form-error">{{ exportDialog.error }}</p>
      <p class="import-note"><Info :size="13" /> 可在「导入作品」中重新导入。</p>
      <template #footer><button type="button" class="btn" :disabled="exportDialog.saving" @click="exportDialog = null">取消</button><button type="button" class="btn btn-primary" :disabled="exportDialog.saving || !exportDialog.path.trim()" @click="submitExport"><Download :size="14" /> {{ exportDialog.saving ? '导出中…' : '导出标准包' }}</button></template>
    </Modal>
    <Modal v-if="cleaningRenameDialog" title="重命名清洗包" subtitle="只修改显示名称。" @close="!cleaningRenameDialog.saving && (cleaningRenameDialog = null)">
      <label class="field"><span class="field-label">显示名称</span><input v-model="cleaningRenameDialog.value" class="input" maxlength="120" autofocus @keyup.enter="submitCleaningRename" /></label>
      <p v-if="cleaningRenameDialog.error" class="form-error">{{ cleaningRenameDialog.error }}</p>
      <template #footer><button type="button" class="btn" :disabled="cleaningRenameDialog.saving" @click="cleaningRenameDialog = null">取消</button><button type="button" class="btn btn-primary" :disabled="cleaningRenameDialog.saving || !cleaningRenameDialog.value.trim()" @click="submitCleaningRename">{{ cleaningRenameDialog.saving ? '保存中…' : '保存' }}</button></template>
    </Modal>
    <Modal v-if="settingsOpen" title="设置" subtitle="阅读与配色" width="520px" max-height="min(80vh, 680px)" scroll-body @close="settingsOpen = false">
      <div class="settings-group">
        <p class="settings-kicker">阅读显示</p>
        <label class="settings-toggle">
          <input v-model="showNarrationLabel" type="checkbox" />
          <span><strong>显示旁白名称</strong><small>在旁白行显示“旁白”标签。</small></span>
        </label>
        <label class="settings-toggle">
          <input v-model="showSceneBackground" type="checkbox" />
          <span><strong>场景底色显示</strong><small>为场景中的台词显示底色。</small></span>
        </label>
      </div>
      <div class="settings-group">
        <p class="settings-kicker">配色</p>
        <div class="color-grid">
          <label class="color-field">
            <span class="color-field-label">浅色主题色</span>
            <span class="color-input-row"><input type="color" :value="appState.lightAccent" aria-label="浅色主题色" @input="onAccentInput('light', $event)" /><code>{{ appState.lightAccent }}</code></span>
          <small>用于浅色模式的强调色和选中状态。</small>
          </label>
          <label class="color-field">
            <span class="color-field-label">深色主题色</span>
            <span class="color-input-row"><input type="color" :value="appState.darkAccent" aria-label="深色主题色" @input="onAccentInput('dark', $event)" /><code>{{ appState.darkAccent }}</code></span>
          <small>用于深色模式的强调色和选中状态。</small>
          </label>
        </div>
        <label class="color-field color-field-wide">
          <span class="color-field-label">夜间模式背景</span>
          <span class="color-input-row"><input type="color" :value="appState.nightColor" aria-label="夜间模式背景" @input="onNightInput($event)" /><code>{{ appState.nightColor }}</code></span>
          <small>夜间模式的背景色，其他颜色会自动适配。</small>
        </label>
        <button type="button" class="btn btn-sm btn-soft" @click="resetColors">恢复默认配色</button>
      </div>
      <div class="settings-group">
        <p class="settings-kicker">关于</p>
        <div class="version-row"><span>版本</span><code>{{ appVersion }}</code></div>
      </div>
      <div class="settings-group">
        <p class="settings-kicker">更新</p>
        <p class="update-status">{{ updateStatusText }}</p>
        <p v-if="updateInfo?.available" class="update-note">
          新版本 {{ updateInfo.latestVersion }} 已发布，请前往 GitHub 仓库查看并下载。
        </p>
        <div class="update-actions">
          <button v-if="desktopUpdateSupported" type="button" class="btn btn-sm btn-soft" :disabled="updateBusy" @click="checkForUpdates">{{ updateBusy ? '检查中…' : '检查更新' }}</button>
          <button v-if="updateInfo?.available" type="button" class="btn btn-sm btn-primary" @click="openUpdateRepository">前往 GitHub 仓库</button>
        </div>
        <p v-if="!desktopUpdateSupported" class="update-note">桌面版可检查更新。</p>
      </div>
      <template #footer><button type="button" class="btn btn-primary" @click="settingsOpen = false">完成</button></template>
    </Modal>
  </div>
</template>

<style scoped>
.workspace-shell { display: flex; width: 100vw; height: 100vh; min-width: 860px; overflow: hidden; background: var(--bg); color: var(--text); }
.ribbon { flex: 0 0 46px; display: flex; flex-direction: column; align-items: center; gap: 6px; padding: 9px 0 12px; background: var(--surface-2); border-right: 1px solid var(--border); z-index: 10; }
.ribbon-brand { width: 28px; height: 28px; display: grid; place-items: center; margin-bottom: 14px; border-radius: 8px 8px 8px 3px; background: var(--accent); color: #fff; font-size: 15px; font-weight: 650; user-select: none; }
.ribbon-modes { display: flex; flex-direction: column; gap: 5px; }
.ribbon-btn { position: relative; width: 34px; height: 34px; display: grid; place-items: center; border: 0; border-radius: 7px; background: transparent; color: var(--muted); transition: background .15s, color .15s; }
.ribbon-btn:hover { background: var(--surface-3); color: var(--text); }
.ribbon-btn.is-active { background: var(--accent-soft); color: var(--accent); }
.ribbon-btn.is-active::before { content: ''; position: absolute; left: -6px; width: 2px; height: 16px; border-radius: 0 2px 2px 0; background: var(--accent); }
.workspace-area { flex: 1; min-width: 0; display: flex; flex-direction: column; min-height: 0; border-top: 1px solid var(--border-strong); }
.titlebar { flex: 0 0 37px; display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 0 10px 0 13px; background: var(--bg); border-bottom: 1px solid var(--border); }
.titlebar-left { min-width: 0; display: flex; align-items: center; gap: 6px; color: var(--muted); font-size: 10.5px; }
.titlebar-mode { color: var(--accent); font-weight: 600; }
.titlebar-slash { color: var(--faint); }
.titlebar-crumb { max-width: 620px; color: var(--text-2); font-weight: 500; }
.titlebar-right { flex: 0 0 auto; display: flex; align-items: center; gap: 5px; }
.desktop-chip { color: var(--faint); font-family: var(--font-mono); font-size: 8px; letter-spacing: .12em; padding-right: 4px; }
.workspace-body { flex: 1; min-height: 0; display: grid; grid-template-columns: 226px minmax(0, 1fr) 286px; }
.workspace-body.left-collapsed { grid-template-columns: minmax(0, 1fr) 286px; }
.workspace-body.right-collapsed { grid-template-columns: 226px minmax(0, 1fr); }
.workspace-body.left-collapsed.right-collapsed { grid-template-columns: minmax(0, 1fr); }
.left-drop-zone { position: relative; display: flex; flex-direction: column; min-width: 0; min-height: 0; }
.left-drop-zone > :deep(.cleaning-sidebar), .left-drop-zone > :deep(.left-sidebar) { flex: 1; min-height: 0; }
.left-drop-zone.is-file-drag::after { content: '松开以载入清洗包或标准包'; position: absolute; inset: 8px; z-index: 20; display: grid; place-items: center; padding: 12px; border: 1px dashed var(--accent); border-radius: 8px; background: color-mix(in srgb, var(--accent-soft) 90%, transparent); color: var(--accent); font-size: 11px; font-weight: 600; line-height: 1.6; text-align: center; pointer-events: none; }
.center-wrap { min-width: 0; min-height: 0; display: flex; flex-direction: column; background: var(--surface); }
.center-wrap > :deep(.reader-pane), .center-wrap > :deep(.character-pane), .center-wrap > :deep(.analysis-pane), .center-wrap > :deep(.cleaning-pane) { flex: 1; min-height: 0; height: auto; }
.mode-restore-bar { flex: 0 0 42px; display: flex; align-items: center; gap: 8px; padding: 0 10px; border-bottom: 1px solid var(--border); background: var(--surface); }
.restore-side-btn { height: 28px; padding: 0 10px; font-size: 10.5px; }
.restore-divider { width: 1px; height: 18px; background: var(--border-strong); margin: 0 3px; flex: 0 0 auto; }
.welcome-empty { height: 100%; padding: 50px 30px; }
.welcome-empty p { max-width: 420px; }
.welcome-empty .btn { margin-top: 9px; }
.ctx-menu { position: fixed; z-index: 80; min-width: 148px; padding: 5px; border: 1px solid var(--border); border-radius: 7px; background: var(--surface); box-shadow: var(--shadow); }
.ctx-menu button { display: block; width: 100%; padding: 7px 9px; border: 0; border-radius: 5px; background: transparent; color: var(--text-2); font-size: 11px; text-align: left; }
.ctx-menu button:hover { background: var(--surface-2); color: var(--text); }
.ctx-menu button.danger { color: var(--danger); }
.ctx-menu button.danger:hover { background: var(--danger-soft); }
.form-error { color: var(--danger); font-size: 11px; line-height: 1.7; }
.delete-warning { display: flex; align-items: flex-start; gap: 9px; padding: 11px 12px; border-radius: 7px; background: var(--warn-soft); color: var(--warn); }
.delete-warning svg { flex: 0 0 auto; margin-top: 1px; }
.delete-warning strong { font-size: 11.5px; font-weight: 600; line-height: 1.65; }
.delete-warning p { margin-top: 4px; white-space: pre-line; font-size: 10.5px; line-height: 1.75; }
.delete-checkbox { display: flex; align-items: flex-start; gap: 8px; padding: 2px; color: var(--text-2); cursor: pointer; }
.delete-checkbox input { margin-top: 3px; accent-color: var(--accent); width: 14px; height: 14px; }
.delete-checkbox span { display: flex; flex-direction: column; gap: 2px; }
.delete-checkbox strong { font-size: 11.5px; font-weight: 550; }
.delete-checkbox small { color: var(--muted); font-size: 10px; line-height: 1.65; }
.import-path-row { display: flex; gap: 6px; align-items: center; }
.import-path-row .input { height: 35px; font-size: 11px; }
.import-error { display: flex; align-items: flex-start; gap: 8px; padding: 10px 11px; border-radius: 7px; background: var(--danger-soft); color: var(--danger); font-size: 10.5px; line-height: 1.7; }
.import-error > svg { flex: 0 0 auto; margin-top: 2px; }
.import-error strong { font-weight: 550; }
.import-error ul { margin-top: 4px; display: flex; flex-direction: column; gap: 3px; }
.import-error code { font-size: 9px; }
.import-error small { display: block; margin-top: 4px; opacity: .8; }
.import-note { display: flex; align-items: flex-start; gap: 5px; color: var(--muted); font-size: 10px; line-height: 1.7; }
.import-note svg { flex: 0 0 auto; margin-top: 2px; }
.settings-toggle { display: flex; align-items: flex-start; gap: 9px; padding: 11px 12px; border: 1px solid var(--border); border-radius: 8px; background: var(--surface-2); cursor: pointer; }
.settings-toggle input { width: 15px; height: 15px; margin-top: 2px; accent-color: var(--accent); }
.settings-toggle span { display: flex; flex-direction: column; gap: 3px; }
.settings-toggle strong { font-size: 12px; font-weight: 600; }
.settings-toggle small { color: var(--muted); font-size: 10.5px; line-height: 1.7; }
.settings-group { display: flex; flex-direction: column; gap: 8px; }
.settings-group + .settings-group { margin-top: 4px; padding-top: 12px; border-top: 1px solid var(--border); }
.settings-kicker { color: var(--accent); font-size: 9.5px; font-weight: 700; letter-spacing: .12em; }
.version-row { display: flex; align-items: center; justify-content: space-between; gap: 16px; padding: 2px 1px; color: var(--text-2); font-size: 11px; }
.version-row code { color: var(--text); font-family: var(--font-mono); font-size: 11px; }
.update-status { margin: 0; color: var(--text-2); font-size: 11px; line-height: 1.55; }
.update-note { margin: 0; color: var(--muted); font-size: 10px; line-height: 1.55; }
.update-actions { display: flex; flex-wrap: wrap; gap: 7px; }
.color-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
.color-field { display: flex; flex-direction: column; gap: 5px; padding: 10px 11px; border: 1px solid var(--border); border-radius: 8px; background: var(--surface-2); }
.color-field small { color: var(--muted); font-size: 9.5px; line-height: 1.65; }
.color-field-label { font-size: 11px; font-weight: 600; color: var(--text-2); }
.color-input-row { display: flex; align-items: center; gap: 8px; }
.color-input-row input[type='color'] { width: 34px; height: 26px; border: 1px solid var(--border-strong); border-radius: 5px; padding: 1px; background: var(--surface); cursor: pointer; }
.color-input-row code { color: var(--muted); font-size: 10px; }
.color-field-wide { margin-top: 1px; }
@media (max-width: 1180px) {
  .workspace-body { grid-template-columns: 205px minmax(0, 1fr) 260px; }
  .workspace-body.left-collapsed { grid-template-columns: minmax(0, 1fr) 260px; }
  .workspace-body.right-collapsed { grid-template-columns: 205px minmax(0, 1fr); }
  .workspace-body.left-collapsed.right-collapsed { grid-template-columns: minmax(0, 1fr); }
}
</style>
