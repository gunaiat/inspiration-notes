import { strToU8, zipSync } from 'fflate'
import type { RootContent } from 'mdast'
import { escapeMarkup as escape, safeLink, type ExportDocument } from './exportDocument.js'

const w = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
const r = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
const packageRels = 'http://schemas.openxmlformats.org/package/2006/relationships'
const contentType = 'application/vnd.openxmlformats-officedocument.wordprocessingml.'
const styles = `<w:styles xmlns:w="${w}">
<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="Microsoft YaHei"/>
<w:color w:val="263D34"/><w:sz w:val="22"/><w:lang w:val="en-US" w:eastAsia="zh-CN"/></w:rPr></w:rPrDefault></w:docDefaults>
<w:style w:type="paragraph" w:styleId="Normal" w:default="1"><w:name w:val="Normal"/>
<w:pPr><w:spacing w:after="125" w:line="360" w:lineRule="auto"/></w:pPr></w:style>
${[34, 30, 26, 24, 23, 22].map((size, i) => `<w:style w:type="paragraph" w:styleId="Heading${i + 1}">
<w:name w:val="heading ${i + 1}"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/>
<w:pPr><w:keepNext/><w:spacing w:before="300" w:after="120"/><w:outlineLvl w:val="${i}"/></w:pPr>
<w:rPr><w:b/><w:color w:val="214F3C"/><w:sz w:val="${size}"/></w:rPr></w:style>`).join('')}</w:styles>`

const linkStyle = '<w:color w:val="23624A"/><w:u w:val="single"/>'
const codeStyle = '<w:rFonts w:ascii="Consolas" w:hAnsi="Consolas"/><w:shd w:fill="F1F5F2"/>'
const xml = (value: string) => strToU8('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' + value)
const rel = (id: string, type: string, target: string, external = false) =>
  `<Relationship Id="${id}" Type="${r}/${type}" Target="${escape(target)}"${external ? ' TargetMode="External"' : ''}/>`
const relationships = (items: string[]) => xml(`<Relationships xmlns="${packageRels}">${items.join('')}</Relationships>`)

function run(text: string, properties = '') {
  const value = escape(text).replace(/\r?\n|\r|\t/g, c =>
    '</w:t>' + (c === '\t' ? '<w:tab/>' : '<w:br/>') + '<w:t xml:space="preserve">')
  return `<w:r><w:rPr>${properties}</w:rPr><w:t xml:space="preserve">${value}</w:t></w:r>`
}
const para = (runs: string, style = '') => '<w:p><w:pPr>' + style + '</w:pPr>' + runs + '</w:p>'
const indent = (depth: number) => `<w:ind w:left="${depth * 320}"/>`

