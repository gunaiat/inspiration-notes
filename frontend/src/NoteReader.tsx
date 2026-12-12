import Markdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { playbackLinks } from './videoLink'
import './reader.css'

export default function NoteReader({ title, content }: { title: string; content: string }) {
  return <article className="note-reader">
    <h2>{title}</h2>
    <Markdown skipHtml remarkPlugins={[remarkGfm]} components={{
      img: ({ alt }) => <span>{alt}</span>,
      a: ({ href, children }) => href && /^https?:\/\//.test(href)
        ? <a href={href} target="_blank" rel="noreferrer noopener">{children}</a>
        : <span>{children}</span>,
      table: ({ children }) => <div className="reader-table"><table>{children}</table></div>,
    }}>{playbackLinks(content)}</Markdown>
  </article>
}
