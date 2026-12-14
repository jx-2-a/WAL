"""Compute a bounded project status from saved creative records."""

import json


def summarize_text(value, limit):
    # Preserve a readable excerpt without carrying long passages into the next task.
    value = " ".join(value.split()) if isinstance(value, str) else ""
    return value if len(value) <= limit else value[:limit] + "…"


def continuation_references(base, previous, task):
    # 只筛选首轮摘要。原始资料仍可按 ID 或分类读取。
    tail = previous.get("content", "")[-1800:]
    context = "\n".join([task, tail, previous.get("chapterSummary", ""),
                         previous.get("sectionNotes", "")[-1200:], previous.get("facts", "")])

    def mentioned(rows):
        # 章末刚出现的人物和物件排在更早的提及之前。
        matches = [row for row in rows if row.get("name", "").strip()
                   and row["name"].strip() in context]
        return sorted(matches, key=lambda row: tail.rfind(row["name"].strip()), reverse=True)

    line_id = previous.get("storyLine")
    stories = [row for row in base["story"] if row.get("completion") != "complete"]
    linked = [row for row in stories if row["id"] == line_id]
    lines = linked + mentioned([row for row in stories if row["id"] != line_id])
    if not lines and len(stories) == 1:
        lines = stories
    line_ids = {row["id"] for row in lines}
    return {
        "story": lines,
        "characters": mentioned(base["characters"]),
        "setting": mentioned(base["setting"]),
        "items": mentioned(base.get("items", [])),
        "network": [row for row in base["network"]
                    if row.get("from") in line_ids or row.get("to") in line_ids],
    }


def project_state(project, byte_budget, target=None, previous_chapter=None, task=""):
    # Use saved records as the source of truth and keep pending work separate.
    base = project["base"]
    pending = project.get("pending")
    stories = base["story"]
    chapters = base["prose"]
    state = {
        "已归档数量": {kind: len(rows) for kind, rows in base.items()},
        "故事线未标记完结": sum(row.get("completion") != "complete" for row in stories),
        "章节完成数": sum(row.get("completion") == "complete" and bool(row.get("content", "").strip()) for row in chapters),
        "有待审修改": pending is not None,
    }

    def add(key, value):
        # Omitted entries remain discoverable via the existing read tools.
        candidate = {**state, key: value}
        if len(json.dumps(candidate, ensure_ascii=False, separators=(",", ":")).encode()) <= byte_budget:
            state[key] = value
            return True
        return False

    def pick(item, limits):
        # Keep stable IDs and only the fields needed to understand the current task.
        result = {"id": item["id"]}
        for field, limit in limits.items():
            value = summarize_text(item.get(field), limit)
            if value:
                result[field] = value
        return result

    synopsis_fields = {"name": 64, "summary": 220, "direction": 140}
    story_fields = {"name": 64, "stage": 72, "event": 140, "outcome": 96}
    chapter_fields = {"name": 64, "volume": 32, "chapter": 20, "storyLine": 64, "beat": 100, "previous": 90}
    handoff = project.get("agentHandoff") or {}
    if handoff.get("text"):
        add("上轮交接提示", {"kind": handoff.get("kind"), "text": summarize_text(handoff["text"], 400)})
    if target and target.get("target") and target.get("kind") in base:
        kind = target["kind"]
        rows = (pending or base)[kind]
        item = next((row for row in rows if row["id"] == target["target"]), None)
        if item is not None:
            detail = pick(item, {"name": 64, "facts": 120, **chapter_fields} if kind == "prose" else {"name": 64})
            detail["kind"] = kind
            if kind == "prose":
                detail["hasContent"] = bool(item.get("content", "").strip())
            add("本轮所指条目", detail)
    if base["synopsis"]:
        add("主梗概", pick(base["synopsis"][0], synopsis_fields))
    source = summarize_text(project.get("storySource"), 160)
    if source:
        add("项目来源摘要", source)

    references = base
    recent = list(reversed(chapters[-3:]))
    if previous_chapter:
        references = continuation_references(base, previous_chapter, task)
        recent = [previous_chapter]
        story_fields = {"name": 64, "event": 140, "conflict": 96}
    sections = {
        "近期章节": [
            {**pick(row, chapter_fields), "hasContent": bool(row.get("content", "").strip()),
             "status": {"complete": "完成", "self_reviewed": "自审完成"}.get(row.get("completion"), "草稿") if row.get("content", "").strip() else "草稿"}
            for row in recent
        ],
        "未标记完结的故事线": [pick(row, story_fields) for row in references["story"] if row.get("completion") != "complete"],
        "人物档案": [pick(row, {"name": 48, "role": 48, "desire": 72}) for row in references["characters"]],
        "项目设定": [pick(row, {"name": 52, "category": 32, "description": 88}) for row in references["setting"]],
        "物品档案": [pick(row, {"name": 48, "category": 28, "grade": 20, "holder": 48}) for row in references.get("items", [])],
        "故事线关系": [pick(row, {"name": 56, "from": 64, "to": 64, "relation": 48}) for row in references["network"]],
    }
    for index in range(6):
        for key, entries in sections.items():
            if index < len(entries):
                add(key, [*state.get(key, []), entries[index]])
    return state
