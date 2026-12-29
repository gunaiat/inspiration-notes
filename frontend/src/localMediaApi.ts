import { isLocalMedia } from './videoLink.js'

export const mediaAccept = '.mp4,.mkv,.mov,.avi,.webm,.mp3,.wav,.m4a,.aac,.flac'
export interface UploadedMedia {
  url: string
  title: string
  duration: number
  size: number
  has_audio: boolean
  has_subtitles: boolean
}

function supportedName(name: string) {
  const suffix = name.slice(name.lastIndexOf('.')).toLowerCase()
  return suffix.length < name.length && mediaAccept.split(',').includes(suffix)
}

export function validateUpload(file: Pick<File, 'name' | 'size'>) {
  if (file.name.length > 255 || /[/\\:\x00-\x1f\x7f]/.test(file.name)) throw new Error('请缩短文件名，并移除特殊字符。')
  if (!supportedName(file.name)) throw new Error('不支持此文件格式，请选择下方列出的音视频文件。')
  if (!file.size) throw new Error('文件为空，请重新选择。')
  if (file.size > 1024 ** 3) throw new Error('文件超过 1 GiB，请压缩或剪辑后重试。')
}

export function isDirectMedia(value: string) {
  if (value.length > 2048) return false
  const match = /^https:\/\/((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63})(?::443)?\/[^\s?#\\\x00-\x1f\x7f]+$/i.exec(value)
  return !!match && match[1].length <= 253 && !/\.(?:internal|local|localhost|home\.arpa)$/i.test(match[1])
    && supportedName(value.split('/').at(-1)!)
}

export function validateDirect(value: string) {
  if (!isDirectMedia(value)) {
    throw new Error('请填写以音视频扩展名结尾的公开 HTTPS 直链，不可带参数或签名。')
  }
}

function mediaResult(data: unknown, status: number): UploadedMedia {
  if (status !== 201) {
    const detail = (data as { detail?: unknown } | null)?.detail
    if (typeof detail === 'string' && /[\u4e00-\u9fff]/.test(detail)) throw new Error(detail)
    throw new Error(status === 413 ? '文件太大，请压缩或剪辑后重试。' : '导入失败，请检查文件或重新登录后重试。')
  }
  const item = data as UploadedMedia
  if (!item || !isLocalMedia(item.url) || typeof item.title !== 'string'
    || !Number.isInteger(item.duration) || item.duration < 1 || !Number.isInteger(item.size) || item.size < 1
    || typeof item.has_audio !== 'boolean' || typeof item.has_subtitles !== 'boolean') {
    throw new Error('无法读取文件信息，请重新导入。')
  }
  return item
}

export async function uploadMedia(account: string, file: File, signal: AbortSignal, onProgress: (percent: number) => void) {
  signal.throwIfAborted()
  validateUpload(file)
  return new Promise<UploadedMedia>((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    const cancel = () => xhr.abort()
    xhr.open('POST', '/api/local-media')
    xhr.responseType = 'json'
    xhr.setRequestHeader('Content-Type', 'application/octet-stream')
    xhr.setRequestHeader('X-Expected-Account', account)
    xhr.setRequestHeader('X-File-Name', encodeURIComponent(file.name))
    xhr.upload.onprogress = event => {
      if (event.lengthComputable && event.total > 0) onProgress(Math.floor(event.loaded * 100 / event.total))
    }
    xhr.onload = () => {
      try { resolve(mediaResult(xhr.response, xhr.status)) } catch (error) { reject(error) }
    }
    xhr.onerror = () => reject(new Error('文件上传中断，请检查网络连接后重试。'))
    xhr.onabort = () => reject(new DOMException('已取消上传', 'AbortError'))
    xhr.onloadend = () => signal.removeEventListener('abort', cancel)
    signal.addEventListener('abort', cancel, { once: true })
    xhr.send(file)
  })
}

export async function importDirect(account: string, url: string, signal: AbortSignal) {
  signal.throwIfAborted()
  validateDirect(url)
  const response = await fetch('/api/local-media/direct', {
    method: 'POST', signal, credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', 'X-Expected-Account': account },
    body: JSON.stringify({ url }),
  })
  return mediaResult(await response.json().catch(() => null), response.status)
}

// A failed cleanup (e.g. because the tab closed) is also covered by the server's expiry timer.
export async function discardMedia(account: string, url: string) {
  if (!isLocalMedia(url)) return
  await fetch('/api/local-media', {
    method: 'DELETE', keepalive: true, credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', 'X-Expected-Account': account },
    body: JSON.stringify({ url }),
  }).catch(() => {})
}
