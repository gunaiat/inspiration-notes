export interface NoteTemplate {
  id: string
  name: string
  content: string
}

export const builtInTemplates: NoteTemplate[] = [
  {
    id: 'builtin-course',
    name: '课程笔记',
    content: `# 课程笔记

- 课程名称：
- 本节主题：

## 核心概念

- 用自己的话解释：
- 举一个例子：

## 课堂原文

{{content}}

## 课后复习

- 还没弄懂的问题：
- [ ] 下一次练习：`,
  },
  {
    id: 'builtin-meeting',
    name: '会议纪要',
    content: `# 会议纪要

- 议题：
- 日期：
- 参会人：

## 会议结论

- 已决定：
- 待确认：

## 跟进事项

- [ ] 任务：
  - 负责人：
  - 截止日期：

## 讨论记录

{{content}}`,
  },
  {
    id: 'builtin-video',
    name: '视频摘录',
    content: `# 视频摘录

- 视频主题：
- 一句话总结：

## 值得回看的片段

- 时间点：
- 摘录：
- 我的理解：

## 字幕原文

{{content}}

## 可以尝试的做法

- [ ] 第一步：`,
  },
]

export function templateOptions(templates: NoteTemplate[]) {
  const counts = new Map<string, number>()
  for (const { name } of templates) counts.set(name, (counts.get(name) ?? 0) + 1)
  return templates.map(({ id, name, content }, index) => {
    // In list order, use the position and a short excerpt to tell matching names apart.
    const excerpt = content.trimStart().slice(0, 40).replace(/\s+/g, ' ')
    const label = counts.get(name) === 1 ? name : `${index + 1}. ${name} · ${excerpt}`
    return { id, label }
  })
}

export function applyTemplate(template: NoteTemplate, content: string): string {
  const text = template.content
  if (text.includes('{{content}}')) {
    // A replacement function keeps dollar sequences in the transcript literal.
    return text.replace('{{content}}', () => content)
  }
  if (!content || !text) return text || content
  const separator = text.endsWith('\n\n') ? '' : text.endsWith('\n') ? '\n' : '\n\n'
  return text + separator + content
}
