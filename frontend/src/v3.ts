import { reactive } from 'vue'

export type V3Theme = 'light' | 'dark'
export interface V3Toast { id: number; message: string; type: 'success' | 'error' | 'info' }

export const DEFAULT_LIGHT_ACCENT = '#6e59d2'
export const DEFAULT_DARK_ACCENT = '#a796ff'
export const DEFAULT_NIGHT_COLOR = '#1e1f22'

export const appState = reactive({
  theme: 'light' as V3Theme,
  lightAccent: DEFAULT_LIGHT_ACCENT,
  darkAccent: DEFAULT_DARK_ACCENT,
  nightColor: DEFAULT_NIGHT_COLOR,
  toasts: [] as V3Toast[],
  toastId: 0,
})

const HEX_COLOR = /^#[0-9a-fA-F]{6}$/
function rgb(hex: string): [number, number, number] {
  const h = hex.replace('#', '')
  return [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)]
}
function toHex(r: number, g: number, b: number): string {
  const c = (v: number) => Math.max(0, Math.min(255, Math.round(v))).toString(16).padStart(2, '0')
  return `#${c(r)}${c(g)}${c(b)}`
}
function mix(a: string, b: string, t: number): string {
  const [ar, ag, ab] = rgb(a)
  const [br, bg, bb] = rgb(b)
  return toHex(ar + (br - ar) * t, ag + (bg - ag) * t, ab + (bb - ab) * t)
}
function rgba(hex: string, alpha: number): string {
  const [r, g, b] = rgb(hex)
  return `rgba(${r}, ${g}, ${b}, ${alpha})`
}
function luminance(hex: string): number {
  const [r, g, b] = rgb(hex).map((v) => {
    const c = v / 255
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4
  })
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}
function validHex(v: unknown): v is string { return typeof v === 'string' && HEX_COLOR.test(v) }
function setVar(name: string, value: string | null) {
  const root = document.documentElement
  if (value === null) root.style.removeProperty(name)
  else root.style.setProperty(name, value)
}

/** 把可自定义的主题色 / 夜间背景应用到当前主题的 CSS 变量。 */
export function applyV3Palette() {
  const root = document.documentElement
  const dark = appState.theme === 'dark'
  const accent = dark ? appState.darkAccent : appState.lightAccent
  const isDefaultAccent = accent.toLowerCase() === (dark ? DEFAULT_DARK_ACCENT : DEFAULT_LIGHT_ACCENT)
  if (isDefaultAccent) {
    for (const name of ['--accent', '--accent-2', '--accent-soft', '--selection']) setVar(name, null)
  } else {
    setVar('--accent', accent)
    if (dark) {
      setVar('--accent-2', mix(accent, '#ffffff', 0.18))
      setVar('--accent-soft', rgba(accent, 0.18))
      setVar('--selection', rgba(accent, 0.24))
    } else {
      setVar('--accent-2', mix(accent, '#000000', 0.14))
      setVar('--accent-soft', mix(accent, '#ffffff', 0.88))
      setVar('--selection', rgba(accent, 0.15))
    }
  }
  const night = appState.nightColor
  const nightCustom = dark && night.toLowerCase() !== DEFAULT_NIGHT_COLOR
  const nightVars = ['--bg', '--surface', '--surface-2', '--surface-3', '--border', '--border-strong', '--text', '--text-2', '--muted', '--faint']
  if (!nightCustom) {
    for (const name of nightVars) setVar(name, null)
    return
  }
  const lightBase = luminance(night) > 0.5
  const toward = lightBase ? '#000000' : '#ffffff'
  setVar('--bg', night)
  setVar('--surface', mix(night, toward, 0.05))
  setVar('--surface-2', mix(night, toward, 0.095))
  setVar('--surface-3', mix(night, toward, 0.15))
  setVar('--border', mix(night, toward, 0.16))
  setVar('--border-strong', mix(night, toward, 0.26))
  setVar('--text', mix(night, lightBase ? '#000000' : '#ffffff', 0.86))
  setVar('--text-2', mix(night, lightBase ? '#000000' : '#ffffff', 0.7))
  setVar('--muted', mix(night, lightBase ? '#000000' : '#ffffff', 0.52))
  setVar('--faint', mix(night, lightBase ? '#000000' : '#ffffff', 0.38))
  root.style.colorScheme = lightBase ? 'light' : 'dark'
}

function persistAppearance() {
  try {
    localStorage.setItem('mujian:v3:accentLight', appState.lightAccent)
    localStorage.setItem('mujian:v3:accentDark', appState.darkAccent)
    localStorage.setItem('mujian:v3:nightColor', appState.nightColor)
  } catch {}
}
export function setThemeAccent(theme: V3Theme, value: string) {
  if (!validHex(value)) return
  if (theme === 'light') appState.lightAccent = value.toLowerCase()
  else appState.darkAccent = value.toLowerCase()
  persistAppearance()
  applyV3Palette()
}
export function setNightColor(value: string) {
  if (!validHex(value)) return
  appState.nightColor = value.toLowerCase()
  persistAppearance()
  applyV3Palette()
}
export function resetAppearanceColors() {
  appState.lightAccent = DEFAULT_LIGHT_ACCENT
  appState.darkAccent = DEFAULT_DARK_ACCENT
  appState.nightColor = DEFAULT_NIGHT_COLOR
  persistAppearance()
  applyV3Palette()
}

export function applyV3Theme(theme: V3Theme) {
  appState.theme = theme
  document.documentElement.dataset.theme = theme
  document.documentElement.style.colorScheme = theme
  try { localStorage.setItem('mujian:v3:theme', theme) } catch {}
  applyV3Palette()
}

export function initV3Theme() {
  let saved: string | null = null
  try { saved = localStorage.getItem('mujian:v3:theme') } catch {}
  try {
    const la = localStorage.getItem('mujian:v3:accentLight')
    const da = localStorage.getItem('mujian:v3:accentDark')
    const nc = localStorage.getItem('mujian:v3:nightColor')
    if (validHex(la)) appState.lightAccent = la.toLowerCase()
    if (validHex(da)) appState.darkAccent = da.toLowerCase()
    if (validHex(nc)) appState.nightColor = nc.toLowerCase()
  } catch {}
  applyV3Theme(saved === 'dark' ? 'dark' : 'light')
}

export function v3Toast(message: string, type: V3Toast['type'] = 'success', duration = 3200) {
  const id = ++appState.toastId
  appState.toasts.push({ id, message, type })
  window.setTimeout(() => dismissV3Toast(id), duration)
}

export function dismissV3Toast(id: number) {
  const i = appState.toasts.findIndex((t) => t.id === id)
  if (i >= 0) appState.toasts.splice(i, 1)
}

export function apiErrorMessage(e: any): string {
  if (!e) return '操作失败'
  if (e instanceof Error) return e.message
  if (typeof e === 'string') return e
  if (typeof e.detail === 'string') return e.detail
  if (e.detail?.message) return e.detail.message
  return JSON.stringify(e).slice(0, 400)
}
