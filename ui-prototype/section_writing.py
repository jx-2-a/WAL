"""分节写作的临时稿和作者评价。"""

import json
import re
from unicodedata import normalize


def continuity_delta(changes):
    # 只写本章发生的变化，同一细节沿用相同名称。
    if not isinstance(changes, list) or len(changes) > 24:
        raise ValueError("请用数组提交本章变动的衔接细节，最多 24 项。")
    delta = {}
    for change in changes:
        if not isinstance(change, dict) or not all(isinstance(change.get(key), str)
                                                   for key in ("kind", "name", "detail")):
            raise ValueError("每条衔接需要类别、名称和实际变化。")
        kind, name, detail = (change[key].strip() for key in ("kind", "name", "detail"))
        closed = change.get("closed", False)
        if (kind not in ("人物", "物品", "伏笔", "约定") or not 1 <= len(name) <= 48
                or not 1 <= len(detail) <= 160 or type(closed) is not bool):
            raise ValueError("请核对衔接类别、名称（48 字内）、变化（160 字内）及是否收束。")
        key = kind + "·" + name
        if key in delta:
            raise ValueError("同一人物、物品、伏笔或约定的变化请合并。")
        delta[key] = {"detail": detail, "closed": closed}
    return json.dumps(delta, ensure_ascii=False, separators=(",", ":"))


def open_threads(chapters):
    # 按卷的首次出现顺序和章号重建状态。已收束的细节仍在来源章节中。
    volumes = {}
    for chapter in chapters:
        if chapter.get("content", "").strip():
            volumes.setdefault(chapter.get("volume", "").strip(), []).append(chapter)
    active = {}
    for rows in volumes.values():
        def position(row):
            # 兼容旧章节的空章号。
            number = row.get("chapter", "").strip()
            return int(number) if number.isdecimal() and len(number) < 20 else 0

        for row in sorted(rows, key=position):
            if not row.get("continuity"):
                continue
            try:
                changes = json.loads(row["continuity"])
            except (TypeError, ValueError):
                continue
            if not isinstance(changes, dict):
                continue
            for key, entry in changes.items():
                if not isinstance(entry, dict) or not isinstance(entry.get("detail"), str):
                    continue
                active.pop(key, None)
                if entry.get("closed") is not True:
                    active[key] = {"id": key, "detail": entry["detail"], "chapterId": row["id"]}
    return list(reversed(active.values()))


def continuity_brief(chapters, previous, task):
    # 优先本章相关项，另外保留一个久未回收的伏笔，全文可分页查阅。
    rows = open_threads(chapters)
    if not rows:
        return ""
    context = task + previous.get("chapterSummary", "") + previous.get("content", "")[-1800:]
    ranked = sorted(rows, key=lambda row: row["id"].partition("·")[2] not in context)
    brief = ranked[:6]
    oldest = next((row for row in reversed(rows) if row["id"].startswith(("伏笔·", "约定·"))), None)
    if oldest and oldest not in brief:
        brief.append(oldest)
    return "\n续写相关细节（共 %d 项，按需要回扣）：" % len(rows) + json.dumps(brief, ensure_ascii=False)


def feedback_key(text):
    # 旧备忘带有章名，同一建议在不同章节提交也只保留一份。
    text = re.sub(r"^续写评价（.*?）：", "", text, count=1)
    return " ".join(normalize("NFKC", text).split()).casefold()


def pending_feedback(project):
    # 按原文去重，保留最初提交时的章节出处。
    feedback = {}
    for entry in project.get("projectNotes", []):
        if entry["text"].startswith("续写评价（"):
            feedback.setdefault(feedback_key(entry["text"]), entry["text"])
    return list(feedback.values())


def archive_feedback(project, step):
    # 只归档这份正文实际收到的评价，写作途中补交的建议留给下一章。
    ids = set(step.get("feedbackIds", []))
    if not ids:
        return
    notes = project.get("projectNotes", [])
    history = project.setdefault("feedbackHistory", [])
    history.extend({**entry, "usedBy": step["target"]} for entry in notes if entry["id"] in ids)
    project["projectNotes"] = [entry for entry in notes if entry["id"] not in ids]


