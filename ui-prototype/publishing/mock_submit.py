"""Exercise chapter submission against the local publishing fixture."""

import argparse
import json
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


def submit_chapter(page, *, book, volume, number, title, body):
    """Check the destination and read the chapter row before and after submitting."""
    expect(page.locator("#book")).to_have_text(book)
    expect(page.locator("#volume")).to_have_text(volume)
    table = page.get_by_role("table", name="章节列表")
    row = table.get_by_role("row").filter(
        has=page.get_by_role("cell", name=str(number), exact=True)
    ).filter(has=page.get_by_role("cell", name=volume, exact=True))
    if row.count():
        expect(row.get_by_role("cell", name=title, exact=True)).to_be_visible()
        status = row.get_by_role("cell").nth(3).inner_text()
        return {"result": "already_submitted", "status": status}

    page.get_by_label("章号", exact=True).fill(str(number))
    page.get_by_label("章节标题", exact=True).fill(title)
    page.get_by_label("章节正文", exact=True).fill(body)
    expect(page.get_by_label("章节正文", exact=True)).to_have_value(body)
    page.get_by_role("button", name="提交审核", exact=True).click()
    dialog = page.get_by_role("dialog", name="确认提交")
    # JS form length uses UTF-16 code units.
    body_length = len(body.encode("utf-16-le")) // 2
    expect(dialog.locator("#confirmation")).to_have_text(
        f"{book} · {volume} · {number} · {title} · {body_length}"
    )
    dialog.get_by_role("button", name="确认提交", exact=True).click()
    expect(page.get_by_role("status")).to_have_text("提交成功，待审核")
    expect(row).to_have_count(1)
    expect(row.get_by_role("cell", name=title, exact=True)).to_be_visible()
    status = row.get_by_role("cell").nth(3).inner_text()
    return {"result": "submitted", "status": status, "body_characters": body_length}


def main():
    """Run success, duplicate submission and wrong-destination checks."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--channel", choices=("msedge", "chrome"))
    args = parser.parse_args()
    fixture = Path(__file__).with_name("mock.html").resolve()
    chapter = {
        "book": "山谷试刊", "volume": "第一卷", "number": 2, "title": "渡口",
        "body": "渡口的绳索还挂在木桩上。\n船家把灯提起来，照了照河面。",
    }
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=args.channel)
        try:
            page = browser.new_page()
            page.set_default_timeout(3000)
            page.goto(fixture.as_uri())
            submitted = submit_chapter(page, **chapter)
            duplicate = submit_chapter(page, **chapter)
            expect(page.locator("tbody tr")).to_have_count(1)
            try:
                submit_chapter(page, **{**chapter, "book": "另一部作品", "number": 3})
            except AssertionError:
                destination_rejected = True
            else:
                raise RuntimeError("Expected an incorrect destination to be rejected.")
            expect(page.locator("tbody tr")).to_have_count(1)
            print(json.dumps({"chapter": chapter["number"], "submitted": submitted,
                              "duplicate": duplicate, "wrong_destination_rejected": destination_rejected},
                             ensure_ascii=False))
        finally:
            browser.close()


if __name__ == "__main__":
    main()
