<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Check, FolderOpen, Info, Play, Sparkles, TriangleAlert, X } from 'lucide-vue-next'
import { api, errorMessage } from '../../api'
import { v3Toast } from '../../v3'
import type { CleaningPackItem } from '../../types'

const props = defineProps<{ pack: CleaningPackItem | null }>()
const emit = defineEmits<{ (e: 'loaded', payload: { gameId: string; displayName: string }): void }>()

const inputDir = ref('')
const outputPath = ref('')
const displayName = ref('')
const chapterRows = ref<Array<{ rel_path: string; name: string }>>([])
const discovering = ref(false)
const runningMode = ref<'' | 'clean' | 'clean_and_load'>('')
const error = ref('')
const lastResult = ref<any | null>(null)
const lastAutoOutput = ref('')
let outputTouched = false

const running = computed(() => !!runningMode.value)
const canRun = computed(() => !!props.pack && !!inputDir.value.trim() && !running.value && !discovering.value && chapterRows.value.length > 0)
const mujianBridge = computed(() => typeof window !== 'undefined' && !!window.mujian?.pickFolder)

function baseName(p: string): string {
  return p.replace(/[\\/]+$/, '').split(/[\\/]/).pop() || ''
}
function joinDir(dir: string, name: string): string {
  const sep = dir.includes('\\') ? '\\' : '/'
  return dir.replace(/[\\/]+$/, '') + sep + name
}
function defaultOutput(input: string): string {
  const v = input.trim()
  if (!v) return ''
  return joinDir(v, `${baseName(v)}.sct`)
}
watch(inputDir, (v) => {
  const def = defaultOutput(v)
  if (!outputPath.value || outputPath.value === lastAutoOutput.value) {
    outputPath.value = def
    lastAutoOutput.value = def
    outputTouched = false
  }
  if (v.trim()) void discoverInput(v.trim())
  else { chapterRows.value = []; displayName.value = '' }
})
watch(() => props.pack?.id, () => { error.value = ''; lastResult.value = null })

async function pickInput() {
  if (!window.mujian?.pickFolder) return
  const picked = await window.mujian.pickFolder('选择脏文本目录')
  if (picked) inputDir.value = picked
}
async function pickOutputParent() {
  if (!window.mujian?.pickFolder) return
  const picked = await window.mujian.pickFolder('选择输出位置')
  if (!picked) return
  const name = inputDir.value.trim() ? `${baseName(inputDir.value)}.sct` : 'output.sct'
  outputPath.value = joinDir(picked, name)
  outputTouched = true
}
function onOutputInput() { outputTouched = true }
function removeChapter(relPath: string) { chapterRows.value = chapterRows.value.filter((r) => r.rel_path !== relPath) }

async function discoverInput(dir: string) {
  discovering.value = true
  try {
    const res = await api.post<{ display_name: string; output_name: string; files: Array<{ rel_path: string; name: string }> }>('/api/cleaning/discover', { input_dir: dir })
    if (inputDir.value.trim() !== dir) return
    displayName.value = res.display_name
    chapterRows.value = res.files.map((f) => ({ rel_path: f.rel_path, name: f.name }))
  } catch (e) {
    if (inputDir.value.trim() === dir) { chapterRows.value = []; error.value = errorMessage(e) }
  } finally { discovering.value = false }
}

async function run(mode: 'clean' | 'clean_and_load') {
  if (!props.pack || running.value || !inputDir.value.trim()) return
  error.value = ''; lastResult.value = null
  runningMode.value = mode
  try {
    const payload: Record<string, any> = {
      pack_id: props.pack.id, input_dir: inputDir.value.trim(), mode,
      display_name: displayName.value.trim() || undefined,
      scene_names: Object.fromEntries(chapterRows.value.map((r) => [r.rel_path, r.name.trim()]).filter(([, n]) => n)),
      included_files: chapterRows.value.map((r) => r.rel_path),
    }
    if (mode === 'clean') payload.output_path = outputPath.value.trim() || undefined
    const res = await api.post<any>('/api/cleaning/run', payload)
    lastResult.value = res
    if (mode === 'clean_and_load') {
      v3Toast(`已导入《${res.display_name}》`)
      emit('loaded', { gameId: res.game_id, displayName: res.display_name })
    } else {
      v3Toast('标准包已生成')
    }
  } catch (e) { error.value = errorMessage(e) }
  finally { runningMode.value = '' }
}
</script>

