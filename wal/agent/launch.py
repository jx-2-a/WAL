"""Agent 启动入口 — 由 start.ps1 调用，或直接 python -m wal.agent.launch <project>"""

import argparse
import os
import sys

# 确保项目根目录在 path 中
project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if project_root not in sys.path:
    sys.path.insert(0, project_root)


def main():
    parser = argparse.ArgumentParser(description="WAL 小说写作 Agent")
    parser.add_argument("project", help="小说项目名称")
    parser.add_argument("--model", default=None, help="LLM 模型（默认读取 WAL_LLM_MODEL）")
    parser.add_argument("--base-url", default=None, help="OpenAI 兼容 API 地址（默认读取 WAL_LLM_BASE_URL）")
    parser.add_argument("--api-key", default=None, help="API Key (默认从环境变量读取)")
    parser.add_argument("--quiet", action="store_true", default=False,
                        help="以安静模式启动（隐藏工具调用详情）")
    parser.add_argument("--mode", default="writing",
                        choices=["writing", "planning", "autonomous"],
                        help="Agent 启动模式 (默认: writing)")
    args = parser.parse_args()

    from wal.agent.repl import TerminalREPL
    from wal.agent.modes import AgentMode

    from wal.engine import resolve_llm_config
    config = resolve_llm_config(args.api_key, args.model, args.base_url)
    api_key = config["api_key"]

    if not api_key and config["is_local"] != "True":
        print("[ERROR] 未配置 LLM API Key！请设置 WAL_LLM_API_KEY（或 DEEPSEEK_API_KEY）。")
        print("  本地模型请设置 WAL_LLM_PROVIDER=ollama/local 和 WAL_LLM_BASE_URL。")
        sys.exit(1)
    mode_map = {
        "writing": AgentMode.WRITING,
        "planning": AgentMode.PLANNING,
        "autonomous": AgentMode.AUTONOMOUS,
    }

    repl = TerminalREPL(
        project_name=args.project,
        api_key=api_key,
        model=config["model"],
        base_url=config["base_url"],
        mode=mode_map[args.mode],
        quiet=args.quiet,
    )

    repl.run()


if __name__ == "__main__":
    main()
