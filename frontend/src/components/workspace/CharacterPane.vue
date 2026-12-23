<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { ArrowLeft, ArrowRight, Check, Edit3, MessageSquare, Pin, Plus, Users, X } from 'lucide-vue-next'
import { api, errorMessage } from '../../api'
import { v3Toast } from '../../v3'
import type { CharacterData, LineData, ReaderGame } from '../../types'
import CharacterAvatar from '../CharacterAvatar.vue'
import LineText from '../LineText.vue'

const props = defineProps<{ game: ReaderGame; characters: CharacterData[]; characterId: string | null }>()
const emit = defineEmits<{
  (e: 'select-character', characterId: string | null): void
  (e: 'open-line', payload: { sceneId?: string; lineUid: string }): void
  (e: 'character-updated', character: CharacterData): void
}>()

const active = computed(() => props.characters.find((c) => c.id === props.characterId) || null)
const actual = computed(() => [...props.characters.filter((c) => !c.is_builtin)].sort((a, b) => {
  const pin = Number(b.is_pinned) - Number(a.is_pinned)
  if (pin) return pin
  if (a.is_pinned && b.is_pinned) {
    const order = Number(a.pin_order || 0) - Number(b.pin_order || 0)
    if (order) return order
  }
  return b.line_count - a.line_count || a.name.localeCompare(b.name, 'zh-CN')
}))
const special = computed(() => props.characters.filter((c) => c.is_builtin && c.line_count > 0))
const page = ref(1)
const pageSize = 24
const lineQuery = ref('')
const jumpPage = ref('1')
let queryTimer: number | undefined
let loadSeq = 0
const lines = ref<LineData[]>([])
const linesTotal = ref(0)
const linesLoading = ref(false)
const pinBusy = ref(false)
const colorBusy = ref(false)
const editOpen = ref(false)
const aliasInput = ref('')
const aliasBusy = ref(false)
const editForm = reactive({ custom_name: '', note: '' })
const pageCount = computed(() => Math.max(1, Math.ceil(linesTotal.value / pageSize)))

async function loadLines() {
  const c = active.value
  if (!c) { lines.value = []; linesTotal.value = 0; return }
  const seq = ++loadSeq
  linesLoading.value = true
  try {
    const params: Record<string, string | number> = {
      offset: (page.value - 1) * pageSize, limit: pageSize,
    }
    const keyword = lineQuery.value.trim()
    if (keyword) params.q = keyword
    const res = await api.get<{ total: number; items: LineData[] }>(`/api/games/${props.game.id}/characters/${c.id}/lines`, {
      ...params,
    })
    if (seq !== loadSeq) return
    lines.value = res.items
    linesTotal.value = res.total
  } catch (e) { if (seq === loadSeq) v3Toast(errorMessage(e), 'error') }
  finally { if (seq === loadSeq) linesLoading.value = false }
}
function applyUpdated(updated: CharacterData) { emit('character-updated', updated) }
function chooseCharacter(id: string | null) { emit('select-character', id) }
function onSelect(id: string) { page.value = 1; editOpen.value = false; emit('select-character', id); loadLines() }
watch(() => props.characterId, () => { page.value = 1; editOpen.value = false; aliasInput.value = ''; lineQuery.value = ''; loadLines() })
watch(page, (value) => { jumpPage.value = String(value) })
onBeforeUnmount(() => { if (queryTimer) window.clearTimeout(queryTimer) })

