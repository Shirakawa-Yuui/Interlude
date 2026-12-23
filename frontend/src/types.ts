export type ThemeName = 'paper' | 'sepia' | 'night'

export interface RubyPart {
  base: string
  reading: string
  start: number
  end: number
}

export interface SpeakerInfo {
  id: string
  name: string
  canonical_name: string
  color: string
  is_special: boolean
  is_protagonist: boolean
}

export interface LineData {
  line_uid: string
  game_id: string
  game_name?: string | null
  route_id: string
  scene_id: string
  scene_name?: string | null
  scene_order?: number | null
  order_in_scene: number
  order_in_file: number
  gidx: number
  speaker_id: string
  raw_speaker?: string | null
  speaker_label: string
  speaker: SpeakerInfo
  text: string
  raw_text: string
  ruby: RubyPart[]
  char_count: number
  sentence_count: number
  kind: 'dialogue' | 'narration' | 'choice' | 'system' | string
  confidence: number
  source_rule: string
  source_path: string
  episode_index: number
  source_line_start: number
  source_line_end: number
  needs_review: boolean
  review_reasons: string[]
  removed_tags: string[]
  chapter_title?: string | null
  anchor_status: string
  raw_context?: Array<{ line_no: number; text: string }>
  overridden: boolean
  bookmarked?: boolean
  hidden?: boolean
  override_note?: string | null
}

export interface Alias {
  id: number
  alias: string
  source: string
  confidence: number
}

export interface CharacterData {
  id: string
  game_id: string
  canonical_name: string
  name: string
  custom_name?: string | null
  aliases: Alias[]
  avatar?: string | null
  is_protagonist: boolean
  is_builtin: boolean
  is_special: boolean
  is_favorite: boolean
  is_pinned: boolean
  pin_order?: number | null
  color_custom?: boolean
  note: string
  description: string
  color: string
  line_count: number
  char_count: number
  turn_count: number
  first_line_uid?: string | null
  last_line_uid?: string | null
  first_gidx?: number | null
  last_gidx?: number | null
}

export interface Progress {
  line_uid: string
  updated_at: string
  gidx: number | null
  percent: number
  preview: string
  scene_id?: string | null
  scene_name?: string
}

export interface ReadingSnapshot {
  game_id: string
  chapter_id: string | null
  scroll_line_uid: string | null
  scroll_line_ratio: number
  scroll_top: number | null
  cursor_line_uid: string | null
  updated_at?: string
}

export interface TopSpeaker {
  id?: string
  character_id?: string
  name: string
  color: string
  line_count: number
  share?: number
}

export interface BuiltScene {
  id: string
  game_id: string
  route_id: string
  name: string
  ord: number
  source_path: string
  episode_index: number
  line_count: number
  char_count: number
  first_gidx: number | null
  last_gidx: number | null
  first_line_uid: string | null
  last_line_uid: string | null
  is_pinned?: number | boolean
  pin_order?: number | null
  created_at?: string | null
  updated_at?: string | null
  progress_line_uid?: string | null
  progress_updated_at?: string | null
}

export interface RouteInfo {
  id: string
  game_id: string
  name: string
  ord: number
}

export interface GameSummary {
  id: string
  display_name: string
  slug?: string
  dir_path: string
  developer: string
  aliases: string[]
  protagonist_id?: string | null
  protagonist_name?: string | null
  line_count: number
  char_count: number
  dialogue_lines: number
  narration_lines: number
  character_count: number
  scene_count: number
  bookmark_count: number
  custom_scene_count: number
  review_lines: number
  quality?: Record<string, any>
  progress?: Progress | null
  top_speakers: TopSpeaker[]
  created_at: string
  updated_at: string
  imported_at: string
}

export interface GameTreeItem {
  id: string
  display_name: string
  developer?: string
  protagonist_name?: string | null
  line_count: number
  char_count: number
  chapter_count: number
  character_count?: number
  is_pinned?: number | boolean
  pin_order?: number | null
  created_at: string
  updated_at: string
}

export interface ReaderGame extends GameTreeItem {
  scenes: BuiltScene[]
}

export interface LineWindowResponse {
  items: LineData[]
  total: number
  hidden_total?: number
  scene_id: string
  start_index: number
  end_index: number
  has_more_before: boolean
  has_more_after: boolean
}

export interface SceneMarker {
  id: string
  name: string
  color: string
  start_gidx: number
  end_gidx: number
  start_line_uid: string
}

export interface CleaningPackItem {
  id: string
  rulepack_id?: string
  name: string
  description: string
  layout: string
  for_work: string
  steps_count: number
  file_name: string
  is_new: boolean
}

export interface LayoutInfo {
  layout?: string
  confidence?: number
  profile_id?: string
  features?: Record<string, number>
  hits?: Record<string, number>
  sampled_lines?: number
  samples?: Array<Record<string, any>>
  warnings?: string[]
}

export interface GameDetail extends GameSummary {
  quality?: Record<string, any>
  layout?: LayoutInfo
  profile?: Record<string, any>
  manifest_counts?: Record<string, number>
  warnings?: string[]
  source_dir?: string
  scenes: BuiltScene[]
  routes: RouteInfo[]
  has_report: boolean
}

export interface BookmarkBrief {
  id: string
  folder: string
  note: string
  tags: string[]
  created_at?: string
  updated_at?: string
}

