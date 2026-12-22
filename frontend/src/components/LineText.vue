<script setup lang="ts">
import { computed } from 'vue'
import type { RubyPart } from '../types'

const props = withDefaults(
  defineProps<{
    text: string
    highlights?: number[][]
    ruby?: RubyPart[]
    showRuby?: boolean
    protagonistName?: string | null
  }>(),
  { highlights: () => [], ruby: () => [], showRuby: true, protagonistName: null },
)

interface Segment {
  text: string
  mark: boolean
  ruby?: { base: string; reading: string }
}

const displayText = computed(() => {
  if (!props.protagonistName) return props.text
  return props.text.replace(/\{protagonist\}/g, props.protagonistName)
})

const segments = computed<Segment[]>(() => {
  const text = displayText.value
  const changed = text !== props.text
  const marks = changed ? [] : (props.highlights || [])
  const rubyParts = changed ? [] : props.showRuby ? (props.ruby || []) : []
  const points = new Set<number>([0, text.length])
  for (const span of marks) {
    const a = Math.max(0, Math.min(text.length, span[0]))
    const b = Math.max(0, Math.min(text.length, span[1]))
    if (b > a) {
      points.add(a)
      points.add(b)
    }
  }
  for (const r of rubyParts) {
    const a = Math.max(0, Math.min(text.length, r.start))
    const b = Math.max(0, Math.min(text.length, r.end))
    if (b > a) {
      points.add(a)
      points.add(b)
    }
  }
  const sorted = [...points].sort((a, b) => a - b)
  const out: Segment[] = []
  for (let i = 0; i < sorted.length - 1; i++) {
    const a = sorted[i]
    const b = sorted[i + 1]
    if (b <= a) continue
    const mark = marks.some((s) => a >= s[0] && b <= s[1])
    const ruby = rubyParts.find((r) => a >= r.start && b <= r.end)
    out.push({
      text: text.slice(a, b),
      mark,
      ruby: ruby ? { base: ruby.base, reading: ruby.reading } : undefined,
    })
  }
  return out
})
</script>

<template>
  <span class="line-text-render">
    <template v-for="(seg, i) in segments" :key="i">
      <mark v-if="seg.mark" class="mark">
        <ruby v-if="seg.ruby && props.showRuby">{{ seg.text }}<rt>{{ seg.ruby.reading }}</rt></ruby>
        <template v-else>{{ seg.text }}</template>
      </mark>
      <ruby v-else-if="seg.ruby && props.showRuby">{{ seg.text }}<rt>{{ seg.ruby.reading }}</rt></ruby>
      <template v-else>{{ seg.text }}</template>
    </template>
  </span>
</template>