async function togglePinned() {
  const c = active.value
  if (!c || pinBusy.value) return
  pinBusy.value = true
  try {
    applyUpdated(await api.patch<CharacterData>(`/api/games/${props.game.id}/characters/${c.id}`, { is_pinned: !c.is_pinned }))
  } catch (e) { v3Toast(errorMessage(e), 'error') }
  finally { pinBusy.value = false }
}
async function changeColor(e: Event) {
  const c = active.value
  const value = (e.target as HTMLInputElement).value
  if (!c || colorBusy.value || !/^#[0-9a-fA-F]{6}$/.test(value)) return
  colorBusy.value = true
  try {
    applyUpdated(await api.patch<CharacterData>(`/api/games/${props.game.id}/characters/${c.id}`, { color: value }))
    v3Toast('颜色已更新')
  } catch (err) { v3Toast(errorMessage(err), 'error') }
  finally { colorBusy.value = false }
}
function openEdit() {
  const c = active.value
  if (!c) return
  editForm.custom_name = c.custom_name || ''
  editForm.note = c.note || ''
  editOpen.value = true
}
async function saveEdit() {
  const c = active.value
  if (!c) return
  try {
    applyUpdated(await api.patch<CharacterData>(`/api/games/${props.game.id}/characters/${c.id}`, { custom_name: editForm.custom_name.trim(), note: editForm.note.trim() }))
    editOpen.value = false
    v3Toast('已保存')
  } catch (e) { v3Toast(errorMessage(e), 'error') }
}
async function addAlias() {
  const c = active.value
  const alias = aliasInput.value.trim()
  if (!c || !alias || aliasBusy.value) return
  aliasBusy.value = true
  try {
    applyUpdated(await api.post<CharacterData>(`/api/games/${props.game.id}/characters/${c.id}/aliases`, { alias }))
    aliasInput.value = ''
    v3Toast(`别名「${alias}」已加入`)
  } catch (e) { v3Toast(errorMessage(e), 'error') }
  finally { aliasBusy.value = false }
}
async function removeAlias(aliasId: number) {
  const c = active.value
  if (!c) return
  try { applyUpdated(await api.delete<CharacterData>(`/api/games/${props.game.id}/characters/${c.id}/aliases/${aliasId}`)) }
  catch (e) { v3Toast(errorMessage(e), 'error') }
}
function changePage(delta: number) {
  const n = page.value + delta
  if (n < 1 || n > pageCount.value) return
  page.value = n
  loadLines()
}
function scheduleLineSearch() {
  if (queryTimer) window.clearTimeout(queryTimer)
  queryTimer = window.setTimeout(() => {
    page.value = 1
    jumpPage.value = '1'
    void loadLines()
  }, 260)
}
function clearLineSearch() {
  if (queryTimer) window.clearTimeout(queryTimer)
  lineQuery.value = ''
  page.value = 1
  jumpPage.value = '1'
  void loadLines()
}
function jumpToPage() {
  const value = Number(jumpPage.value)
  if (!Number.isFinite(value)) return
  const target = Math.min(pageCount.value, Math.max(1, Math.trunc(value)))
  jumpPage.value = String(target)
  if (target === page.value) return
  page.value = target
  void loadLines()
}
function openLine(line: LineData) {
  emit('open-line', { sceneId: line.scene_id, lineUid: line.line_uid })
}
onMounted(async () => {
  if (props.characterId) await loadLines()
})
</script>

<template>
  <div class="character-pane">
    <div v-if="!active" class="overview-scroll">
      <div class="cast-head">
        <p class="kicker">CHARACTERS IN THIS GAME</p>
        <h1>{{ game.display_name }} · 角色</h1>
        <p>{{ actual.length }} 位角色 · {{ game.line_count.toLocaleString() }} 行台词。</p>
      </div>
      <div class="cast-grid">
        <button v-for="c in actual" :key="c.id" type="button" class="cast-card" :class="{ 'is-pinned': c.is_pinned }" @click="onSelect(c.id)">
          <CharacterAvatar :name="c.name" :color="c.color" :size="46" />
          <div class="cast-copy">
            <strong>{{ c.name }}</strong>
            <span>{{ c.canonical_name !== c.name ? c.canonical_name + ' · ' : '' }}{{ c.line_count.toLocaleString() }} 句台词 · {{ c.turn_count.toLocaleString() }} 轮</span>
            <small v-if="c.note">{{ c.note }}</small>
          </div>
          <Pin v-if="c.is_pinned" :size="14" fill="currentColor" class="cast-star" />
          <ArrowRight :size="15" class="cast-arrow" />
        </button>
      </div>
      <div v-if="special.length" class="special-cast">
        <h3>其他发言</h3>
        <div class="special-list">
          <button v-for="c in special" :key="c.id" type="button" class="special-pill" @click="onSelect(c.id)">
            <CharacterAvatar :name="c.name" :color="c.color" :size="22" muted /><span>{{ c.name }}</span><small>{{ c.line_count }}</small>
          </button>
        </div>
      </div>
    </div>

    <div v-else class="detail-scroll">
      <div class="detail-top">
        <button type="button" class="btn btn-sm btn-ghost" @click="chooseCharacter(null)"><ArrowLeft :size="14" /> 全部角色</button>
        <div class="detail-actions">
          <button type="button" class="btn btn-sm" :class="active.is_pinned ? 'is-pinned' : ''" :disabled="pinBusy" @click="togglePinned"><Pin :size="14" :fill="active.is_pinned ? 'currentColor' : 'none'" /> {{ active.is_pinned ? '取消置顶' : '置顶角色' }}</button>
          <button type="button" class="btn btn-sm" @click="openEdit"><Edit3 :size="14" /> 昵称与标注</button>
        </div>
      </div>

      <div class="profile-band">
        <label v-if="!active.is_builtin && !active.is_special" class="avatar-color-pick" title="点击圆形色点自定义角色颜色">
          <CharacterAvatar :name="active.name" :color="active.color" :size="82" />
          <input type="color" :value="active.color" :disabled="colorBusy" aria-label="自定义角色颜色" @change="changeColor" />
        </label>
        <CharacterAvatar v-else :name="active.name" :color="active.color" :size="82" muted />
        <div class="profile-copy">
          <p class="kicker">{{ active.is_builtin ? 'SPECIAL BUCKET' : 'CHARACTER' }}</p>
          <h1>{{ active.name }}</h1>
          <p>{{ active.canonical_name !== active.name ? `原名 ${active.canonical_name} · ` : '' }}{{ active.description || active.note || (active.is_builtin ? '其他发言' : '角色档案') }}</p>
        </div>
      </div>

      <div v-if="editOpen" class="edit-box">
        <div class="edit-fields">
          <label class="field"><span class="field-label">自定义昵称</span><input v-model="editForm.custom_name" class="input" maxlength="60" :placeholder="active.canonical_name" /></label>
          <label class="field"><span class="field-label">角色标注</span><input v-model="editForm.note" class="input" maxlength="1000" placeholder="可选备注" /></label>
        </div>
        <div class="row between">
          <span class="field-hint">仅用于本地显示与搜索。</span>
          <div class="row"><button type="button" class="btn btn-sm btn-ghost" @click="editOpen = false">取消</button><button type="button" class="btn btn-sm btn-primary" @click="saveEdit"><Check :size="13" /> 保存</button></div>
        </div>
      </div>
      <div v-if="active.note && !editOpen" class="profile-note">{{ active.note }}</div>

      <div class="stats-row">
        <div><span>台词条数</span><strong>{{ active.line_count.toLocaleString() }}</strong></div>
        <div><span>可见字数</span><strong>{{ active.char_count.toLocaleString() }}</strong></div>
        <div><span>说话轮次</span><strong>{{ active.turn_count.toLocaleString() }}</strong></div>
        <div><span>出场跨度</span><strong>{{ active.first_gidx !== null && active.first_gidx !== undefined && active.last_gidx !== null && active.last_gidx !== undefined ? (active.last_gidx - active.first_gidx + 1).toLocaleString() : '—' }} <small>句</small></strong></div>
      </div>

      <div class="alias-block">
        <div class="alias-header">
          <div><p class="kicker">ALIASES</p><h3>称呼与别名</h3></div>
          <form class="alias-form" @submit.prevent="addAlias">
            <input v-model="aliasInput" class="input" maxlength="60" placeholder="添加别名或昵称…" />
            <button type="submit" class="btn btn-sm btn-primary" :disabled="aliasBusy || !aliasInput.trim()"><Plus :size="13" /> 添加</button>
          </form>
        </div>
        <div class="alias-list">
          <span v-for="a in active.aliases" :key="a.id" class="alias-chip">{{ a.alias }}<small>{{ a.source === 'user' ? '自定义' : '规则包' }}</small><button type="button" aria-label="移除别名" @click="removeAlias(a.id)"><X :size="11" /></button></span>
          <span v-if="!active.aliases.length" class="faint tiny">还没有别名。</span>
        </div>
      </div>

      <div class="appear-row">
        <button v-if="active.first_line_uid" type="button" class="appear-card" @click="emit('open-line', { lineUid: active.first_line_uid! })"><span>首次出场</span><strong>第 {{ (active.first_gidx ?? 0) + 1 }} 句</strong></button>
        <button v-if="active.last_line_uid" type="button" class="appear-card" @click="emit('open-line', { lineUid: active.last_line_uid! })"><span>末次出场</span><strong>第 {{ (active.last_gidx ?? 0) + 1 }} 句</strong></button>
      </div>

      <div class="lines-head"><div><p class="kicker">ALL LINES</p><h3>全部台词 <small>{{ linesTotal.toLocaleString() }}</small></h3></div><span class="faint tiny">第 {{ page }} / {{ pageCount }} 页</span></div>
      <div class="line-search">
        <input v-model="lineQuery" class="input" type="search" placeholder="搜索这名角色的台词关键词…" aria-label="搜索角色台词关键词" @input="scheduleLineSearch" @keyup.enter="scheduleLineSearch" />
        <button v-if="lineQuery" type="button" class="btn btn-sm" aria-label="清除台词搜索" @click="clearLineSearch"><X :size="12" /> 清除</button>
      </div>
      <div class="character-lines">
        <div v-if="linesLoading" class="loading-block"><span class="spinner" /> 正在加载…</div>
        <div v-else-if="!lines.length" class="empty-state"><div class="empty-icon"><MessageSquare :size="20" /></div><h4>还没有台词</h4><p>暂无台词。</p></div>
        <button v-for="line in lines" v-else :key="line.line_uid" type="button" class="char-line" @click="openLine(line)">
          <span class="char-line-index">{{ line.gidx + 1 }}</span>
          <span class="char-line-main"><LineText :text="line.text" :show-ruby="false" /><small>{{ line.scene_name }} · {{ line.source_path }} : {{ line.source_line_start }}</small></span>
          <ArrowRight :size="14" />
        </button>
      </div>
      <div v-if="pageCount > 1" class="pager">
        <button type="button" class="btn btn-sm" :disabled="page <= 1" @click="changePage(-1)">上一页</button><span>{{ page }} / {{ pageCount }}</span><button type="button" class="btn btn-sm" :disabled="page >= pageCount" @click="changePage(1)">下一页</button>
        <span class="page-jump">跳至 <input v-model="jumpPage" class="input" type="number" min="1" :max="pageCount" aria-label="跳转页码" @keyup.enter="jumpToPage" /> 页 <button type="button" class="btn btn-sm" @click="jumpToPage">跳转</button></span>
      </div>
    </div>
  </div>
</template>

<style scoped>
.character-pane { flex: 1; min-height: 0; overflow-y: auto; background: var(--surface); }
.overview-scroll, .detail-scroll { max-width: 980px; margin: 0 auto; padding: 32px clamp(20px, 4vw, 46px) 60px; }
.kicker { color: var(--accent); font-size: 9.5px; font-weight: 700; letter-spacing: .12em; }
.cast-head h1 { margin-top: 5px; font-size: 25px; font-weight: 650; line-height: 1.4; }
.cast-head p:last-child { margin-top: 6px; color: var(--muted); font-size: 11.5px; line-height: 1.8; }
.cast-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 9px; margin-top: 22px; }
.cast-card { display: flex; align-items: center; gap: 11px; min-width: 0; padding: 13px; border: 1px solid var(--border); border-radius: 9px; background: var(--surface); text-align: left; transition: border-color .15s, background .15s, transform .15s; }
.cast-card:hover { border-color: var(--accent); background: var(--surface-2); transform: translateY(-1px); }
.cast-card.is-pinned { border-color: var(--accent); background: var(--accent-soft); }
.cast-copy { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; }
.cast-copy strong { font-size: 13.5px; font-weight: 600; }
.cast-copy span { color: var(--muted); font-size: 10px; }
.cast-copy small { color: var(--faint); font-size: 10px; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
.cast-star { color: var(--accent); flex: 0 0 auto; }
.cast-arrow { color: var(--faint); flex: 0 0 auto; }
.special-cast { margin-top: 24px; padding-top: 16px; border-top: 1px solid var(--border); }
.special-cast h3 { font-size: 12.5px; font-weight: 600; }
.special-list { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 9px; }
.special-pill { display: inline-flex; align-items: center; gap: 5px; height: 29px; padding: 0 9px 0 4px; border: 1px solid var(--border); border-radius: 99px; background: transparent; color: var(--muted); font-size: 10.5px; }
.special-pill:hover { background: var(--surface-2); color: var(--text); }
.special-pill small { color: var(--faint); font-size: 9px; }
.detail-top { display: flex; justify-content: space-between; align-items: center; gap: 12px; }
.detail-actions { display: flex; gap: 6px; }
.detail-actions .is-pinned { color: var(--accent); background: var(--accent-soft); border-color: transparent; }
.avatar-color-pick { position: relative; display: inline-flex; border-radius: 50%; cursor: pointer; flex: 0 0 auto; }
.avatar-color-pick input[type='color'] { position: absolute; inset: 0; width: 100%; height: 100%; opacity: 0; cursor: pointer; padding: 0; border: 0; }
.avatar-color-pick:hover { box-shadow: 0 0 0 3px var(--accent-soft); }
.profile-band { display: flex; align-items: center; gap: 19px; margin-top: 24px; padding-bottom: 21px; border-bottom: 1px solid var(--border); }
.profile-copy h1 { margin-top: 2px; font-size: 29px; font-weight: 650; line-height: 1.35; }
.profile-copy p:last-child { margin-top: 4px; color: var(--muted); font-size: 11.5px; line-height: 1.65; }
.profile-note { margin-top: 12px; padding: 9px 12px; border-left: 2px solid var(--accent); border-radius: 0 6px 6px 0; background: var(--accent-soft); color: var(--text-2); font-size: 11.5px; line-height: 1.75; }
.edit-box { display: flex; flex-direction: column; gap: 10px; margin-top: 12px; padding: 13px; border: 1px solid var(--border); border-radius: 8px; background: var(--surface-2); }
.edit-fields { display: grid; grid-template-columns: 1fr 1.3fr; gap: 10px; }
.stats-row { display: grid; grid-template-columns: repeat(4, 1fr); margin-top: 13px; padding: 14px 0; border-bottom: 1px solid var(--border); }
.stats-row div { display: flex; flex-direction: column; gap: 2px; padding-left: 18px; border-left: 1px solid var(--border); }
.stats-row div:first-child { padding-left: 0; border-left: 0; }
.stats-row span { color: var(--faint); font-size: 9.5px; }
.stats-row strong { font-size: 19px; font-weight: 650; font-variant-numeric: tabular-nums; line-height: 1.4; }
.stats-row small { font-size: 10px; font-weight: 400; color: var(--faint); }
.alias-block { padding: 16px 0 13px; border-bottom: 1px solid var(--border); }
.alias-header { display: flex; justify-content: space-between; align-items: flex-end; gap: 14px; }
.alias-header h3, .lines-head h3 { font-size: 13.5px; font-weight: 600; }
.alias-form { display: flex; gap: 6px; width: min(390px, 55%); }
.alias-form .input { height: 30px; font-size: 11px; padding: 0 8px; }
.alias-list { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; margin-top: 9px; }
.alias-chip { display: inline-flex; align-items: center; gap: 5px; padding: 3px 5px 3px 9px; border-radius: 99px; background: var(--surface-2); font-size: 10.5px; }
.alias-chip small { color: var(--faint); font-size: 8px; }
.alias-chip button { display: grid; place-items: center; width: 17px; height: 17px; border: 0; border-radius: 50%; background: transparent; color: var(--muted); padding: 0; }
.alias-chip button:hover { background: var(--danger-soft); color: var(--danger); }
.appear-row { display: flex; gap: 8px; margin-top: 12px; }
.appear-card { flex: 1; display: flex; flex-direction: column; align-items: flex-start; gap: 1px; padding: 9px 11px; border: 1px solid var(--border); border-radius: 7px; background: var(--surface); text-align: left; }
.appear-card:hover { background: var(--surface-2); border-color: var(--border-strong); }
.appear-card span { color: var(--muted); font-size: 9.5px; }
.appear-card strong { font-size: 11.5px; font-weight: 600; }
.lines-head { display: flex; justify-content: space-between; align-items: flex-end; margin-top: 22px; }
.lines-head h3 small { margin-left: 4px; font-size: 10px; color: var(--muted); font-weight: 400; }
.character-lines { margin-top: 8px; }
.line-search { display: flex; align-items: center; gap: 8px; margin-top: 10px; }
.line-search .input { flex: 1; min-width: 0; }
.char-line { display: flex; align-items: flex-start; gap: 10px; width: 100%; padding: 10px 6px; border: 0; border-bottom: 1px solid var(--border); background: transparent; text-align: left; }
.char-line:hover { background: var(--surface-2); }
.char-line-index { flex: 0 0 27px; color: var(--faint); font-family: var(--font-mono); font-size: 8.5px; padding-top: 3px; }
.char-line-main { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; font-size: 12.5px; line-height: 1.75; }
.char-line-main small { color: var(--faint); font-size: 9px; }
.char-line > svg { flex: 0 0 auto; margin-top: 4px; color: var(--faint); }
.char-line:hover > svg { color: var(--accent); }
.pager { display: flex; justify-content: center; align-items: center; gap: 10px; margin-top: 15px; color: var(--muted); font-size: 10.5px; }
.page-jump { display: inline-flex; align-items: center; gap: 5px; margin-left: 10px; }
.page-jump .input { width: 56px; height: 28px; padding: 3px 6px; text-align: center; }
@media (max-width: 720px) {
  .cast-grid { grid-template-columns: 1fr; }
  .detail-top { flex-wrap: wrap; }
  .stats-row { grid-template-columns: 1fr 1fr; gap: 12px 0; }
  .stats-row div:nth-child(3) { padding-left: 0; border-left: 0; }
  .alias-header { flex-direction: column; align-items: flex-start; }
  .alias-form { width: 100%; }
  .edit-fields { grid-template-columns: 1fr; }
}
</style>