<template>
  <section class="cleaning-pane">
    <header class="clean-head">
      <div class="clean-head-mark"><Sparkles :size="23" /></div>
      <div class="clean-head-copy">
        <p class="clean-kicker">CLEANING WORKBENCH</p>
        <h1>{{ pack ? pack.name : '清洗' }}</h1>
        <p v-if="!pack">请选择清洗包。</p>
      </div>
    </header>

    <div v-if="!pack" class="clean-empty"><div class="empty-icon"><Info :size="24" /></div><h3>请选择清洗包</h3><p>从左侧选择或添加清洗包。</p></div>
    <div v-else class="clean-form">
      <div class="clean-card">
        <div class="card-title"><span class="step-no">01</span><div><h3>选择脏文本</h3></div></div>
        <label class="field"><span class="field-label">脏文本目录</span>
          <div class="path-row"><input v-model="inputDir" class="input mono" placeholder="选择或输入脏文本目录" /><button v-if="mujianBridge" type="button" class="btn btn-sm btn-soft" @click="pickInput"><FolderOpen :size="14" /> 选择目录…</button></div>
        </label>
        <div v-if="chapterRows.length || discovering" class="chapter-list">
          <div class="chapter-list-head"><span>章节名称</span><small>{{ discovering ? '正在读取…' : '可修改' }}</small></div>
          <div v-for="row in chapterRows" :key="row.rel_path" class="chapter-edit-row">
            <span class="chapter-file">{{ row.rel_path }}</span>
            <input v-model="row.name" class="input" maxlength="80" :aria-label="`章节名称 ${row.rel_path}`" />
            <button type="button" class="icon-btn sm chapter-remove" title="取消导入这一章" aria-label="取消导入这一章" @click="removeChapter(row.rel_path)"><X :size="13" /></button>
          </div>
        </div>
      </div>

      <div class="clean-card">
        <div class="card-title"><span class="step-no">02</span><div><h3>输出与选项</h3></div></div>
        <div class="clean-fields-grid clean-fields-single">
          <label class="field"><span class="field-label">显示名称</span><input v-model="displayName" class="input" :placeholder="inputDir ? baseName(inputDir) : '默认使用目录名'" maxlength="120" /></label>
        </div>
        <label class="field"><span class="field-label">输出文件 <small class="field-label-note">默认保存在源目录下</small></span>
          <div class="path-row"><input v-model="outputPath" class="input mono" placeholder="自动生成，可修改" @input="onOutputInput" /><button v-if="mujianBridge" type="button" class="btn btn-sm btn-soft" @click="pickOutputParent"><FolderOpen :size="14" /> 选择位置…</button></div>
        </label>
      </div>

      <div class="clean-actions">
        <button type="button" class="btn btn-soft clean-run-btn" :disabled="!canRun" @click="run('clean')"><Play :size="15" /> {{ runningMode === 'clean' ? '单清洗中…' : '单清洗' }}</button>
        <button type="button" class="btn btn-primary clean-run-btn" :disabled="!canRun" @click="run('clean_and_load')"><Check :size="15" /> {{ runningMode === 'clean_and_load' ? '清洗并载入中…' : '清洗并载入' }}</button>
      </div>
      <div v-if="error" class="clean-error"><TriangleAlert :size="16" /><div><strong>清洗失败</strong><p>{{ error }}</p></div></div>
      <div v-if="lastResult && lastResult.mode === 'clean'" class="clean-result"><Check :size="16" /><div><strong>已生成标准包</strong><p>{{ lastResult.out_dir }}</p><small>{{ lastResult.lines }} 行 · {{ lastResult.scenes }} 个章节 · 待复核 {{ lastResult.review_lines }} 行</small></div></div>
    </div>
  </section>
</template>