// Use native Word headings, bookmarks, text and tables so documents remain editable.
export function wordDocument(doc: ExportDocument) {
  const links = [rel('styles', 'styles', 'styles.xml'), rel('footer', 'footer', 'footer1.xml')]
  function hyperlink(url: string | undefined, children: string) {
    const href = safeLink(url)
    if (!href) return children
    const id = 'link' + links.length
    links.push(rel(id, 'hyperlink', href, true))
    return `<w:hyperlink r:id="${id}">${children}</w:hyperlink>`
  }
  function inline(node: RootContent, props = ''): string {
    const contents = (add = '') => 'children' in node ? node.children.map(c => inline(c, props + add)).join('') : ''
    switch (node.type) {
      case 'text': return run(node.value, props)
      case 'inlineCode': return run(node.value, codeStyle + props)
      case 'strong': return contents('<w:b/>')
      case 'emphasis': return contents('<w:i/>')
      case 'delete': return contents('<w:strike/>')
      case 'link': return hyperlink(node.url, contents(linkStyle))
      case 'linkReference': return hyperlink(doc.refs.get(node.identifier), contents(linkStyle))
      case 'image': case 'imageReference': return run(node.alt ?? '', props)
      case 'footnoteReference': return run('[' + node.identifier + ']', props)
      case 'break': return '<w:r><w:br/></w:r>'
      default: return contents()
    }
  }
  let chapter = 0
  function block(node: RootContent, level = 0, prefix = '', quote = false): string {
    const extra = (quote ? '<w:shd w:fill="EDF5EF"/>' : '') + indent(level)
    switch (node.type) {
      case 'heading': {
        const style = `<w:pStyle w:val="Heading${node.depth}"/>`
        if (level) return para(run(prefix) + inline(node), style + extra)
        const id = ++chapter
        return para(`<w:bookmarkStart w:id="${id}" w:name="chapter${id}"/>` + inline(node)
          + `<w:bookmarkEnd w:id="${id}"/>`, style)
      }
      case 'paragraph': return para(run(prefix) + inline(node), extra)
      case 'code': return para(run(prefix + node.value, codeStyle), '<w:shd w:fill="F1F5F2"/>' + indent(level))
      case 'blockquote': return node.children.map(child => block(child, level + 1, '', true)).join('')
      case 'footnoteDefinition': return node.children.map((child, i) =>
        block(child, level + 1, i ? '' : '[' + node.identifier + '] ')).join('')
      case 'list': return node.children.map((item, i) => {
        const bullet = item.checked != null ? (item.checked ? '☑ ' : '☐ ') :
          node.ordered ? (node.start ?? 1) + i + '. ' : '• '
        return item.children.map((child, j) => block(child, level + 1, j ? '' : bullet, quote)).join('')
      }).join('')
      case 'thematicBreak': return para('', '<w:pBdr><w:bottom w:val="single" w:sz="6" w:color="BCCFC3"/></w:pBdr>')
      case 'table': {
        const cols = node.children.reduce((max, row) => Math.max(max, row.children.length), 1)
        if (cols > 63) throw new Error('Word 表格最多支持 63 列，请减少列数或选择 HTML 格式。')
        const width = Math.floor(9790 / cols)
        const borders = ['top', 'left', 'bottom', 'right', 'insideH', 'insideV'].map(edge =>
          `<w:${edge} w:val="single" w:sz="5" w:color="C9DAD0"/>`).join('')
        const rows = node.children.map((row, i) =>
          '<w:tr>' + (i ? '' : '<w:trPr><w:tblHeader/></w:trPr>') + Array.from({ length: cols }, (_, column) => {
            const cell = row.children[column]
            return `<w:tc><w:tcPr><w:tcW w:w="${width}" w:type="dxa"/>` +
              (i ? '' : '<w:shd w:fill="E7F1EA"/>') + '</w:tcPr>' +
              para(cell ? inline(cell, i ? '' : '<w:b/>') : '', '<w:spacing w:before="65" w:after="65"/>') + '</w:tc>'
          }).join('') + '</w:tr>').join('')
        return '<w:tbl><w:tblPr><w:tblW w:w="5000" w:type="pct"/><w:tblBorders>' + borders +
          '</w:tblBorders><w:tblLayout w:type="fixed"/></w:tblPr><w:tblGrid>' +
          `<w:gridCol w:w="${width}"/>`.repeat(cols) + '</w:tblGrid>' + rows + '</w:tbl>'
      }
      default: return ''
    }
  }
  const cover = doc.options.cover
  const title = para(run('灵感笔记    /    INSPIRATION NOTES', '<w:color w:val="577263"/><w:sz w:val="18"/>'),
    cover ? '<w:spacing w:before="4100"/>' : '') +
    para(run(doc.title, `<w:b/><w:color w:val="1F4939"/><w:sz w:val="${cover ? 58 : 42}"/>`)) +
    (doc.source ? para(hyperlink(doc.source, run(doc.source, linkStyle))) : '') +
    (cover ? para('<w:r><w:br w:type="page"/></w:r>') : '')
  const toc = doc.options.toc && doc.outline.length ? para(run('目录', '<w:b/><w:sz w:val="28"/>')) +
    doc.outline.map(({ name, depth, id }) => para(
      `<w:hyperlink w:anchor="${id}">${run(name, linkStyle)}</w:hyperlink>`, indent(depth))).join('') : ''
  const body = title + toc + doc.nodes.map(node => block(node)).join('')
  const page = '<w:sectPr><w:footerReference w:type="default" r:id="footer"/><w:pgSz w:w="11906" w:h="16838"/>' +
    '<w:pgMar w:top="1134" w:right="1058" w:bottom="1134" w:left="1058" w:header="540" w:footer="540" w:gutter="0"/></w:sectPr>'
  const footer = para(run('灵感笔记　·　') + '<w:fldSimple w:instr="PAGE"/>' + run(' / ') +
    '<w:fldSimple w:instr="NUMPAGES"/>', '<w:jc w:val="right"/>')
  return zipSync({
    '[Content_Types].xml': xml(`<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
      <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
      <Default Extension="xml" ContentType="application/xml"/>
      <Override PartName="/word/document.xml" ContentType="${contentType}document.main+xml"/>
      <Override PartName="/word/styles.xml" ContentType="${contentType}styles+xml"/>
      <Override PartName="/word/footer1.xml" ContentType="${contentType}footer+xml"/></Types>`),
    '_rels/.rels': relationships([rel('document', 'officeDocument', 'word/document.xml')]),
    'word/_rels/document.xml.rels': relationships(links),
    'word/document.xml': xml(`<w:document xmlns:w="${w}" xmlns:r="${r}"><w:body>${body}${page}</w:body></w:document>`),
    'word/styles.xml': xml(styles),
    'word/footer1.xml': xml(`<w:ftr xmlns:w="${w}">${footer}</w:ftr>`),
  }, { level: 4 })
}
