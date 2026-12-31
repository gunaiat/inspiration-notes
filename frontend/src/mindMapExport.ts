// Export diagram coordinates, independent of pan, zoom, or viewport size.
function vector(diagram: SVGSVGElement, width: number, height: number) {
  const svg = diagram.cloneNode(true) as SVGSVGElement
  svg.setAttribute('width', String(width))
  svg.setAttribute('height', String(height))
  svg.setAttribute('viewBox', '-32 -32 ' + width + ' ' + height)
  svg.removeAttribute('class')
  svg.querySelector('g')!.removeAttribute('transform')
  svg.querySelectorAll('.mm-fold').forEach(node => node.remove())
  for (const node of svg.querySelectorAll('[tabindex]')) {
    node.removeAttribute('tabindex')
    node.removeAttribute('role')
    node.removeAttribute('aria-label')
  }
  const paper = document.createElementNS('http://www.w3.org/2000/svg', 'rect')
  paper.setAttribute('x', '-32')
  paper.setAttribute('y', '-32')
  paper.setAttribute('width', '100%')
  paper.setAttribute('height', '100%')
  paper.setAttribute('fill', '#ffffff')
  svg.prepend(paper)
  return new Blob([new XMLSerializer().serializeToString(svg)], { type: 'image/svg+xml;charset=utf-8' })
}

async function raster(svg: Blob, width: number, height: number) {
  const url = URL.createObjectURL(svg)
  try {
    const image = new Image()
    image.src = url
    await image.decode()
    const scale = Math.min(2, 16_000 / Math.max(width, height), Math.sqrt(16_000_000 / (width * height)))
    const canvas = document.createElement('canvas')
    canvas.width = Math.floor(width * scale)
    canvas.height = Math.floor(height * scale)
    canvas.getContext('2d')!.drawImage(image, 0, 0, canvas.width, canvas.height)
    return await new Promise<Blob>((resolve, reject) =>
      canvas.toBlob(file => file ? resolve(file) : reject(new Error()), 'image/png'))
  } finally {
    URL.revokeObjectURL(url)
  }
}

export async function downloadMap(diagram: SVGSVGElement, layout: { width: number; height: number },
  format: 'svg' | 'png', title: string) {
  const width = Math.ceil(layout.width) + 64
  const height = Math.ceil(layout.height) + 64
  const svg = vector(diagram, width, height)
  const file = format === 'svg' ? svg : await raster(svg, width, height)
  const anchor = document.createElement('a')
  anchor.href = URL.createObjectURL(file)
  anchor.download = '思维导图-' + Array.from(title.replace(/[\\/:*?"<>|\x00-\x1f]/g, '_')).slice(0, 72).join('') + '.' + format
  anchor.click()
  window.setTimeout(() => URL.revokeObjectURL(anchor.href), 1000)
}
