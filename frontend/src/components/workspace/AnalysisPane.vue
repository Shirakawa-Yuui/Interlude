<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import * as echarts from 'echarts'
import { BarChart3, Info, Layers, RotateCcw, Sparkles, TrendingUp, X } from 'lucide-vue-next'
import { api, errorMessage } from '../../api'
import { appState, v3Toast } from '../../v3'
import type { AnalysisData, AnalysisSpeaker, LineData } from '../../types'
import CharacterAvatar from '../CharacterAvatar.vue'
import LineText from '../LineText.vue'
import Modal from '../Modal.vue'

const props = withDefaults(defineProps<{
  gameId: string
  scopeType?: 'game' | 'scene' | 'chapters' | 'custom_scene'
  scopeId?: string | null
}>(), { scopeType: 'game', scopeId: null })
const emit = defineEmits<{ (e: 'open-line', lineUid: string): void }>()

const data = ref<AnalysisData | null>(null)
const loading = ref(true)
const error = ref('')
const buckets = ref(10)
const metric = ref<'lines' | 'chars'>('lines')
const mode = ref<'histogram' | 'line' | 'area'>('histogram')
const slideMode = ref<'abs' | 'per100' | 'share'>('abs')
const selectedId = ref('')
const specialVisible = reactive<Record<string, boolean>>({})
const chartEl = ref<HTMLDivElement | null>(null)
const rangeLines = ref<LineData[] | null>(null)
let chart: echarts.ECharts | null = null
let resizeObserver: ResizeObserver | null = null
let lineSeriesIds: string[] = []
let reqSeq = 0

const specialSpeakers = computed(() => data.value?.speakers.filter((s) => s.is_special) || [])
const visibleSpeakers = computed<AnalysisSpeaker[]>(() => (data.value?.speakers || []).filter((s) => !s.is_special || !!specialVisible[s.character_id]))
const ranked = computed(() => {
  const key = metric.value === 'chars' ? 'char_count' : 'line_count'
  return [...visibleSpeakers.value].sort((a, b) => Number(b[key]) - Number(a[key]) || a.first_gidx - b.first_gidx)
})
const maxRank = computed(() => Math.max(1, ...ranked.value.map((s) => Number(metric.value === 'chars' ? s.char_count : s.line_count))))
const focus = computed<AnalysisSpeaker | null>(() => visibleSpeakers.value.find((s) => s.character_id === selectedId.value) || visibleSpeakers.value[0] || null)
const focusSeries = computed(() => data.value?.timeline.series.find((s) => s.character_id === focus.value?.character_id) || null)
const maxBars = ref(12)

function valueAt(i: number, cid: string): number {
  const c = data.value?.timeline.buckets[i]?.by_character?.[cid]
  return c ? Number(metric.value === 'chars' ? c.char_count : c.line_count) : 0
}
function bLabel(i: number) { const b = data.value?.timeline.buckets[i]; return b ? `${Math.round(b.from_percent)}–${Math.round(b.to_percent)}%` : '' }
function rawRange(i: number) { const b = data.value?.timeline.buckets[i]; return b ? `原句 #${b.start_gidx + 1}–#${b.end_gidx + 1}` : '' }
function rgba(hex: string, a: number) {
  const h = (hex || '#7c5bd3').replace('#', ''); const f = h.length === 3 ? h.split('').map((c) => c + c).join('') : h
  return `rgba(${parseInt(f.slice(0, 2), 16)},${parseInt(f.slice(2, 4), 16)},${parseInt(f.slice(4, 6), 16)},${a})`
}
function firstLast(arr: number[]) {
  let first = -1, last = -1, peak = 0
  arr.forEach((v, i) => { if (v > 0) { if (first < 0) first = i; last = i } if (v > arr[peak]) peak = i })
  return { first, last, peak }
}
function syncState() {
  if (!data.value) return
  for (const s of data.value.speakers) if (s.is_special && !(s.character_id in specialVisible)) specialVisible[s.character_id] = false
  if (!visibleSpeakers.value.some((s) => s.character_id === selectedId.value)) {
    selectedId.value = visibleSpeakers.value[0]?.character_id || ''
  }
}
async function load() {
  if (!props.gameId) return
  const seq = ++reqSeq
  loading.value = true; error.value = ''
  try {
    const res = await api.get<AnalysisData>('/api/analysis', {
      game_id: props.gameId, scope_type: props.scopeType, scope_id: props.scopeId || undefined, buckets: buckets.value,
    })
    if (seq !== reqSeq) return
    data.value = res
    syncState()
    if (!focus.value) selectedId.value = res.speakers[0]?.character_id || ''
  } catch (e) {
    if (seq === reqSeq) { error.value = errorMessage(e); data.value = null }
  } finally {
    if (seq === reqSeq) loading.value = false
  }
  if (seq === reqSeq) { await nextTick(); renderChart() }
}
function loadMoreBars() { maxBars.value += 12 }
function toggleSpecial(cid: string) {
  specialVisible[cid] = !specialVisible[cid]
  if (selectedId.value === cid && !specialVisible[cid]) selectedId.value = visibleSpeakers.value[0]?.character_id || ''
  if (!selectedId.value) selectedId.value = visibleSpeakers.value[0]?.character_id || ''
}