class SectionWriting:
    def __init__(self, project):
        # 只在当前创作会话保留构思和初稿。
        self.feedback = pending_feedback(project)
        self.feedback_ids = [entry["id"] for entry in project.get("projectNotes", [])
                             if entry["text"].startswith("续写评价（")]
        self.calls = []
        self.number = 1
        self.winner = None

    def is_section(self, operation, chapters):
        # 已有整章的独立校稿不消耗续写评价。空章起笔和接在节尾的新内容按三轮处理。
        if self.calls or operation.get("op") == "create":
            return True
        original = next((row.get("content", "").strip() for row in chapters
                         if row["id"] == operation.get("id")), "")
        content = operation["fields"]["content"]
        if not isinstance(content, str):
            raise ValueError("章节正文必须是文本。")
        return not original or (content.strip() != original and content.strip().startswith(original))

    def next_tool(self, tool):
        # 每次请求只开放当前阶段。第三轮使用原有的正文保存工具。
        if not self.calls:
            return tool("plan_section", "先读上节末尾，定好人物位置、想做的事和必须现在行动的理由。换地方时想清路线和时间。"
                        "再找一个可变化的细节。有发挥空间时提交 3～5 个合理候选，工作台立即加权抽取。"
                        "提纲写共同的承接点和落点，给候选留空间。走向已定且无合适变化，或本节已抽过时传空数组。",
                        {"outline": {"type": "string", "maxLength": 800},
                         "category": {"type": "string", "description": "人物反应、剧情变化、场景衬托或伏笔"},
                         "options": {"type": "array", "maxItems": 5, "items": {
                             "type": "object", "properties": {
                                 "label": {"type": "string", "description": "一句话写出变化及依据"},
                                 "weight": {"type": "number", "exclusiveMinimum": 0}},
                             "required": ["label", "weight"]}}}, ["outline", "options"])
        if len(self.calls) == 1:
            return tool("draft_section", "根据刚才的构思写出本节完整初稿，只写小说正文。",
                        {"content": {"type": "string", "maxLength": 4000}}, ["content"])
        return None

    def draw_request(self, args):
        # 由工作台执行抽取，避免增加一次模型请求或重抽同一节。
        options = args["options"]
        if options == []:
            return None
        if self.winner is not None:
            raise ValueError("本节已抽取，请沿用结果并将 options 置空。")
        if not isinstance(options, list) or not 3 <= len(options) <= 5:
            raise ValueError("请给 3～5 个不同候选，固定情节传空数组。")
        labels = set()
        for option in options:
            if not isinstance(option, dict) or not isinstance(option.get("label"), str):
                raise ValueError("请填写候选内容。")
            weight = option.get("weight")
            if type(weight) not in (int, float) or not 0 < weight < float("inf"):
                raise ValueError("每个候选都要有正权重。")
            labels.add(" ".join(option["label"].split()).casefold())
        if len(labels) != len(options):
            raise ValueError("请合并重复候选。")
        return {"title": f"第 {self.number} 节 · {args['outline'].strip()[:80]}",
                "category": args.get("category") or "分节构思", "options": options}

    def prepare(self, function, args):
        # 初稿只进入下一次模型请求，不进入正文、交接或项目档案。
        planning = function["name"] == "plan_section"
        field, limit = ("outline", 800) if planning else ("content", 4000)
        text = args[field]
        if not isinstance(text, str) or not 0 < len(text.strip()) <= limit:
            raise ValueError(f"请填写本节{'构思' if planning else '初稿'}，最多 {limit} 字符。")
        self.calls.append(function)
        if planning:
            return "第二轮用 draft_section 接着上节最后一个动作往前写。新场景先让读者看清全貌和人物位置，再写近处的行动。"
        return ("第三轮按作者评价、项目经验和前文的叙述声音修订初稿，核对人物口吻、节奏和衔接。"
                "连读上节末尾和本节开头，删掉换词重复的动作、对白和解释，核对人物手里的物件与钱数。"
                "只交修订稿。首节用 propose_edits，后续用 append_chapter_section。")

    def finish(self):
        # 定稿保存后缩减历史工具参数，避免后续小节再读一遍初稿。
        for function in self.calls:
            function["arguments"] = "{}"
        self.calls.clear()
        self.winner = None
        self.number += 1
