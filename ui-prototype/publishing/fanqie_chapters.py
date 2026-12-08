"""Read the chapter management page for the current project's Fanqie book."""

import re
from urllib.parse import urlsplit

from creative_agent import normalize_chapter_breaks

from .book_record import BOOK_LIBRARY
from .fanqie_login import LOCK


CHAPTER_NUMBER = re.compile(r"^第\s*([0-9]+)\s*章(?:\s|[：:]|$)")


def open_book_chapters(page, title):
    # Use this account's exact book match for both lookup and submission.
    page.goto(BOOK_LIBRARY, wait_until="domcontentloaded", timeout=12000)
    page.get_by_text("我的小说", exact=True).wait_for(timeout=8000)
    book = page.get_by_text(title, exact=True)
    book.first.wait_for(timeout=6000)
    if book.count() != 1:
        raise ValueError(f"无法唯一定位当前账号的《{title}》。")
    card = book.locator("xpath=ancestor::*[.//*[normalize-space(text())='章节管理']][1]")
    total_match = re.search(r"(?m)^\s*([0-9]+)\s*章\s*$", card.inner_text(timeout=8000))
    card.get_by_text("章节管理", exact=True).click(timeout=8000)
    page.wait_for_url("https://fanqienovel.com/main/writer/chapter-manage/**", timeout=8000)
    page.get_by_text("草稿箱", exact=True).wait_for(timeout=8000)
    return int(total_match.group(1)) if total_match else None


def fill_next_chapter(context, page, book, chapters, expected_chapter=None):
    # Re-read the platform list, then fill the saved chapter in the verified volume.
    from playwright.sync_api import TimeoutError as PlaywrightTimeout

    selection = select_next_chapter(page, open_book_chapters(page, book), chapters)
    candidate = selection.get("candidate")
    if not candidate:
        raise ValueError(selection["message"])
    if expected_chapter is not None and expected_chapter != candidate["chapter"]:
        raise ValueError(f"作者指定第 {expected_chapter} 章。{selection['message']}")
    number, title = str(candidate["chapter"]), candidate["title"]
    chapter = next(entry for entry in chapters if entry["chapter"].strip().lstrip("0") == number)
    volume = chapter.get("volume", "").strip()
    if not volume and number == "1":
        named_volumes = {entry.get("volume", "").strip() for entry in chapters} - {""}
        if named_volumes == {"第一卷"}:
            volume = "第一卷"
    if not volume:
        raise ValueError("工作台章节尚未设置卷。")
    tip = page.get_by_text("我知道了", exact=True)
    if tip.is_visible():
        tip.click(timeout=3000)
    labels = [volume]
    if volume == "第一卷":
        labels.extend(["第一卷：默认", "第一卷: 默认"])
    elif not volume.startswith("第"):
        labels.append(re.compile(r"^第[^卷]+卷[：:]\s*" + re.escape(volume) + r"$"))
    selected = next((page.get_by_text(label, exact=True) for label in labels
                     if page.get_by_text(label, exact=True).count() == 1), None)
    if selected is None or not selected.is_visible():
        raise ValueError(f"当前章节管理页未确认显示目标卷「{volume}」，请先在番茄匹配卷名。")
    with context.expect_page(timeout=8000) as popup:
        page.get_by_text("新建章节", exact=True).click(timeout=5000)
    editor_page = popup.value
    title_input = editor_page.get_by_placeholder("请输入标题", exact=True)
    title_input.wait_for(timeout=8000)
    volume_banner = editor_page.get_by_text(labels[0], exact=True)
    for label in labels[1:]:
        volume_banner = volume_banner.or_(editor_page.get_by_text(label, exact=True))
    try:
        volume_banner.first.wait_for(timeout=8000)
    except PlaywrightTimeout as error:
        raise ValueError(f"番茄编辑器未确认目标卷「{volume}」。") from error
    number_input = editor_page.locator("input.serial-input:visible").first
    editor = editor_page.locator(".ProseMirror[contenteditable=true]:visible").first
    body = normalize_chapter_breaks(chapter["content"]).strip()
    editor.click()
    editor_page.keyboard.insert_text(body)
    number_input.fill(number)
    title_input.fill(title)
    title_input.press("Tab")
    if (number_input.input_value() != number or title_input.input_value() != title
            or "".join(editor.inner_text().split()) != "".join(body.split())):
        raise ValueError("番茄编辑器的章号、标题或正文回读不一致。")
    return editor_page, {"volume": volume, "chapter": int(number), "title": title}


