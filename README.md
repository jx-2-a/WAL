# 叙间 · WAL 2.0

叙间是一个可在自己电脑或小服务器上运行的小说创作工作台。用浏览器写正文、管理人物和设定、审阅章节，也可以在手机上全屏阅读和留下续写建议。日常工作围绕写小说与提交章节两件事。

WAL 2.0 重构了网页工作台、创作 API 和部署入口。工作台请求独立的创作服务，服务负责调用模型、保存归档资料和执行后台任务。WAL 1.0 的终端 Agent 及原有说明见 [WAL-1.0 分支](https://github.com/jx-2-a/WAL/tree/WAL-1.0)。2.0 源码中保留了终端入口，网页工作台使用自己的项目存储。

## 写作与提交

- **写作**。续章先读上一章的剧情总结和末节原文，每轮完成一章。人物、设定和故事线随正文需要补充。整章自审后保存正文和剧情总结，供下一章衔接。开启自动审核时，定稿资料可逐条提交归档。
- **阅读与评价**。正文可全屏阅读并调整字体和字号。章节评价进入续写备忘，供助手参考。
- **提交**。需要投稿的项目可绑定番茄作品。工作台核对平台下一章号，提交对应的已自审正文，并记录平台回执。小服务器可选配置定时任务，定时扫描符合条件的项目，按项目任务决定是否投稿。

## 选择部署方式

| 方式 | 适用场景 | 如何运行 |
|---|---|---|
| 单机运行 | 只在自己的电脑上使用 | 启动一个 Python 进程，同时提供网页和创作 API，浏览器打开本机地址 |
| 小服务器 | 手机访问、跨设备查看，或希望电脑关掉后仍能执行定时任务 | 服务器分别运行创作 API 和网页前端，前端经 Tailscale HTTPS 或 SSH 隧道访问。模型调用、归档和后台任务在服务器上执行 |

## 单机快速开始

先安装 Python 3.12 或更新版本，克隆 2.0 分支。

```sh
git clone --branch WAL-2.0 https://github.com/jx-2-a/WAL.git
cd WAL
```

**Windows PowerShell**

```powershell
py -3 -m venv .venv
& './.venv/Scripts/python.exe' -m pip install -r requirements.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
& './.venv/Scripts/python.exe' ui-prototype/server.py
```

**macOS / Linux**

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
[ -f .env ] || cp .env.example .env
.venv/bin/python ui-prototype/server.py
```

打开 [本机叙间](http://127.0.0.1:18765/)，新建项目并填写项目来源。手工编辑和阅读无需模型密钥。要用 AI 写作，先在运行创作 API 的机器上填好 `.env`，再到「设置 → 模型接入」设置端点、模型和密钥变量。用本机的 OpenAI 兼容服务时，填写对应的本地地址。

## 小服务器与手机

按 [小服务器部署说明](ui-prototype/README.md#小服务器的手机访问) 启动创作 API 和网页前端。创作 API 留在服务器回环地址，由网页前端代理。手机通过同一 Tailscale 网络访问 HTTPS 入口。希望安装 Android 应用时，按 [Android 打包说明](android-reader/README.md) 用自己的服务器地址生成 APK。

[工作台使用说明](ui-prototype/README.md) 还包含 SSH 连接、番茄浏览器依赖和后台任务的配置方法。

## 源码与数据

- `ui-prototype/` 提供网页、创作 API、模型工具、发布与定时入口。
- `android-reader/` 提供加载部署站点的 Android WebView 外壳。
- `wal/` 包含模型相关代码、写作技能和保留的终端实现。
- `AGENT.md` 是网页创作助手的全局写作规则，`Rule.md` 是仓库维护规则。

工作台的服务端归档位于 `config/creative-api.json`，浏览器也保留本地工作状态。终端 Agent 使用的 `projects/` 数据与网页归档分开保存。部署者应分别保管自己的 `.env`、服务端数据和 APK 签名材料。

## 许可

MIT