function renderChart() {
  const d = data.value
  const el = chartEl.value
  if (!el) return
  if (chart && chart.getDom() !== el) { resizeObserver?.disconnect(); resizeObserver = null; chart.dispose(); chart = null }
  if (!chart) {
    chart = echarts.init(el)
    chart.on('click', onChartClick)
    chart.on('brushselected', (p: any) => { void onBrush(p) })
    resizeObserver = new ResizeObserver(() => chart?.resize())
    resizeObserver.observe(el)
  }
  if (!d || !d.timeline.buckets.length) { chart.clear(); return }
  const css = getComputedStyle(document.documentElement)
  const text = css.getPropertyValue('--text').trim() || '#23262c'
  const muted = css.getPropertyValue('--muted').trim() || '#767d88'
  const faint = css.getPropertyValue('--faint').trim() || '#a0a6b0'
  const border = css.getPropertyValue('--border-strong').trim() || '#cdd1da'
  const surface = css.getPropertyValue('--surface').trim() || '#ffffff'
  const tooltip = {
    backgroundColor: surface, borderColor: border, borderWidth: 1, padding: [8, 11],
    // richText 由 ECharts 用 canvas 绘制，不写 DOM HTML；formatter 只能返回纯文本。
    renderMode: 'richText',
    textStyle: { color: text, fontSize: 11, fontFamily: 'Noto Sans SC, Microsoft YaHei UI, sans-serif' },
    extraCssText: 'border-radius:7px;box-shadow:0 8px 28px rgba(20,24,32,.16);',
  }
  const grid = { left: 40, right: 20, top: 34, bottom: 38 }
  const labels = d.timeline.buckets.map((_, i) => bLabel(i))
  let option: any
  lineSeriesIds = []
  if (mode.value === 'histogram') {
    const sp = focus.value; const series = focusSeries.value
    if (!sp || !series) { chart.clear(); return }
    const chars = metric.value === 'chars'
    const values = chars ? series.char_values : series.line_values
    const fl = firstLast(values)
    const marks: any[] = []
    if (fl.first >= 0) {
      marks.push({ xAxis: fl.first, label: { formatter: '首次', color: muted, fontSize: 9, distance: 4 }, lineStyle: { color: faint, type: 'dashed' } })
      if (fl.last !== fl.first) marks.push({ xAxis: fl.last, label: { formatter: '末次', color: muted, fontSize: 9, distance: 4 }, lineStyle: { color: faint, type: 'dashed' } })
    }
    option = {
      animationDuration: 400, grid,
      tooltip: {
        ...tooltip, trigger: 'axis', axisPointer: { type: 'shadow', shadowStyle: { color: 'rgba(110,89,210,.06)' } },
        formatter: (p: any) => {
          const x = Array.isArray(p) ? p[0] : p; const i = x.dataIndex; const b = d.timeline.buckets[i]
          const value = Number(x.value)
          return [
            `${sp.name} · ${bLabel(i)}`,
            rawRange(i),
            `${Number.isFinite(value) ? value.toLocaleString() : String(x.value ?? '')} ${chars ? '字' : '句'}`,
          ].join('\n')
        },
      },
      xAxis: { type: 'category', data: labels, axisTick: { show: false }, axisLine: { lineStyle: { color: border } }, axisLabel: { color: muted, fontSize: 9.5, margin: 9 } },
      yAxis: { type: 'value', minInterval: 1, splitLine: { lineStyle: { color: border, type: [3, 4], opacity: .55 } }, axisLabel: { color: faint, fontSize: 9 }, axisLine: { show: false } },
      series: [{
        name: sp.name, type: 'bar', barMaxWidth: 34,
        data: values.map((v, i) => ({ value: v, itemStyle: { borderRadius: [4, 4, 1, 1], color: i === fl.peak && v > 0 ? sp.color : new echarts.graphic.LinearGradient(0, 0, 0, 1, [{ offset: 0, color: sp.color }, { offset: 1, color: rgba(sp.color, .42) }]) } })),
        markLine: marks.length ? { symbol: 'none', silent: true, animation: false, data: marks } : undefined,
        markPoint: fl.peak > 0 && values[fl.peak] > 0 ? { symbol: 'circle', symbolSize: 10, itemStyle: { color: sp.color, borderColor: surface, borderWidth: 2 }, label: { show: false }, data: [{ coord: [fl.peak, values[fl.peak]] }] } : undefined,
      }],
    }
  } else if (mode.value === 'line') {
    const points = d.timeline.sliding_points || []
    let list = visibleSpeakers.value.slice(0, 7)
    const cur = focus.value
    if (cur && !list.some((s) => s.character_id === cur.character_id)) list = [...list.slice(0, 6), cur]
    lineSeriesIds = list.map((s) => s.character_id)
    const chars = metric.value === 'chars'
    const totals = points.map((p) => (chars ? p.char_count : p.line_count))
    option = {
      animationDuration: 350, grid: { ...grid, bottom: 50, right: 26 }, color: list.map((s) => s.color),
      legend: { type: 'scroll', bottom: 0, left: 'center', icon: 'roundRect', itemWidth: 9, itemHeight: 4, textStyle: { color: muted, fontSize: 9.5 }, pageTextStyle: { color: faint, fontSize: 9 } },
      toolbox: { right: 3, top: 0, itemSize: 13, iconStyle: { borderColor: muted }, feature: { brush: { type: ['rect', 'clear'], title: { rect: '框选时段区间', clear: '清除框选' } } } },
      brush: { xAxisIndex: 0, brushMode: 'single', brushType: 'rect', brushLink: 'none', removeOnClick: true, throttleType: 'debounce', throttleDelay: 250, outOfBrush: { opacity: .3 } },
      tooltip: { ...tooltip, trigger: 'axis', axisPointer: { type: 'line', lineStyle: { color: border, type: 'dashed' } },
        formatter: (params: any) => {
          const arr = Array.isArray(params) ? params : [params]; const i = Number(arr[0].dataIndex); const p = points[i]
          const unit = slideMode.value === 'abs' ? (chars ? ' 字' : ' 句') : slideMode.value === 'share' ? '%' : chars ? ' 字/百字' : ' 句/百句'
          return [
            `进度 ${Number(p.center_percent).toFixed(1)}% · 窗口 ${p.line_count} 句`,
            '滑动窗口内各角色',
            ...arr.slice(0, 8).map((x: any) => `• ${String(x.seriesName ?? '')}  ${Number(x.value).toFixed(slideMode.value === 'abs' ? 0 : 1)}${unit}`),
          ].join('\n')
        } },
      xAxis: { type: 'category', boundaryGap: false, data: points.map((p) => `${p.center_percent.toFixed(0)}%`), axisTick: { show: false }, axisLine: { lineStyle: { color: border } }, axisLabel: { color: muted, fontSize: 9, margin: 8, interval: Math.max(0, Math.floor(points.length / 7) - 1) } },
      yAxis: { type: 'value', splitLine: { lineStyle: { color: border, type: [3, 4], opacity: .55 } }, axisLabel: { color: faint, fontSize: 9, formatter: (v: number) => `${v}${slideMode.value === 'abs' ? '' : '%'}` }, axisLine: { show: false } },
      series: list.map((s) => {
        const sd = d.timeline.series.find((x) => x.character_id === s.character_id)
        const raw = sd ? (chars ? sd.sliding_char_values : sd.sliding_line_values) : []
        const vals = raw.map((v, i) => slideMode.value === 'abs' ? v : totals[i] > 0 ? Number(((v / totals[i]) * 100).toFixed(2)) : 0)
        const isFocus = s.character_id === focus.value?.character_id
        return { name: s.name, type: 'line', data: vals, smooth: .32, symbol: 'circle', showSymbol: isFocus, symbolSize: isFocus ? 5 : 3, z: isFocus ? 4 : 1, lineStyle: { width: isFocus ? 2.4 : 1.2, color: s.color, opacity: isFocus ? 1 : .55 }, itemStyle: { color: s.color, borderColor: surface, borderWidth: 1.2 }, emphasis: { focus: 'series' } }
      }),
    }
  } else {
    const list = visibleSpeakers.value; lineSeriesIds = []
    const chars = metric.value === 'chars'
    const counts = list.map((s) => { const sd = d.timeline.series.find((x) => x.character_id === s.character_id); return sd ? (chars ? sd.char_values : sd.line_values) : [] })
    const totals = labels.map((_, i) => counts.reduce((sum, arr) => sum + Number(arr[i] || 0), 0))
    option = {
      animationDuration: 350, grid: { ...grid, bottom: 52 },
      tooltip: { ...tooltip, trigger: 'axis', formatter: (params: any) => {
        const arr = Array.isArray(params) ? params : [params]; const i = Number(arr[0].dataIndex)
        return [
          `${bLabel(i)} · ${rawRange(i)}`,
          ...arr.slice().reverse().filter((x: any) => Number(x.value) > 0).slice(0, 10)
            .map((x: any) => `• ${String(x.seriesName ?? '')}  ${Number(x.value).toFixed(1)}%`),
        ].join('\n')
      } },
      legend: { type: 'scroll', bottom: 0, left: 'center', icon: 'roundRect', itemWidth: 9, itemHeight: 4, textStyle: { color: muted, fontSize: 9.5 }, pageTextStyle: { color: faint, fontSize: 9 } },
      xAxis: { type: 'category', boundaryGap: false, data: labels, axisTick: { show: false }, axisLine: { lineStyle: { color: border } }, axisLabel: { color: muted, fontSize: 9.5, margin: 8 } },
      yAxis: { type: 'value', min: 0, max: 100, splitLine: { lineStyle: { color: border, type: [3, 4], opacity: .55 } }, axisLabel: { color: faint, fontSize: 9, formatter: '{value}%' }, axisLine: { show: false } },
      series: list.map((s, si) => ({ name: s.name, type: 'line', stack: 'all', smooth: .3, showSymbol: false, lineStyle: { width: 1, color: s.color }, itemStyle: { color: s.color }, areaStyle: { color: s.color, opacity: .44 }, emphasis: { focus: 'series' }, data: labels.map((_, i) => totals[i] > 0 ? Number(((Number(counts[si][i] || 0) / totals[i]) * 100).toFixed(2)) : 0) })),
    }
  }
  chart.setOption(option, true)
  chart.resize()
}
function openLine(uid?: string | null) { if (uid) emit('open-line', uid) }
function onChartClick(params: any) {
  const d = data.value; if (!d) return
  if (mode.value === 'histogram') {
    const s = focusSeries.value; openLine(s?.bucket_first_line_uids[params.dataIndex] || d.timeline.buckets[params.dataIndex]?.start_line_uid)
  } else if (mode.value === 'area') {
    const sp = d.speakers.find((s) => s.name === params.seriesName); const sd = d.timeline.series.find((s) => s.character_id === sp?.character_id)
    openLine(sd?.bucket_first_line_uids[params.dataIndex] || d.timeline.buckets[params.dataIndex]?.start_line_uid)
  } else {
    selectedId.value = lineSeriesIds[params.seriesIndex] || selectedId.value
  }
}
async function onBrush(params: any) {
  const d = data.value; if (!d || mode.value !== 'line') return
  const entries = params?.batch?.[0]?.selected?.filter((x: any) => Array.isArray(x.dataIndex) && x.dataIndex.length) || []
  if (!entries.length) return
  const pref = entries.find((x: any) => lineSeriesIds[x.seriesIndex] === focus.value?.character_id) || entries[0]
  const cid = lineSeriesIds[pref.seriesIndex]; if (!cid) return
  const pts = d.timeline.sliding_points; const min = Math.min(...pref.dataIndex); const max = Math.max(...pref.dataIndex)
  if (!pts[min] || !pts[max]) return
  try {
    const res = await api.get<{ total: number; lines: LineData[] }>('/api/analysis/range-lines', { game_id: props.gameId, scope_type: props.scopeType, scope_id: props.scopeId || props.gameId, start_index: pts[min].start_index, end_index: pts[max].end_index, character_id: cid })
    if (!res.lines.length) { v3Toast('该时段没有此角色的台词。', 'info'); return }
    rangeLines.value = res.lines
  } catch (e) { v3Toast(errorMessage(e), 'error') }
}
function openRangeLine(line: LineData) { rangeLines.value = null; emit('open-line', line.line_uid) }
function retry() { load() }

