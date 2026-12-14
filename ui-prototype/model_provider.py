"""OpenAI-compatible chat completions for the browser workspace."""

import json
import os
import re
import urllib.error
import urllib.request
from urllib.parse import urlsplit


class ModelError(RuntimeError):
    """The provider could not complete the requested operation."""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Never forward a configured provider credential to another URL.
        return None


def credential(key_name, env_file):
    # Resolve only the explicitly configured variable without exposing its value to the browser.
    if not re.fullmatch(r"[A-Z][A-Z0-9_]*_API_KEY", key_name):
        raise ValueError("密钥变量须以 _API_KEY 结尾。")
    value = os.environ.get(key_name, "").strip()
    if not value and env_file.is_file():
        for line in env_file.read_text(encoding="utf-8-sig").splitlines():
            name, _, candidate = line.partition("=")
            if name.strip().removeprefix("export ") == key_name:
                value = candidate.strip().strip("\x22\x27")
    if not value:
        raise ValueError(f"未配置 {key_name}。")
    return value


def normalize_profile(profile):
    # Validate non-secret settings before constructing provider requests.
    if not isinstance(profile, dict):
        raise ValueError("模型配置须为对象。")
    base = profile.get("base", "")
    if not isinstance(base, str):
        raise ValueError("API 地址无效。")
    url = urlsplit(base)
    loopback = url.hostname in {"localhost", "127.0.0.1", "::1"}
    if not url.hostname or (url.scheme != "https" and not (url.scheme == "http" and loopback)):
        raise ValueError("API 地址须使用 HTTPS，本机地址可使用 HTTP。")
    if url.username or url.password or url.query or url.fragment:
        raise ValueError("API 地址不能包含账号、查询参数或片段。")
    model = profile.get("model", "")
    if not isinstance(model, str) or not model.strip() or len(model) > 200:
        raise ValueError("请填写模型 ID。")
    for key, minimum, maximum in (("context", 256, 4_000_000), ("output", 1, 500_000), ("timeout", 5, 300)):
        value = profile.get(key)
        if type(value) is not int or not minimum <= value <= maximum:
            raise ValueError(f"{key} 参数超出范围。")
    if profile["output"] >= profile["context"]:
        raise ValueError("输出上限必须小于上下文窗口。")
    if profile.get("tokenField") not in ("max_tokens", "max_completion_tokens"):
        raise ValueError("输出 Token 参数无效。")
    temperature = profile.get("temperature")
    if temperature is not None and (type(temperature) not in (int, float) or not 0 <= temperature <= 2):
        raise ValueError("温度须在 0 到 2 之间，或留空。")
    if profile.get("thinking") not in ("default", "none", "low", "high", "max"):
        raise ValueError("推理配置无效。")
    if type(profile.get("jsonMode")) is not bool:
        raise ValueError("JSON 输出配置无效。")
    if not isinstance(profile.get("keyEnv"), str):
        raise ValueError("密钥变量无效。")
    return {**profile, "base": base.rstrip("/"), "model": model.strip(), "deepseek": url.hostname == "api.deepseek.com"}


def provider_request(profile, env_file, path, body=None):
    # Send only explicit model requests and suppress upstream bodies that may contain sensitive data.
    secret = credential(profile["keyEnv"], env_file) if profile["keyEnv"] else ""
    if not secret and urlsplit(profile["base"]).hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("远程模型需要密钥变量。")
    if secret and urlsplit(profile["base"]).scheme != "https":
        raise ValueError("带密钥的接口须使用 HTTPS。")
    headers = {"Content-Type": "application/json"}
    if secret:
        headers["Authorization"] = "Bearer " + secret
    data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
    request = urllib.request.Request(profile["base"] + path, data=data, headers=headers)
    try:
        with urllib.request.build_opener(NoRedirect).open(request, timeout=profile["timeout"]) as response:
            raw = response.read(2_000_001)
        if len(raw) > 2_000_000:
            raise ModelError("模型服务返回的数据过大。")
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise ModelError("模型服务返回格式无效。")
        return value
    except urllib.error.HTTPError as error:
        error.close()
        raise ModelError(f"模型服务返回 HTTP {error.code}。") from error
    except (OSError, ValueError) as error:
        raise ModelError("无法读取模型响应，请检查地址、网络和超时设置。") from error


