"""Loopback workspace server and structured creative editing API."""

import argparse
import ctypes
import json
import os
import re
import secrets
import socket
import subprocess
import threading
import time
from base64 import b64encode
from datetime import datetime, timezone
from hashlib import sha256
from http.server import ThreadingHTTPServer
from pathlib import Path
from sys import executable, float_info, path as module_path
from uuid import uuid4
from unicodedata import normalize
from urllib.parse import parse_qs, urlsplit

from frontend import FrontendHandler
from publishing.fanqie_login import fanqie_session, saved_fanqie_credentials
from publishing.fanqie_chapters import find_chapter_management
from publishing.fanqie_verification import request_verification
from publishing.book_record import draft_book, validate_book
from draft_schedules import DraftSchedules
from creative_agent import CHARACTER_IMPORTANCE, normalize_chapter_breaks, run_creative_agent
from section_writing import archive_feedback, feedback_key
from model_provider import ModelError, generate_candidates, normalize_profile, provider_request

ROOT = Path(__file__).resolve().parent
module_path.insert(0, str(ROOT.parent))
from wal.skills import WritingSkillRegistry

WRITING_SKILLS = WritingSkillRegistry()
STORE = ROOT.parent / "config" / "creative-api.json"
AGENT_RULES_FILE = ROOT.parent / "AGENT.md"
SESSION = secrets.token_urlsafe(32)
WORKBENCH_SETTINGS = STORE.with_name("workbench-settings.json")


def read_workbench_settings():
    # All clients share execution settings; credentials remain in the environment.
    defaults = {"profile": {"base": "https://api.deepseek.com/v1", "model": "deepseek-flash",
                            "keyEnv": "DEEPSEEK_API_KEY", "timeout": 90, "context": 500000,
                            "output": 100000, "tokenField": "max_tokens", "thinking": "none",
                            "temperature": None, "jsonMode": True},
                "maxRequests": 128, "autoAccept": False}
    if WORKBENCH_SETTINGS.is_file():
        defaults.update(json.loads(WORKBENCH_SETTINGS.read_text(encoding="utf-8")))
    return defaults
LOCK = threading.Lock()
AGENT_RUNS = set()
AGENT_PROGRESS = {}


def service_memory():
    # Windows working set is the resident physical memory of this process.
    if os.name != "nt":
        return None
    from ctypes import wintypes

    class MemoryCounters(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("faults", wintypes.DWORD),
                    ("peak", ctypes.c_size_t), ("working_set", ctypes.c_size_t),
                    ("other", ctypes.c_size_t * 6)]

    kernel = ctypes.WinDLL("kernel32")
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    read_memory = ctypes.WinDLL("psapi").GetProcessMemoryInfo
    read_memory.argtypes = [wintypes.HANDLE, ctypes.POINTER(MemoryCounters), wintypes.DWORD]
    counters = MemoryCounters()
    counters.size = ctypes.sizeof(counters)
    if read_memory(kernel.GetCurrentProcess(), ctypes.byref(counters), counters.size):
        return counters.working_set
    return None
FIELDS = {
    "synopsis": "name summary direction setting details",
    "setting": "name category description notes",
    "items": "name category grade unit value quantum effects notes origin acquiredChapter holder payoff payoffChapter",
    "characters": "name role importance desire conflict relations arc",
    "story": "name stage event conflict characters outcome completion",
    "network": "name from to relation facts reason",
    "plots": "name scene goal action turn result",
    "prose": "name volume chapter storyLine completion beat facts previous content sectionNotes chapterSummary continuity lastSectionMarker alternateDraftNotes",
}


def read_agent_rules():
    # Read the same workspace rules for every model request.
    try:
        content = AGENT_RULES_FILE.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        content = ""
    return {"content": content, "revision": sha256(content.encode()).hexdigest()}


def writing_skill_settings():
    # 保留安装文件供查阅，创作请求不加载外部技能。
    return {"skills": [
        {"id": skill.identifier, "title": skill.title,
         "enabled": False}
        for skill in WRITING_SKILLS.available()
    ]}


def writing_skill_files(skill):
    # Enumerate known preview formats under the installed skill directory only.
    external = (WRITING_SKILLS.root / "external").resolve()
    directory = external / skill.identifier
    files = {}
    if directory.resolve() != directory:
        return directory, files
    for path in sorted(directory.rglob("*")):
        relative = path.relative_to(directory)
        if any(part.startswith(".") or part == "__pycache__" for part in relative.parts[:-1]):
            continue
        if not path.is_file() or path.resolve() != path:
            continue
        if path.suffix.lower() in {".md", ".json", ".yaml", ".yml", ".py", ".txt", ".png"} or path.name in {"LICENSE", ".gitignore"}:
            files[relative.as_posix()] = path
    return directory, files


def read_store(*, persist_normalized=False):
    # The caller holds LOCK for reads and writes.
    if not STORE.exists():
        return {}
    projects = json.loads(STORE.read_text(encoding="utf-8"))
    changed = False

    def normalize_row(row):
        nonlocal changed
        if not isinstance(row, dict) or "content" not in row:
            return
        content = normalize_chapter_breaks(row["content"])
        if content != row["content"]:
            row["content"] = content
            changed = True

    for project in projects.values():
        checkpoint = project.get("agentCheckpoint") or {}
        for resources in (project["base"], project.get("pending"), checkpoint.get("pending")):
            if resources is not None:
                for kind in FIELDS:
                    resources.setdefault(kind, [])
                for row in resources["prose"]:
                    normalize_row(row)
        for step in [*project.get("agentSteps", []), *checkpoint.get("steps", [])]:
            if step.get("kind") == "prose":
                normalize_row(step.get("fields"))
        for change in (project.get("liveReview") or {}).get("chapters", {}).values():
            normalize_row(change.get("before"))
            normalize_row(change.get("after"))
    if changed and persist_normalized:
        write_store(projects)
    return projects


def write_store(data):
    # Replace the persisted document only after writing the complete replacement.
    STORE.parent.mkdir(parents=True, exist_ok=True)
    temp = STORE.with_suffix(".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    temp.replace(STORE)


def validate_fields(kind, fields):
    # The API only writes known editable string fields.
    if not isinstance(fields, dict) or not fields:
        raise ValueError("需要提供非空字段对象。")
    if kind == "characters":
        importance = fields.get("importance", "")
        if not isinstance(importance, str) or importance not in CHARACTER_IMPORTANCE:
            allowed = "、".join(f"{label}（{value or '空字符串'}）" for value, label in CHARACTER_IMPORTANCE.items())
            raise ValueError(f"人物重要程度须使用以下值：{allowed}。也可省略该字段。")
    for key, value in fields.items():
        if kind == "synopsis" and key == "details":
            if not isinstance(value, dict) or any(
                not isinstance(name, str) or not name.strip() or name != name.strip() or not isinstance(text, str)
                for name, text in value.items()
            ):
                raise ValueError("扩展细节需要非空字段名和对应的文本内容。")
        elif key not in FIELDS[kind].split() or not isinstance(value, str):
            raise ValueError("存在未知字段或非文本字段值。")
    if kind == "items":
        for key in ("value", "quantum"):
            raw = fields.get(key, "")
            if raw and (not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,6})?", raw) or not raw.strip("0.")):
                raise ValueError("单位价值和最小兑换量须为正数，最多六位小数。")
    if kind == "prose" and fields.get("completion", "") not in ("", "draft", "self_reviewed", "complete"):
        raise ValueError("章节状态无效。")
    if kind == "story" and fields.get("completion", "") not in ("", "active", "complete"):
        raise ValueError("故事线状态无效。")
    if kind == "prose" and fields.get("chapter") and not re.fullmatch(r"[1-9][0-9]*", fields["chapter"]):
        raise ValueError("章号须为正整数。")


def source_revision(source):
    # Source revisions are tracked across publishing, review and reload.
    return sha256(source.encode()).hexdigest()


CHAPTER_TITLE_PREFIX = re.compile(
    r"^(?:第\s*[0-9〇零一二三四五六七八九十百千万两]+\s*[章回节]|"
    r"[0-9]+\s*[章回节]|chapter\s*[0-9]+(?=\s|[:、.·—-]|$))[\s:、.·—-]*",
    re.IGNORECASE,
)


def chapter_title_key(name):
    # Compare chapter names independently of legacy numbering and typography.
    title = CHAPTER_TITLE_PREFIX.sub("", normalize("NFKC", name).strip(), count=1)
    return "".join(title.casefold().split())


def automatic_name_key(kind, name):
    # Recognize the same title across case, width and whitespace changes.
    return kind + ":" + "".join(normalize("NFKC", name).casefold().split())


def prepare_automatic_edit(body, project, support_kind=None):
    # One short new item must pass both structural validation and deduplication.
    operations = body.get("operations")
    if not isinstance(operations, list) or len(operations) != 1 or not isinstance(operations[0], dict):
        raise ValueError("这一步只提交一条草案。")
    operation = operations[0]
    synopsis_update = operation.get("kind") == "synopsis" and operation.get("op") == "update"
    support_update = support_kind is not None and operation.get("kind") == support_kind and operation.get("op") == "update"
    if operation.get("op") != "create" and not synopsis_update and not support_update:
        raise ValueError("自动创作只新增条目或补充本轮指定的现有资料。")
    staged = edit_project(body, project)
    kind = operation["kind"]
    rows = staged["pending"][kind]
    item = next(row for row in rows if row["id"] == operation["id"]) if support_update else rows[0 if synopsis_update else -1]
    key = automatic_name_key(kind, item["name"])
    limits = {"synopsis": 1800, "prose": 12000}
    if not key.partition(":")[2] or len(item["name"]) > 100 or any(
        len(value) > limits.get(kind, 700) for field, value in operation["fields"].items()
        if field != "name" and isinstance(value, str)
    ):
        raise ValueError("草案的名称或字段长度超出当前分类上限。")
    if kind == "synopsis" and not item.get("summary", "").strip():
        raise ValueError("请补写故事梗概正文。")
    if kind == "story" and not item.get("event", "").strip():
        raise ValueError("请写明故事线当前发生的事。")
    if kind == "prose" and not item.get("content", "").strip():
        raise ValueError("续章须在 content 字段提交正文；章纲和相关事实请分开填写。")
    if synopsis_update or support_update:
        return staged
    if key in project.get("automaticEntries", []) or any(
        automatic_name_key(kind, entry.get("name", "")) == key for entry in project["base"][kind]
    ):
        raise ValueError("同类同名条目已存在或已经审阅，请选一个缺失的条目。")
    return {**staged, "automaticEntries": [*project.get("automaticEntries", []), key]}


