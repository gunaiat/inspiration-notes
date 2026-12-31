import { strToU8 } from 'fflate'
import { annotationsApi } from './annotationsApi.js'
import { notesApi, type Note, type NoteInput } from './notesApi.js'
import { bundle, embeddedSource, filename, htmlDocument, htmlPage, markdown, prepareDocument,
  type ExportNote, type ExportOptions } from './exportDocument.js'
import { wordDocument } from './exportWord.js'

export const customExportLimit = 50
export interface ExportJob {
  account: string
  notes: (Note | NoteInput)[]
  options: ExportOptions
  format: 'md' | 'docx' | 'html' | 'pdf'
  batch: boolean
}

export type ExportUpdate = { progress: string } | { error: string } | { file: Blob }

export function exportRoute(count: number, format: ExportJob['format'], options: ExportOptions,
  linked: boolean, serverAvailable: boolean) {
  // The existing server-side export checks revisions and streams a ZIP with the original Markdown.
  if (serverAvailable && format === 'md' && !options.cover && !options.toc && options.source === linked &&
      !options.annotations && !options.transcript) return 'server'
  return count > customExportLimit ? 'limit' : 'worker'
}

async function enrich(account: string, note: Note | NoteInput, options: ExportOptions, signal: AbortSignal) {
  const result: ExportNote = { title: note.title, content: note.content }
  if ('id' in note) {
    if (options.transcript || (options.source && !embeddedSource(note.content))) {
      const source = await notesApi.source(account, note.id, signal)
      if (options.source) result.url = source?.url
      if (options.transcript) result.transcript = source?.transcript
    }
    if (options.annotations) result.annotations = await annotationsApi.read(account, note.id, signal)
  }
  return result
}

// Runs in a dedicated worker, including both the per-document and final archive compression.
export async function buildExport(job: ExportJob, report: (progress: string) => void) {
  const { account, notes, options, format, batch } = job
  if (!notes.length || notes.length > customExportLimit) throw new Error('请重新选择 1 至 ' + customExportLimit + ' 篇笔记。')
  const requests = new AbortController()
  const files = []
  const pages: ReturnType<typeof htmlPage>[] = []
  const groupSize = 4
  try {
    // Cap simultaneous requests and release raw transcripts after each group. Promise.all
    // preserves selection order even when later notes finish loading first.
    for (let index = 0; index < notes.length; index += groupSize) {
      report('正在读取资料 · ' + index + ' / ' + notes.length)
      const inputs = await Promise.all(notes.slice(index, index + groupSize)
        .map(note => enrich(account, note, options, requests.signal)))
      for (const input of inputs) {
        report('正在排版 · ' + (files.length + pages.length + 1) + ' / ' + notes.length)
        if (format === 'pdf') {
          pages.push(htmlPage(prepareDocument(input, options), pages.length))
        } else {
          const data = format === 'md' ? markdown(input, options) : format === 'docx'
            ? wordDocument(prepareDocument(input, options))
            : strToU8(htmlDocument([htmlPage(prepareDocument(input, options))]))
          files.push({ name: filename(input.title) + '.' + format, data })
        }
      }
    }
  } finally {
    requests.abort()
  }
  if (format === 'pdf') {
    report('正在生成打印预览…')
    return new Blob([htmlDocument(pages)], { type: 'text/html;charset=utf-8' })
  }
  if (batch) report('正在压缩 ' + files.length + ' 个文件…')
  const bytes = batch ? bundle(files) : files[0].data
  const mime = {
    md: 'text/markdown;charset=utf-8', html: 'text/html;charset=utf-8',
    docx: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
  }
  return new Blob([bytes.slice().buffer], { type: batch ? 'application/zip' : mime[format] })
}