def chat_completion(profile, env_file, messages, *, tools=None, json_mode=False):
    # Share provider settings and bound the complete request, including tool results.
    size = len(json.dumps([messages, tools], ensure_ascii=False).encode())
    if size + profile["output"] > profile["context"]:
        raise ValueError("按保守输入预算估算，请求超过配置的上下文窗口。")
    payload = {
        "model": profile["model"],
        "messages": messages,
        "stream": False,
        profile["tokenField"]: profile["output"],
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    thinking = profile["thinking"]
    if profile["deepseek"] and thinking != "default":
        payload["thinking"] = {"type": "disabled" if thinking == "none" else "enabled"}
    if thinking not in ("default", "none"):
        payload["reasoning_effort"] = thinking
    if profile.get("temperature") is not None and thinking in ("default", "none") and (not profile["deepseek"] or thinking == "none"):
        payload["temperature"] = profile["temperature"]
    if tools:
        payload["tools"] = tools
    return provider_request(profile, env_file, "/chat/completions", payload)


def with_author_rules(instructions, rules, project_rules=""):
    # Scope author instructions by project without changing tool or output protocols.
    if rules.strip():
        instructions += "\n\n作者全局约束（AGENT.md）：\n" + rules.strip()
    if project_rules.strip():
        instructions += "\n\n当前项目约束（与全局约束冲突时优先，工具和输出约定仍适用）：\n" + project_rules.strip()
    return instructions


DRAW_CANDIDATE_GUIDANCE = (
    "候选要有不同的起因、做法或后果。保留可预期的走向，也给至少一条初看意外、"
    "回看能从现有规则、人物动机、场景细节或已知物件推出的选择。"
    "意外方案写清成立依据，以及它会改变谁的下一步或带来什么代价。"
    "权重按设定契合度与戏剧效果分配，合理的意外项应有实际抽中机会。"
)


def generate_candidates(profile, body, env_file, author_rules="", project_rules=""):
    # Ask for options only; the workspace performs the draw after validation.
    brief = body.get("brief")
    source = body.get("source", "")
    count = body.get("count")
    if not isinstance(brief, str) or not brief.strip() or len(brief) > 4000:
        raise ValueError("请填写候选要求，最多 4000 字符。")
    if not isinstance(source, str) or len(source) > 100_000 or type(count) is not int or not 2 <= count <= 20:
        raise ValueError("项目来源或候选数量无效。")
    system = (
        '为小说作者生成候选方案。只输出 JSON 对象，形如 '
        '{"title":"人物姓名","category":"人物创建","options":[{"label":"沈砚","weight":2},{"label":"许知微","weight":1}]}。'
        '候选互不重复，权重为非负数且至少一项大于零，不替作者抽取。'
        + DRAW_CANDIDATE_GUIDANCE
    )
    system = with_author_rules(system, author_rules, project_rules)
    message = json.dumps({"要求": brief, "候选数量": count, "项目来源": source}, ensure_ascii=False)
    if len((system + message).encode()) + 64 + profile["output"] > profile["context"]:
        raise ValueError("按保守输入预算估算，当前资料加输出超过配置的上下文窗口。")
    messages = [{"role": "system", "content": system}, {"role": "user", "content": message}]
    result = chat_completion(profile, env_file, messages, json_mode=profile["jsonMode"])
    try:
        choice = result["choices"][0]
        if choice.get("finish_reason") == "length":
            raise ModelError("候选输出被截断，请提高输出上限或减少候选数量。")
        text = choice["message"]["content"]
        candidate = json.loads(text)
        if not isinstance(candidate, dict) or len(candidate.get("options", [])) != count:
            raise ValueError("invalid candidate set")
        return candidate
    except (KeyError, IndexError, TypeError, ValueError, AttributeError) as error:
        raise ModelError("模型未返回有效候选 JSON，请检查 JSON 模式和输出上限。") from error
