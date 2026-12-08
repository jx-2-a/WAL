"""Persistent, project-scoped draft schedules."""

import json
import logging
import threading
import uuid
from datetime import datetime, timedelta


class DraftSchedules:
    def __init__(self, path, run):
        # Restore schedules and pause any run interrupted by a service exit.
        self.path = path
        self.run = run
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.items = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        interrupted = [item for item in self.items.values() if item["state"] in {"running", "stopping"}]
        for item in interrupted:
            was_stopping = item["state"] == "stopping"
            item.update(state="stopped" if was_stopping else "paused",
                        result="服务中断，请核对项目内的待审草案。")
        if interrupted:
            self.save()

    def save(self):
        # Replace the schedule file atomically under the schedule lock.
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.items, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(self.path)

    def list(self, project):
        # Keep model settings internal.
        with self.lock:
            return [{k: v for k, v in item.items() if k != "profile"}
                    for item in reversed(list(self.items.values())) if item["project"] == project]

    def change(self, project, body, profile=None):
        # A stop request prevents future runs, including after the current run returns.
        with self.lock:
            if body.get("action") in {"stop", "resume"}:
                item = self.items.get(body.get("id"))
                if not item or item["project"] != project or item["state"] not in {"waiting", "running", "paused"}:
                    raise ValueError("找不到可停止的任务。")
                if body["action"] == "resume":
                    if item["state"] != "paused":
                        raise ValueError("只能继续已暂停的任务。")
                    item["state"] = "waiting"
                else:
                    item["state"] = "stopping" if item["state"] == "running" else "stopped"
                self.save()
                return
            prompt = body.get("prompt")
            cadence = body.get("cadence")
            limit = body.get("limit")
            if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 3800:
                raise ValueError("请填写任务内容，最多 3800 字符。")
            if cadence not in ("once", "daily", "weekly") or type(limit) is not int or not 1 <= limit <= 365:
                raise ValueError("执行频率或执行次数无效。")
            try:
                due = datetime.fromisoformat(body.get("due", ""))
                if due.utcoffset() is None:
                    raise ValueError
            except (ValueError, TypeError):
                raise ValueError("开始时间须包含时区。") from None
            identifier = uuid.uuid4().hex
            self.items[identifier] = {
                "id": identifier, "project": project, "prompt": prompt.strip(), "profile": profile,
                "cadence": cadence, "limit": 1 if cadence == "once" else limit, "runs": 0,
                "due": due.isoformat(), "state": "waiting", "result": "", "history": [],
            }
            self.save()

    def serve(self):
        # Run a single job at a time to limit load on the deployment machine.
        while not self.stop.wait(2):
            with self.lock:
                now = datetime.now().astimezone()
                item = next((entry for entry in self.items.values()
                             if entry["state"] == "waiting" and datetime.fromisoformat(entry["due"]) <= now), None)
                if item is None:
                    continue
                item["state"] = "running"
                self.save()
            try:
                success, result = self.run(item)
            except Exception:
                logging.exception("Scheduled WAL draft failed")
                success, result = False, "任务执行异常，请查看服务日志。"
            with self.lock:
                item["result"] = result
                item["history"].append({"time": datetime.now().astimezone().isoformat(),
                                        "success": success, "result": result})
                if success:
                    item["runs"] += 1
                if item["state"] == "stopping":
                    item["state"] = "stopped"
                elif not success:
                    item["state"] = "paused"
                elif item["runs"] >= item["limit"]:
                    item["state"] = "completed"
                else:
                    step = timedelta(days=1 if item["cadence"] == "daily" else 7)
                    due = datetime.fromisoformat(item["due"])
                    now = datetime.now().astimezone()
                    item["due"] = (due + step * ((now - due) // step + 1)).isoformat()
                    item["state"] = "waiting"
                self.save()
