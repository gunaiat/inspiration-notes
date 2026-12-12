// Accept the sharing text copied by the Bilibili app as well as a plain URL.
// The server independently validates and reconstructs the URL before fetching anything.
export function extractVideoLink(value: string) {
  const input = value.trim()
  if (/^(?:BV[a-zA-Z0-9]{10}|av[1-9]\d*)$/.test(input)) return 'https://www.bilibili.com/video/' + input
  const links = input.match(/https?:\/\/[^\s<>"'，。！、；【】（）]+/gi)
  return links?.length === 1 ? links[0] : input
}

export function supportedLink(value: string) {
  return /^https?:\/\/(?:(?:(?:www|m)\.)?bilibili\.com\/video\/(?:BV[a-zA-Z0-9]{10}|av[1-9]\d*)|b23\.tv\/[a-zA-Z0-9]{1,32})\/?(?:[?#][^\s\\]*)?$/.test(value)
}

// Only turn timestamps into playback links for a note with a trusted, canonical source.
export function playbackLinks(markdown: string, savedUrl?: string) {
  const source = /^视频来源：<(https:\/\/www\.bilibili\.com\/video\/(?:BV[a-zA-Z0-9]{10}|av[1-9]\d*)\/?(?:\?p=[1-9]\d*)?)>\r?\n/.exec(markdown)
  const url = savedUrl ?? source?.[1]
  if (!url || !/^https:\/\/www\.bilibili\.com\/video\/(?:BV[a-zA-Z0-9]{10}|av[1-9]\d*)\/?(?:\?p=[1-9]\d*)?$/.test(url)) return markdown
  const separator = url.includes('?') ? '&' : '?'
  const text = source ? markdown.replace(source[0], savedUrl ? '' : '[在 B 站观看原视频](' + url + ')\n') : markdown
  return text.replace(/\[(?:(\d{2}):)?([0-5]\d):([0-5]\d)\](?!\()/g, (_, h, m, s) => {
    const seconds = Number(h ?? 0) * 3600 + Number(m) * 60 + Number(s)
    return '[' + (h ? h + ':' : '') + m + ':' + s + '](' + url + separator + 't=' + seconds + ')'
  })
}
