export function formatFileSize(bytes: number): string {
  if (bytes < 1024) return bytes + ' B'
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + ' KB'
  return (bytes / (1024 * 1024)).toFixed(1) + ' MB'
}

export function splitFileName(name: string) {
  const dot = name.lastIndexOf('.')
  return dot < 0 ? { stem: name, suffix: '' } : { stem: name.slice(0, dot), suffix: name.slice(dot) }
}

export function validateFileName(name: string): string {
  const { stem, suffix } = splitFileName(name)
  if (!/^\.(srt|vtt|txt)$/i.test(suffix)) return '请选择 SRT、VTT 字幕或 TXT 文稿。'
  if (!stem.replace(/[.\s]/g, '')) return '请输入文件名。'
  if (Array.from(name).length > 180) return '文件名含扩展名不能超过 180 个字符。'
  if (name !== name.trim() || /[<>:"/\\|?*\x00-\x1f\x7f-\x9f\u061c\u200b\u200e\u200f\u2028-\u202e\u2066-\u2069\ufeff]/u.test(name)) {
    return '文件名不能含首尾空格、路径分隔符或特殊控制字符。'
  }
  if (/^(con|prn|aux|nul|conin\$|conout\$|com[1-9¹²³]|lpt[1-9¹²³])$/i.test(stem.split('.')[0].trim())) {
    return '该文件名为系统保留名称，请换一个名称。'
  }
  return ''
}
