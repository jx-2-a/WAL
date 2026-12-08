"""Prepare and validate project book metadata for the Fanqie creation form."""

import json

from model_provider import ModelError, chat_completion, with_author_rules

CREATE_BOOK = "https://fanqienovel.com/main/writer/create"
BOOK_LIBRARY = "https://fanqienovel.com/main/writer/book-manage"
SCHEMA = {"title": 15, "lead": 5, "secondLead": 5, "introduction": 500}


def validate_book(value):
    # Enforce the public form's limits before saving or filling.
    if not isinstance(value, dict):
        raise ValueError("请填写书籍资料。")
    book = {}
    for key, limit in SCHEMA.items():
        text = value.get(key, "")
        if not isinstance(text, str) or len(text.strip()) > limit:
            raise ValueError("书籍资料格式或长度无效。")
        book[key] = text.strip()
    if not book["title"] or not 50 <= len(book["introduction"]) <= 500:
        raise ValueError("书名须为 1–15 字，简介须为 50–500 字。")
    mode = value.get("mode", "半连载模式")
    audience = value.get("audience", "")
    category = value.get("category", "")
    tags = value.get("tags", "")
    if mode not in ("半连载模式", "完本模式") or audience not in ("", "男频", "女频"):
        raise ValueError("请选择有效的签约模式和目标读者。")
    if not isinstance(category, str) or len(category) > 30 or not isinstance(tags, str) or len(tags) > 120:
        raise ValueError("作品标签格式无效。")
    book.update(mode=mode, audience=audience, category=category.strip(), tags=tags.strip())
    return book


def draft_book(project, profile, env_file, current, author_rules):
    # Fill missing book metadata while preserving the author's form values.
    summary = project["base"]["synopsis"]
    synopsis = summary[0] if summary else {}
    payload = {
        "项目名": project["name"], "作品来源": project["storySource"][:3000],
        "主梗概": {key: synopsis.get(key, "")[:1500] for key in ("summary", "direction", "setting")},
        "已有书籍资料": current,
    }
    system = with_author_rules(
        "为番茄创建作品补齐一份书籍资料。只输出一个 JSON 对象，字段为 "
        "title、lead、secondLead、introduction。书名最多15字，简介约80至120字，"
        "主角名最多5字，未确定时留空。保留作者已经填写的有效字段，"
        "沿用当前确认的作品基调和事实，简介避免剧透结局。",
        author_rules, project.get("agentRules", ""),
    )
    response = chat_completion(profile, env_file, [
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ], json_mode=profile["jsonMode"])
    try:
        generated = json.loads(response["choices"][0]["message"]["content"])
        if not isinstance(generated, dict):
            raise ValueError("expected book metadata")
        return validate_book({**{key: generated[key] for key in SCHEMA if key in generated}, **{
            key: value for key, value in current.items()
            if value.strip() and (key not in SCHEMA or len(value.strip()) <= SCHEMA[key])
            and (key != "introduction" or len(value.strip()) >= 50)
        }})
    except (KeyError, IndexError, TypeError, ValueError) as error:
        raise ModelError("模型未返回有效的书籍资料。书名须为 1–15 字，简介须为 50–500 字。") from error


def fill_book_page(page, book):
    # Fill the verified creation form and leave its submit control untouched.
    page.goto(CREATE_BOOK, wait_until="domcontentloaded", timeout=12000)
    page.get_by_placeholder("请输入作品名称", exact=True).wait_for(timeout=6000)
    acknowledgement = page.get_by_role("button", name="知道了", exact=True)
    if acknowledgement.is_visible():
        acknowledgement.click(timeout=3000)
    for option in (book["mode"], book["audience"]):
        if not option:
            continue
        radio = page.get_by_role("radio", name=option, exact=True)
        if not radio.is_checked():
            radio.locator("..").get_by_text(option, exact=True).click(timeout=5000)
        if not radio.is_checked():
            raise ValueError("番茄没有确认所选的书籍选项。")
    for key, placeholder in (
        ("title", "请输入作品名称"), ("lead", "请输入主角名1"),
        ("secondLead", "请输入主角名2"), ("introduction", "请输入50-500字以内的作品简介"),
    ):
        page.get_by_placeholder(placeholder, exact=key != "introduction").fill(book[key], timeout=6000)


    if book["audience"] and book["category"]:
        page.get_by_text("请选择作品标签", exact=True).first.click(timeout=4000)
        dialog = page.get_by_role("dialog", include_hidden=False)
        categories = dialog.locator(".category-choose-section").filter(
            has=page.get_by_text("主分类", exact=True)
        )
        categories.get_by_text(book["category"], exact=True).click(timeout=5000)
        dialog.get_by_role("button", name="确认", exact=True).click(timeout=4000)
    if book["audience"] and book["tags"]:
        page.get_by_text("请选择作品标签", exact=True).last.click(timeout=4000)
        dialog = page.get_by_role("dialog", include_hidden=False)
        for tag in dict.fromkeys(label.strip() for label in book["tags"].replace("、", ",").replace("，", ",").split(",") if label.strip()):
            dialog.get_by_text(tag, exact=True).click(timeout=5000)
        dialog.get_by_role("button", name="确认", exact=True).click(timeout=4000)
