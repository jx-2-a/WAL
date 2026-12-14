"""Manually operate the server's Fanqie browser from the workbench."""

from base64 import b64encode
from hashlib import sha256
from queue import Empty, Full, Queue
from secrets import token_urlsafe
from threading import Lock, Thread
from time import monotonic

from .book_record import BOOK_LIBRARY, fill_book_page
from .fanqie_chapters import fill_next_chapter, submit_next_chapter
from .fanqie_login import LOCK, WRITER_HOME, check_writer_page

WIDTH = 900
HEIGHT = 660
OPEN_ACTIONS = {"verify-open", "verify-open-book", "verify-open-chapter", "submit-chapter"}
SESSION_LOCK = Lock()
ACTIVE = None
KEYS = {"Backspace", "Delete", "Enter", "Tab", "Escape", "Home", "End",
        "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "Control+a"}


def request_verification(profile, body):
    # Own one verification window and require its unguessable handle for input.
    global ACTIVE
    action = body["action"]
    with SESSION_LOCK:
        if action in OPEN_ACTIONS:
            if not LOCK.acquire(blocking=False):
                return 409, {"error": "已有番茄浏览器会话正在使用。"}
            session = (token_urlsafe(24), Queue(maxsize=8))
            ACTIVE = session
            Thread(target=verification_browser, args=(profile, session), daemon=True).start()
        elif not ACTIVE or body.get("handle") != ACTIVE[0]:
            return 410, {"error": "验证窗口已关闭，请重新打开。"}
        else:
            session = ACTIVE
    reply = Queue(maxsize=1)
    try:
        session[1].put_nowait((body, reply))
    except Full:
        return 429, {"error": "验证窗口正在处理操作，请稍等。"}
    try:
        status, result = reply.get(timeout=95 if action == "submit-chapter" else 55 if action == "verify-open-chapter" else 30)
    except Empty:
        return 504, {"error": "远程验证窗口没有响应。"}
    if action in OPEN_ACTIONS and status == 200 and "frame" in result:
        result["handle"] = session[0]
    return status, result


def browser_input(page, body):
    # Forward deliberate keyboard and pointer input without exposing browser APIs.
    event = body.get("event")
    if event == "text":
        text = body.get("text")
        if not isinstance(text, str) or not 0 < len(text) <= 1000:
            raise ValueError
        page.keyboard.insert_text(text)
    elif event == "key":
        key = body.get("key")
        if not isinstance(key, str) or key not in KEYS:
            raise ValueError
        page.keyboard.press(key)
    elif event in ("down", "move", "up"):
        x, y = body.get("x"), body.get("y")
        if type(x) is not int or type(y) is not int or not (0 <= x < WIDTH and 0 <= y < HEIGHT):
            raise ValueError
        page.mouse.move(x, y)
        if event == "down":
            page.mouse.down()
        if event == "up":
            page.mouse.up()
    else:
        raise ValueError


def verification_browser(profile, session):
    # Create and close Playwright on the same thread.
    global ACTIVE
    commands = session[1]
    reply = None
    submission = None
    try:
        from playwright.sync_api import sync_playwright

        profile.mkdir(mode=0o700, parents=True, exist_ok=True)
        if profile.is_symlink():
            raise OSError
        profile.chmod(0o700)
        with sync_playwright() as playwright:
            context = playwright.chromium.launch_persistent_context(
                profile, headless=True, viewport={"width": WIDTH, "height": HEIGHT}, timeout=12000
            )
            try:
                page = context.pages[0]
                page.goto(WRITER_HOME, wait_until="domcontentloaded", timeout=12000)
                expires = monotonic() + 900
                while monotonic() < expires:
                    try:
                        body, reply = commands.get(timeout=min(60, max(0.1, expires - monotonic())))
                    except Empty:
                        break
                    action = body["action"]
                    chapter = None
                    if action == "submit-chapter":
                        try:
                            receipt = submit_next_chapter(context, page, body["title"], body["chapters"],
                                                          body.get("expectedChapter"))
                            submission = (reply, (200, {"chapter": receipt}))
                        except ValueError as error:
                            submission = (reply, (409, {"error": str(error)}))
                        reply = None
                        break
                    if action == "verify-open-chapter":
                        try:
                            page, chapter = fill_next_chapter(context, page, body["title"], body["chapters"])
                        except ValueError as error:
                            reply.put((409, {"error": str(error)}))
                            reply = None
                            break
                    if action == "verify-open-book":
                        from playwright.sync_api import TimeoutError

                        try:
                            page.wait_for_function(
                                """() => location.pathname.includes('/login') ||
                                    /工作台|作品管理/.test(document.body?.innerText || '')""", timeout=6000
                            )
                        except TimeoutError:
                            pass
                        if check_writer_page(page) != "signed_in":
                            reply.put((409, {"error": "番茄会话未登录，请先完成登录。"}))
                            reply = None
                            break
                        book = body["book"]
                        page.goto(BOOK_LIBRARY, wait_until="domcontentloaded", timeout=12000)
                        page.get_by_text("我的小说", exact=True).wait_for(timeout=6000)
                        try:
                            page.locator(".long-article-table-empty:visible, table:visible").first.wait_for(timeout=5000)
                        except TimeoutError:
                            pass
                        if page.get_by_text(book["title"], exact=True).count():
                            reply.put((200, {"state": "existing", "message": "当前番茄账号的「我的小说」中已有同名作品。"}))
                            reply = None
                            break
                        if not page.locator(".long-article-table-empty:visible").count():
                            reply.put((409, {"error": "未能确认当前番茄账号的完整作品列表，请在「我的小说」核对书名。"}))
                            reply = None
                            break
                        fill_book_page(page, book)
                    if action == "verify-close":
                        break
                    if action == "verify-finish":
                        if check_writer_page(page) == "signed_in":
                            break
                        reply.put((409, {"error": "尚未进入番茄作家工作台，请在验证窗口继续操作。"}))
                    elif action == "verify-input":
                        try:
                            browser_input(page, body)
                            reply.put((200, {}))
                        except ValueError:
                            reply.put((400, {"error": "验证窗口收到无效操作。"}))
                    else:
                        frame = page.screenshot(type="png", timeout=5000)
                        tag = sha256(frame).hexdigest()
                        result = {"frameTag": tag, "mime": "image/png", "width": WIDTH, "height": HEIGHT}
                        if chapter:
                            result["chapter"] = chapter
                        if body.get("frameTag") != tag:
                            result["frame"] = b64encode(frame).decode("ascii")
                        reply.put((200, result))
                    reply = None
            finally:
                context.close()
        if reply is not None:
            reply.put((200, {"state": "signed_in" if action == "verify-finish" else "closed"}))
            reply = None
    except Exception:
        # Browser exceptions may contain typed input. Do not log or return them.
        if reply is None:
            try:
                _, reply = commands.get_nowait()
            except Empty:
                pass
        if reply is not None:
            reply.put((503, {"error": "远程验证窗口暂不可用。"}))
    finally:
        with SESSION_LOCK:
            ACTIVE = None
            LOCK.release()
        if submission is not None:
            submission[0].put(submission[1])
