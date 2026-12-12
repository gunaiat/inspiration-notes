# 灵感笔记

灵感笔记可以将已有的字幕或文字稿整理为可编辑的笔记，支持邮箱验证码登录、按账号管理笔记和模板、导出 Markdown 和收藏 B 站视频链接。目前仅供本机开发使用，尚未接入音视频自动转写。

## 从字幕或文稿创建笔记

1. 登录后，在工作台选择「导入字幕或文稿」。如果已在「任务记录」保存 B 站链接，也可以点击该条记录旁的「导入字幕」，草稿会附上视频地址并保留分 P 编号。
2. 选择或拖入一个 UTF-8 编码的 `.srt`、`.vtt` 或 `.txt` 文件，大小不超过 4 MB。预览时可以选择笔记模板和是否保留字幕的起始时间。默认不使用模板。长文只预览前 3,000 个字符，含模板和视频来源的完整正文不得超过 1,000,000 个字符。
3. 点击「打开笔记草稿」，按需修改标题和正文，再点击「保存笔记」。原文件只在浏览器中读取，保存时只提交笔记标题和正文。关闭未保存的草稿会丢失修改。

## 使用笔记模板

在「笔记模板」中选择课程笔记、会议纪要或视频摘录，点击「使用模板」打开一篇新草稿。也可以点击「自定义副本」修改内置提纲，或点击「新建模板」从头编写。个人模板保存在当前账号下，可通过「编辑模板」修改或删除。修改或删除模板不会改变已有笔记。

模板名称最多 60 个字符，Markdown 正文最多 20,000 个字符。点击「插入原文占位符」可在光标处插入一次 `{{content}}`。例如，使用下面的模板导入字幕时，字幕会放在「原文」和「我的想法」之间。

```markdown
## 原文

{{content}}

## 我的想法

- 下一步要验证的问题
```

省略占位符时，导入的原文会追加到模板末尾。直接从模板新建笔记时，占位符留空。模板只提供排版和提纲，不会自动生成摘要。

## 技术栈

- 前端：React、TypeScript、Vite。
- 后端：Python、FastAPI、SQLite。
- 邮件：SMTP；后续计划接入阿里云百炼和对象存储。

## 项目结构

```text
frontend/   React 前端
backend/    FastAPI 后端及测试
```

## 本地开发

需要 Python 3.11 或更新版本，以及符合 `frontend/package.json` 要求的 Node.js 和 npm。以下命令在 PowerShell 中执行，前后端分别使用一个终端。

启动后端：

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
$env:INSPIRATION_MAIL_BACKEND = "console"
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload
```

后端默认运行在 `http://127.0.0.1:8000`，可访问 `/api/health` 检查服务状态，访问 `/docs` 查看接口文档。

启动前端：

```powershell
cd frontend
npm ci
npm run dev
```

打开终端输出的本地地址。开发服务器将 `/api` 请求代理到本地后端。

以上 `console` 模式仅供本机开发：请求验证码后，验证码会显示在后端终端中，不会发送邮件。未配置邮件模式时，发送验证码会返回不可用错误。

使用真实 SMTP 时，将 `INSPIRATION_MAIL_BACKEND` 设为 `smtp`，并配置 `INSPIRATION_SMTP_HOST`、`INSPIRATION_SMTP_FROM`。按服务商要求配置 `INSPIRATION_SMTP_USERNAME`、`INSPIRATION_SMTP_PASSWORD`、`INSPIRATION_SMTP_PORT` 和 `INSPIRATION_SMTP_SECURITY`（`starttls` 或 `ssl`）。验证码在重启后默认失效；多进程运行时需设置一致且随机的 `INSPIRATION_AUTH_SECRET`。如使用 HTTPS，可设置 `INSPIRATION_COOKIE_SECURE=true`。这些配置通过运行环境提供，不要提交密钥。

笔记和账号数据默认保存在 `backend/data/notes.sqlite3`，重启后仍然保留；可以通过环境变量 `INSPIRATION_NOTES_DB_PATH` 指定其他 SQLite 文件路径。升级前的本机笔记会保留，登录后可在笔记页面主动导入当前账号。请自行备份需要保留的数据库文件。

在「任务记录」中可以保存和删除 B 站视频链接，任务仅对当前账号可见，和笔记保存在同一个本地数据库中。目前支持 `bilibili.com`、`www.bilibili.com` 或 `m.bilibili.com` 下的 `/video/BV...`、`/video/av...` 链接，暂不支持 `b23.tv` 短链接。保存链接不会下载或转写视频。手动导入的笔记独立保存，删除链接不会删除笔记。

**当前仅供本机开发使用。** 邮箱登录和笔记账号隔离已加入，但本机来源限制不能依赖反向代理保护数据；请勿将此版本暴露到公网或多人共享环境。

验证：

```powershell
# 在 frontend 目录
npm test
npm run build

# 在 backend 目录
.\.venv\Scripts\python.exe -m pytest
```

## 规划

- 接入 B 站视频处理及音视频文件上传，后台处理任务并展示真实进度。
- 接入内容生成服务后，支持自定义提示词。
- 提供私有文件管理和账号删除功能。

这些内容是初步方案，可能在开发过程中调整。

## 安全约定

本仓库公开。不要提交密钥、真实环境变量、用户数据、上传文件或本地数据库；部署所需凭据应在本地或部署环境中单独配置。
