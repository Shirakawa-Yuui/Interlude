import { ref } from 'vue'

/** 场景颜色：默认色永远在前，自定义色最多 6 个，满了以后按循环指针依次覆盖自定义色槽。 */
export const SCENE_COLOR_PRESETS = ['#7c5bd3', '#4b8bd6', '#3d9a83', '#c58b38', '#cf5d6b', '#7c8794']
export const MAX_SCENE_CUSTOM_COLORS = 6
const STORAGE_KEY = 'mujian:v3:sceneCustomColors'
const CURSOR_KEY = 'mujian:v3:sceneCustomColorCursor'
const HEX = /^#[0-9a-fA-F]{6}$/

function loadCustomColors(): string[] {
  try {
    const parsed = JSON.parse(localStorage.getItem(STORAGE_KEY) || '[]')
    if (!Array.isArray(parsed)) return []
    return [...new Set(parsed.filter((x): x is string => typeof x === 'string' && HEX.test(x)).map((x) => x.toLowerCase()))]
      .slice(0, MAX_SCENE_CUSTOM_COLORS)
  } catch { return [] }
}

export const sceneCustomColors = ref<string[]>(loadCustomColors())
export const sceneCustomColorCursor = ref<number>(loadCursor(sceneCustomColors.value.length))

function loadCursor(length: number): number {
  if (length < MAX_SCENE_CUSTOM_COLORS) return length
  try {
    const parsed = Number(localStorage.getItem(CURSOR_KEY))
    if (Number.isInteger(parsed) && parsed >= 0) return parsed % MAX_SCENE_CUSTOM_COLORS
  } catch {}
  return 0
}

function persist() {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(sceneCustomColors.value))
    localStorage.setItem(CURSOR_KEY, String(sceneCustomColorCursor.value))
  } catch {}
}

export function addSceneCustomColor(input: string): void {
  if (!HEX.test(input)) return
  const color = input.toLowerCase()
  if (SCENE_COLOR_PRESETS.includes(color) || sceneCustomColors.value.includes(color)) return
  const next = [...sceneCustomColors.value]
  let cursor = sceneCustomColorCursor.value
  if (next.length < MAX_SCENE_CUSTOM_COLORS) {
    next.push(color)
    cursor = next.length % MAX_SCENE_CUSTOM_COLORS
  } else {
    // 已满 6 个：依次覆盖第 1、2、3… 个自定义色槽，满一圈后回到第 1 个。
    const index = ((cursor % MAX_SCENE_CUSTOM_COLORS) + MAX_SCENE_CUSTOM_COLORS) % MAX_SCENE_CUSTOM_COLORS
    next[index] = color
    cursor = (index + 1) % MAX_SCENE_CUSTOM_COLORS
  }
  sceneCustomColors.value = next
  sceneCustomColorCursor.value = cursor
  persist()
}
