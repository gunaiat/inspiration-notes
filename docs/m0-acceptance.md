# M0 验收基线

在 [#33](https://github.com/gunaiat/inspiration-notes/pull/33) 合入 develop 的 `25d78e8` 上建立基线。目的是让下一阶段能用相同数据比较检索效果，并在每次改动时重跑视频、升级和浏览器流程。M0 保持现有应用的检索逻辑。

## M0.1 视频回放

[20 条合成课程](../backend/tests/fixtures/video_baseline.json) 都有稳定编号、时间与输入。正常样本标出要保留的事实、数字和顺序，异常样本标出错误提示和应用扣次。每条使用独立临时数据库，还会用另一个账号检查笔记归属。

| 样本 | 数量 | 主要验收点 |
| --- | ---: | --- |
| C01 至 C06 | 6 | 公开字幕、中英文、分 P、时间区间及术语替换 |
| A01 至 A04 | 4 | 无字幕、真实 FFmpeg 切片、跨切片时间和句级转写结果合并 |
| L01 至 L04 | 4 | 按编号扩展长课内容，覆盖 12,000 字切分、首尾事实保留与章节汇总 |
| T01 至 T03 | 3 | 步骤顺序、表格列值、代码中时间常量保留 |
| F01 至 F03 | 3 | 访问受限、无转写授权、生成中断，失败不留半篇笔记 |

[回放测试](../backend/tests/test_video_baseline.py) 在 HTTP 边界模拟平台和语音服务，音频由本机生成静音样本，模拟写作模型只提取实际收到的文本。它检查解析、传递、排版、任务状态和落库结果。它不能衡量真实语音识别准确率、模型写作水平或平台当前可用性。真实样本验收须另行确认素材、服务、次数和费用，结果单独登记。

## M0.2 每个 PR 的检查

[工作流](../.github/workflows/acceptance.yml) 分两个并行任务，也可手动触发。测试不需要 GitHub Secrets。首次安装依赖与 Chromium 需要联网，工作流不下载向量权重。

- **后端**　用 [#2 和 #14 的历史表结构](../backend/tests/test_legacy_upgrade.py) 新建两份隔离数据库，分别启动两次。检查手动认领、账号隔离、历史任务、字幕修改、FTS5 和数据完整性。其余测试包含 20 条视频回放及检索基线。
- **前端**　安装锁定依赖，跑单测并构建。用 [临时服务](../frontend/e2e/browser.py) 托管生产构建，浏览器执行[注册、退出、密码登录、链接生成、阅读字幕、知识库搜索和永久删除](../frontend/e2e/note-flow.mjs)。刷新后再次确认笔记、最近任务和知识库均清空。邮件验证码只写入临时目录，模型与平台使用模拟响应。

在仓库根目录执行下列 PowerShell 命令。沿用 [README 的后端虚拟环境](../README.md#本地开发)，确保已安装开发依赖。浏览器验收会自行选择本机空闲端口，无需启动开发服务器。

```powershell
$env:Path = (Resolve-Path .\backend\.venv\Scripts).Path + ';' + $env:Path
python -m pytest -q backend/tests
Set-Location frontend
npm ci
npm test
npm run build
npx playwright install chromium
npm run test:e2e
Set-Location ..
```

使用已有 Chrome 时，可将 `E2E_CHROMIUM` 设为可执行文件的绝对路径，跳过 Chromium 安装。单独重放一例可运行 `python -m pytest -q backend/tests/test_video_baseline.py -k L04`。

## M0.3 关键词与向量检索

[固定语料](../backend/benchmarks/retrieval.json) 包含 16 篇合成笔记、16 段正文和 32 条字幕。每个目标配一条精确查询和一条同义改写，另有主题相近的干扰项。两种方式均先从每篇笔记选最匹配的片段，再补充其他结果，最多返回 24 条。

**命中规则**　前 5 条结果中至少一条同时匹配笔记标识、正文或字幕类型以及标注的连续原文，才算命中。只找到同名笔记不计分。下表每格按“精确词排名 / 改写排名”记录，空缺用“未命中”表示前 24 条内没有目标片段。

| 精确词 | 同义改写 | SQLite FTS5 | BGE 中文 | E5 多语言 |
| --- | --- | ---: | ---: | ---: |
| git revert | 怎样撤回已经推送的提交 | 1 / 1 | 1 / 1 | 2 / 1 |
| ROLLBACK | 数据库操作只成功了一部分，如何让这批修改全部作废 | 1 / 1 | 未命中 / 1 | 1 / 3 |
| 完整缓存 | 同一个链接再次做成笔记能免费吗 | 1 / 3 | 1 / 17 | 1 / 18 |
| 断点续跑 | 视频处理到半途停了，能接着做吗 | 1 / 2 | 1 / 1 | 1 / 5 |
| 语音识别 | 没有台词稿的录音怎样变成文本 | 1 / 1 | 1 / 1 | 1 / 1 |
| 术语词典 | 自动听写总是把品牌名称写错怎么办 | 1 / 未命中 | 1 / 1 | 1 / 2 |
| 间隔重复 | 单词卡片答不上来后多久会再考一次 | 1 / 5 | 1 / 1 | 1 / 1 |
| 轮询调度 | 一个人一次上传太多会让其他人一直排不上吗 | 1 / 6 | 1 / 5 | 1 / 17 |
| 异机恢复 | 服务器坏了，要在另一台电脑上还原资料需要带走什么 | 1 / 3 | 1 / 1 | 1 / 1 |
| request timeout | How do I stop a network call from waiting forever? | 1 / 1 | 1 / 17 | 1 / 1 |
| **前 5 条命中数** | **精确词 / 同义改写，各 10 条** | **10 / 8** | **9 / 8** | **10 / 8** |

关键词搜索能找到“完整缓存”的费用说明，却漏掉了“品牌名称写错”。两种向量模型都找到了后者，前者的正确片段却排在第 17 或 18 位。当前样本中单独使用向量没有提高同义查询总命中数。M1 应保留精确词与原文定位，再用相同样本验证混合排序能否同时解决这两类问题。小样本不用于推断线上准确率。

### 本机资源对照

在 Windows、Python 3.13.13、SQLite 3.50.4 上分别用三个新进程复跑，排名一致。表中各项取三次运行的中位数。向量实验用 ONNX Runtime CPU 单线程逐条编码，按余弦相似度全量排序。记录整个进程的峰值工作集，包含运行时、模型和分词器。两种方案均未调用付费 API，未计机器运行成本。

| 模型 | 维度 | 加载 | 48 段建库 | 单次查询中位数 | 进程峰值 | 向量净大小 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| [bge-small-zh-v1.5](https://modelscope.cn/models/Xenova/bge-small-zh-v1.5) | 512 | 68 ms | 113 ms | 2.19 ms | 107.5 MiB | 96 KiB |
| [multilingual-e5-small](https://modelscope.cn/models/Xenova/multilingual-e5-small) | 384 | 507 ms | 208 ms | 2.72 ms | 567.2 MiB | 72 KiB |

FTS5 通过应用的检索函数查询临时 SQLite，包含打开数据库、确定范围和版本检查，本机中位数为 4.33 ms。向量实验只测查询编码和内存排序，未包含这些应用开销。两者的耗时不能直接用来判断线上方案优劣。

### 复现命令

在 backend 目录使用后端虚拟环境运行 `python -m benchmarks.retrieval`，会打印每条查询的两种排名。数据仅写入临时目录。[回归测试](../backend/tests/test_retrieval_baseline.py) 固定了初始 FTS5 排名。

可选的向量实验单独安装依赖，以下从仓库根目录开始。首次使用 `--download` 从 ModelScope 下载两个公开模型的量化权重和分词器，合计约 153 MiB。[实验脚本](../backend/benchmarks/vectors.py) 固定文件版本并校验 SHA-256。文件保存在 Git 忽略的 build 目录，后续去掉 `--download` 即可离线运行。不会读取个人笔记或模型配置。

```powershell
python -m venv build/m0-vector
.\build\m0-vector\Scripts\python.exe -m pip install -r backend/benchmarks/requirements.txt
Set-Location backend
..\build\m0-vector\Scripts\python.exe -m benchmarks.vectors bge-small-zh-v1.5 --download
..\build\m0-vector\Scripts\python.exe -m benchmarks.vectors multilingual-e5-small --download
Set-Location ..
```