def submit_next_chapter(context, page, book, chapters, expected_chapter=None):
    # Submit only through the visible platform controls, then check the chapter listing.
    from playwright.sync_api import TimeoutError as PlaywrightTimeout, expect

    editor, chapter = fill_next_chapter(context, page, book, chapters, expected_chapter)
    next_button = editor.get_by_role("button", name="下一步", exact=True)
    def publish_panel(heading, action):
        # The publisher uses custom overlays that do not always expose a dialog role.
        return editor.get_by_text(heading, exact=True).locator(
            f"xpath=ancestor::*[.//button[normalize-space(.)='{action}']][1]"
        ).filter(visible=True)

    warning_heading = editor.get_by_text("发布提示", exact=True)
    detection_heading = editor.get_by_text("请选择内容检测方式", exact=True)
    settings_heading = editor.get_by_text("发布设置", exact=True)
    warning = publish_panel("发布提示", "提交").filter(has_text="错别字")
    detection = publish_panel("请选择内容检测方式", "仅基础检测")
    settings = publish_panel("发布设置", "确认提交")
    stage = "编辑器下一步"
    try:
        next_button.click(timeout=8000)
        pending = [(warning_heading, warning, "提交"), (detection_heading, detection, "仅基础检测")]
        while pending:
            visible = settings_heading
            for heading, _, _ in pending:
                visible = visible.or_(heading)
            visible.first.wait_for(timeout=18000)
            if settings_heading.is_visible():
                break
            for index, (heading, dialog, button) in enumerate(pending):
                if heading.is_visible():
                    stage = heading.inner_text()
                    dialog.get_by_role("button", name=button, exact=True).click(timeout=5000)
                    heading.wait_for(state="hidden", timeout=5000)
                    pending.pop(index)
                    break
        stage = "发布设置"
        settings.wait_for(timeout=18000)
        settings_text = settings.inner_text()
        chapter_label = r"第\s*" + str(chapter["chapter"]) + r"\s*章\s*" + re.escape(chapter["title"])
        if not re.search(chapter_label, settings_text) or chapter["volume"] not in settings_text:
            raise ValueError("发布设置中的分卷或章节与工作台不一致。")
        ai_label = settings.locator("label").filter(has_text=re.compile(r"^\s*是\s*$"))
        ai_label.click(timeout=5000)
        ai_choice = ai_label.get_by_role("radio")
        expect(ai_choice).to_be_checked(timeout=5000)
        publish = settings.get_by_role("button", name="确认提交", exact=True)
        expect(publish).to_be_enabled(timeout=5000)
    except (PlaywrightTimeout, AssertionError) as error:
        hint = editor.get_by_text(re.compile(r"标题至少输入|章节序号只支持")).first
        detail = hint.inner_text() if hint.is_visible() else f"番茄流程停在「{stage}」。"
        raise ValueError(f"第 {chapter['chapter']} 章已填入，但未进入提交确认。{detail}") from error
    try:
        publish.click(timeout=8000)
        settings.wait_for(state="hidden", timeout=10000)
        open_book_chapters(page, book)
        row = page.locator("tbody tr:visible, [role=row]:visible").filter(has_text=chapter["title"])
        row.wait_for(timeout=10000)
        number = CHAPTER_NUMBER.match(row.inner_text().strip())
        if not number or int(number.group(1)) != chapter["chapter"]:
            raise ValueError("平台回执章号未能核对。")
        status = next((text for text in ("待审核", "审核中", "已发布") if text in row.inner_text()), "已收录")
    except (PlaywrightTimeout, ValueError) as error:
        raise ValueError("已点击番茄提交，但尚未确认平台回执。请先查章节管理，避免重复提交。") from error
    return {**chapter, "status": status, "url": page.url}