watch(() => [props.gameId, props.scopeType, props.scopeId] as const, () => { load() })
watch(() => props.gameId, () => {
  selectedId.value = ''
  for (const key of Object.keys(specialVisible)) delete specialVisible[key]
  rangeLines.value = null
})
watch(() => buckets.value, () => { load() })
watch([metric, mode, slideMode, focus, () => ({ ...specialVisible })], async () => { await nextTick(); renderChart() }, { deep: true })
watch(() => [appState.theme, appState.lightAccent, appState.darkAccent, appState.nightColor], async () => { await nextTick(); renderChart() })
watch(specialVisible, () => { if (!visibleSpeakers.value.some((s) => s.character_id === selectedId.value)) selectedId.value = visibleSpeakers.value[0]?.character_id || '' }, { deep: true })
onMounted(async () => { await load() })
onBeforeUnmount(() => { reqSeq++; resizeObserver?.disconnect(); chart?.dispose(); chart = null })
</script>

<template>
  <div class="analysis-pane">
    <div class="analysis-scroll">
      <div v-if="loading && !data" class="loading-block"><span class="spinner" /> 正在加载…</div>
      <div v-else-if="error" class="empty-state"><div class="empty-icon"><BarChart3 :size="23" /></div><h4>分析加载失败</h4><p>{{ error }}</p><button type="button" class="btn btn-sm btn-soft" @click="retry"><RotateCcw :size="13" /> 重试</button></div>
      <template v-else-if="data">
        <div class="analysis-head">
          <div><p class="kicker">READING RHYTHM</p><h1>{{ data.scope.name }}</h1><p>{{ data.scope.line_count.toLocaleString() }} 行 · {{ data.totals.chars.toLocaleString() }} 字 · {{ data.totals.speaker_count }} 位角色</p></div>
          <div class="analysis-controls">
            <div class="pill-tabs"><button v-for="n in [5, 10, 20, 50]" :key="n" type="button" :class="{ 'is-active': buckets === n }" @click="buckets = n">{{ n }} 等分</button></div>
            <div class="pill-tabs"><button type="button" :class="{ 'is-active': metric === 'lines' }" @click="metric = 'lines'">台词条数</button><button type="button" :class="{ 'is-active': metric === 'chars' }" @click="metric = 'chars'">可见字数</button></div>
          </div>
        </div>
        <div v-if="data.bucket_shortened" class="shorten-note"><Info :size="13" /> 已调整为 {{ data.effective_buckets }} 个时段。</div>
        <div class="analysis-body" :class="{ 'is-loading': loading }">
          <aside class="rank-panel">
            <div class="panel-head"><div><p class="kicker">SPEAKER RANKING</p><h3>角色排行</h3></div><span>{{ metric === 'chars' ? '按字数' : '按条数' }}</span></div>
            <div class="rank-list">
              <button v-for="(s, i) in ranked" :key="s.character_id" type="button" class="rank-row" :class="{ 'is-active': focus?.character_id === s.character_id }" @click="selectedId = s.character_id">
                <span class="rank-no">{{ String(i + 1).padStart(2, '0') }}</span>
                <CharacterAvatar :name="s.name" :color="s.color" :size="25" :muted="s.is_special" />
                <span class="rank-main"><span class="rank-top"><strong>{{ s.name }}</strong><b>{{ (metric === 'chars' ? s.char_count : s.line_count).toLocaleString() }}</b></span><span class="rank-track"><i :style="{ width: `${Math.max(3, ((metric === 'chars' ? s.char_count : s.line_count) / maxRank) * 100)}%`, background: s.color }" /></span></span>
              </button>
              <div v-if="!ranked.length" class="faint tiny">暂无角色。</div>
            </div>
            <div v-if="specialSpeakers.length" class="special-box">
              <p>特殊桶 · 可勾选显示</p>
              <div class="special-list"><button v-for="s in specialSpeakers" :key="s.character_id" type="button" :class="{ 'is-on': !!specialVisible[s.character_id] }" :title="`${s.name}：${s.line_count} 行 / ${s.char_count} 字`" @click="toggleSpecial(s.character_id)"><i :style="{ background: s.color }" />{{ s.name }}<small>{{ s.line_count }}</small></button></div>
              <p class="special-note">旁白、系统等单独统计。</p>
            </div>
          </aside>
          <section class="chart-panel">
            <div class="chart-head">
              <div><p class="kicker">RHYTHM & DISTRIBUTION</p><h3>{{ mode === 'histogram' ? `${focus?.name || ''} · 时段分布` : mode === 'line' ? '滑动窗口活跃度' : '角色占比 · 堆叠面积' }}</h3><p>{{ mode === 'histogram' ? '点击柱状图可跳到对应台词。' : mode === 'line' ? '拖动框选可查看区间台词。' : '点击色块可跳到对应台词。' }}</p></div>
              <div class="pill-tabs mode-tabs"><button type="button" :class="{ 'is-active': mode === 'histogram' }" @click="mode = 'histogram'">时段直方图</button><button type="button" :class="{ 'is-active': mode === 'line' }" @click="mode = 'line'">活跃度折线</button><button type="button" :class="{ 'is-active': mode === 'area' }" @click="mode = 'area'">堆叠占比</button></div>
            </div>
            <div class="chart-options">
              <label v-if="mode !== 'area'" class="focus-pick"><span>焦点角色</span><select v-model="selectedId" class="select"><option v-for="s in visibleSpeakers" :key="s.character_id" :value="s.character_id">{{ s.name }}{{ s.is_special ? ' · 特殊桶' : '' }}</option></select></label>
              <div v-if="mode === 'line'" class="slide-modes"><button v-for="m in ([{v:'abs',l:'绝对数'},{v:'per100',l:metric==='chars'?'每百字':'每百句'},{v:'share',l:'占比'}] as const)" :key="m.v" type="button" :class="{ 'is-active': slideMode === m.v }" @click="slideMode = m.v">{{ m.l }}</button></div>
              <span v-if="mode === 'area'" class="area-note"><Layers :size="12" /> 按当前角色占比显示</span>
            </div>
            <div class="chart-wrap"><div ref="chartEl" class="chart-canvas"></div><div v-if="!visibleSpeakers.length" class="chart-empty">请选择要显示的角色。</div></div>
            <div class="chart-note"><span v-if="mode === 'histogram'"><Sparkles :size="12" /> 标注首次、末次与峰值</span><span v-else-if="mode === 'line'"><Info :size="12" /> 拖动框选区间查看台词</span><span v-else><Layers :size="12" /> 点击色块查看台词</span><span class="chart-note-right">点击跳转</span></div>
          </section>
        </div>
        <div class="insight-row">
          <div class="insight-card"><div class="insight-title"><span class="insight-icon"><TrendingUp :size="15" /></span><div><p class="kicker">FOCUS INSIGHT</p><h3>{{ focus?.name || '角色' }} · 出场与峰值</h3></div></div><div v-if="focus" class="mini-stats"><div><span>首次</span><b>第 {{ focus.first_gidx + 1 }} 句</b></div><div><span>末次</span><b>第 {{ focus.last_gidx + 1 }} 句</b></div><div><span>说话轮次</span><b>{{ focus.turn_count }} 轮</b></div><div><span>最长连续</span><b>{{ focus.longest_streak?.line_count || 0 }} 句</b></div></div><button v-if="focus?.densest_window" type="button" class="peak-btn" @click="emit('open-line', focus.densest_window.start_line_uid)"><Sparkles :size="14" /><div><span>最密集窗口 · 宽 {{ focus.densest_window.window_size }} 句</span><strong>{{ focus.densest_window.line_count }} 句在该窗口内 · {{ focus.densest_window.start_percent.toFixed(1) }}%–{{ focus.densest_window.end_percent.toFixed(1) }}%</strong></div><span class="peak-go">→</span></button></div>
          <div class="insight-card"><div class="insight-title"><span class="insight-icon alt"><BarChart3 :size="15" /></span><div><p class="kicker">SCOPE NOTES</p><h3>这一范围构成</h3></div></div><div class="kind-bars"><div><span>对白</span><i><b :style="{ width: `${data.totals.dialogue_ratio * 100}%` }" /></i><em>{{ data.totals.kind_counts.dialogue }}</em></div><div><span>旁白</span><i><b :style="{ width: `${data.totals.narration_ratio * 100}%`, background: 'var(--success)' }" /></i><em>{{ data.totals.kind_counts.narration }}</em></div><div><span>其它</span><i><b :style="{ width: `${((data.totals.kind_counts.system + data.totals.kind_counts.choice) / Math.max(1, data.totals.lines)) * 100}%`, background: 'var(--warn)' }" /></i><em>{{ data.totals.kind_counts.system + data.totals.kind_counts.choice }}</em></div></div><div v-if="data.totals.hidden_count" class="hidden-kind-row"><span>隐藏</span><p>已从以上统计中排除</p><em>{{ data.totals.hidden_count }} 句</em></div><div v-if="data.peaks.overall_densest" class="overall-peak"><span>全范围最密集窗口</span><strong>{{ data.peaks.overall_densest.start_percent.toFixed(1) }}% – {{ data.peaks.overall_densest.end_percent.toFixed(1) }}%</strong><p>原句 #{{ data.peaks.overall_densest.start_gidx + 1 }}–#{{ data.peaks.overall_densest.end_gidx + 1 }} · 共 {{ data.peaks.overall_densest.line_count }} 行。滑动窗宽 {{ data.timeline.window_size }} 句。</p></div></div>
        </div>
      </template>
    </div>
    <div v-if="loading && data" class="analysis-loading-mask"><span class="spinner" /></div>
    <Modal v-if="rangeLines" :title="`${focus?.name || ''} · 框选区间台词`" :subtitle="`共 ${rangeLines.length} 句，点击任意一句跳到原文。`" width="640px" @close="rangeLines = null">
      <div class="range-list"><button v-for="line in rangeLines" :key="line.line_uid" type="button" class="range-line" @click="openRangeLine(line)"><span class="range-no">#{{ line.gidx + 1 }}</span><span class="range-main"><LineText :text="line.text" :show-ruby="false" /><small>{{ line.scene_name }} · {{ line.speaker_label }}</small></span><span>→</span></button></div>
    </Modal>
  </div>
