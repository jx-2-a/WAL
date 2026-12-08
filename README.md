# 叙间 · WAL 2.0

[![Python 3.12+](https://img.shields.io/badge/python-3.12+-blue)](https://www.python.org/)
[![DeepSeek](https://img.shields.io/badge/LLM-DeepSeek-purple)](https://platform.deepseek.com/)
[![SQLite](https://img.shields.io/badge/storage-SQLite%203-green)](https://www.sqlite.org/)

叙间是 WAL 的长篇小说工作台。可以用浏览器写作、读正文和审核草案，也可以部署到小服务器，从电脑或手机访问同一个项目。

- **写作**。逐章读取前情，写完后自审并归档章节总结。人物、设定和故事线随正文需要补充。
- **阅读与评价**。正文支持全屏、字体和字号调整。章节评价进入后续写作备忘。
- **提交与定时任务**。可选接入番茄投稿与平台回执，也可在常在线服务器上运行定时任务。

## 快速开始

安装 Python 3.12 或更新版本，然后克隆 2.0 分支。

```sh
git clone --branch WAL-2.0 https://github.com/jx-2-a/WAL.git
cd WAL
```

### Windows

```powershell
py -3 -m venv .venv
& './.venv/Scripts/python.exe' -m pip install -r requirements.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
& './.venv/Scripts/python.exe' ui-prototype/server.py
```

### macOS / Linux

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
[ -f .env ] || cp .env.example .env
.venv/bin/python ui-prototype/server.py
```

打开浏览器访问 [叙间工作台](http://127.0.0.1:18765/)，新建项目并填写项目来源。使用 DeepSeek 时，在本机 `.env` 中填写 `DEEPSEEK_API_KEY`，并在「设置 → 模型接入」核对模型 ID。浏览项目和手工编辑无需模型密钥。

Windows 可用 `.\ui-prototype\start-ui.ps1` 打开 Edge 独立窗口。

### 小服务器和手机

需要跨设备访问或后台定时写作时，按[小服务器部署说明](ui-prototype/README.md#小服务器的手机访问)启动回环 API 和网页前端，再配置 Tailscale HTTPS。手机连上同一网络即可打开工作台，也可以按 [Android 打包说明](android-reader/README.md) 构建自己的 APK。

### 终端 Agent（可选）

```powershell
.\start.ps1                # 交互选择项目
.\start.ps1 项目名          # 直接打开
.\start.ps1 项目名 -Quiet  # 安静模式（隐藏工具调用）
```

---

## 源码位置

| 目录或文件 | 用途 |
|---|---|
| `ui-prototype/` | 叙间网页、创作 API、手机阅读和发布入口 |
| `wal/` | 终端 Agent、模型配置、存储和写作技能 |
| `android-reader/` | Android WebView 外壳源码 |
| `AGENT.md`、`Rule.md` | 创作提示词和项目维护规则 |

`.env`、`config/` 和 `projects/` 由部署者本地维护。它们可能含密钥、小说正文、投稿会话和运行状态。网页状态也会缓存在浏览器中。

<details>
<summary>终端 Agent 进阶用法</summary>

## 本地模型（Ollama / LM Studio / vLLM）

模型档案与服务配置统一维护在 `wal/engine/models.yaml`，格式与 AIO 的 `AIO/Local/models.yaml` 一致。通过 `WAL_MODEL_PROFILE=local-qwen35-4b` 选择档案；终端和 Hub 网页读取同一份目录。



WAL 支持提供 OpenAI 兼容 `POST /v1/chat/completions` 接口的本地模型服务。将以下配置填入 `.env` 后直接启动；本地服务不需要 DeepSeek API Key。

```env
# Ollama 示例（先执行 ollama serve，并拉取模型：ollama pull qwen3）
WAL_LLM_PROVIDER=ollama
WAL_LLM_MODEL=qwen3
WAL_LLM_BASE_URL=http://127.0.0.1:11434/v1
```

```powershell
.\start.ps1 项目名
# 临时覆盖：.\start.ps1 项目名 -Model qwen3 -BaseUrl http://127.0.0.1:11434/v1
```

LM Studio 使用 `WAL_LLM_PROVIDER=local` 和 `http://127.0.0.1:1234/v1`。vLLM 与 llama.cpp 填入各自 OpenAI 兼容服务的 `/v1` 地址。为保证兼容，本地请求不会发送 DeepSeek 专属的 `thinking` 和 `reasoning_effort` 参数。
## 三种工作模式

| 模式 | 切换 | 工具数 | 用途 |
|------|------|--------|------|
| **[Write] 写作** | `/w`（默认） | 44 | 内容创作、管理、搜索、导出 |
| **[Plan] 规划** | `/p` | 34 | 创意讨论、剧情分析 + 只读查询 |
| **[Auto] 自主** | `/a` | 54 | 批量自动写作 + 检查点保护 |

自主模式下：Agent 连续循环推进，轮间按 **Enter** 暂停说话，`/sa` 退出。

---

## Agent 工具一览

### 写作模式 (44 个)

**故事管理 (10)**
`get_story_status` `get_chapter_context` `get_chapter_context_text` `get_volume_context` `list_volumes` `add_chapter` `delete_chapter` `set_chapter_status` `update_chapter_info` `add_volume`

**场景写作 (3)**
`write_scene_content` `suggest_next_scene` `delete_scene`

**剧情管理 (9)**
`list_plot_lines` `get_plot_tree` `plot_health_check` `list_dangling_plots` `add_plot_line` `update_plot_point` `add_foreshadowing` `resolve_foreshadowing` `check_foreshadowing_health`

**角色管理 (7)**
`list_characters` `get_character` `add_character` `add_character_relationship` `character_relationship_map` `create_character_snapshot` `get_character_evolution`

**全文搜索 (3)**
`search_story_index` `quick_review` `generate_chapter_summary`

**导出 (3)**
`export_novel_files` — 支持 plain/markdown/html/**docx**，支持 volume/chapter/**single** 分层，**structure=flat** 纯章节模式

`export_outline` `export_yaml_backup`

**自定义文档 (5)**
`add_custom_document` `get_custom_document` `list_custom_documents` `update_custom_document` `delete_custom_document`

**跨模式 (3)**
`switch_mode` `save_agent_memory` `get_agent_memory`

**故事信息 (1)**
`update_story_info`

### 规划模式 (34 个)

8 个分析工具 + 3 个持久化工具 + 20 个只读查询工具 + 3 个跨模式工具

| 工具 | 用途 |
|------|------|
| `suggest_plot_direction` | 分析剧情现状，建议发展方向 |
| `brainstorm_character_arc` | 为角色构思弧光 |
| `analyze_plot_holes` | 检测剧情漏洞 |
| `propose_plot_twist` | 构思剧情转折 |
| `evaluate_pacing` | 评估故事节奏 |
| `suggest_conflict_escalation` | 建议冲突升级 |
| `brainstorm_world_building` | 构思世界观扩展 |
| `analyze_theme_consistency` | 检查主题一致性 |
| `add_planning_note` | 保存分析结论 |
| `list_planning_notes` | 查看规划笔记 |
| `get_planning_note` | 查看完整笔记 |
| `switch_mode` `save_agent_memory` `get_agent_memory` | 跨模式 |

### 自主模式 (54 个)

全部 44 个写作工具 + 13 个自主控制工具（去重后）：

| 工具 | 用途 |
|------|------|
| `set_autonomy_level` | 自主等级 (suggest_only/auto_minor/auto_moderate/full_auto) |
| `set_direction` | 写作方向/目标 |
| `start_auto_session` `end_auto_session` | 会话管理 |
| `create_checkpoint` `rollback_to_checkpoint` `list_checkpoints` | 检查点保护 |
| `approve_decision` `reject_decision` | 决策审批 |
| `get_auto_status` | 状态 + 待审批列表 |
| `switch_mode` `save_agent_memory` `get_agent_memory` | 跨模式 |

---

## CLI 管理命令

```powershell
# 设置 PYTHONPATH；WAL_VENV 在 .env 中配置
$env:PYTHONPATH = "."; $py = Join-Path $env:WAL_VENV "Scripts\python.exe"

# 项目
& $py -m wal.cli.main init <名> --author <作者> --summary <简介> --genre <类型>
& $py -m wal.cli.main status <名>
& $py -m wal.cli.main outline <名>

# 章节/卷/部
& $py -m wal.cli.main chapter-add <名> "标题" --words 3000 --volume 1
& $py -m wal.cli.main volume-add <名> "标题" --theme "主题"
& $py -m wal.cli.main volume-list <名>
& $py -m wal.cli.main part-add <名> "部标题"

# 剧情
& $py -m wal.cli.main plot-list <名>
& $py -m wal.cli.main plot-add <名> "剧情名" --type main
& $py -m wal.cli.main plot-point-add <名> <plot_id> "情节点" --chapter 1
& $py -m wal.cli.main plot-check <名>
& $py -m wal.cli.main plot-tree <名>

# 角色
& $py -m wal.cli.main char-list <名>
& $py -m wal.cli.main char-add <名> "角色" --role protagonist
& $py -m wal.cli.main char-check <名>

# 搜索
& $py -m wal.cli.main index-search <名> "关键词"
& $py -m wal.cli.main review <名> 1 20 --topic "叶凡"

# 导出
& $py -m wal.cli.main export <名> --to-files                          # 按卷分文件
& $py -m wal.cli.main export <名> --to-files --split single --format docx      # 单文件总集 DOCX
& $py -m wal.cli.main export <名> --to-files --split single --structure flat   # 纯章节总集
& $py -m wal.cli.main export <名> --full --format docx                 # 全书 DOCX
```

---

## 导出选项

| 选项 | 值 | 说明 |
|------|-----|------|
| `--format` | plain / markdown / html / **docx** | docx 自带中文排版（微软雅黑 12pt，首行缩进） |
| `--split` | volume / chapter / **single** / auto | single=全书合并为单文件（总集） |
| `--structure` | full / **flat** | flat=纯章节排列，无卷标题（仅 single 模式） |

---

## 项目结构

```
WAL/
├── start.ps1                  # 一键启动
├── .env.example               # API Key 模板
├── requirements.txt
├── wal/                       # Python 主包
│   ├── agent/
│   │   ├── core.py            # AgentLoop — 核心循环（UI 无关）
│   │   ├── repl.py            # TerminalREPL — Rich 终端界面
│   │   ├── launch.py          # 启动入口
│   │   ├── tools.py           # 44 个写作工具
│   │   ├── tool_defs.py       # 工具定义 + 执行调度
│   │   ├── plan_mode.py       # 模式枚举 + 系统提示词
│   │   ├── plan_tools.py      # 8 个规划工具
│   │   ├── plan_tool_defs.py  # 规划工具定义
│   │   ├── auto_tools.py      # 13 个自主控制工具
│   │   ├── auto_tool_defs.py  # 自主工具定义
│   │   ├── memory_tools.py    # Agent 持久记忆
│   │   └── SKILL.md
│   ├── engine/
│   │   ├── llm_client.py      # DeepSeek API（OpenAI 兼容）
│   │   ├── context_manager.py # 滑动窗口 + 摘要压缩 + RAG
│   │   ├── context_builder.py # 写作上下文组装
│   │   └── prompt_builder.py  # Jinja2 模板
│   ├── core/
│   │   ├── story_manager.py   # 故事/卷/章 CRUD + 导出（含 DOCX）
│   │   ├── plot_manager.py    # 剧情线/情节点/伏笔
│   │   ├── char_manager.py    # 角色/关系/快照
│   │   ├── world_manager.py   # 世界观/地点/时间线
│   │   ├── index_manager.py   # FTS5 搜索/里程碑
│   │   └── auto_manager.py    # 检查点/决策/自主等级
│   ├── models/                # Pydantic 数据模型（5 组）
│   ├── storage/               # SQLite 持久化（17 表 + FTS5）
│   │   ├── database.py        # Schema DDL + 迁移
│   │   ├── story_repo.py      # 7 个 Repository
│   │   ├── ...
│   │   └── migrate.py         # YAML → SQLite 迁移
│   └── cli/main.py            # 26 个 CLI 命令
├── projects/                  # 用户项目（不入库）
└── Dur/                       # 测试
```

---

## 架构

```
┌─────────────────────────────┐
│  表现层（可替换）              │
│  TerminalREPL (Rich)         │
└──────────┬──────────────────┘
           │ 回调: on_thinking, on_tool_call, on_response, on_mode_switch
┌──────────▼──────────────────┐
│  AgentLoop (core.py)        │
│  - 对话历史 + 工具调用循环     │
│  - 三种模式 (Write/Plan/Auto) │
│  - 安静模式                   │
│  - ContextManager (窗口+RAG)  │
└──────────┬──────────────────┘
           │
┌──────────▼──────────────────┐
│  LLMClient (DeepSeek API)   │
│  - Function Calling          │
│  - 流式输出                   │
└──────────┬──────────────────┘
           │
┌──────────▼──────────────────┐
│  44+34+54 个 Agent Tools     │
│  → Core Managers → SQLite   │
└─────────────────────────────┘
```

---

## 关键设计

- **SQLite 3**: 单文件 `wal.db`，17 表 + FTS5 全文搜索
- **上下文保护**: 滑动窗口 + 摘要压缩 + 结果截断 + RAG 检索注入
- **数据安全**: 检查点备份、回滚前自动备份
- **持久记忆**: `save_agent_memory` / `get_agent_memory`，重启不丢失
- **终端兼容**: 自动检测 Win10 蓝底控制台 → 改黑色背景；老控制台 emoji→ASCII 自动降级

</details>

## 许可

MIT
