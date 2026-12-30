// Only canonical server URLs become reader links. Share text never supplies a playback URL.
export function extractVideoLink(value: string) {
  const input = value.trim()
  if (/^(?:BV[a-zA-Z0-9]{10}|av[1-9]\d{0,19})$/.test(input)) return 'https://www.bilibili.com/video/' + input
  const links = input.match(/https?:\/\/[^\s<>"'，。！、；【】（）]+/gi)
  return links?.length === 1 ? links[0].replace(/[.,;!?)]+$/, '') : input
}

export function isLocalMedia(value?: string | null) {
  return !!value && /^local-media:\/\/[0-9a-f]{64}$/.test(value)
}

function publicPlatform(value: string) {
  if (value.length > 2048 || /[\s\\\x00-\x1f\x7f]/.test(value)) return ''
  const raw = /^https?:\/\/[a-z0-9.-]+(\/[^?#]*)/i.exec(value)
  if (!raw) return ''
  let url: URL
  try { url = new URL(value) } catch { return '' }
  const host = url.hostname
  const path = url.pathname
  // Do not accept paths normalized by URL (e.g. parent directory components).
  if (raw[1] !== path) return ''
  const param = (name: string, pattern: RegExp) => {
    const values = url.searchParams.getAll(name)
    return values.length === 1 && pattern.test(values[0])
  }
  if (/^(?:www\.|m\.)?bilibili\.com$/.test(host) && /^\/video\/(?:BV[a-zA-Z0-9]{10}|av[1-9]\d{0,19})\/?$/.test(path)
    || host === 'b23.tv' && /^\/[a-zA-Z0-9]{1,32}\/?$/.test(path)) {
    return !url.searchParams.has('p') || param('p', /^[1-9]\d{0,5}$/) ? 'B 站' : ''
  }
  if (/^(?:www\.|m\.)?youtube\.com$/.test(host) && (
    path === '/watch' && param('v', /^[\w-]{11}$/) || /^\/(?:shorts|embed|live)\/[\w-]{11}\/?$/.test(path)
  ) || host === 'youtu.be' && /^\/[\w-]{11}\/?$/.test(path)) return 'YouTube'
  if (/^(?:www\.|m\.)?douyin\.com$/.test(host) && (
    /^\/video\/\d{1,20}\/?$/.test(path) || path === '/' && param('modal_id', /^\d{1,20}$/)
  ) || host === 'v.douyin.com' && /^\/[\w-]{1,64}\/?$/.test(path)
    || host === 'www.iesdouyin.com' && /^\/share\/video\/\d{1,20}\/?$/.test(path)) return '抖音'
  if (/^(?:www\.)?xiaohongshu\.com$/.test(host) && /^\/(?:explore|discovery\/item)\/[a-fA-F0-9]{24}\/?$/.test(path)
    || host === 'xhslink.com' && /^\/(?:a\/)?[\w-]{1,64}\/?$/.test(path)) return '小红书'
  if (/^(?:www\.|m\.)?ixigua\.com$/.test(host) && /^\/(?:video\/)?\d{1,20}\/?$/.test(path)) return '西瓜视频'
  return ''
}

export const publicPlatforms = ['B 站', 'YouTube', '抖音', '小红书', '西瓜视频']
export const supportedLink = (value: string) => !!publicPlatform(value)
export const platformName = (value?: string | null) => isLocalMedia(value) ? '本地文件' : publicPlatform(value ?? '')

export function videoUrl(source?: string, seconds?: number) {
  if (!source || seconds !== undefined && (!Number.isFinite(seconds) || seconds < 0)) return
  if (/^https:\/\/www\.bilibili\.com\/video\/(?:BV[a-zA-Z0-9]{10}|av[1-9]\d{0,19})\/?(?:\?p=[1-9]\d{0,5})?$/.test(source)) {
    return seconds === undefined ? source : source + (source.includes('?') ? '&t=' : '?t=') + Math.floor(seconds)
  }
  if (/^https:\/\/www\.youtube\.com\/watch\?v=[\w-]{11}$/.test(source)) {
    return seconds === undefined ? source : source + '&t=' + Math.floor(seconds) + 's'
  }
  if (seconds === undefined && /^https:\/\/www\.(?:douyin\.com\/video\/\d{1,20}|xiaohongshu\.com\/explore\/[a-f0-9]{24}|ixigua\.com\/\d{1,20}\/)$/.test(source)) return source
  // A private upload can refer to a share link that the platform would not expand.
  if (seconds === undefined && /^https:\/\/(?:b23\.tv\/[a-zA-Z0-9]{1,32}(?:\?p=[1-9]\d{0,5})?|v\.douyin\.com\/[\w-]{1,64}\/|xhslink\.com\/(?:a\/)?[\w-]{1,64})$/.test(source)) return source
}

export function playbackLinks(markdown: string, savedUrl?: string) {
  const source = /^视频来源：<([^>\r\n]+)>\r?\n/.exec(markdown)
  const url = videoUrl(savedUrl ?? source?.[1])
  if (!url) return markdown
  const text = source?.[1] === url ? markdown.replace(source[0], savedUrl ? '' : '[在 ' + platformName(url) + ' 观看原视频](' + url + ')\n') : markdown
  if (!videoUrl(url, 0)) return text
  return text.replace(/\[(?:(\d{2}):)?([0-5]\d):([0-5]\d)\](?!\()/g, (_, h, m, s) => {
    const seconds = Number(h ?? 0) * 3600 + Number(m) * 60 + Number(s)
    return '[' + (h ? h + ':' : '') + m + ':' + s + '](' + videoUrl(url, seconds) + ')'
  })
}
