export interface Cue {
  seconds: number
  text: string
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

export function readProgress(id: string) {
  try {
    const value = Number(localStorage.getItem('note:' + id + ':scroll'))
    if (Number.isFinite(value) && value >= 0) return value
  } catch { /* Storage can be disabled. */ }
  return 0
}

export function savePosition(id: string, value: number) {
  try {
    if (Number.isFinite(value)) localStorage.setItem('note:' + id + ':scroll', String(Math.max(0, Math.floor(value))))
  } catch { /* Reading must work in private browsing too. */ }
}

export function clearProgress(id: string) {
  try {
    localStorage.removeItem('note:' + id + ':scroll')
    localStorage.removeItem('note:' + id + ':time') // Older versions remembered video position too.
  } catch { /* Browser storage may be disabled. The server has already deleted the note. */ }
}
