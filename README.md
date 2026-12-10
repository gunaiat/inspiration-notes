# 灵感笔记

灵感笔记是一个规划中的网页应用，旨在将视频或音频内容整理为可编辑的笔记。目前支持本地邮箱验证码登录、按账号管理笔记，以及保存和管理 B 站视频链接任务；转写、任务处理和自动生成笔记尚未实现。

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

在「任务记录」中可以保存和删除 B 站视频链接，任务仅对当前账号可见，和笔记保存在同一个本地数据库中。目前支持 `bilibili.com`、`www.bilibili.com` 或 `m.bilibili.com` 下的 `/video/BV...`、`/video/av...` 链接；暂不支持 `b23.tv` 短链接。保存链接不会下载、转写视频或生成笔记，任务会显示等待接入处理服务。

**当前仅供本机开发使用。** 邮箱登录和笔记账号隔离已加入，但本机来源限制不能依赖反向代理保护数据；请勿将此版本暴露到公网或多人共享环境。

验证：

```powershell
# 在 frontend 目录
npm run build

# 在 backend 目录
.\.venv\Scripts\python.exe -m pytest
```

## 规划

- 接入 B 站视频处理及文件上传，后台处理任务并展示真实进度。
- 提供多种笔记模板、自定义提示词和 Markdown 导出。
- 提供私有文件管理和账号删除功能。

这些内容是初步方案，可能在开发过程中调整。

## 安全约定

本仓库公开。不要提交密钥、真实环境变量、用户数据、上传文件或本地数据库；部署所需凭据应在本地或部署环境中单独配置。