def select_next_chapter(page, chapter_total, chapters):
    # The book card counts published chapters; the table also includes review.
    result = {"platformPublishedCount": chapter_total}
    if chapter_total is None:
        return {**result, "message": "无法确认番茄的章节总数，暂不能选章。"}
    rows = page.locator("tbody tr:visible, [role=row]:visible")
    empty = page.get_by_text("暂无章节内容", exact=True)
    rows.or_(empty).first.wait_for(timeout=8000)
    numbers = []
    review_count = 0
    for row in rows.all():
        text = row.inner_text().strip()
        match = CHAPTER_NUMBER.match(text)
        if match:
            numbers.append(int(match.group(1)))
            review_count += int(any(status in text.split() for status in ("待审核", "审核中")))
    more_pages = page.locator(".arco-pagination-item-next:visible, .byte-pagination-item-next:visible")
    if (len(numbers) != chapter_total + review_count or sorted(numbers) != list(range(1, len(numbers) + 1))
            or (not numbers and not empty.is_visible())
            or any(control.is_enabled() and not control.get_attribute("aria-disabled") == "true"
                   and "disabled" not in (control.get_attribute("class") or "") for control in more_pages.all())):
        return {**result, "message": "番茄章节管理列表与发布或审核计数无法核对，暂不能选章。"}
    result["platformChapterCount"] = len(numbers)
    last = max(numbers, default=0)
    next_number = last + 1
    matches = [entry for entry in chapters if str(entry.get("chapter", "")).strip().lstrip("0") == str(next_number)]
    result.update(lastChapter=last, nextChapter=next_number)
    prefix = f"番茄已收录至第 {last} 章。" if last else "番茄暂无已收录章节。"
    if len(matches) != 1:
        return {**result, "message": prefix + f"工作台未找到唯一的第 {next_number} 章，暂不能选章。"}
    entry = matches[0]
    name = entry.get("name", "").strip()
    if entry.get("completion") not in ("self_reviewed", "complete") or not entry.get("content", "").strip() or not name:
        return {**result, "message": prefix + f"工作台第 {next_number} 章还未达到提交条件。"}
    return {**result, "candidate": {"chapter": next_number, "title": name},
            "message": prefix + f"下一待提交章节为第 {next_number} 章《{name}》。"}


def find_chapter_management(profile, title, chapters=None):
    # Locate the account's book by exact title and open its own chapter controls.
    if not title or title == "暂无命名":
        return {"state": "unbound", "message": "请先保存项目的番茄书名。"}
    if not LOCK.acquire(blocking=False):
        return {"state": "busy", "message": "番茄浏览器正在使用，请关闭操作窗口后重试。"}
    try:
        from playwright.sync_api import Error, TimeoutError, sync_playwright

        with sync_playwright() as playwright:
            with playwright.chromium.launch_persistent_context(profile, headless=True, timeout=15000) as browser:
                page = browser.pages[0]
                chapter_total = open_book_chapters(page, title)
                location = urlsplit(page.url)
                if location.scheme != "https" or location.netloc != "fanqienovel.com":
                    return {"state": "unavailable", "message": "番茄章节管理页面地址未能确认。"}
                result = {"state": "found", "url": page.url,
                          "message": f"已找到《{title}》的番茄章节管理页面。{page.url}"}
                if chapters is not None:
                    selection = select_next_chapter(page, chapter_total, chapters)
                    result.update(selection, message=result["message"] + "\n" + selection["message"])
                return result
    except ValueError as error:
        return {"state": "unavailable", "message": str(error)}
    except ImportError:
        return {"state": "unavailable", "message": "服务器尚未配置番茄浏览器。"}
    except Error:
        return {"state": "unavailable", "message": "无法打开番茄章节管理页，请检查登录状态和作品列表。"}
    finally:
        LOCK.release()
