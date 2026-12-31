import { buildExport, type ExportJob, type ExportUpdate } from './exportJob'

const send = (update: ExportUpdate) => self.postMessage(update)

self.onmessage = async ({ data }: MessageEvent<ExportJob>) => {
  try {
    const file = await buildExport(data, progress => send({ progress }))
    send({ file })
  } catch (error) {
    send({ error: error instanceof Error ? error.message : '导出失败，请重试。' })
  }
}