export interface BookmarkItem extends BookmarkBrief {
  game_id: string
  line_uid: string
  fallback?: Record<string, any> | null
  anchor_status: string
  pinned: boolean
  pin_order?: number | null
  created_at: string
  updated_at: string
  line: LineData | null
  member_scenes: Array<{ id: string; name: string; color: string }>
}

export interface BookmarksResponse {
  items: BookmarkItem[]
  total: number
  folders: Array<{ name: string; count: number }>
  tags: Array<{ name: string; count: number }>
}

export interface CustomSceneRange {
  start_label?: string
  end_label?: string
  start_line?: LineData | null
  end_line?: LineData | null
  start_percent?: number
  end_percent?: number
  start_gidx?: number
  end_gidx?: number | null
}

export interface CustomScene {
  id: string
  game_id: string
  name: string
  note: string
  tags: string[]
  color: string
  pinned: boolean
  pin_order?: number | null
  start_line_uid: string
  start_scene_id?: string | null
  end_line_uid?: string | null
  end_scope: 'scene' | 'game'
  start_fallback?: Record<string, any> | null
  end_fallback?: Record<string, any> | null
  anchor_status: string
  valid: boolean
  anchor_message: string
  line_count: number
  char_count: number
  top_speakers: TopSpeaker[]
  bookmark_count: number
  range?: CustomSceneRange | null
  range_label: string
  created_at: string
  updated_at: string
}

export interface Overview {
  stats: {
    games: number
    lines: number
    characters: number
    bookmarks: number
    custom_scenes: number
    review_lines: number
  }
  games: GameSummary[]
  recent_bookmarks: BookmarkItem[]
  upcoming_scenes: CustomScene[]
}

export interface SearchResultItem {
  line: LineData
  highlights: number[][]
  before?: LineData | null
  after?: LineData | null
  bookmark?: BookmarkBrief | null
}

export interface SearchResponse {
  query: string
  mode: string
  total: number
  page: number
  page_size: number
  pages: number
  elapsed_ms: number
  engine: string
  results: SearchResultItem[]
}

export interface SearchParams {
  q: string
  mode: 'text' | 'regex' | 'fuzzy'
  game_id?: string
  speaker_id?: string
  scene_id?: string
  custom_scene_id?: string
  kind?: string
  bookmark_tag?: string
  folder?: string
  page?: number
  page_size?: number
}

export interface SavedSearch {
  id: string
  name: string
  params: SearchParams
  created_at?: string
}

export interface SearchHistoryItem {
  id: number
  query: string
  mode: string
  filters: Record<string, any>
  created_at: string
}

export interface AnalysisSpeaker {
  character_id: string
  name: string
  canonical_name: string
  color: string
  is_special: boolean
  is_protagonist: boolean
  is_builtin: boolean
  line_count: number
  char_count: number
  share: number
  char_share: number
  turn_count: number
  first_line_uid: string
  last_line_uid: string
  first_gidx: number
  last_gidx: number
  appearance_span_gidx: number
  longest_streak?: any
  densest_window?: any
}

export interface TimelineBucket {
  index: number
  from_percent: number
  to_percent: number
  start_index: number
  end_index: number
  start_gidx: number
  end_gidx: number
  start_line_uid: string
  end_line_uid: string
  line_count: number
  char_count: number
  by_character: Record<string, { line_count: number; char_count: number; first_line_uid?: string; last_line_uid?: string }>
}

export interface TimelineSeries {
  character_id: string
  name: string
  color: string
  is_special: boolean
  is_protagonist: boolean
  line_values: number[]
  char_values: number[]
  bucket_first_line_uids: Array<string | null>
  bucket_last_line_uids: Array<string | null>
  sliding_line_values: number[]
  sliding_char_values: number[]
}

export interface SlidingPoint {
  index: number
  start_index: number
  end_index: number
  start_percent: number
  end_percent: number
  center_percent: number
  start_line_uid: string
  end_line_uid: string
  line_count: number
  char_count: number
  by_character: Record<string, { line_count: number; char_count: number }>
}

export interface AnalysisData {
  game_id: string
  cache_hit?: boolean
  scope: {
    type: string
    id: string
    game_id: string
    name: string
    line_count: number
    char_count: number
  }
  requested_buckets: number
  effective_buckets: number
  bucket_shortened: boolean
  totals: {
    lines: number
    chars: number
    average_chars_per_line: number
    kind_counts: Record<string, number>
    dialogue_ratio: number
    narration_ratio: number
    speaker_count: number
    hidden_count?: number
  }
  speakers: AnalysisSpeaker[]
  timeline: {
    buckets: TimelineBucket[]
    series: TimelineSeries[]
    sliding_points: SlidingPoint[]
    window_size: number
    step: number
  }
  peaks: {
    densest: Record<string, any>
    longest_streak: Record<string, any>
    overall_densest?: any
  }
  generated_at: string
}

export interface ReviewResponse {
  total: number
  offset: number
  limit: number
  items: LineData[]
  quality: Record<string, any>
  layout: LayoutInfo
  profile: Record<string, any>
  warnings: string[]
  report_available: boolean
}

export interface ToastItem {
  id: number
  message: string
  type: 'success' | 'error' | 'info'
}