</template>

<style scoped>
.analysis-pane { position: relative; flex: 1; min-height: 0; background: var(--surface); }
.analysis-scroll { height: 100%; overflow-y: auto; padding: 26px clamp(18px, 3.2vw, 38px) 50px; }
.kicker { color: var(--accent); font-size: 9px; font-weight: 700; letter-spacing: .11em; }
.analysis-head { display: flex; align-items: flex-end; justify-content: space-between; gap: 18px; }
.analysis-head h1 { margin-top: 4px; font-size: clamp(21px, 2.2vw, 28px); line-height: 1.35; font-weight: 650; }
.analysis-head p:last-child { margin-top: 4px; color: var(--muted); font-size: 11px; }
.analysis-controls { display: flex; gap: 7px; flex-wrap: wrap; justify-content: flex-end; }
.pill-tabs { display: inline-flex; gap: 2px; padding: 2px; border: 1px solid var(--border); border-radius: 6px; background: var(--surface-2); }
.pill-tabs button { height: 25px; padding: 0 8px; border: 0; border-radius: 4px; background: transparent; color: var(--muted); font-size: 10px; white-space: nowrap; }
.pill-tabs button:hover { color: var(--text); }
.pill-tabs button.is-active { background: var(--surface); color: var(--text); box-shadow: 0 1px 4px rgba(20, 24, 32, .12); }
.shorten-note { display: flex; align-items: center; gap: 5px; margin-top: 11px; padding: 6px 9px; border-radius: 6px; background: var(--warn-soft); color: var(--warn); font-size: 10.5px; }
.analysis-body { display: grid; grid-template-columns: 226px minmax(0, 1fr); gap: 15px; align-items: start; margin-top: 17px; transition: opacity .15s; }
.analysis-body.is-loading { opacity: .55; pointer-events: none; }
.rank-panel { padding: 13px 9px 12px; border: 1px solid var(--border); border-radius: 9px; background: var(--surface); }
.panel-head { display: flex; justify-content: space-between; align-items: flex-end; gap: 6px; padding: 0 4px 8px; }
.panel-head h3 { margin-top: 2px; font-size: 14px; font-weight: 600; }
.panel-head > span { color: var(--faint); font-size: 9px; padding-bottom: 2px; }
.rank-list { display: flex; flex-direction: column; gap: 1px; max-height: 320px; overflow-y: auto; }
.rank-row { display: flex; align-items: center; gap: 6px; width: 100%; padding: 5px 5px; border: 0; border-radius: 6px; background: transparent; text-align: left; }
.rank-row:hover { background: var(--surface-2); }
.rank-row.is-active { background: var(--accent-soft); }
.rank-no { flex: 0 0 15px; color: var(--faint); font-family: var(--font-mono); font-size: 8px; }
.rank-row.is-active .rank-no { color: var(--accent); }
.rank-main { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; }
.rank-top { display: flex; justify-content: space-between; gap: 4px; align-items: center; }
.rank-top strong { font-size: 10.5px; font-weight: 550; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.rank-top b { font-family: var(--font-mono); font-size: 9px; font-weight: 500; color: var(--text-2); }
.rank-track { display: block; height: 2.5px; border-radius: 99px; background: var(--surface-3); overflow: hidden; }
.rank-track i { display: block; height: 100%; border-radius: inherit; opacity: .8; }
.special-box { margin-top: 10px; padding: 10px 4px 0; border-top: 1px solid var(--border); }
.special-box > p:first-child { color: var(--muted); font-size: 9.5px; font-weight: 550; }
.special-list { display: flex; flex-wrap: wrap; gap: 4px; margin-top: 6px; }
.special-list button { display: inline-flex; align-items: center; gap: 4px; height: 23px; padding: 0 6px; border: 1px solid var(--border); border-radius: 5px; background: transparent; color: var(--muted); font-size: 9px; }
.special-list button:hover { color: var(--text); }
.special-list button.is-on { background: var(--accent-soft); color: var(--accent); border-color: transparent; }
.special-list i { width: 5px; height: 5px; border-radius: 50%; opacity: .75; }
.special-list small { font-size: 8px; color: var(--faint); }
.special-note { margin-top: 7px; color: var(--faint); font-size: 8.5px; line-height: 1.65; }
.chart-panel { min-width: 0; padding: 14px 15px 10px; border: 1px solid var(--border); border-radius: 9px; background: var(--surface); }
.chart-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 10px; }
.chart-head h3 { margin-top: 2px; font-size: 16px; font-weight: 600; }
.chart-head p:not(.kicker) { margin-top: 3px; max-width: 520px; color: var(--muted); font-size: 9.5px; line-height: 1.65; }
.mode-tabs { flex: 0 0 auto; }
.chart-options { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; min-height: 36px; margin-top: 9px; padding: 5px 7px; border: 1px solid var(--border); border-radius: 6px; background: var(--surface-2); }
.focus-pick { display: inline-flex; align-items: center; gap: 5px; color: var(--faint); font-size: 9px; }
.focus-pick .select { height: 25px; width: auto; min-width: 105px; max-width: 150px; padding: 0 22px 0 6px; font-size: 9.5px; border-radius: 5px; background-position: calc(100% - 12px) 50%, calc(100% - 8px) 50%; }
.slide-modes { display: inline-flex; gap: 2px; padding: 2px; border: 1px solid var(--border); border-radius: 5px; background: var(--surface); }
.slide-modes button { border: 0; border-radius: 3px; padding: 3px 6px; background: transparent; color: var(--muted); font-size: 9px; }
.slide-modes button.is-active { background: var(--accent); color: #fff; }
.area-note { display: inline-flex; align-items: center; gap: 4px; color: var(--muted); font-size: 9.5px; }
.chart-wrap { position: relative; height: 300px; margin-top: 5px; }
.chart-canvas { width: 100%; height: 100%; }
.chart-empty { position: absolute; inset: 0; display: grid; place-items: center; background: color-mix(in srgb, var(--surface) 86%, transparent); color: var(--muted); font-size: 10.5px; }
.chart-note { display: flex; align-items: center; gap: 10px; padding-top: 7px; border-top: 1px solid var(--border); color: var(--faint); font-size: 8.5px; line-height: 1.6; }
.chart-note span { display: inline-flex; align-items: center; gap: 4px; }
.chart-note-right { margin-left: auto; white-space: nowrap; }
.insight-row { display: grid; grid-template-columns: 1fr 1fr; gap: 13px; margin-top: 13px; }
.insight-card { padding: 13px 15px; border: 1px solid var(--border); border-radius: 9px; background: var(--surface); }
.insight-title { display: flex; align-items: center; gap: 8px; }
.insight-icon { width: 29px; height: 29px; display: grid; place-items: center; border-radius: 8px; background: var(--accent-soft); color: var(--accent); flex: 0 0 auto; }
.insight-icon.alt { background: var(--success-soft); color: var(--success); }
.insight-title h3 { margin-top: 1px; font-size: 12.5px; font-weight: 600; }
.mini-stats { display: grid; grid-template-columns: repeat(4, 1fr); gap: 0; margin-top: 11px; padding: 9px 0; border-top: 1px solid var(--border); border-bottom: 1px solid var(--border); }
.mini-stats div { display: flex; flex-direction: column; gap: 1px; padding-left: 9px; border-left: 1px solid var(--border); }
.mini-stats div:first-child { padding-left: 0; border-left: 0; }
.mini-stats span { color: var(--faint); font-size: 8.5px; }
.mini-stats b { font-size: 10.5px; font-weight: 600; }
.peak-btn { display: flex; align-items: center; gap: 7px; width: 100%; margin-top: 9px; padding: 8px 9px; border: 0; border-radius: 6px; background: var(--accent-soft); color: var(--accent-2); text-align: left; }
.peak-btn div { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 1px; }
.peak-btn span { font-size: 8.5px; }
.peak-btn strong { font-size: 10px; font-weight: 600; color: var(--text-2); }
.peak-btn .peak-go { font-size: 14px; color: var(--accent); }
.kind-bars { display: flex; flex-direction: column; gap: 7px; margin-top: 13px; }
.kind-bars > div { display: grid; grid-template-columns: 28px 1fr 46px; align-items: center; gap: 7px; color: var(--muted); font-size: 9.5px; }
.kind-bars i { display: block; height: 5px; border-radius: 99px; background: var(--surface-3); overflow: hidden; }
.kind-bars b { display: block; height: 100%; border-radius: inherit; background: var(--accent); opacity: .85; }
.kind-bars em { text-align: right; font-style: normal; font-family: var(--font-mono); font-size: 9px; color: var(--text-2); }
.hidden-kind-row { display: flex; align-items: center; gap: 7px; margin-top: 9px; padding-top: 8px; border-top: 1px dashed var(--border); color: var(--muted); font-size: 9.5px; }
.hidden-kind-row p { flex: 1; margin: 0; color: var(--faint); font-size: 9px; }
.hidden-kind-row em { font-style: normal; font-family: var(--font-mono); font-size: 9px; color: var(--text-2); }
.overall-peak { margin-top: 10px; padding-top: 9px; border-top: 1px solid var(--border); }
.overall-peak span { display: block; color: var(--faint); font-size: 8.5px; }
.overall-peak strong { display: block; margin-top: 2px; font-size: 11px; font-weight: 600; }
.overall-peak p { margin-top: 2px; color: var(--muted); font-size: 9px; line-height: 1.65; }
.analysis-loading-mask { position: absolute; inset: 0; display: grid; place-items: center; background: color-mix(in srgb, var(--surface) 55%, transparent); }
.range-list { display: flex; flex-direction: column; max-height: 420px; overflow-y: auto; }
.range-line { display: flex; align-items: flex-start; gap: 9px; width: 100%; padding: 10px 5px; border: 0; border-bottom: 1px solid var(--border); background: transparent; text-align: left; }
.range-line:hover { background: var(--surface-2); }
.range-no { flex: 0 0 auto; padding-top: 2px; color: var(--faint); font-family: var(--font-mono); font-size: 8.5px; }
.range-main { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; font-size: 12px; line-height: 1.75; }
.range-main small { color: var(--faint); font-size: 9px; }
@media (max-width: 1100px) {
  .analysis-body { grid-template-columns: 1fr; }
  .rank-list { display: grid; grid-template-columns: 1fr 1fr; max-height: 230px; }
}
@media (max-width: 820px) {
  .analysis-head { flex-direction: column; align-items: flex-start; }
  .analysis-controls { justify-content: flex-start; }
  .chart-head { flex-direction: column; }
  .insight-row { grid-template-columns: 1fr; }
  .chart-note-right { display: none; }
}
</style>
