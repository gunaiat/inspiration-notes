export interface Cue {
  seconds: number
  text: string
}

const sourcePattern = /^https:\/\/www\.bilibili\.com\/video\/(BV[A-Za-z0-9]{10}|av[1-9]\d{0,19})\/(?:\?p=([1-9]\d{0,5}))?$/

export function playerUrl(source: string, position: number, autoplay: boolean) {
  const match = sourcePattern.exec(source)
  if (!match || !Number.isFinite(position)) return null
  const params = new URLSearchParams({
    ...(match[1].startsWith('av') ? { aid: match[1].slice(2) } : { bvid: match[1] }),
    p: match[2] || '1', t: String(Math.max(0, Math.floor(position))),
    autoplay: autoplay ? '1' : '0', danmaku: '0', poster: '1',
  })
  return 'https://player.bilibili.com/player.html?' + params
}

export function formatTime(seconds: number) {
  const n = Math.max(0, Math.floor(seconds))
  return [Math.floor(n / 3600), Math.floor(n / 60) % 60, n % 60]
    .map((v) => v.toString().padStart(2, '0')).join(':')
}

export function timedCues(text: string) {
  const cues: Cue[] = []
  for (const line of text.split(/\r?\n/)) {
    const match = /^\[(\d\d):([0-5]\d):([0-5]\d)\]\s*(.*)/.exec(line)
    if (match) {
      const seconds = Number(match[1]) * 3600 + Number(match[2]) * 60 + Number(match[3])
      cues.push({ seconds, text: match[4] })
    } else if (line.trim()) {
      if (!cues.length) cues.push({ seconds: 0, text: line })
      else cues[cues.length - 1].text += '\n' + line
    }
  }
  return cues.sort((a, b) => a.seconds - b.seconds)
}

// Keep the original indices when filtering. A time alone is not a unique caption identifier.
export function matchingCues(cues: Cue[], query: string) {
  const needle = query.trim().toLowerCase()
  return cues.flatMap((cue, index) => !needle || cue.text.toLowerCase().includes(needle)
    || formatTime(cue.seconds).includes(needle) ? [{ ...cue, index }] : [])
}

// Return the last cue reached, including duplicate starts from subtitle tracks.
export function activeCue(cues: readonly { seconds: number }[], time: number) {
  let low = 0
  let high = cues.length
  while (low < high) {
    const mid = Math.floor((low + high) / 2)
    if (cues[mid].seconds <= time) low = mid + 1
    else high = mid
  }
  return low - 1
}

export function linkedTime(source: string, href?: string) {
  if (!href || !sourcePattern.test(source)) return null
  const prefix = source + (source.includes('?') ? '&t=' : '?t=')
  if (!href.startsWith(prefix)) return null
  const value = href.slice(prefix.length)
  return /^\d{1,6}$/.test(value) ? Number(value) : null
}

export interface ReadingProgress { time: number; scroll: number }

export function readProgress(id: string) {
  const read = (field: string) => {
    try {
      const value = Number(localStorage.getItem('note:' + id + ':' + field))
      if (Number.isFinite(value) && value >= 0) return value
    } catch { /* Storage can be disabled. */ }
    return 0
  }
  return { time: read('time'), scroll: read('scroll') }
}

export function savePosition(id: string, field: keyof ReadingProgress, value: number) {
  try {
    if (Number.isFinite(value)) localStorage.setItem('note:' + id + ':' + field, String(Math.max(0, Math.floor(value))))
  } catch { /* Reading must work in private browsing too. */ }
}