def publish_project(body, existing):
    # Keep the exported resources as the comparison baseline for applying edits.
    resources = body.get("resources")
    source = body.get("storySource")
    project_rules = body.get("agentRules", existing.get("agentRules", "") if existing else "")
    old_status = existing.get("projectStatus", "active") if existing else "active"
    project_status = body.get("projectStatus", old_status)
    old_publication = existing.get("nightlyPublish", False) if existing else False
    nightly_publish = body.get("nightlyPublish", old_publication)
    old_tasks = existing.get("projectTasks") if existing else None
    project_tasks = body.get("projectTasks", old_tasks)
    if project_tasks is not None and (not isinstance(project_tasks, list) or len(project_tasks) > 200
                                      or any(not isinstance(task, dict) for task in project_tasks)):
        raise ValueError("项目任务列表无效。")
    if type(nightly_publish) is not bool:
        raise ValueError("投稿任务状态无效。")
    if project_status not in ("active", "locked", "finished"):
        raise ValueError("项目状态无效。")
    reference = body.get("referenceData", existing.get("referenceData", {}) if existing else {})
    name = body.get("name")
    if not isinstance(name, str) or not name.strip() or not isinstance(source, str):
        raise ValueError("项目名称或来源无效。")
    if not isinstance(project_rules, str):
        raise ValueError("项目约束须为文本。")
    if not isinstance(reference, dict) or reference.keys() - {"characterRecords", "draft", "randomDraws"}:
        raise ValueError("项目参考资料格式无效。")
    if not isinstance(reference.get("characterRecords", {}), dict) or not isinstance(reference.get("draft", ""), str):
        raise ValueError("人物记录或灵感草稿格式无效。")
    if not isinstance(reference.get("randomDraws", []), list):
        raise ValueError("本地抽取记录格式无效。")
    if isinstance(resources, dict) and "items" not in resources:
        resources = {**resources, "items": existing["base"].get("items", []) if existing else []}
    if not isinstance(resources, dict) or set(resources) != set(FIELDS):
        raise ValueError("创作资料分类不完整。")
    for kind, items in resources.items():
        if not isinstance(items, list):
            raise ValueError("创作资料须为数组。")
        ids = set()
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"] or item["id"] in ids:
                raise ValueError("资料 ID 无效或重复。")
            ids.add(item["id"])
            validate_fields(kind, {key: value for key, value in item.items() if key != "id"})
            if kind == "prose" and "content" in item:
                item["content"] = normalize_chapter_breaks(item["content"])
    live_review = existing.get("liveReview") if existing else None
    if live_review and not body.get("revision") and body.get("liveReviewRevision") != live_review["revision"]:
        incoming = {item["id"]: item for item in resources["prose"]}
        latest_changes = {(entry["kind"], entry["after"]["id"]): entry
                          for entry in live_review.get("changes", [])}
        if (any(incoming.get(key) != entry["after"] for key, entry in live_review.get("chapters", {}).items())
                or any(entry["after"] not in resources[entry["kind"]] for entry in latest_changes.values())):
            raise Conflict("服务器已归档新资料，请先同步审核结果。")
    if existing and (source, reference, resources) == (existing["storySource"], existing.get("referenceData", {}), existing["base"]) and not body.get("revision") and not body.get("discardPending"):
        if project_rules != existing.get("agentRules", "") or project_status != old_status or nightly_publish != old_publication:
            return {**existing, "name": name, "agentRules": project_rules, "projectStatus": project_status,
                    "nightlyPublish": nightly_publish, "projectTasks": project_tasks, "revision": uuid4().hex}
        if project_tasks != old_tasks:
            return {**existing, "name": name, "projectTasks": project_tasks}
        return {**existing, "name": name} if name != existing["name"] else existing
    if existing and existing["pending"] is not None:
        same_revision = body.get("revision") == existing["revision"]
        if not same_revision or (resources != existing["pending"] and body.get("discardPending") is not True):
            raise Conflict("已有待应用的修改。")
    steps = existing.get("agentSteps", []) if existing else []
    handoff = existing.get("agentHandoff") if existing else None
    if existing and existing["pending"] is not None:
        status = "discarded" if body.get("discardPending") is True else "applied"
        if status == "applied":
            for step in steps:
                if step.get("status") == "pending" and step.get("kind") == "prose" and step.get("fields") in resources["prose"]:
                    archive_feedback(existing, step)
            rename = existing.get("pendingProjectName")
            if rename and (existing["name"] != rename["base"] or name != rename["name"]):
                raise Conflict("项目名称已经变化，请重新核对改名草案。")
            for kind, items in existing["base"].items():
                retained = {entry["id"] for entry in resources[kind]}
                for item in items:
                    if item["id"] not in retained:
                        validate_resource_removal({"referenceData": reference}, resources, kind, item["id"])
        steps = [{**step, "status": status} if step.get("status") == "pending" else step for step in steps]
        if status == "applied" and existing.get("pendingAgentHandoff") is not None:
            candidate_handoff = existing["pendingAgentHandoff"]
            handoff = candidate_handoff if candidate_handoff.get("text") else None
    if handoff and handoff.get("sourceRevision") != source_revision(source):
        handoff = None
    return {
        "agentSteps": steps,
        "agentCheckpoint": existing.get("agentCheckpoint") if existing else None,
        "liveReview": None,
        "agentHandoff": handoff,
        "projectNotes": existing.get("projectNotes", []) if existing else [],
        "feedbackHistory": existing.get("feedbackHistory", []) if existing else [],
        "bookRecord": existing.get("bookRecord") if existing else None,
        "pendingAgentHandoff": None,
        "pendingProjectName": None,
        "name": name, "storySource": source, "agentRules": project_rules, "projectStatus": project_status,
        "nightlyPublish": nightly_publish, "projectTasks": project_tasks,
        "referenceData": reference, "base": resources, "pending": None,
        "revision": uuid4().hex,
        "automaticSource": existing.get("automaticSource") if existing else None,
        "automaticEntries": existing.get("automaticEntries", []) if existing else [],
        "randomOptions": existing.get("randomOptions", []) if existing else [],
        "randomDraws": existing.get("randomDraws", []) if existing else [],
    }


def chapter_slot(item):
    # Normalize legacy volume names and zero-padded chapter numbers for comparison.
    volume = normalize("NFKC", item.get("volume", "")).strip()
    number = normalize("NFKC", item.get("chapter", "")).strip()
    return volume, number.lstrip("0") if re.fullmatch(r"[0-9]+", number) else ""


def next_chapter_slot(chapters):
    # Continue the last numbered volume and advance beyond every occupied number in it.
    last = next((entry for entry in reversed(chapters) if chapter_slot(entry)[1]), None)
    if last is None:
        return chapters[-1].get("volume", "").strip() if chapters else "第一卷", "1"
    volume, _ = chapter_slot(last)
    numbers = [number for group, number in map(chapter_slot, chapters) if group == volume and number]
    highest = max(numbers, key=lambda number: (len(number), number))
    return last.get("volume", "").strip(), str(int(highest) + 1)


def character_record_references(project, item_id, fields):
    # Match only the ID fields defined by the character record forms.
    records = project.get("referenceData", {}).get("characterRecords", {})
    return any(
        row.get(field) == item_id
        for person in records.values() if isinstance(person, dict)
        for key, field in fields
        for row in (person.get(key) if isinstance(person.get(key), list) else [])
        if isinstance(row, dict)
    )


def chapter_has_references(project, item_id):
    return character_record_references(project, item_id, tuple(
        (kind, "scene") for kind in ("participation", "visits", "sceneState")
    ))


def validate_resource_removal(project, resources, kind, item_id):
    # Validate links against the resulting batch, allowing related drafts to be cleaned up together.
    if kind == "prose" and chapter_has_references(project, item_id):
        raise ValueError("人物记录仍引用此章节，请先解除关联。")
    if kind == "story" and (
        any(item_id in (item.get("from"), item.get("to")) for item in resources["network"])
        or any(item.get("storyLine") == item_id for item in resources["prose"])
        or character_record_references(project, item_id, (("importance", "line"), ("sceneState", "line"), ("timeline", "node")))
    ):
        raise ValueError("故事线仍被网格、章节或人物记录引用，请先解除关联。")
    if kind in ("prose", "setting") and any(
        item.get(key) == item_id for item in resources.get("items", [])
        for key in (("acquiredChapter", "payoffChapter") if kind == "prose" else ("origin",))
    ):
        raise ValueError("物品记录仍引用这项资料，请先解除关联。")
    if kind == "characters":
        records = project.get("referenceData", {}).get("characterRecords", {}).get(item_id, {})
        if (isinstance(records, dict) and any(records.values())) or character_record_references(
            project, item_id, (("relations", "target"),)
        ):
            raise ValueError("该人物仍有档案关联记录或被其他人物引用，请先处理这些记录。")


def empty_chapter_duplicate(project, removed, keeper):
    # A numbered metadata-only draft can be cleaned up when the surviving chapter is unambiguous.
    return bool(
        keeper and chapter_slot(removed)[1] and chapter_slot(removed) == chapter_slot(keeper)
        and keeper.get("content", "").strip() and removed.get("completion") != "complete"
        and not removed.get("content", "").strip()
        and (not removed.get("storyLine") or removed.get("storyLine") == keeper.get("storyLine"))
        and not chapter_has_references(project, removed["id"])
    )


def alternate_draft_notes(chapter):
    # Preserve the discarded draft's metadata verbatim outside the surviving chapter's canon.
    parts = [
        f"{label}\n{chapter[key]}"
        for key, label in (("beat", "章节要点"), ("facts", "相关事实"),
                           ("previous", "上一章衔接"), ("alternateDraftNotes", "旧草稿备忘"))
        if chapter.get(key, "").strip()
    ]
    if not parts:
        return ""
    return "来源：《" + (chapter.get("name") or "未命名") + "》\n\n" + "\n\n".join(parts)


def chapter_removal_auto_eligible(project, pending, step):
    # Apply without a prompt only after verifying that the source notes survived.
    removed = step["fields"]
    original = next((item for item in project["base"]["prose"] if item["id"] == removed["id"]), None)
    keeper = next((item for item in pending["prose"] if item["id"] == step.get("keepId")), None)
    notes = alternate_draft_notes(removed)
    return bool(original == removed and empty_chapter_duplicate(project, removed, keeper)
                and (not notes or notes in keeper.get("alternateDraftNotes", "")))


