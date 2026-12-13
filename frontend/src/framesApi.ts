export interface Frame {
  id: string
  seconds: number
  kind: 'manual' | 'auto'
  text: string
}

const base = (id: string) => '/api/notes/' + encodeURIComponent(id) + '/frames'
export const imagePath = (id: string, frame: Frame) => base(id) + '/' + encodeURIComponent(frame.id)

const conflicts: Record<string, string> = {
  'Frame exists': '这一秒已有截图，可在「关键画面」中查看。',
  'Frame limit': '每篇最多保留 36 张截图，请删除部分截图后再试。',
  'Recognition in progress': '这张画面正在识别，请稍后刷新。',
  'Model changed': '管理员已更新识别模型，请刷新后再确认。',
  'Account changed': '当前账号已切换，请刷新页面。',
}

async function request<T>(account: string, path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers)
  headers.set('X-Expected-Account', account)
  const response = await fetch(path, { ...options, headers, cache: 'no-store', credentials: 'same-origin' })
    .catch(() => { throw new Error('无法连接服务，请刷新画面列表确认结果。') })
  if (!response.ok) {
    const details = await response.json().catch(() => null)
    const vision = path.endsWith('/recognize')
    const messages: Record<number, string> = {
      401: '登录已失效，请重新登录。', 403: '账号或访问环境已变化，请刷新页面。',
      404: '找不到对应笔记或画面，请刷新列表。',
      409: conflicts[details?.detail] ?? '画面状态已变化，请刷新列表。',
      413: path.endsWith('/auto') ? '自动提取仅支持 512 MiB 以内的视频，请改用手动截图。' : '截图超过 2 MiB，请尝试其他画面。',
      415: '浏览器无法生成 JPEG，请更换浏览器重试。',
      422: '无法读取该画面，请确认视频加载完成。',
      429: vision ? '账号的 AI 额度已用完。' : '有其他视频正在提取画面，请稍后重试。',
      502: vision ? '识别未完成，请检查百炼密钥和视觉模型权限。' : '视频无法直接访问，暂不能自动提取。',
      503: vision ? '请联系管理员配置百炼密钥和视觉模型。' : '无法处理截图，请检查本机 FFmpeg 与磁盘空间。',
      504: '处理超时，请稍后重试。',
    }
    throw new Error(messages[response.status] || '操作未完成，请刷新后重试。')
  }
  if (response.status === 204) return undefined as T
  return response.json()
}

export const framesApi = {
  list: (account: string, id: string, signal?: AbortSignal) => request<Frame[]>(account, base(id), { signal }),
  scan: (account: string, id: string) => request<Frame[]>(account, base(id) + '/auto', { method: 'POST' }),
  capture: (account: string, id: string, seconds: number, body: Blob) =>
    request<Frame>(account, base(id) + '?seconds=' + Math.floor(seconds), { method: 'POST', body }),
  model: (account: string, signal?: AbortSignal) => request<{ model: string }>(account, '/api/notes/vision/status', { signal }),
  recognize: (account: string, id: string, frame: Frame, model: string) => request<Frame>(account, imagePath(id, frame) + '/recognize',
    { method: 'POST', headers: { 'X-Vision-Model': model } }),
  remove: (account: string, id: string, frame: Frame) => request<void>(account, imagePath(id, frame), { method: 'DELETE' }),
}

export async function currentFrame(player: HTMLVideoElement | null) {
  if (!player || player.readyState < 2 || player.seeking || !player.videoWidth || !player.videoHeight) {
    throw new Error('请在视频加载完成并显示画面后截图。')
  }
  const seconds = Math.floor(player.currentTime)
  const canvas = document.createElement('canvas')
  const scale = Math.min(1, 1600 / Math.max(player.videoWidth, player.videoHeight))
  canvas.width = Math.round(player.videoWidth * scale)
  canvas.height = Math.round(player.videoHeight * scale)
  const context = canvas.getContext('2d')
  if (!context) throw new Error('浏览器不支持截图。')
  context.drawImage(player, 0, 0, canvas.width, canvas.height)
  const jpeg = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, 'image/jpeg', 0.9))
  if (!jpeg || jpeg.type !== 'image/jpeg') throw new Error('截图失败，请稍后重试。')
  return { seconds, jpeg }
}
