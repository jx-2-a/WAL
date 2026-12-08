# 叙间本地工作台

## 选择运行方式

只在自己的电脑用时，按[仓库快速开始](../README.md#快速开始)启动本地网页。需要手机阅读、跨设备访问或关掉电脑后继续后台任务时，把同一份仓库部署到一台常在线的小服务器。

### 小服务器的手机访问

服务器完成依赖安装并配置本机 .env 后，在两个服务进程分别运行下面的命令。长期使用可以交给 systemd 管理。把示例域名和账号换成部署者自己的值。

```bash
.venv/bin/python ui-prototype/server.py --api-only --port 18766
.venv/bin/python ui-prototype/frontend.py --api-port 18766 --serve-origin https://your-server.example.ts.net --serve-user you@example.com
sudo tailscale serve --bg 18765
```

用 tailscale serve status 核对 HTTPS 地址。手机连接同一个 Tailscale 网络后直接打开该地址。SSH 桌面连接可以独立使用，见下文的前后端拆分部署。服务器只需把前端交给 Tailscale Serve，API 保持回环监听。

### 可选功能

- 番茄投稿需要在运行创作 API 的机器上额外安装 Playwright 和 Chromium。用该机器的虚拟环境运行 python -m pip install playwright，然后运行 python -m playwright install chromium，并在工作台内完成登录。
- 常在线服务器可调度 nightly_workbench.py。定时器调用它扫描服务端项目并逐个写作，提交取决于各项目已有的番茄任务。先用 --check 预检，参数见 --help。配置和状态文件留在部署机器。
- Android APK 的构建方式见 [Android 阅读端](../android-reader/README.md)。手机直接用网页也能阅读和评价。

在项目根目录运行 `.\ui-prototype\start-ui.ps1`，叙间会用 Microsoft Edge 应用模式打开独立窗口。加 `-ServerOnly` 可只启动本地服务，旧参数 `-NoBrowser` 仍可用。服务仅监听本机，不启动 SSH 或模型。窗口使用 Edge 配置文件的站点存储，其他浏览器中的本地项目和偏好仍保存在原来的浏览器中。

首次安装用 `.\ui-prototype\start-ui.ps1 -Install` 打开 Edge，再进入「设置 → 安装应用」，或用 Edge 菜单安装。之后可从开始菜单打开叙间，使用前需启动本机服务。

浏览器的文件页面与 HTTP 页面使用不同的本地存储。已有项目留在原地址，服务不会把浏览器资料自动取走。

## 创作流程

每个项目维护一份主梗概，从项目来源扩展梗概、剧情方向和背景，再拆出故事线。主梗概支持自定义字段名和内容，也可在 Agent 评论里要求补充某一项。旧项目的额外梗概留在历史存档。设定库存放可复用的世界设定。故事网格关联两条故事线。Agent 内容审核后保存到相应资料页，已归档的梗概和设定可继续修订。旧情节仍可按需读取，旧正文作为章节草稿保留。章节按卷和章号组织，可按卷筛选并打开独立编辑页；章节详情默认打开正文预览，可展开信息编辑或复制正文。章名和章号分开，Agent 提交的同名或带编号标题会退回。没有卷名的旧章节归入未分卷。章节有正文且作者标记为完成后才计入统计。

## Agent 全局约束

在「设置 → 助手设置 → 助手约束」编辑并保存 AGENT.md。规则保存在工作区根目录，每次发起创作助手或 AI 随机候选请求时读取，对所有项目生效。左侧「项目约束」仅作用于当前项目，优先于冲突的全局约束。外部候选生成请求可传入 `projectId` 使用已同步的项目约束。

## 创作 API v1

通过本地服务打开工作台后，浏览器会将项目名称、人工撰写的来源和结构化创作资料自动同步到本地 API。来源供读取，不能通过编辑接口写入。

本地客户端先请求 `GET /api/session`，在以下请求中用 `X-WAL-Session` 传入返回的 `token`。令牌随服务重启更新。

| 方法与路径 | 用途 |
|---|---|
| `GET /api/v1/projects` | 列出已同步项目 |
| `GET /api/v1/schema` | 查看允许编辑的分类和字段 |
| `GET /api/v1/projects/{id}` | 读取来源、基础资料、待应用资料及 `revision` |
| `POST /api/v1/projects/{id}/edits` | 提交结构化新建或编辑操作 |

点击顶部星形图标打开创作助手。从「项目状态 → 创作进展」进入「项目来源」填写内容。点击「下一步」后，Agent 使用已保存的模型配置，按需读取当前项目资料并执行一步创作。侧栏会记录实际读取的资料、随机工具结果和草案。点击步骤可查看详情，点击「评论」可针对该步骤提出修改意见。审核后可以应用或放弃，再按需点击「下一步」。自动生成会过滤已经存在或提出过的同名资料。每步先注入服务根据已归档资料计算的简明状态，正文按需读取。模型请求上限在「设置 → 助手设置 → 助手行为」调整，默认 16 次。草案通过校验后结束工具循环。也可以在侧栏直接对话，Agent 可按需查询当前项目资料。对话不会自动应用改动，最近消息在当前浏览器标签页按项目保留。

本地客户端也可调用 `POST /api/v1/projects/{id}/agent`，提交 `task`、`revision`、`profile`。自动模式使用 `automatic: true` 代替 `task`，并允许按需读取该项目资料。响应包含 `pending`，完成模型请求时还包含 `answer`。

编辑请求使用 `Content-Type: application/json`。以更新人物为例：

```json
{
  "revision": "<读取项目时返回的版本>",
  "operations": [
    {
      "op": "update",
      "kind": "characters",
      "id": "<人物 ID>",
      "fields": {"desire": "找到失踪的姐姐"}
    }
  ]
}
```

`create` 使用相同结构，省略 `id` 并提供 `fields.name`。修改先保存在服务端，作者在「查看待审修改」中核对并点击「应用修改」。若浏览器资料或项目来源在待审修改提交后发生变化，页面会保留本地编辑并阻止覆盖。HTTP 409 表示版本冲突或已有待处理修改。

### 随机候选

`POST /api/v1/projects/{id}/random-options` 接收 `title`、`category`、`options`。候选项包含 `label` 和非负有限数值 `weight`，需要 2–100 项且至少一项权重大于零。概率由工作台按权重归一化。

```json
{"title":"主角姓名","category":"人物创建","options":[{"label":"沈砚","weight":2},{"label":"许知微","weight":1}]}
```

AI 可用 `POST /api/v1/projects/{id}/random-draws` 传同一 JSON 直接抽取，也可传 `{"setId":"…"}` 抽取已保存方案。服务生成 `trigger: "ai"`，返回抽中项索引、归一化概率及完整候选。工作台人工操作使用同源的 `POST /api/v1/projects/{id}/manual-draws`，服务标记为 `human`。两者均通过 `GET /api/v1/projects/{id}/random-draws` 查询，在独立「抽取记录」页展示。旧浏览器记录继续显示，未标注触发来源的记录保持原样。

抽取请求可带 `count`，省略时抽一项。多项抽取按权重不放回，返回 `winners`（选项索引）及每一步的 `drawProbabilities`，`winner` 仍是第一项，`probabilities` 是首抽概率。人工抽取用同一个 `runId` 重抽相同候选和数量时覆盖历史结果。更改候选或数量应使用新的 `runId`。

## 模型接入

### 创作助手工具

| 工具 | 用途 | 主要输入与结果 |
| --- | --- | --- |
| `read_project` | 查询目录和条目资料 | `kind`、可选 `id` 和条目偏移量。章节结果带 `hasContent`，默认省略正文。 |
| `read_text` | 读取单个文本字段 | `kind`、条目 `id`、`field` 和字符偏移量。项目来源和灵感草稿只需分类。返回正文片段、下一页位置或明确的空内容状态。 |
| `report_progress` | 向作者说明进展和缺项 | 写入简短过程评论。 |
| `draw_option` | 从创作候选抽取 | 提交 2–6 个加权候选，返回抽中项与记录 ID。 |
| `propose_edits` | 暂存结构化草案 | 传入创建、更新或删除操作，返回待核对条目的 ID。删除提供条目 ID 和理由，整理重复项时可指定要保留的同类条目。 |
| `finish_turn` | 结束当前工作并交接 | 提交完成状态、给作者的结论和至多 400 字的下一轮提示。草案在本轮结束后送审，关联提示随审核结果生效。 |

「设置 → 助手设置 → 助手行为」的「自动审核通过」默认关闭。开启后，助手完成本轮且草案通过版本检查时，工作台自动应用本次新提交的草案。

「设置 → 模型接入」使用 OpenAI 兼容 Chat Completions。DeepSeek 预填模型为 `deepseek-flash`，默认地址为 `https://api.deepseek.com/v1`。将 `DEEPSEEK_API_KEY` 配在项目根目录 `.env` 或启动进程的环境变量。其他兼容服务可配置自己的地址、模型 ID 和密钥变量。本机免密服务可以清空变量名。

上下文窗口和输出上限是本地配置的使用预算，生成前按保守方式估算输入，服务端仍会执行模型自己的限制。使用 `max_tokens` 或 `max_completion_tokens` 取决于提供方。JSON 对象输出和推理参数只在模型支持时启用，DeepSeek 支持独立的思考模式开关。

连接检查读取 `/models` 并核对模型 ID。外部工具可调用 `POST /api/v1/models/candidates` 并提供 `profile`、`brief`、`count` 与可选 `source` 来生成候选。调用方明确提供的来源才会发送给模型。生成候选和抽取分别调用，方便在抽取前审阅或调整权重。

[DeepSeek 首次调用](https://api-docs.deepseek.com/zh-cn/) · [Chat Completions 参数](https://api-docs.deepseek.com/zh-cn/api/create-chat-completion/)


## 前端与服务分开部署

旧电脑运行创作 API，当前电脑运行前端。两端使用同一版本的 WAL。前端只需要 Python 标准库，浏览器仍从 `http://127.0.0.1:18765/` 打开。沿用之前的浏览器配置文件和访问地址，原来保存在浏览器里的项目和偏好可以继续使用。

1. 在旧电脑部署 WAL，进入项目根目录，用 Python 3.12 或更新版本安装依赖。将模型配置与密钥放在旧电脑的环境变量或根目录 `.env`。如需延续服务端已同步的数据与待审修改，停止原服务后复制 `config/creative-api.json` 和已修改的 `AGENT.md` 到旧电脑的对应位置。然后启动 API。

   ```powershell
   python -m pip install -r requirements.txt
   python ui-prototype/server.py --api-only --port 18766
   ```

2. 在可通过 SSH 登录旧电脑后，于当前电脑打开一个终端建立隧道。替换用户名和局域网 IP，并保持终端运行。两侧的 API 端口均用 18766，服务只监听回环地址。

   ```powershell
   ssh -N -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 -L 127.0.0.1:18766:127.0.0.1:18766 olduser@192.168.1.50
   ```

3. 如果当前电脑已有一体式服务在使用 18765，先从工作台「服务状态」关闭它。另开终端，在当前工作区运行前端，再用原浏览器打开 `http://127.0.0.1:18765/`。已经安装叙间的用户也可以打开已有应用窗口。

   ```powershell
   & .\.venv\Scripts\python.exe ui-prototype/frontend.py --api-port 18766
   ```

拆分模式下，「服务状态」对应旧电脑的创作 API。关闭服务后，可在旧电脑重新运行 API 启动命令。单机使用仍可运行 `.\ui-prototype\start-ui.ps1`。

## 项目任务

在项目侧栏打开「任务中心」，可以添加多个任务。推进章节时填写目标章数，进度按任务创建后新标记完成的有正文的章节计算。整理设定、补充人物及物品等事项由作者标记完成。任务各自保存在当前浏览器的项目资料中。

此前创建的定时草案计划仍保存在服务端的 `config/draft-schedules.json`，可在「已有定时计划」查看或停止。计划运行中的停止请求会在本轮结束后取消后续执行。

### Linux 小服务器

在 Linux 上进入 WAL 目录，用 Python 3.12 或更新版本创建环境并启动服务。模型环境变量或 `.env` 配置放在 服务器 上。

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python ui-prototype/server.py --api-only --port 18766
```

前端电脑按上面的拆分部署方式连接，将 SSH 主机改为 `服务器` 或它的局域网 IP。服务需要持续运行才能执行计划。

本机可运行 `.\ui-prototype\start-ui.ps1 -Remote -SshTarget user@server` 启动 服务器 隧道、前端和 Edge 窗口。若 18765 正运行单机服务，先在工作台关闭该服务。

### 手机通过 Tailscale 访问

服务器的 `wal-web.service` 在回环地址运行前端，转发到同机 API。服务器管理员可用 `sudo tailscale serve --bg --yes 18765` 启用 HTTPS 入口。用 `tailscale serve status` 查看网址。手机须加入同一个 Tailscale 网络，使用部署时配置的账号。

服务器 IP 变更后，运行 `.\ui-prototype\start-ui.ps1 -ConnectionSettings` 更新本机服务器地址，再用 `-Remote` 启动。若旧 SSH 隧道仍在运行，先关闭该隧道。SSH 用户和认证继续沿用 服务器 配置。

任务中心只显示当前项目的提醒。项目锁定或完结后，服务暂停该项目到期的任务。重新开启或解锁后，可继续已暂停的计划。


### 由 Windows 定时任务触发

在各项目的任务中心给需要自动执行的任务单独设置间隔，并勾选启用。任务的间隔留空时仅手动执行。Windows 定时任务用同一个 Windows 用户和 Edge 配置文件运行以下命令，选择「仅当用户登录时运行」。任务和项目草稿保存在该浏览器中，服务器 继续处理模型请求。

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File ".\ui-prototype\start-ui.ps1" -Remote -RunProjectTasks
```

触发后，工作台扫描该浏览器配置文件内的全部项目，跳过锁定和完结项目。按各任务上次由工作台触发的时刻与本次工作台唤醒的时刻计算间隔，允许提前一分钟。实际执行耗时和手动启动不参与计算。通过版本检查的新增或修改草案可自动应用。项目遇到待审或执行失败时保留记录，继续检查下一项目。

## 番茄提交工具

1. **登录并检查会话。** 在「设置 → 番茄登录」点「检查会话」，也可以在聊天里说「检查番茄登录」。遇到扫码、验证码或安全验证时，点「打开验证窗口」，在叙间显示的番茄页面完成验证。进入作家工作台后点「完成验证」，会话保留在运行浏览器的服务端。
2. **创建新书。** 在当前项目的「书籍资料」点「同步番茄书籍」，也可以在聊天里说「注册新书到番茄」。工作台补齐并保存资料，默认半连载，检查当前账号的「我的小说」。发现同名作品会反馈，确认列表中无同名作品后填写建书表单。其他作者的同名提示由番茄页面提供。核对平台选项后，在番茄页面点「立即创建」。
3. **提交章节。** 在项目聊天里明确要求提交番茄章节。工作台核对已有章号、目标卷以及编辑器回读内容，自动提交并回查平台状态。无法确认按钮或平台回执时，聊天会反馈实际阻碍。

聊天里可以用自然语言要求检查会话或同步书籍。助手根据当前请求和最近对话选择番茄工具，工作台调用浏览器，结果以工作台返回为准。刷新同一个标签页会恢复当前项目最近 20 条聊天消息和输入草稿。项目资料和草案审核记录仍按原流程保存。