def edit_project(body, project, *, allow_self_review=False):
    # Apply the batch atomically to a copy; a stale revision cannot overwrite edits.
    if body.get("revision") != project["revision"]:
        raise Conflict("项目版本已变化，请重新读取。")
    operations = body.get("operations")
    if not isinstance(operations, list) or not 1 <= len(operations) <= 100:
        raise ValueError("需要提供 1 到 100 条编辑操作。")
    current = project["pending"] or project["base"]
    resources = {kind: [dict(item) for item in items] for kind, items in current.items()}
    removals = []
    for operation in operations:
        if not isinstance(operation, dict):
            raise ValueError("操作格式无效。")
        kind, action = operation.get("kind"), operation.get("op")
        if not isinstance(kind, str) or kind not in FIELDS or kind == "plots" or action not in ("create", "update", "delete"):
            raise ValueError("未知资源或操作。")
        if action == "delete":
            item_id, reason = operation.get("id"), operation.get("reason")
            if not isinstance(item_id, str) or not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 300:
                raise ValueError("删除资料须提供条目 ID 和简短理由。")
            item = next((entry for entry in resources[kind] if entry["id"] == item_id), None)
            if item is None or not any(entry["id"] == item_id for entry in current[kind]):
                if any(entry["id"] == item_id for entry in project["base"][kind]) and not any(
                    entry["id"] == item_id for entry in current[kind]
                ):
                    raise ValueError("该条目已列入待审删除，无需重复提交。")
                raise ValueError("找不到可删除的原有条目。")
            keep_id = operation.get("keep_id")
            resources[kind].remove(item)
            removals.append((kind, item, keep_id))
            continue
        fields = operation.get("fields")
        if kind == "characters" and isinstance(fields, dict) and isinstance(fields.get("importance"), str):
            raw = normalize("NFKC", fields["importance"]).strip().casefold()
            labels = {label: value for value, label in CHARACTER_IMPORTANCE.items()}
            fields = {**fields, "importance": labels.get(raw, raw)}
        validate_fields(kind, fields)
        if kind == "prose" and "content" in fields:
            fields = {**fields, "content": normalize_chapter_breaks(fields["content"])}
        if kind == "prose" and "alternateDraftNotes" in fields:
            raise ValueError("重复草稿备忘由工作台归档，助手应修改正文、要点或相关事实等正式字段。")
        if kind == "story" and fields.get("completion") == "complete":
            raise ValueError("故事线完结状态由作者在故事线详情页标记。")
        previous_slot = None
        if kind == "synopsis" and resources[kind] and (
            action == "create" or operation.get("id") != resources[kind][0]["id"]
        ):
            raise ValueError("每个项目只维护一份主梗概，请更新该条目。")
        if action == "create":
            if not fields.get("name", "").strip():
                raise ValueError("新建资料需要名称。")
            item = {"id": str(uuid4()), **fields}
            resources[kind].append(item)
        else:
            item = next((entry for entry in resources[kind] if entry["id"] == operation.get("id")), None)
            if item is None:
                raise ValueError("要编辑的资料不存在。")
            if kind == "prose":
                previous_slot = chapter_slot(item)
            if kind == "synopsis" and "details" in fields:
                fields = {**fields, "details": {**item.get("details", {}), **fields["details"]}}
            if all(key in item and item[key] == value for key, value in fields.items()):
                if kind == "prose":
                    raise ValueError("章节没有实际修改。润色正文时，请在 fields.content 提交润色后的完整正文。")
                if kind == "synopsis":
                    raise ValueError("梗概没有实际修改，请用 update_synopsis 填写改写后的 summary、direction 或 setting。")
                if kind == "story":
                    raise ValueError("故事线没有实际修改，请用 update_story_line 填写需要改写的事件、冲突或走向。")
                raise ValueError("提交的字段没有实际修改，请填写修改后的值。")
            if kind == "prose" and (
                "content" in fields and fields["content"] != item.get("content", "")
            ):
                item.pop("chapterSummary", None)
                item.pop("continuity", None)
                if item.get("completion") in {"self_reviewed", "complete"}:
                    item["completion"] = "draft"
            item.update(fields)
        if kind == "items":
            for key, target_kind in (("origin", "setting"), ("acquiredChapter", "prose"), ("payoffChapter", "prose")):
                if fields.get(key) and not any(row["id"] == fields[key] for row in resources[target_kind]):
                    raise ValueError("物品关联的设定或章节不存在。")
        if kind == "network" and (action == "create" or {"from", "to"} & fields.keys()):
            line_ids = {line["id"] for line in resources["story"]}
            if item.get("from") not in line_ids or item.get("to") not in line_ids or item["from"] == item["to"]:
                raise ValueError("故事网格必须关联两条不同的故事线 ID。")
        if kind == "prose":
            slot = chapter_slot(item)
            if slot[1] and slot != previous_slot and any(
                entry["id"] != item["id"] and chapter_slot(entry) == slot for entry in resources["prose"]
            ):
                raise ValueError(f"{slot[0] or '未分卷'}的第 {slot[1]} 章已存在，请使用其他章号。")
            if "name" in fields:
                title = normalize("NFKC", fields["name"]).strip()
                key = chapter_title_key(title)
                if not key or CHAPTER_TITLE_PREFIX.match(title):
                    raise ValueError("章节标题只写章名，章号请单独填写。")
                if any(entry["id"] != item["id"] and chapter_title_key(entry.get("name", "")) == key
                       for entry in resources["prose"]):
                    raise ValueError("章节标题与本项目已有章节重复，请换一个章名。")
            if fields.get("completion") == "complete":
                raise ValueError("章节完成状态由作者在章节页确认。")
            if "continuity" in fields and not allow_self_review:
                raise ValueError("跨章细节随整章自审保存。")
            if fields.get("completion") == "self_reviewed" and (
                not allow_self_review or action != "update" or set(fields) != {"completion", "chapterSummary", "continuity"}
                or not 1 <= len(fields.get("chapterSummary", "").strip()) <= 1200
                or not item.get("content", "").strip()
            ):
                raise ValueError("请先核对非空正文，再通过 self_review_chapter 标记自审完成。")
            if fields.get("storyLine") and not any(line["id"] == fields["storyLine"] for line in resources["story"]):
                raise ValueError("关联故事线不存在。")
    for kind, item, keep_id in removals:
        keeper = next((entry for entry in resources[kind] if entry["id"] == keep_id), None)
        if keep_id is not None and keeper is None:
            raise ValueError("指定保留的条目必须是同类且在应用修改后仍然存在。")
        validate_resource_removal(project, resources, kind, item["id"])
        if kind == "prose" and empty_chapter_duplicate(project, item, keeper):
            notes = alternate_draft_notes(item)
            existing_notes = keeper.get("alternateDraftNotes", "")
            if notes and notes not in existing_notes:
                keeper["alternateDraftNotes"] = "\n\n".join(filter(None, (existing_notes, notes)))
    return {**project, "pending": resources, "revision": uuid4().hex}


def validate_random_set(body):
    # Use the same validation for stored options and requests that draw immediately.
    title, category, options = body.get("title"), body.get("category"), body.get("options")
    if any(not isinstance(value, str) or not 0 < len(value.strip()) <= 120 for value in (title, category)):
        raise ValueError("标题和分类不能为空且最多 120 字符。")
    if not isinstance(options, list) or not 2 <= len(options) <= 100:
        raise ValueError("需要 2 到 100 个候选项。")
    for option in options:
        if not isinstance(option, dict):
            raise ValueError("候选项须为对象。")
        label, weight = option.get("label"), option.get("weight")
        if not isinstance(label, str) or not 0 < len(label.strip()) <= 2000:
            raise ValueError("候选名称不能为空且最多 2000 字符。")
        if type(weight) not in (int, float) or not 0 <= weight <= float_info.max:
            raise ValueError("候选权重须为有限非负数。")
    if not any(option["weight"] > 0 for option in options):
        raise ValueError("至少一项权重须大于零。")
    return {"title": title.strip(), "category": category.strip(), "options": [
        {"label": option["label"].strip(), "weight": option["weight"]} for option in options
    ]}


def add_random_options(body, project):
    # Candidate sets are independent of the editable creative snapshot.
    record = {"id": uuid4().hex, **validate_random_set(body)}
    return {**project, "randomOptions": [*project.get("randomOptions", []), record]}, record


def add_random_draw(body, project, trigger):
    # Source is assigned by the endpoint. It is never accepted from submitted options.
    set_id = body.get("setId")
    if set_id is not None:
        candidate = next((item for item in project.get("randomOptions", []) if item["id"] == set_id), None)
        if candidate is None:
            raise ValueError("未找到候选方案。")
    else:
        candidate = validate_random_set(body)
    weights = [item["weight"] for item in candidate["options"]]
    remaining = [index for index, weight in enumerate(weights) if weight > 0]
    count = body.get("count", 1)
    if type(count) is not int or not 1 <= count <= len(remaining):
        raise ValueError("抽取数量须介于 1 和正权重选项数之间。")
    maximum = max(weights)
    scaled = [weight / maximum for weight in weights]
    total = sum(scaled)
    rng = secrets.SystemRandom()
    winners, draw_probabilities = [], []
    for _ in range(count):
        maximum = max(weights[index] for index in remaining)
        chances = [weights[index] / maximum for index in remaining]
        picked = rng.choices(range(len(remaining)), weights=chances, k=1)[0]
        draw_probabilities.append(chances[picked] / sum(chances))
        winners.append(remaining.pop(picked))
    history = project.get("randomDraws", [])
    run_id = body.get("runId") if trigger == "human" else None
    previous = None
    if run_id is not None:
        if not isinstance(run_id, str) or not 1 <= len(run_id) <= 80:
            raise ValueError("本轮抽取 ID 无效。")
        previous = next((record for record in history if record.get("runId") == run_id and record["trigger"] == "human"), None)
        if previous is not None and (previous["set"] != candidate or len(previous["winners"]) != count):
            raise ValueError("选项或数量已改变，请开始新一轮抽取。")
    record = {
        "id": previous["id"] if previous else uuid4().hex,
        "trigger": trigger, "time": datetime.now(timezone.utc).isoformat(),
        "set": candidate, "winner": winners[0], "winners": winners,
        "probabilities": [weight / total for weight in scaled], "drawProbabilities": draw_probabilities,
    }
    if run_id is not None:
        record["runId"] = run_id
    kept = [item for item in history if item is not previous]
    return {**project, "randomDraws": [*kept, record]}, record


def approve_turn_materials(current, pending, steps, revision):
    # Only merge validated non-chapter edits from the completed turn.
    changes = []
    for step in steps:
        kind = step.get("kind")
        if step["action"] != "draft" or step.get("status") != "pending":
            continue
        if (kind not in {"story", "synopsis", "characters", "setting", "network", "items"}
                or step.get("operation") not in {"create", "update"}):
            return False
        row = step["fields"]
        if row not in pending[kind] or row["id"] != step["target"]:
            return False
        before = next((item for item in current["base"][kind] if item["id"] == row["id"]), None)
        if (before is None) != (step["operation"] == "create"):
            return False
        changes.append({"kind": kind, "before": before, "after": row})
    if not changes or pending.keys() != current["base"].keys():
        return False
    # Require the entire remaining difference to match these steps, including linked rows.
    expected = {kind: {row["id"]: row for row in rows} for kind, rows in current["base"].items()}
    for change in changes:
        row = change["after"]
        expected[change["kind"]][row["id"]] = row
    if any(len(rows) != len(expected[kind]) or expected[kind] != {row["id"]: row for row in rows}
           for kind, rows in pending.items()):
        return False
    review = current.get("liveReview") or {}
    current["liveReview"] = {**review, "revision": revision,
                             "changes": [*review.get("changes", []), *changes]}
    current["base"] = pending
    for step in steps:
        if step.get("status") == "pending" and step["action"] in {"draft", "handoff"}:
            step["status"] = "applied"
    return True


