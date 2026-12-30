import type { TranscriptChoices } from './tasksApi.js'
import type { Segment } from './videoSelection.js'

export interface Quality {
  count: number
  duplicates: number
  out_of_order: number
  out_of_bounds: number
  sparse: boolean
  gaps: { start: number; end: number; kind: 'head' | 'middle' | 'tail' }[]
  last_second: number
}

export interface Inspection extends TranscriptChoices {
  audio: 'available' | 'unavailable' | 'unknown'
  status: 'captions' | 'audio' | 'unavailable' | 'restricted' | 'unknown'
  quality: Record<string, Quality>
}

export function isQuality(value: unknown): value is Quality {
  const q = value as Quality
  return !!q && [q.count, q.duplicates, q.out_of_order, q.out_of_bounds, q.last_second]
    .every(n => Number.isSafeInteger(n) && n >= 0)
    && typeof q.sparse === 'boolean' && Array.isArray(q.gaps)
    && q.gaps.every((gap, i) => gap && ['head', 'middle', 'tail'].includes(gap.kind)
      && Number.isSafeInteger(gap.start) && Number.isSafeInteger(gap.end) && gap.start >= 0
      && gap.end > gap.start && (!i || gap.start >= q.gaps[i - 1].end))
}

export function isInspection(value: unknown): value is Inspection {
  const d = value as Inspection
  return !!d && typeof d.error === 'string' && ['available', 'unavailable', 'unknown'].includes(d.audio)
    && ['captions', 'audio', 'unavailable', 'restricted', 'unknown'].includes(d.status)
    && Array.isArray(d.tracks) && d.tracks.every(t => t && typeof t.id === 'string' && typeof t.language === 'string'
      && typeof t.automatic === 'boolean' && typeof t.sample === 'string')
    && Array.isArray(d.saved) && d.saved.every(s => s && typeof s.note_id === 'string' && typeof s.title === 'string'
      && typeof s.sample === 'string' && Number.isInteger(s.version))
    && !!d.quality && typeof d.quality === 'object' && !Array.isArray(d.quality) && Object.values(d.quality).every(isQuality)
}

// A preview never authorizes transcription. Only explicitly checked gaps go to the job.
export function toggleGap(selected: Segment[], gap: Quality['gaps'][number]): Segment[] {
  const { start, end } = gap
  const keep = selected.filter(([a, b]) => a !== start || b !== end)
  if (keep.length !== selected.length || keep.length >= 10) return keep
  keep.push([start, end])
  return keep.sort(([a], [b]) => a - b)
}

export function unavailable(status?: Inspection['status']) {
  return status === 'unavailable' || status === 'restricted'
}

export type SourceVerdict = 'cache' | 'source' | 'saved' | 'captions' | 'audio' | 'repair'
  | 'unknown' | 'restricted' | 'unavailable' | 'noAudio' | 'missing'

export function sourceVerdict(result: Inspection, mode: string, cache: 'none' | 'full' | 'source', repairing: boolean): SourceVerdict {
  if (cache === 'full') return 'cache'
  if (cache === 'source') return 'source'
  if (mode.startsWith('note:')) {
    if (result.saved.some(s => 'note:' + s.note_id === mode)) return 'saved'
    return result.status === 'unknown' ? 'unknown' : 'missing'
  }
  if (mode === 'asr' || repairing) {
    if (result.audio === 'unavailable') return 'noAudio'
    if (result.status === 'restricted') return 'restricted'
    if (repairing) return 'repair'
    return result.audio === 'available' ? 'audio' : 'unknown'
  }
  if (mode !== 'auto') {
    if (result.tracks.some(t => t.id === mode)) return 'captions'
    return result.status === 'unknown' ? 'unknown' : 'missing'
  }
  return result.status
}

export function blockedVerdict(verdict: SourceVerdict) {
  return verdict === 'missing' || verdict === 'noAudio' || verdict === 'restricted' || verdict === 'unavailable'
}
