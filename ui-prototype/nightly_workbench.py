"""Run the configured nightly writing and submission tasks against the local WAL service."""

import argparse
from datetime import datetime
import json
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen
from uuid import uuid4
from zoneinfo import ZoneInfo


ORIGIN = "http://127.0.0.1:18766"
PROFILE = {
    "base": "https://api.deepseek.com/v1", "model": "deepseek-flash",
    "keyEnv": "DEEPSEEK_API_KEY", "timeout": 90, "context": 65536,
    "output": 8192, "tokenField": "max_tokens", "thinking": "none",
    "temperature": None, "jsonMode": True,
}


def run(args):
    # Discover current projects on every trigger, using the workbench's existing project states.
    with urlopen(f"{ORIGIN}/api/session", timeout=10) as response:
        token = json.load(response)["token"]

    def api(path, payload=None, timeout=100):
        # Reuse the same authenticated entry points as the workbench.
        headers = {"X-WAL-Session": token, "Origin": ORIGIN, "Content-Type": "application/json"}
        data = json.dumps(payload, ensure_ascii=False).encode() if payload is not None else None
        try:
            with urlopen(Request(ORIGIN + path, data, headers), timeout=timeout) as response:
                return json.load(response)
        except HTTPError as error:
            raise RuntimeError(json.load(error).get("error", f"HTTP {error.code}")) from error

    failures = []
    for project in api("/api/v1/projects")["projects"]:
        route = "/api/v1/projects/" + quote(project["id"], safe="")
        try:
            snapshot = api(route)
            if snapshot.get("projectStatus", "active") != "active":
                continue
            if not snapshot.get("storySource", "").strip():
                continue
            if snapshot.get("agentRunning") or snapshot.get("pending") is not None:
                print(f"《{project['name']}》有运行中任务或待审草案，本次跳过。", flush=True)
                continue
            state = args.state_dir / (quote(project["id"], safe="") + ".json")
            run_project(args, api, route, project["name"], state, snapshot)
        except (RuntimeError, OSError, ValueError) as error:
            failures.append(f"《{project['name']}》：{error}")
    if failures:
        raise RuntimeError("\n".join(failures))


def run_project(args, api, route, name, state, snapshot):
    # Resume writing from the workbench and publication from the platform's confirmed count.
    def request(suffix="", payload=None, timeout=100):
        return api(route + suffix, payload, timeout)

    def read_project():
        # Stop at existing human review, locks, or overlapping model runs.
        snapshot = request()
        if snapshot.get("projectStatus", "active") != "active":
            raise RuntimeError("项目已锁定或完结。")
        if snapshot.get("agentRunning") or snapshot.get("pending") is not None:
            raise RuntimeError("项目有正在执行的工作或待审草案。")
        return snapshot

    def read_platform():
        # The platform count includes chapters under review.
        result = request("/fanqie-chapters")
        if result.get("state") != "found" or type(result.get("lastChapter")) is not int:
            raise RuntimeError(result.get("message", "无法确认番茄章节进度。"))
        return result["lastChapter"]

    def chapters(snapshot):
        # Reject ambiguous chapter numbers before choosing a chapter to write or publish.
        result = {}
        for row in snapshot["base"]["prose"]:
            number = (row.get("chapter") or "").strip()
            if not number.isdecimal() or int(number) < 1 or int(number) in result:
                raise RuntimeError("工作台章号不唯一或格式无效。")
            result[int(number)] = row
        return result

    def ready(row):
        return (row.get("completion") in {"self_reviewed", "complete"}
                and bool(row.get("content", "").strip()))

    today = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
    plan = json.loads(state.read_text(encoding="utf-8")) if state.exists() else {}
    if plan.get("done") and plan["date"] == today:
        print(f"《{name}》今天的任务已完成。", flush=True)
        return
    rows = chapters(snapshot)
    if not plan or plan.get("done"):
        last = max(rows, default=0)
        if last and not ready(rows[last]):
            last -= 1
        plan = {"date": today, "start": last + 1, "end": last + args.count, "done": False}

    def save_plan():
        # Replace atomically so interrupted runs can recover their original range.
        state.parent.mkdir(parents=True, exist_ok=True)
        temp = state.with_suffix(".tmp")
        temp.write_text(json.dumps(plan), encoding="utf-8")
        temp.replace(state)

    if args.check:
        print(f"《{name}》计划写作第 {plan['start']} 至 {plan['end']} 章。")
        if snapshot.get("nightlyPublish"):
            print(f"番茄已收录至第 {read_platform()} 章。")
        return
    save_plan()
    for number in range(plan["start"], plan["end"] + 1):
        snapshot = read_project()
        rows = chapters(snapshot)
        if number in rows and ready(rows[number]):
            continue
        if max(rows, default=0) != number - 1:
            raise RuntimeError(f"无法接续第 {number} 章，请核对工作台章号。")
        result = request("/agent", {
            "task": f"午夜写作任务。只写第 {number} 章，整章自审后用 submit_draft 归档。"
                    "随正文补充的必要资料也分别提交，最后结束本轮。",
            "revision": snapshot["revision"], "profile": PROFILE, "clientTurnId": uuid4().hex,
            "singleChapter": True, "autoApplySubmissions": True, "maxRequests": 128,
        }, timeout=7200)
        snapshot = read_project()
        rows = chapters(snapshot)
        if not result.get("completed") or not ready(rows.get(number, {})):
            raise RuntimeError(result.get("answer", f"第 {number} 章未完成。"))
        print(f"第 {number} 章已写作并归档。", flush=True)

    snapshot = read_project()
    if snapshot.get("nightlyPublish"):
        published = read_platform()
        book = (snapshot.get("bookRecord") or {}).get("title")
        if plan.get("publicationBook") != book:
            plan["publicationBook"] = book
            plan["publishEnd"] = min(plan["end"], published + args.count)
            save_plan()
        for number in range(published + 1, plan["publishEnd"] + 1):
            snapshot = read_project()
            if not snapshot.get("nightlyPublish"):
                break
            if (snapshot.get("bookRecord") or {}).get("title") != book:
                raise RuntimeError("本轮投稿期间作品绑定已变化。")
            receipt = request("/prepare-fanqie-chapter", {
                "revision": snapshot["revision"], "chapter": number,
            })["chapter"]
            if receipt["chapter"] != number:
                raise RuntimeError("番茄回执章号与计划不符。")
            print(f"番茄已收录第 {number} 章，状态：{receipt['status']}。", flush=True)
    plan.update(done=True, date=today)
    save_plan()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, choices=range(1, 11), required=True)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--check", action="store_true")
    try:
        run(parser.parse_args())
    except (RuntimeError, OSError, ValueError) as error:
        raise SystemExit(str(error)) from None
