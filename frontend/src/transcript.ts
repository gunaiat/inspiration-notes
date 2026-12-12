export interface Transcript {
  format: 'srt' | 'vtt' | 'txt'
  cues: { start: string; text: string }[]
}

export async function readTranscriptFile(file: File): Promise<Transcript> {
  if (file.size > 4 * 1024 * 1024) throw new Error('文件超过 4 MB，请分段导入。')
  let bytes: ArrayBuffer
  try {
    bytes = await file.arrayBuffer()
  } catch {
    throw new Error('无法读取文件，请检查文件是否可用后重新选择。')
  }
  let text: string
  try {
    text = new TextDecoder('utf-8', { fatal: true }).decode(bytes)
  } catch {
    throw new Error('无法识别文件编码，请将文件另存为 UTF-8 后重试。')
  }
  return parseTranscript(file.name, text)
}

// Task URLs are validated on creation. Keep the video and its part, not sharing parameters.
export function videoSource(taskUrl: string): string {
  const { pathname, searchParams } = new URL(taskUrl)
  const part = searchParams.get('p')
  const video = 'https://www.bilibili.com' + pathname.replace(/\/$/, '')
  return part && /^[1-9]\d*$/.test(part) ? video + '?p=' + part : video
}

function parseTime(value: string, format: 'srt' | 'vtt') {
  const match = /^(?:(\d+):)?([0-5]\d):([0-5]\d)([.,])(\d{3})$/.exec(value)
  if (!match || (format === 'srt' && !match[1]) || (format === 'vtt' && match[4] !== '.')) return null
  const [, hours = '00', minutes, seconds, , fraction] = match
  const milliseconds = ((Number(hours) * 60 + Number(minutes)) * 60 + Number(seconds)) * 1000 + Number(fraction)
  if (!Number.isSafeInteger(milliseconds)) return null
  return { milliseconds, label: [hours.padStart(2, '0'), minutes, seconds].join(':') }
}

function subtitleText(text: string): string {
  // Only remove known subtitle markup. Keep literal comparisons and speaker names.
  return text
    .replace(/<v(?:\.[^\s<>]+)?[ \t]([^<>]+)>/gi, '$1：')
    .replace(/<\/?(?:b|i|u|ruby|rt|v|c(?:\.[^\s<>]*)?|(?:font|lang)(?:[ \t][^<>]*)?)>/gi, '')
    .replace(/<(?:\d+:)?\d{2}:\d{2}\.\d{3}>/g, '')
    .replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&nbsp;/g, ' ').replace(/&amp;/g, '&')
    .trim()
}

export function parseTranscript(filename: string, text: string): Transcript {
  const format = /\.(srt|vtt|txt)$/i.exec(filename)?.[1].toLowerCase()
  if (format !== 'srt' && format !== 'vtt' && format !== 'txt') {
    throw new Error('请选择 SRT、VTT 字幕或 TXT 文稿。')
  }
  const normalized = text.replace(/^\uFEFF/, '').replace(/\r\n?/g, '\n')
  if (!normalized.trim()) throw new Error('文件内容为空，请选择有文字的文件。')
  if (/[\x00-\x08\x0b-\x1f\x7f]/.test(normalized)) {
    throw new Error('文件含有不可读的字符，请使用 UTF-8 编码的文本文件。')
  }
  if (format === 'txt') return { format, cues: [{ start: '', text: normalized }] }

  const blocks = normalized.trim().split(/\n(?:[ \t]*\n)+/)
  if (format === 'vtt') {
    const header = blocks.shift()!
    if (!/^WEBVTT(?:[ \t][^\n]*)?(?:\n|$)/.test(header) || header.includes('-->')) {
      throw new Error('VTT 文件开头应为 WEBVTT，头部与字幕之间需留一个空行。')
    }
  }

  const cues: Transcript['cues'] = []
  for (const block of blocks) {
    const lines = block.trim().split('\n')
    if (format === 'vtt' && /^(?:NOTE(?:[ \t].*)?|STYLE|REGION)$/.test(lines[0].trim()) && !block.includes('-->')) continue

    // SRT sequence numbers and WebVTT cue identifiers are both optional.
    if (!lines[0].includes('-->') && (format === 'vtt' || /^\d+$/.test(lines[0].trim()))) lines.shift()
    const [from, arrow, to = '', ...settings] = (lines.shift() ?? '').trim().split(/[ \t]+/)
    const start = parseTime(from, format)
    const end = parseTime(to, format)
    const index = cues.length + 1
    if (!start || !end || arrow !== '-->' || end.milliseconds <= start.milliseconds
      || settings.some((option) => !/^[a-z]+:\S+$/i.test(option))) {
      throw new Error('第 ' + index + ' 条字幕的时间格式或起止顺序有误，请检查原文件。')
    }
    // In SRT, arrows can be part of ordinary text such as "输入 --> 输出".
    const hasExtraTiming = lines.some((line) => format === 'vtt'
      ? line.includes('-->')
      : /^\s*\d+:\d\d:\d\d[.,]\d+\s*-->/.test(line))
    if (hasExtraTiming) {
      throw new Error('第 ' + index + ' 条字幕包含额外的时间行，请用空行分隔字幕。')
    }
    const content = subtitleText(lines.join('\n'))
    if (!content) throw new Error('第 ' + index + ' 条字幕缺少正文，请检查原文件。')
    cues.push({ start: start.label, text: content })
  }
  if (cues.length === 0) throw new Error('文件中没有可导入的字幕。')
  return { format, cues }
}

export function formatTranscript(transcript: Transcript, includeTimestamps: boolean): string {
  return transcript.cues.map(({ start, text }) =>
    includeTimestamps && start ? '[' + start + '] ' + text : text
  ).join('\n\n')
}