<style scoped>
.cleaning-pane { position: relative; display: flex; flex-direction: column; min-width: 0; min-height: 0; height: 100%; background: var(--surface); overflow: hidden; }
.clean-head { flex: 0 0 auto; display: flex; align-items: flex-start; gap: 14px; padding: 34px 36px 22px; border-bottom: 1px solid var(--border); }
.clean-head-mark { flex: 0 0 auto; display: grid; place-items: center; width: 48px; height: 48px; margin-top: 2px; border-radius: 13px; background: var(--accent-soft); color: var(--accent); }
.clean-head-copy { flex: 1; min-width: 0; }
.clean-kicker { margin: 0 0 4px; color: var(--accent); font-size: 9px; font-weight: 700; letter-spacing: .16em; }
.clean-head h1 { margin: 0; font-size: 25px; font-weight: 650; line-height: 1.35; overflow-wrap: anywhere; }
.clean-head p { margin: 5px 0 0; color: var(--muted); font-size: 10.5px; line-height: 1.7; }
.clean-pack-meta { flex: 0 0 auto; display: flex; flex-wrap: wrap; justify-content: flex-end; gap: 5px; max-width: 220px; padding-top: 15px; }
.clean-pack-meta span { padding: 3px 7px; border: 1px solid var(--border); border-radius: 99px; color: var(--muted); font-size: 9px; background: var(--surface-2); }
.clean-empty { flex: 1; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 7px; color: var(--muted); text-align: center; padding: 30px; }
.clean-empty h3 { margin: 3px 0 0; color: var(--text-2); font-size: 14px; }
.clean-empty p { margin: 0; max-width: 420px; font-size: 10.5px; line-height: 1.7; }
.clean-form { flex: 1; min-height: 0; overflow-y: auto; padding: 22px 36px 40px; }
.clean-card { max-width: 820px; margin: 0 auto 14px; padding: 18px 20px; border: 1px solid var(--border); border-radius: 11px; background: var(--surface); }
.card-title { display: flex; align-items: flex-start; gap: 11px; margin-bottom: 13px; }
.step-no { flex: 0 0 auto; display: grid; place-items: center; width: 27px; height: 27px; border-radius: 8px; background: var(--accent-soft); color: var(--accent); font-family: var(--font-mono); font-size: 9px; font-weight: 700; }
.card-title h3 { margin: 0; font-size: 13px; font-weight: 650; }
.card-title p { margin: 3px 0 0; color: var(--muted); font-size: 10px; line-height: 1.6; }
.path-row { display: flex; gap: 7px; align-items: center; }
.path-row .input { flex: 1; min-width: 0; }
.clean-fields-grid { display: grid; grid-template-columns: minmax(0, 1fr) 200px; gap: 18px; align-items: end; }
.clean-fields-single { grid-template-columns: 1fr; }
.chapter-list { margin-top: 12px; padding: 10px 11px; border: 1px solid var(--border); border-radius: 8px; background: var(--surface-2); }
.chapter-list-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 7px; color: var(--text-2); font-size: 10.5px; font-weight: 600; }
.chapter-list-head small { color: var(--muted); font-size: 9px; font-weight: 400; }
.chapter-edit-row { display: flex; align-items: center; gap: 9px; margin-top: 5px; }
.chapter-file { flex: 0 0 130px; color: var(--muted); font-family: var(--font-mono); font-size: 9.5px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.chapter-edit-row .input { flex: 1; min-width: 0; height: 28px; font-size: 10.5px; }
.chapter-remove { flex: 0 0 auto; width: 25px; height: 25px; }
.clean-check { display: flex; align-items: flex-start; gap: 8px; padding-bottom: 4px; cursor: pointer; }
.clean-check input { width: 14px; height: 14px; margin-top: 2px; accent-color: var(--accent); }
.clean-check span { display: flex; flex-direction: column; gap: 3px; }
.clean-check strong { font-size: 11px; font-weight: 600; }
.clean-check small { color: var(--muted); font-size: 9px; line-height: 1.5; }
.field-label-note { color: var(--muted); font-size: 9px; font-weight: 400; margin-left: 5px; }
.clean-note { display: flex; align-items: flex-start; gap: 6px; margin: 12px 0 0; color: var(--muted); font-size: 9.5px; line-height: 1.65; }
.clean-actions { max-width: 820px; margin: 0 auto; display: flex; justify-content: flex-end; gap: 9px; padding-top: 2px; }
.clean-run-btn { min-width: 126px; height: 34px; font-weight: 600; }
.clean-error, .clean-result { max-width: 820px; margin: 12px auto 0; display: flex; align-items: flex-start; gap: 8px; padding: 11px 13px; border-radius: 8px; font-size: 10.5px; line-height: 1.65; }
.clean-error { border: 1px solid color-mix(in srgb, var(--danger) 32%, transparent); background: var(--danger-soft); color: var(--danger); }
.clean-result { border: 1px solid color-mix(in srgb, var(--success) 30%, transparent); background: var(--surface-2); color: var(--text-2); }
.clean-error p, .clean-result p { margin: 3px 0 0; overflow-wrap: anywhere; }
.clean-result small { display: block; margin-top: 2px; color: var(--muted); }
@media (max-width: 1000px) { .clean-head { padding: 24px 22px 16px; } .clean-form { padding: 18px 22px 30px; } .clean-fields-grid { grid-template-columns: 1fr; gap: 10px; } .clean-pack-meta { display: none; } }
</style>
