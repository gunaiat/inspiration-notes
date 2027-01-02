import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { chromium } from 'playwright'

const [, , origin, mailbox] = process.argv
const browser = await chromium.launch({ executablePath: process.env.E2E_CHROMIUM })
const page = await browser.newPage({ serviceWorkers: 'block' })
page.setDefaultTimeout(10000)
const errors = []
page.on('pageerror', error => errors.push(error.message))
page.on('response', response => {
  if (response.status() >= 500) errors.push(response.status() + ' ' + response.url())
})
await page.route('**/*', route => {
  if (new URL(route.request().url()).origin === origin) return route.continue()
  errors.push('Unexpected external request')
  return route.abort()
})

const button = name => page.getByRole('button', { name, exact: true })
const field = label => page.getByLabel(label, { exact: true })
const visible = text => page.getByText(text, { exact: true }).waitFor()
const title = '撤销已推送的提交'
const email = 'reader@example.com'
const password = 'test-only-password'

try {
  await page.goto(origin)
  await button('邮箱注册').click()
  await field('邮箱').fill(email)
  await button('发送验证码').click()
  await visible('请查收邮件，验证码 10 分钟内有效。')
  await field('验证码').fill(await readFile(mailbox, 'ascii'))
  await field('密码').fill(password)
  await button('注册并登录').click()
  await button('退出登录').click()
  await field('邮箱').fill(email)
  await field('密码').fill(password)
  await button('登录').click()
  await visible(email)
  console.log('Registration, logout and password login passed')

  await field('视频链接').fill('https://www.bilibili.com/video/BV1xx411c7mD/')
  await visible('可使用字幕')
  await button('生成笔记').click()
  await page.getByRole('heading', { name: title, exact: true }).waitFor()
  await visible('使用 git revert 保留历史。')
  await visible('offline-writer')
  await button('原文字幕').click()
  await visible('git revert 会生成新的提交。')
  console.log('Link preview, generation, note reader and captions passed')

  await button('返回我的笔记').click()
  // Seed one peer in this throwaway account. Exercise both ends of the link via the UI.
  const peer = '团队协作与回滚'
  const headers = { 'X-Expected-Account': email }
  const seeded = await page.request.post(origin + '/api/notes', {
    headers, data: { title: peer, content: '团队成员使用 git revert 保留历史，提交前应检查改动。' },
  })
  assert.equal(seeded.status(), 201)
  const other = await seeded.json()
  await button('知识库').click()
  const index = page.locator('.kb-index[data-state="ready"], .kb-index[data-state="unavailable"]')
  await index.waitFor()
  const mode = await index.getAttribute('data-state')
  await field('向知识库提问').fill('git revert')
  await button('检索原文').click()
  const matches = page.getByTitle('打开笔记 · ' + title)
  await matches.filter({ hasText: '原文字幕' }).first().click()
  await page.locator('.source-text li.passage-hit').filter({ hasText: 'git revert' }).waitFor()
  await button('返回知识库').click()
  await matches.filter({ hasText: '笔记正文' }).first().click()
  await page.locator('.annotation-body mark.passage-hit').filter({ hasText: 'git revert' }).first().waitFor()
  await button('相关笔记').click()
  await button('确认关联').click()
  await button('解除关联').waitFor()
  await button(peer).click()
  await page.locator('.annotation-body mark.passage-hit').first().waitFor()
  await button('相关笔记').click()
  await button('解除关联').click()
  await button('忽略推荐').click()
  await visible('已忽略这条推荐。仍可通过「手动关联」找到它。')
  await button('手动关联').click()
  await field('按标题查找笔记').fill(title)
  await button('关联此篇').click()
  await button('解除关联').waitFor()
  await button('返回上篇笔记').click()
  await button('解除关联').waitFor()
  await button('返回知识库').click()
  assert.equal((await page.request.delete(origin + '/api/notes/' + other.id, {
    headers, params: { expected_updated_at: other.updated_at },
  })).status(), 204)
  console.log('Index ' + mode + ', body and caption anchors, linking, reverse unlink, ignore and manual linking passed')
  await page.goto(origin + '/?page=notes')
  await button(title).waitFor()
  page.once('dialog', dialog => dialog.message().includes('永久删除《' + title + '》') ? dialog.accept() : dialog.dismiss())
  await button('删除笔记').click()
  await visible('笔记已永久删除。')
  await page.reload()
  await visible('还没有笔记，试试新建笔记或从视频生成。')
  const tasks = page.waitForResponse(origin + '/api/tasks')
  await button('工作台').click()
  assert.deepEqual(await (await tasks).json(), [])
  await visible('还没有生成记录。粘贴视频链接或导入文件，开始第一篇笔记。')
  await button('知识库').click()
  await visible('知识库里还没有笔记')
  assert.deepEqual(errors, [])
  console.log('Search, persistence and deletion of note and recent task passed')
} finally {
  await browser.close()
}