class Conflict(ValueError):
    """The submitted snapshot is stale or has unapplied edits."""


class Handler(FrontendHandler):
    def authorized(self):
        # Local tools and the same-origin UI use the current process token.
        return secrets.compare_digest(self.headers.get("X-WAL-Session", "").encode(), SESSION.encode())

    def do_GET(self):
        # Static files are allowlisted; project data requires the session token.
        if not self.local_request():
            return self.reply(403, {"error": "仅允许本机访问。"})
        path = self.path.split("?", 1)[0]
        if not self.server.api_only and self.serve_asset(path):
            return
        if path == "/api/session":
            return self.reply(200, {"token": SESSION, "apiVersion": 1})
        if not self.authorized():
            return self.reply(403, {"error": "需要有效的本机会话令牌。"})
        try:
            if path == "/api/v1/workbench-settings":
                with LOCK:
                    return self.reply(200, read_workbench_settings())
            if path == "/api/v1/draft-schedules":
                project = parse_qs(urlsplit(self.path).query).get("project", [""])[0]
                return self.reply(200, {"items": self.server.schedules.list(project)})
            if path == "/api/v1/service-status":
                uptime = time.monotonic() - self.server.started_at
                with LOCK:
                    active_runs = len(AGENT_RUNS)
                return self.reply(200, {
                    "pid": os.getpid(), "port": self.server.server_port, "uptime": uptime,
                    "workingSet": service_memory(), "activeRuns": active_runs,
                    "cpuAverage": 100 * (time.process_time() - self.server.started_cpu) / max(uptime, 0.001),
                })
            if path == "/api/v1/agent-rules":
                return self.reply(200, read_agent_rules())
            if path == "/api/v1/writing-skills":
                return self.reply(200, writing_skill_settings())
            if path.startswith("/api/v1/writing-skills/"):
                identifier = path.removeprefix("/api/v1/writing-skills/")
                for skill in WRITING_SKILLS.available():
                    if skill.identifier == identifier:
                        directory, files = writing_skill_files(skill)
                        requested = parse_qs(urlsplit(self.path).query).get("file", [None])[0]
                        name = requested or "SKILL.md"
                        document = files.get(name)
                        if document is None:
                            return self.reply(404, {"error": "找不到可预览的技能文件。"})
                        with document.open("rb") as stream:
                            data = stream.read(2_097_153)
                        if len(data) > 2_097_152:
                            return self.reply(413, {"error": "文件超过 2 MiB，无法在线预览。"})
                        result = {"path": name}
                        if document.suffix.lower() == ".png":
                            result["image"] = b64encode(data).decode("ascii")
                        else:
                            result["content"] = data.decode("utf-8-sig")
                        if requested is None:
                            result.update({"directory": str(directory), "files": list(files)})
                        return self.reply(200, result)
                return self.reply(404, {"error": "找不到已安装的写作技能。"})
            with LOCK:
                projects = read_store()
            if path == "/api/v1/projects":
                return self.reply(200, {"projects": [{"id": key, "name": item["name"]} for key, item in projects.items()]})
            if path == "/api/v1/schema":
                return self.reply(200, {"fields": {kind: fields.split() for kind, fields in FIELDS.items()}, "readOnly": ["plots"]})
            prefix = "/api/v1/projects/"
            if path.startswith(prefix) and path.endswith("/fanqie-chapters"):
                project = projects.get(path.removeprefix(prefix).removesuffix("/fanqie-chapters"))
                if project is None:
                    return self.reply(404, {"error": "找不到项目。"})
                title = (project.get("bookRecord") or {}).get("title")
                return self.reply(200, find_chapter_management(
                    STORE.with_name("fanqie-browser"), title, project["base"]["prose"]
                ))
            if path.startswith(prefix) and path.endswith("/agent-progress"):
                project_id = path.removeprefix(prefix).removesuffix("/agent-progress")
                with LOCK:
                    live = AGENT_PROGRESS.get(project_id)
                    progress = {"runId": live["runId"], "pauseRequested": live["pause"].is_set(),
                                "liveReview": live.get("liveReview"),
                                "phase": live["phase"], "steps": list(live["steps"]),
                                "draftVersion": live.get("draftVersion", 0)} if live else None
                return self.reply(200, {"progress": progress})
            if path.startswith(prefix) and path.endswith("/random-draws"):
                project = projects.get(path.removeprefix(prefix).removesuffix("/random-draws"))
                if project is not None:
                    return self.reply(200, {"records": project.get("randomDraws", [])})
            project = projects.get(path.removeprefix(prefix)) if path.startswith(prefix) else None
            if project is not None:
                view = {key: value for key, value in project.items()
                        if key not in {"randomDraws", "automaticSource", "automaticEntries", "agentCheckpoint"}}
                project_key = path.removeprefix(prefix)
                if re.fullmatch(r"[a-zA-Z0-9-]+", project_key):
                    plan_file = STORE.parent / "nightly-workbench" / f"{project_key}.json"
                    if plan_file.is_file():
                        view["nightlyPlan"] = json.loads(plan_file.read_text(encoding="utf-8"))
                checkpoint = project.get("agentCheckpoint")
                if checkpoint:
                    view["agentCheckpoint"] = {
                        "runId": checkpoint["runId"], "savedAt": checkpoint["savedAt"],
                        "steps": checkpoint["steps"], "canRestore": checkpoint["baseRevision"] == project["revision"]
                        and project["pending"] is None,
                    }
                view["automaticSourceHandled"] = project.get("automaticSource") == source_revision(project["storySource"])
                with LOCK:
                    view["agentRunning"] = path.removeprefix(prefix) in AGENT_RUNS
                    live = AGENT_PROGRESS.get(path.removeprefix(prefix))
                    if live:
                        view["agentProgress"] = {"runId": live["runId"], "pauseRequested": live["pause"].is_set(),
                                                 "phase": live["phase"], "steps": list(live["steps"])}
                return self.reply(200, view)
            return self.reply(404, {"error": "接口或项目不存在。"})
        except (ValueError, OSError):
            return self.reply(500, {"error": "无法读取本地创作 API 数据。"})

    def schedule_action(self):
        # Accept schedule changes only from the workbench.
        if not self.headers.get("Origin"):
            return self.reply(403, {"error": "请从工作台设置任务。"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if self.headers.get_content_type() != "application/json" or not 0 < length <= 32_000:
                raise ValueError("任务请求无效。")
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict) or not isinstance(body.get("project"), str):
                raise ValueError("请选择项目。")
            project = body["project"]
            if body.get("action") != "stop":
                with LOCK:
                    snapshot = read_store().get(project)
                    if snapshot is None:
                        raise ValueError("请先同步当前项目。")
                    if snapshot.get("projectStatus", "active") != "active":
                        raise ValueError("项目已锁定或完结，请先恢复项目再安排任务。")
            if body.get("action") in ("stop", "resume"):
                self.server.schedules.change(project, body)
            else:
                keys = ("base", "model", "context", "output", "timeout", "tokenField",
                        "temperature", "thinking", "jsonMode", "keyEnv")
                profile = normalize_profile({key: body.get("profile", {}).get(key) for key in keys}
                                            if isinstance(body.get("profile"), dict) else None)
                self.server.schedules.change(project, body, profile)
            return self.reply(200, {"items": self.server.schedules.list(project)})
        except (ValueError, TypeError, UnicodeError) as error:
            return self.reply(400, {"error": str(error)})

    def fanqie_login_action(self):
        # Accept same-origin credentials and keep the encrypted copy outside project data.
        if not self.headers.get("Origin"):
            return self.reply(403, {"error": "请在叙间中连接番茄。"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if self.headers.get_content_type() != "application/json" or not 0 < length <= 4096:
                raise ValueError
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise ValueError
            profile = STORE.with_name("fanqie-browser")
            encrypted = STORE.with_name("fanqie-login.cred")
            if body.get("action") in ("verify-open", "verify-frame", "verify-input", "verify-finish", "verify-close", "verify-open-book"):
                if body["action"] == "verify-open-book":
                    body = {**body, "book": validate_book(body.get("book"))}
                return self.reply(*request_verification(profile, body))
            if body.get("action") == "status":
                return self.reply(200, {**fanqie_session(profile), "saved": encrypted.is_file()})
            if body.get("action") == "use-saved":
                if not encrypted.is_file():
                    return self.reply(404, {"error": "还没有保存成功的番茄账号。"})
                credentials = saved_fanqie_credentials(encrypted)
                result = fanqie_session(profile, credentials["account"], credentials["password"])
                return self.reply(200, {**result, "saved": True})
            account, password = body.get("account"), body.get("password")
            if (body.get("action") != "login" or body.get("consent") is not True
                    or not isinstance(account, str) or not 0 < len(account.strip()) <= 256
                    or not isinstance(password, str) or not 0 < len(password) <= 512):
                raise ValueError
            result = fanqie_session(profile, account.strip(), password)
            if result["state"] == "signed_in" and result.get("usedCredentials"):
                try:
                    saved_fanqie_credentials(encrypted, {"account": account.strip(), "password": password})
                except (OSError, subprocess.SubprocessError):
                    result["message"] = "已登录，但服务器未能保存加密凭据。"
                else:
                    result["message"] = "已登录，账号密码已加密保存。"
            elif result["state"] == "signed_in":
                result["message"] = "当前会话已登录，未重新验证本次填写的密码。"
            result.pop("usedCredentials", None)
            return self.reply(200, {**result, "saved": encrypted.is_file()})
        except (ValueError, TypeError):
            return self.reply(400, {"error": "请输入账号、密码并确认番茄的协议与隐私政策。"})
        except (OSError, subprocess.SubprocessError, KeyError):
            return self.reply(500, {"error": "服务器无法读取已保存的番茄凭据。"})

    def do_POST(self):
        # Validate every write before atomically updating local storage.
        if not self.local_request() or not self.authorized():
            return self.reply(403, {"error": "需要有效的本机会话令牌。"})
        if self.path in {"/api/v1/service-restart", "/api/v1/service-stop"}:
            return self.change_service_state()
        if self.server.service_action:
            return self.reply(503, {"error": "服务正在关闭或重启。"})
        if self.path == "/api/v1/fanqie-login":
            return self.fanqie_login_action()
        if self.path == "/api/v1/draft-schedules":
            return self.schedule_action()
        if self.path == "/api/v1/agent-rules":
            return self.save_agent_rules()
        if self.path == "/api/v1/workbench-settings":
            if not self.headers.get("Origin"):
                return self.reply(403, {"error": "请通过工作台保存设置。"})
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 4096:
                    raise ValueError("设置请求过大或为空。")
                changes = json.loads(self.rfile.read(length))
                if not isinstance(changes, dict) or not changes or changes.keys() - {"profile", "maxRequests", "autoAccept"}:
                    raise ValueError("设置字段无效。")
                if "profile" in changes:
                    profile = normalize_profile(changes["profile"])
                    if profile["keyEnv"] and not re.fullmatch(r"[A-Z][A-Z0-9_]*_API_KEY", profile["keyEnv"]):
                        raise ValueError("请填写密钥变量名。")
                    keys = read_workbench_settings()["profile"].keys()
                    changes["profile"] = {key: profile[key] for key in keys}
                if "maxRequests" in changes and (type(changes["maxRequests"]) is not int
                                                  or not 2 <= changes["maxRequests"] <= 1024):
                    raise ValueError("每步请求上限须为 2 到 1024。")
                if "autoAccept" in changes and type(changes["autoAccept"]) is not bool:
                    raise ValueError("自动审核状态无效。")
                with LOCK:
                    settings = {**read_workbench_settings(), **changes}
                    WORKBENCH_SETTINGS.parent.mkdir(parents=True, exist_ok=True)
                    temp = WORKBENCH_SETTINGS.with_suffix(".tmp")
                    temp.write_text(json.dumps(settings, ensure_ascii=False), encoding="utf-8")
                    temp.replace(WORKBENCH_SETTINGS)
                return self.reply(200, settings)
            except (TypeError, ValueError) as error:
                return self.reply(400, {"error": str(error)})
        if self.path == "/api/v1/writing-skills":
            return self.reply(403, {"error": "外部写作技能已关闭，仅供查阅。"})
        if self.path in {"/api/v1/models/check", "/api/v1/models/candidates"}:
            return self.model_action()
        parts = self.path.strip("/").split("/")
        if len(parts) != 5 or parts[:3] != ["api", "v1", "projects"] or parts[4] not in {"publish", "edits", "random-options", "random-draws", "manual-draws", "remove-draws", "remove", "agent", "remove-note", "save-notes", "restore-checkpoint", "book-draft", "book-record", "prepare-book", "prepare-fanqie-chapter", "agent-pause"}:
            return self.reply(404, {"error": "接口不存在。"})
        project_id, action = parts[3:]
        if not project_id or len(project_id) > 128:
            return self.reply(400, {"error": "项目 ID 无效。"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if self.headers.get_content_type() != "application/json" or not 0 < length <= 4_000_000:
                raise ValueError("需要有效的 JSON 请求。")
            self.connection.settimeout(15)
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise ValueError("请求须为 JSON 对象。")
            if action == "agent":
                return self.agent_action(project_id, body)
            if action == "prepare-fanqie-chapter":
                if not self.headers.get("Origin"):
                    return self.reply(403, {"error": "请在工作台准备番茄章节。"})
                expected_chapter = body.get("chapter")
                if expected_chapter is not None and (type(expected_chapter) is not int or expected_chapter < 1):
                    raise ValueError("指定章号须为正整数。")
                with LOCK:
                    project = read_store().get(project_id)
                    if project is None or project["revision"] != body.get("revision"):
                        raise Conflict("项目章节已有更新，请刷新后再试。")
                    title = (project.get("bookRecord") or {}).get("title")
                    if not title or title == "暂无命名":
                        raise ValueError("请先保存项目的番茄书名。")
                    chapters = project["base"]["prose"]
                status, receipt = request_verification(STORE.with_name("fanqie-browser"), {
                    "action": "submit-chapter", "title": title, "chapters": chapters, "expectedChapter": expected_chapter,
                })
                if status == 200:
                    chapter = receipt["chapter"]
                    with LOCK:
                        projects = read_store()
                        current = projects.get(project_id)
                        if current is not None:
                            steps = current.get("agentSteps", [])
                            target = f"fanqie:{title}:{chapter['chapter']}"
                            if not any(step.get("target") == target for step in steps):
                                steps.append({"id": uuid4().hex, "action": "reply", "kind": "other",
                                              "target": target, "title": "番茄提交回执",
                                              "detail": f"第 {chapter['chapter']} 章《{chapter['title']}》，平台状态：{chapter['status']}。"})
                                current["agentSteps"] = steps[-100:]
                                write_store(projects)
                return self.reply(status, receipt)
            if action == "agent-pause":
                if not self.headers.get("Origin"):
                    return self.reply(403, {"error": "请在工作台暂停创作。"})
                with LOCK:
                    live = AGENT_PROGRESS.get(project_id)
                    if not live or live["runId"] != body.get("runId") or live.get("committed"):
                        raise Conflict("本轮已经结束，请刷新运行状态。")
                    live["pause"].set()
                    live["phase"] = "已请求暂停，正在等待当前模型请求返回。"
                return self.reply(202, {"pauseRequested": True})

            if action in ("book-draft", "book-record", "prepare-book") and self.headers.get("Origin") is None:
                return self.reply(403, {"error": "请在叙间中编辑书籍资料。"})
            if action in ("book-draft", "prepare-book"):
                with LOCK:
                    snapshot = read_store().get(project_id)
                if snapshot is None:
                    return self.reply(404, {"error": "请先同步项目。"})
                current = body.get("current")
                current = {key: value[:500] for key, value in current.items()
                           if key in {"title", "lead", "secondLead", "introduction", "mode", "audience", "category", "tags"} and isinstance(value, str)
                           } if isinstance(current, dict) else {}
                if current.get("title", "").strip() == "暂无命名":
                    current.pop("title")
                try:
                    book = validate_book(current) if action == "prepare-book" else None
                except ValueError:
                    book = None
                if book is None:
                    book = draft_book(snapshot, normalize_profile(body.get("profile")),
                                                   ROOT.parent / ".env", current, read_agent_rules()["content"])
                with LOCK:
                    projects = read_store()
                    latest = projects.get(project_id)
                    if latest is None or latest["revision"] != snapshot["revision"] or (
                        action == "prepare-book" and latest.get("bookRecord") != body.get("base")
                    ):
                        raise Conflict("项目或书籍资料已有更新，请先核对。")
                    if action == "prepare-book":
                        projects[project_id] = {**latest, "bookRecord": book}
                        write_store(projects)
                return self.reply(200, {"bookRecord": book})
            with LOCK:
                projects = read_store()
                existing = projects.get(project_id)
                if action in {"publish", "remove", "manual-draws", "remove-draws", "remove-note", "save-notes", "restore-checkpoint"} and self.headers.get("Origin") is None:
                    return self.reply(403, {"error": "请通过本机工作台同步项目。"})
                if action == "remove":
                    if projects.pop(project_id, None) is not None:
                        write_store(projects)
                    return self.reply(200, {"removed": True})
                if action == "publish":
                    project = publish_project(body, existing)
                elif existing is None:
                    return self.reply(404, {"error": "请先在本机工作台打开项目，等待自动同步。"})
                elif action == "book-record":
                    book = validate_book(body.get("bookRecord"))
                    if body.get("base") != existing.get("bookRecord"):
                        raise Conflict("书籍资料已在别处修改，请重新读取。")
                    project = {**existing, "bookRecord": book}
                elif action == "restore-checkpoint":
                    checkpoint = existing.get("agentCheckpoint")
                    if (project_id in AGENT_RUNS or not checkpoint or checkpoint["runId"] != body.get("runId")
                            or checkpoint["baseRevision"] != existing["revision"] or existing["pending"] is not None):
                        raise Conflict("暂存草稿已变化，或项目有其他待审修改。可以查看并复制暂存正文。")
                    steps = [{**step, "runId": checkpoint["runId"]} for step in checkpoint["steps"]]
                    project = {**existing, "pending": checkpoint["pending"], "revision": uuid4().hex,
                               "agentSteps": [*existing.get("agentSteps", []), *steps][-100:],
                               "agentCheckpoint": None, "pendingAgentHandoff": None}
                elif action == "save-notes":
                    previous = existing.get("projectNotes", [])
                    if "chapterId" in body:
                        chapter = next((row for row in existing["base"]["prose"]
                                        if row["id"] == body["chapterId"]), None)
                        feedback = body.get("text")
                        if chapter is None or not isinstance(feedback, str) or not 1 <= len(feedback.strip()) <= 240:
                            raise ValueError("请选择已同步的章节，并填写 1 至 240 字的建议。")
                        label = ("第" + chapter.get("chapter", "") + "章 " + chapter.get("name", ""))[:42]
                        note = f"续写评价（{label}）：" + " ".join(feedback.split())
                        key = feedback_key(note)
                        repeated = any(feedback_key(entry["text"]) == key
                                       for entry in [*previous, *existing.get("feedbackHistory", [])])
                        if not repeated:
                            if len(previous) >= 8:
                                raise ValueError("助手备忘已满，请在助手备忘中整理后重试。")
                            previous = [*previous, {"id": uuid4().hex, "text": note}]
                            projects[project_id] = {**existing, "projectNotes": previous}
                            write_store(projects)
                        return self.reply(200, {"projectNotes": previous, "duplicate": repeated})
                    if body.get("baseIds") != [item["id"] for item in previous]:
                        raise Conflict("助手备忘已有更新，当前编辑已保留。")
                    text = body.get("text")
                    if not isinstance(text, str) or len(text) > 3000:
                        raise ValueError("备忘须为文本，总长最多 3000 字符。")
                    lines = list(dict.fromkeys(line.strip() for line in text.splitlines() if line.strip()))
                    if len(lines) > 8 or any(len(line) > 300 for line in lines):
                        raise ValueError("最多保存 8 条备忘，每条最多 300 字符。")
                    existing_ids = {item["text"]: item["id"] for item in previous}
                    notes = [{"id": existing_ids.get(line) or uuid4().hex, "text": line} for line in lines]
                    projects[project_id] = {**existing, "projectNotes": notes}
                    write_store(projects)
                    return self.reply(200, {"projectNotes": notes})
                elif action == "remove-note":
                    identifier = body.get("id")
                    if not isinstance(identifier, str) or not identifier:
                        raise ValueError("请指定备忘。")
                    notes = [item for item in existing.get("projectNotes", []) if item["id"] != identifier]
                    projects[project_id] = {**existing, "projectNotes": notes}
                    write_store(projects)
                    return self.reply(200, {"projectNotes": notes})
                elif action == "remove-draws":
                    ids = body.get("ids")
                    if not isinstance(ids, list) or not ids or any(not isinstance(item, str) or not item for item in ids):
                        raise ValueError("需要提供要删除的抽取记录 ID。")
                    selected = set(ids)
                    records = existing.get("randomDraws", [])
                    kept = [record for record in records if record["id"] not in selected]
                    projects[project_id] = {**existing, "randomDraws": kept}
                    write_store(projects)
                    return self.reply(200, {"removed": len(records) - len(kept)})
                elif action == "random-options":
                    project, record = add_random_options(body, existing)
                elif action in {"random-draws", "manual-draws"}:
                    trigger = "human" if action == "manual-draws" else "ai"
                    project, record = add_random_draw(body, existing, trigger)
                else:
                    project = edit_project(body, existing)
                projects[project_id] = project
                write_store(projects)
            return self.reply(201, record) if action in {"random-options", "random-draws", "manual-draws"} else self.reply(200, project)
        except ModelError as error:
            return self.reply(502, {"error": str(error)})
        except Conflict as error:
            return self.reply(409, {"error": str(error)})
        except ModelError as error:
            return self.reply(502, {"error": str(error)})
        except ValueError as error:
            return self.reply(400, {"error": str(error)})
        except OSError:
            return self.reply(500, {"error": "无法更新本地创作 API 数据。"})

    def agent_action(self, project_id, body):
        # Send the shared creative runner's result over HTTP.
        return self.reply(*self.run_agent(self.server, project_id, body,
                                          interactive=self.headers.get("Origin") is not None))

    @staticmethod
    def run_agent(server, project_id, body, scheduled=False, interactive=False):
        # Release the store lock during model calls and check the revision before saving.
        automatic = body.get("automatic", False)
        next_step = body.get("nextStep", False)
        if type(automatic) is not bool or type(next_step) is not bool:
            raise ValueError("创作模式无效。")
        task = body.get("task")
        max_requests = body.get("maxRequests", 16)
        if type(max_requests) is not int or not 2 <= max_requests <= 1024:
            raise ValueError("每步模型请求上限须为 2 到 1024 次。")
        turn_id = body.get("clientTurnId")
        if turn_id is not None and (not isinstance(turn_id, str) or not re.fullmatch(r"[a-f0-9]{32}", turn_id)):
            raise ValueError("创作对话标识无效。")
        if not automatic and (not isinstance(task, str) or not task.strip() or len(task) > 4000):
            raise ValueError("请填写创作任务，最多 4000 字符。")
        recent = body.get("recentConversation")
        if interactive and turn_id and not automatic and isinstance(recent, list):
            history = [
                {"role": entry["role"], "content": entry["content"][:600]}
                for entry in recent[-4:]
                if isinstance(entry, dict) and entry.get("role") in ("user", "assistant")
                and isinstance(entry.get("content"), str)
            ]
            if history:
                task = ("以下历史消息仅用于理解指代，助手的旧回复不能作为平台状态依据。\n"
                        + json.dumps(history, ensure_ascii=False) + "\n本轮作者要求：\n" + task)
        step_id = body.get("stepId")
        if step_id is not None and (automatic or not isinstance(step_id, str) or len(step_id) > 64):
            raise ValueError("创作步骤无效。")
        profile = normalize_profile(body.get("profile"))
        with LOCK:
            snapshot = read_store().get(project_id)
            if snapshot is None:
                return (404, {"error": "请先同步当前项目。"})
            if scheduled and snapshot.get("projectStatus", "active") != "active":
                raise Conflict("项目已锁定或完结，本轮未执行。项目恢复后可继续任务。")
            if snapshot["revision"] != body.get("revision") or ((automatic or scheduled) and snapshot["pending"] is not None):
                raise Conflict("项目版本已变化或已有待审修改，请先处理。")
            saved_rules = snapshot.get("agentRules", "")
            requested_rules = body.get("projectRules", saved_rules)
            if not isinstance(requested_rules, str):
                raise ValueError("项目约束须为文本。")
            project_rules = saved_rules or requested_rules
            if requested_rules.strip() and saved_rules.strip() and requested_rules.strip() != saved_rules.strip():
                project_rules = saved_rules + "\n\n本轮补充要求：\n" + requested_rules
            revision = source_revision(snapshot["storySource"])
            if automatic:
                if not snapshot["storySource"].strip():
                    raise ValueError("请先填写项目来源。")
                if snapshot.get("automaticSource") == revision and not next_step:
                    return (200, {"pending": False, "skipped": True})
            if server.service_action:
                raise Conflict("服务正在关闭或重启。")
            if project_id in AGENT_RUNS:
                if automatic:
                    return (202, {"pending": False, "running": True})
                raise Conflict("这个项目正在生成，请稍后再发送。")
            if turn_id and any(step.get("runId") == turn_id for step in snapshot.get("agentSteps", [])):
                raise Conflict("这条消息已经处理，请查看执行记录。")
            AGENT_RUNS.add(project_id)
            live = {"runId": turn_id or uuid4().hex, "phase": "正在准备本轮资料", "steps": [],
                    "pause": threading.Event()}
            AGENT_PROGRESS[project_id] = live
        try:
            target_step = next((step for step in snapshot.get("agentSteps", []) if step["id"] == step_id), None)
            if step_id and target_step is None:
                raise ValueError("找不到选中的创作步骤。")
            next_kind = None
            def editor(change, project):
                # Only the internal self-review tool can submit a review marker.
                return edit_project(change, project, allow_self_review=change.get("selfReview") is True)
            if target_step:
                target = {key: target_step[key] for key in ("action", "kind", "target", "title", "status") if key in target_step}
                task = "作者对选中步骤的意见：" + task + "\n所指条目：" + json.dumps(target, ensure_ascii=False)
                if target.get("kind") == "prose" and target.get("target"):
                    chapters = (snapshot["pending"] or snapshot["base"])["prose"]
                    chapter = next((item for item in chapters if item["id"] == target["target"]), None)
                    if chapter is not None:
                        if chapter.get("content", "").strip():
                            task += "\n需要核对或修改原文时，用 read_text 按上述章节 ID 读取 content。"
                        else:
                            task += "\n所附章节目前没有正文，facts 等字段仅是章前资料。"
                if target_step["action"] == "draft" and target_step.get("status") != "discarded":
                    def editor(change, project):
                        # A revision of an existing step may only update that step's entry.
                        operations = change.get("operations")
                        if not isinstance(operations, list) or len(operations) != 1 or not isinstance(operations[0], dict):
                            raise ValueError("请只修改选中的条目。")
                        operation = operations[0]
                        if operation.get("op") not in ("update", "delete") or (operation.get("kind"), operation.get("id")) != (
                            target_step["kind"], target_step["target"]
                        ):
                            raise ValueError("只能修改或删除当前评论所指的条目。")
                        return edit_project(change, project, allow_self_review=change.get("selfReview") is True)
            if automatic:
                base = snapshot["base"]
                support_kind = None
                if not base["synopsis"] or not base["synopsis"][0].get("summary", "").strip():
                    next_kind = "synopsis"
                elif not base["story"]:
                    next_kind = "story"
                else:
                    # A written chapter may request one intervening support task before prose resumes.
                    previous = snapshot.get("agentHandoff") or {}
                    suggested = previous.get("kind") if previous.get("sourceRevision") == revision else None
                    from_chapter = previous.get("fromChapter")
                    just_wrote_chapter = any(
                        chapter["id"] == from_chapter and chapter.get("content", "").strip()
                        for chapter in base["prose"]
                    )
                    support_task = suggested in {"story", "setting", "characters", "network", "items"}
                    if suggested == "network" and len(base["story"]) < 2:
                        support_task = False
                    if just_wrote_chapter and support_task:
                        support_kind = suggested
                    next_kind = support_kind or "prose"
                task = (
                    "这是自动创作的「下一步」。本步只处理 " + next_kind
                    + "。先核对已有条目，不重复创建。本轮只提交一项草案。"
                )
                if next_kind == "synopsis" and base["synopsis"]:
                    task += " 已有主梗概，请用 update 补充，ID 为 " + base["synopsis"][0]["id"] + "。"
                elif support_kind:
                    task += (f" 先核对上一章（ID：{from_chapter}）的已落地事实。"
                             "本轮只补交接明确指出、会影响下一章的资料。已有条目用 update，缺档才用 create。"
                             "补齐这一项后，交接回章节。")
                elif next_kind == "story":
                    task += " 用 create_story_line 写入名称和关键事件，未定的走向可以留空。收到草案 ID 后如需修改，用 update_story_line 更新同一条，再调用 finish_turn。"
                else:
                    task += " 用 propose_edits 提交 create 操作。"
                chapter_numbering = None
                if next_kind == "prose":
                    volume, chapter = next_chapter_slot(base["prose"])
                    chapter_numbering = {"volume": volume, "chapter": chapter}
                    task += f" 本步由工作台分配：{volume or '未分卷'}，第 {chapter} 章。"
                    task += "本轮只写这一章。把后续会用到的已落地事实写入 facts。"
                def editor(change, project):
                    # The next action only writes to the planned archive category.
                    operations = change.get("operations")
                    if project["pending"] is not None:
                        if next_kind == "prose" and (change.get("appendSection") is True or change.get("selfReview") is True) and len(operations) == 1:
                            chapter_ids = {item["id"] for item in base["prose"]}
                            target = operations[0]["id"]
                            if target not in chapter_ids:
                                return edit_project(change, project, allow_self_review=change.get("selfReview") is True)
                        if next_kind == "story" and isinstance(operations, list) and len(operations) == 1:
                            operation = operations[0]
                            if isinstance(operation, dict) and operation.get("op") == "update" and operation.get("kind") == "story":
                                existing_ids = {item["id"] for item in base["story"]}
                                item = next((row for row in project["pending"]["story"] if row["id"] == operation.get("id")), None)
                                fields = operation.get("fields")
                                if item and item["id"] not in existing_ids and isinstance(fields, dict):
                                    if fields.get("name", item["name"]) != item["name"]:
                                        raise ValueError("本轮新故事线已有名称，只能修改其余字段。")
                                    updated = edit_project(change, project)
                                    edited = next(row for row in updated["pending"]["story"] if row["id"] == item["id"])
                                    if not edited.get("event", "").strip():
                                        raise ValueError("故事线仍需保留关键事件。")
                                    return updated
                        raise ValueError("本轮已有一条暂存草案，只能补充当前暂存条目。")
                    if not isinstance(operations, list) or any(
                        not isinstance(operation, dict) or operation.get("kind") != next_kind
                        for operation in operations
                    ):
                        raise ValueError("本步只处理指定分类。")
                    if chapter_numbering and len(operations) == 1 and isinstance(operations[0].get("fields"), dict):
                        operation = operations[0]
                        change = {**change, "operations": [
                            {**operation, "fields": {**operation["fields"], **chapter_numbering}}
                        ]}
                    return prepare_automatic_edit(change, project, support_kind)
            def report_progress(phase=None, step=None):
                # Keep running activity separate from committed records.
                with LOCK:
                    if phase is not None and not live["pause"].is_set():
                        live["phase"] = phase
                    if step is not None:
                        live["steps"].append({**step, "runId": live["runId"]})

            approved = {}
            current_revision = snapshot["revision"]
            immediate_review = (body.get("autoApplySubmissions") is True and interactive
                                and snapshot["pending"] is None and snapshot.get("projectStatus", "active") == "active")
            auto_revisions = body.get("autoApplyParagraphs", read_workbench_settings()["autoAccept"]) is True
            revised_ids = set()

            def approve_revisions(current, staged, steps):
                # Commit reviewed paragraph edits together with the final turn under the project lock.
                nonlocal current_revision
                if not revised_ids or current.get("projectStatus", "active") != "active":
                    return
                chapters = current["base"]["prose"]
                changes = []
                for step in steps:
                    if (step["action"] != "draft" or step["kind"] != "prose" or step.get("operation") != "update"
                            or step.get("status") != "pending" or step["target"] not in revised_ids):
                        continue
                    row = step["fields"]
                    before = next((item for item in chapters if item["id"] == row["id"]), None)
                    if (not before or not before.get("content", "").strip() or row not in staged["pending"]["prose"]
                            or row["content"] == before["content"] or not row["content"].strip()
                            or row.get("completion") not in {"self_reviewed", "complete"}
                            or not row.get("chapterSummary", "").strip()
                            or any(before.get(k) != row.get(k) for k in ("name", "storyLine"))
                            or chapter_slot(before) != chapter_slot(row)):
                        continue
                    changes.append({"kind": "prose", "before": before, "after": row})
                    approved[step["id"]] = row
                    archive_feedback(current, {**step, "runId": live["runId"], "status": "applied"})
                if changes:
                    replacements = {change["after"]["id"]: change["after"] for change in changes}
                    current["base"] = {**current["base"], "prose": [replacements.get(c["id"], c) for c in chapters]}
                    current_revision = staged["revision"]
                    review = current.get("liveReview") or {}
                    current["liveReview"] = {**review, "revision": current_revision,
                                             "changes": [*review.get("changes", []), *changes]}

            def submit_draft(staged, draft):
                # Commit only the nominated row and keep unrelated drafts staged.
                nonlocal current_revision
                kind, row = draft["kind"], draft["fields"]
                if kind == "prose" and (not row.get("content", "").strip()
                                       or row.get("completion") not in {"self_reviewed", "complete"}
                                       or not row.get("chapterSummary", "").strip()):
                    raise ValueError("请自审完整正文并保存整章总结，再提交。")
                with LOCK:
                    projects = read_store()
                    current = projects.get(project_id)
                    if (current is None or current["revision"] != current_revision
                            or current.get("projectStatus", "active") != "active" or live["pause"].is_set()):
                        raise ValueError("项目状态或版本已变化，草案保留待审。")
                    base = current["base"]
                    references = {
                        "prose": {"storyLine": "story"},
                        "network": {"from": "story", "to": "story"},
                        "items": {"origin": "setting", "acquiredChapter": "prose", "payoffChapter": "prose"},
                    }
                    for field, category in references.get(kind, {}).items():
                        if row.get(field) and not any(item["id"] == row[field] for item in base[category]):
                            raise ValueError("请先提交此条资料依赖的条目。")
                    before = next((item for item in base[kind] if item["id"] == row["id"]), None)
                    if kind == "prose" and any(item["id"] != row["id"] and (
                        (chapter_slot(row)[1] and chapter_slot(item) == chapter_slot(row))
                        or chapter_title_key(item["name"]) == chapter_title_key(row["name"])
                    ) for item in base[kind]):
                        raise ValueError("目前归档的章节已有相同章号或章名。")
                    rows = [row if item["id"] == row["id"] else item for item in base[kind]]
                    if before is None:
                        rows.append(row)
                    live_review = current.get("liveReview") or {}
                    revision = uuid4().hex
                    review = {**live_review, "revision": revision, "changes": [
                        *live_review.get("changes", []), {"kind": kind, "before": before, "after": row},
                    ]}
                    applied = {**draft, "runId": live["runId"], "status": "applied"}
                    if kind == "prose":
                        archive_feedback(current, applied)
                    current.update(base={**base, kind: rows}, revision=revision, liveReview=review,
                                   agentSteps=[*current.get("agentSteps", []), applied][-100:])
                    checkpoint = current.get("agentCheckpoint")
                    if checkpoint and checkpoint.get("runId") == live["runId"]:
                        current["agentCheckpoint"] = {**checkpoint, "baseRevision": revision,
                                                       "pending": staged["pending"],
                                                       "steps": [applied if step["id"] == draft["id"] else step
                                                                 for step in checkpoint["steps"]]}
                    write_store(projects)
                    current_revision = revision
                    approved[draft["id"]] = row
                    live["liveReview"] = review
                    live["steps"] = [applied if step["id"] == draft["id"] else step for step in live["steps"]]
                    if not any(step["id"] == draft["id"] for step in live["steps"]):
                        live["steps"].append(applied)

            def save_checkpoint(staged, drafts, paragraph_target=None):
                nonlocal current_revision
                # Publish editable prose only after the tool has validated and staged a full step.
                if not drafts or not staged["pending"]:
                    return
                if not any(step["kind"] == "prose" and step["operation"] != "delete"
                           and step["fields"].get("content", "").strip() for step in drafts):
                    return
                with LOCK:
                    live["steps"] = [step for step in live["steps"] if step["action"] != "draft"] + [
                        {**step, "runId": live["runId"]} for step in drafts
                    ]
                    live["draftVersion"] = live.get("draftVersion", 0) + 1
                    projects = read_store()
                    current = projects.get(project_id)
                    if current is None or current["revision"] != current_revision:
                        raise Conflict("项目已变化，无法保存本轮草稿。")
                    if auto_revisions and paragraph_target:
                        revised_ids.add(paragraph_target)
                    current["agentCheckpoint"] = {
                        "runId": live["runId"], "baseRevision": current_revision,
                        "savedAt": datetime.now(timezone.utc).isoformat(),
                        "pending": staged["pending"], "steps": drafts,
                    }
                    write_store(projects)

            def pause_message():
                # Only advertise a recovery draft once this run staged prose.
                if any(step["action"] == "draft" for step in live["steps"]):
                    return "本轮已暂停，已保存的章节草稿可以恢复。"
                return "本轮已暂停，尚未保存章节草稿。"

            completed = True
            handoff = None
            fanqie_result = {}

            def run_fanqie_tool(name, args):
                # Return browser state without passing account data into model context.
                if name == "prepare_fanqie_chapter":
                    fanqie_result[name] = args
                    return {"state": "queued", "message": "工作台将核对番茄进度和目标卷，提交对应章节并检查平台回执。"}
                if name == "find_fanqie_chapters":
                    if name not in fanqie_result:
                        title = (snapshot.get("bookRecord") or {}).get("title")
                        fanqie_result[name] = find_chapter_management(
                            STORE.with_name("fanqie-browser"), title, snapshot["base"]["prose"]
                        )
                    return fanqie_result[name]
                if name == "read_book_record":
                    book = snapshot.get("bookRecord")
                    return {"state": "saved" if book else "empty", "bookRecord": book,
                            "message": "已读取当前项目的书籍资料。" if book else "当前项目尚未保存书籍资料。"}
                if name == "update_book_record":
                    fanqie_result[name] = {**fanqie_result.get(name, {}), **args}
                    return {"state": "queued", "message": "已请求保存当前项目的书籍资料，等待工作台回执。"}
                if name not in fanqie_result:
                    fanqie_result[name] = (
                        fanqie_session(STORE.with_name("fanqie-browser"))
                        if name == "check_fanqie_session" else
                        {"state": "queued", "message": "已请求工作台同步当前项目的番茄书籍，等待实际结果。"}
                    )
                result = fanqie_result[name]
                return {"state": result["state"], "message": result["message"]}

            try:
                previous_chapter = None
                if next_kind == "prose" or body.get("singleChapter") is True:
                    chapters = snapshot["base"]["prose"]
                    volume, number = next_chapter_slot(chapters)
                    normalized_volume, _ = chapter_slot({"volume": volume})
                    written = [row for row in chapters if row.get("content", "").strip()]
                    earlier = [(int(slot[1]), row) for row in written
                               if (slot := chapter_slot(row))[0] == normalized_volume
                               and slot[1] and int(slot[1]) < int(number)]
                    previous_chapter = (max(earlier, key=lambda entry: entry[0])[1] if earlier
                                        else next((row for row in reversed(written) if chapter_slot(row)[0]
                                                   != normalized_volume), None))
                answer, staged, steps, handoff, completed = run_creative_agent(
                    profile, ROOT.parent / ".env", task, snapshot, FIELDS, editor, add_random_draw,
                    author_rules=read_agent_rules()["content"], project_rules=project_rules,
                    on_progress=report_progress,
                    max_requests=max_requests, target=target_step, on_checkpoint=save_checkpoint,
                    should_pause=live["pause"].is_set,
                    single_chapter=next_kind == "prose" or body.get("singleChapter") is True,
                    previous_chapter=previous_chapter,
                    auto_revisions=auto_revisions, submit_draft=submit_draft if immediate_review else None,
                    fanqie_tool=run_fanqie_tool if interactive and turn_id and not scheduled and not automatic else None,
                )
                if automatic and completed and not any(
                    step["action"] == "draft" and (next_kind is None or step["kind"] == next_kind)
                    for step in steps
                ):
                    completed = False
                    answer = "本轮未提交草案。\n" + answer
                    steps[-1] = {**steps[-1], "title": "本轮未完成", "detail": answer}
            except (ModelError, ValueError) as error:
                completed = False
                staged = snapshot
                answer = pause_message() if live["pause"].is_set() else f"本轮未完成，未应用任何修改。{error}"
                steps = [*[step for step in live["steps"] if step["action"] != "draft"],
                         {"id": uuid4().hex, "action": "reply", "kind": "other",
                                         "title": "本轮已暂停" if live["pause"].is_set() else "本轮未完成", "detail": answer}]
            if scheduled and not completed:
                staged, handoff = snapshot, None
                steps = [step for step in steps if step["action"] not in {"draft", "handoff", "draw"}]
            if automatic or steps:
                with LOCK:
                    projects = read_store()
                    current = projects.get(project_id)
                    if current is None or current["revision"] != current_revision:
                        raise Conflict("生成期间项目已变化，请基于最新来源重试。")
                    if live["pause"].is_set() and completed:
                        completed, staged, handoff = False, snapshot, None
                        answer = pause_message()
                        steps = [step for step in live["steps"] if step["action"] != "draft"]
                        steps.append({"id": uuid4().hex, "action": "reply", "kind": "other",
                                      "title": "本轮已暂停", "detail": answer})
                    if completed and staged.get("pending") is not None:
                        approve_revisions(current, staged, steps)
                    if approved:
                        if not completed:
                            steps = [*live["steps"], *[step for step in steps if step["action"] == "reply"]]
                            unique = {step["id"]: step for step in steps}
                            steps = list(unique.values())
                            answer = "已归档的资料保留。本轮后续修改未提交。"
                        pending = staged.get("pending") if completed else None
                        if pending is not None and all(
                            {item["id"]: item for item in rows}
                            == {item["id"]: item for item in current["base"][kind]}
                            for kind, rows in pending.items()
                        ):
                            pending = None
                        staged = {**staged, "pending": pending,
                                  "revision": staged["revision"] if pending is not None else current_revision}
                        steps = [{**step, "status": "applied"} if
                                 step["id"] in approved and approved[step["id"]] == step.get("fields") else step
                                 for step in steps]
                    if (completed and immediate_review and staged.get("pending") is not None
                            and not staged.get("pendingProjectName") and current.get("projectStatus", "active") == "active"
                            and approve_turn_materials(current, staged["pending"], steps, staged["revision"])):
                        staged = {**staged, "pending": None}
                        approved.update({step["id"]: step["fields"] for step in steps
                                         if step["action"] == "draft" and step.get("status") == "applied"})
                    if completed and (current.get("agentCheckpoint") or {}).get("runId") == live["runId"]:
                        current["agentCheckpoint"] = None
                    if automatic and completed:
                        current["automaticSource"] = revision
                        current["automaticEntries"] = staged.get("automaticEntries", [])
                    if handoff is not None:
                        note = handoff.pop("projectNote", "")
                        notes = current.get("projectNotes", [])
                        normalized = feedback_key(note)
                        if completed and normalized and len(notes) < 8 and not any(
                            feedback_key(entry["text"]) == normalized
                            for entry in [*notes, *current.get("feedbackHistory", [])]
                        ):
                            current["projectNotes"] = [*notes, {"id": uuid4().hex, "text": note}][-8:]
                        handoff = {**handoff, "sourceRevision": revision}
                        new_chapter = next((step["target"] for step in reversed(steps)
                                            if step["action"] == "draft" and step["kind"] == "prose"
                                            and step["operation"] == "create" and step["fields"].get("content", "").strip()), None)
                        if new_chapter is not None:
                            handoff["fromChapter"] = new_chapter
                        if staged["pending"] is not None:
                            current["pendingAgentHandoff"] = handoff
                        else:
                            current["agentHandoff"] = handoff if handoff["text"] else None
                            for step in steps:
                                if step["action"] == "handoff":
                                    step["status"] = "applied"
                    steps = [{**step, "runId": live["runId"]} for step in steps]
                    for step in steps:
                        if step.get("operation") == "delete" and step["kind"] == "prose":
                            step["autoReviewEligible"] = chapter_removal_auto_eligible(snapshot, staged["pending"], step)
                    if target_step:
                        steps = [{**step, "parentStep": target_step["id"]} for step in steps]
                    draws = {step["target"] for step in steps if step["action"] == "draw"}
                    replaced_targets = {(step["kind"], step["target"]) for step in steps if step["action"] == "draft"}
                    earlier = [
                        {**step, "status": "superseded"}
                        if step.get("status") == "pending" and (
                            (step["kind"], step.get("target")) in replaced_targets
                            or (step["action"] == "handoff" and handoff is not None)
                        )
                        else step for step in current.get("agentSteps", [])
                        if not any(step["id"] == latest["id"] for latest in steps)
                    ]
                    projects[project_id] = {
                        **current, "pending": staged["pending"], "revision": staged["revision"],
                        "agentSteps": [*earlier, *steps][-100:],
                        "pendingProjectName": staged.get("pendingProjectName"),
                        "randomDraws": [*current.get("randomDraws", []),
                                        *(record for record in staged.get("randomDraws", []) if record["id"] in draws)],
                    }
                    write_store(projects)
                    live["committed"] = True
            return (200, {"answer": answer, "pending": staged["pending"] is not None,
                                    "steps": steps, "revision": staged["revision"], "completed": completed,
                                    "incrementalApplied": bool(approved),
                                    "fanqieSession": fanqie_result.get("check_fanqie_session"),
                                    "bookRecordUpdate": fanqie_result.get("update_book_record") if completed else None,
                                    "prepareFanqieChapter": fanqie_result.get("prepare_fanqie_chapter") if completed else None,
                                    "syncFanqieBook": completed and "sync_fanqie_book" in fanqie_result})
        finally:
            with LOCK:
                AGENT_RUNS.discard(project_id)
                AGENT_PROGRESS.pop(project_id, None)

    def change_service_state(self):
        # Stop accepting new work once a local control request is accepted.
        if self.headers.get("Origin") is None:
            return self.reply(403, {"error": "请通过本地工作台控制服务。"})
        with LOCK:
            if AGENT_RUNS:
                return self.reply(409, {"error": "创作助手正在运行，请等任务结束后再操作。"})
            if self.server.service_action:
                return self.reply(409, {"error": "服务正在关闭或重启。"})
            self.server.service_action = "restart" if self.path.endswith("restart") else "stop"
        try:
            return self.reply(202, {"action": self.server.service_action})
        finally:
            threading.Thread(target=self.server.shutdown, daemon=True).start()

    def save_agent_rules(self):
        # Use the revision from the settings form to protect manual file edits.
        if self.headers.get("Origin") is None:
            return self.reply(403, {"error": "请通过本地工作台保存 AGENT.md。"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if self.headers.get_content_type() != "application/json" or not 0 < length <= 4_000_000:
                raise ValueError("需要有效的 JSON 请求。")
            self.connection.settimeout(15)
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict) or not isinstance(body.get("content"), str):
                raise ValueError("规则内容须为文本。")
            with LOCK:
                if body.get("revision") != read_agent_rules()["revision"]:
                    raise Conflict("AGENT.md 已在别处修改。请先复制当前编辑，再刷新设置。")
                temporary = AGENT_RULES_FILE.with_suffix(".md.tmp")
                temporary.write_text(body["content"], encoding="utf-8")
                temporary.replace(AGENT_RULES_FILE)
                saved = read_agent_rules()
            return self.reply(200, saved)
        except Conflict as error:
            return self.reply(409, {"error": str(error)})
        except ValueError as error:
            return self.reply(400, {"error": str(error)})
        except OSError:
            return self.reply(500, {"error": "无法保存项目根目录的 AGENT.md。"})

    def model_action(self):
        # Model checks and generation use the same authenticated loopback API.
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if self.headers.get_content_type() != "application/json" or not 0 < length <= 500_000:
                raise ValueError("需要有效的模型 JSON 请求。")
            self.connection.settimeout(15)
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise ValueError("请求须为对象。")
            profile = normalize_profile(body.get("profile"))
            env_file = ROOT.parent / ".env"
            if self.path.endswith("/check"):
                models = provider_request(profile, env_file, "/models").get("data", [])
                if not isinstance(models, list) or not any(isinstance(item, dict) and item.get("id") == profile["model"] for item in models):
                    raise ModelError("接口可达，但模型列表没有配置的模型 ID。")
                return self.reply(200, {"model": profile["model"]})
            project_rules = ""
            project_id = body.get("projectId")
            if project_id is not None:
                if not isinstance(project_id, str) or not project_id:
                    raise ValueError("项目 ID 无效。")
                with LOCK:
                    project = read_store().get(project_id)
                if project is None:
                    return self.reply(404, {"error": "请先同步当前项目。"})
                project_rules = project.get("agentRules", "")
            candidate = generate_candidates(profile, body, env_file, read_agent_rules()["content"], project_rules)
            try:
                _, candidate = add_random_options(candidate, {})
            except ValueError as error:
                raise ModelError("模型候选未通过结构校验：" + str(error)) from error
            return self.reply(200, candidate)
        except ValueError as error:
            return self.reply(400, {"error": str(error)})
        except ModelError as error:
            return self.reply(502, {"error": str(error)})
        except OSError:
            return self.reply(500, {"error": "无法读取本机模型配置。"})


class WorkspaceServer(ThreadingHTTPServer):
    daemon_threads = False

    def __init__(self, address, handler):
        # Track resources for the current listening session.
        self.started_at = time.monotonic()
        self.started_cpu = time.process_time()
        self.service_action = None
        super().__init__(address, handler)

    def server_bind(self):
        # Windows otherwise permits two workspace servers to share the port.
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.allow_reuse_address = False
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def run_scheduled_draft(server, item):
    # Execute an explicitly scheduled prompt against the current synced revision.
    with LOCK:
        project = read_store().get(item["project"])
        if project is None:
            return False, "项目已移除或尚未同步。"
        revision = project["revision"]
    try:
        status, result = Handler.run_agent(server, item["project"], {
            "task": "按作者的定时任务生成一份待审创作草案：\n" + item["prompt"],
            "profile": item["profile"], "revision": revision,
        }, scheduled=True)
    except (Conflict, ValueError) as error:
        return False, str(error)
    if status != 200 or not result.get("completed") or not result.get("pending"):
        return False, result.get("error") or result.get("answer") or "本轮未生成待审草案。"
    return True, "已生成待审草案，请在创作助手中查看。"


def main():
    # The workspace API is exposed only on the local machine.
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=18765)
    parser.add_argument("--api-only", action="store_true", help="Disable serving frontend assets")
    parser.add_argument("--after-restart", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    for attempt in range(25):
        try:
            server = WorkspaceServer(("127.0.0.1", args.port), Handler)
            server.api_only = args.api_only
            break
        except OSError as error:
            if not args.after_restart or attempt == 24 or getattr(error, "winerror", None) not in {10013, 10048}:
                raise
            time.sleep(0.5)
    with server:
        with LOCK:
            read_store(persist_normalized=True)
        server.schedules = DraftSchedules(STORE.with_name("draft-schedules.json"),
                                          lambda item: run_scheduled_draft(server, item))
        scheduler = threading.Thread(target=server.schedules.serve, name="wal-draft-schedules")
        scheduler.start()
        print(f"WAL: http://127.0.0.1:{args.port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            return
        finally:
            server.schedules.stop.set()
            scheduler.join()
    if server.service_action == "restart":
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        command = [executable, str(ROOT / "server.py"), "--port", str(args.port), "--after-restart"]
        if args.api_only:
            command.append("--api-only")
        subprocess.Popen(command, cwd=ROOT, creationflags=flags)


if __name__ == "__main__":
    main()
