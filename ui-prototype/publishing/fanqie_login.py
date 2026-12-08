"""Sign in to the Fanqie writer console with a dedicated browser profile."""

import json
import re
import subprocess
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from urllib.parse import urlsplit

WRITER_HOME = "https://fanqienovel.com/main/writer/home"
LOCK = Lock()


def saved_fanqie_credentials(path, credentials=None):
    # Bind encrypted credentials to this Linux service user.
    name = "wal-fanqie"
    if credentials is None:
        plaintext = subprocess.run(
            ["systemd-creds", "--user", f"--name={name}", "decrypt", str(path), "-"],
            capture_output=True, check=True, timeout=5,
        ).stdout
        return json.loads(plaintext)
    encrypted = subprocess.run(
        ["systemd-creds", "--user", "--with-key=host", f"--name={name}", "encrypt", "-", "-"],
        input=json.dumps(credentials).encode(), capture_output=True, check=True, timeout=5,
    ).stdout
    with NamedTemporaryFile(dir=path.parent, delete=False) as temporary:
        temporary.write(encrypted)
    try:
        Path(temporary.name).replace(path)
    finally:
        Path(temporary.name).unlink(missing_ok=True)


def check_writer_page(page):
    # Treat the account as signed in only when the writer console is visible.
    url = urlsplit(page.url)
    if url.scheme != "https" or url.hostname != "fanqienovel.com":
        return "verification_required"
    if url.path.rstrip("/") == "/main/writer/login":
        return "login_required"
    if url.path.startswith("/main/writer/"):
        body = page.locator("body").inner_text(timeout=5000)
        if "工作台" in body or "作品管理" in body:
            return "signed_in"
    return "unconfirmed"


def login_feedback(page):
    # Report only recognized visible messages, without echoing account details.
    body = page.locator("body").inner_text(timeout=5000)
    if re.search(r"密码(?:错误|不正确)|账号或密码(?:错误|不正确)|账号不存在|用户不存在", body):
        return "credentials_rejected", "番茄提示账号或密码有误。"
    if re.search(r"操作频繁|尝试次数过多|请稍后再试", body):
        return "rate_limited", "番茄提示尝试过于频繁，请稍后再试。"
    if re.search(r"输入(?:短信|手机)?验证码|获取验证码|验证码已发送|发送到.{0,18}(?:手机|邮箱)", body):
        return "verification_required", "番茄要求输入验证码，当前自动登录流程尚未接入验证码输入。"
    if re.search(r"安全验证|拖动滑块|请完成验证|请完成安全检查|请进行人机验证", body) or any(
        re.search(r"captcha|verifycenter", urlsplit(frame.url).netloc + urlsplit(frame.url).path, re.I)
        for frame in page.frames if frame != page.main_frame
    ):
        return "verification_required", "番茄显示了安全验证，需要在站点上完成。"
    if re.search(r"请扫码|请使用.{0,12}扫码", body):
        return "verification_required", "番茄要求扫码确认登录。"
    return "unconfirmed", "密码提交后仍停留在登录页，番茄没有显示可识别的原因。"


def fanqie_session(profile, account=None, password=None):
    # Serialize access to the Chromium profile and keep credentials in memory.
    try:
        from playwright.sync_api import Error, TimeoutError, sync_playwright
    except ImportError:
        return {"state": "unavailable", "message": "服务器尚未配置番茄浏览器。"}
    if not LOCK.acquire(blocking=False):
        return {"state": "busy", "message": "已有番茄登录请求正在处理。"}
    try:
        profile.mkdir(mode=0o700, parents=True, exist_ok=True)
        if profile.is_symlink():
            raise OSError("Unexpected browser profile path")
        profile.chmod(0o700)
        with sync_playwright() as playwright:
            context = playwright.chromium.launch_persistent_context(profile, headless=True, timeout=15000)
            try:
                page = context.pages[0]
                response = page.goto(WRITER_HOME, wait_until="domcontentloaded", timeout=15000)
                if response is not None and response.status >= 400:
                    return {"state": "unavailable", "message": "番茄登录页面暂时无法访问。"}
                try:
                    page.wait_for_function(
                        """() => location.pathname.includes('/login') ||
                            /工作台|作品管理/.test(document.body?.innerText || '')""", timeout=6000
                    )
                except TimeoutError:
                    pass
                state = check_writer_page(page)
                used_credentials = False
                if state == "login_required" and account is not None:
                    page.get_by_text("密码登录", exact=True).click(timeout=5000)
                    page.get_by_placeholder("请输入手机号/邮箱", exact=True).fill(account, timeout=5000)
                    page.get_by_placeholder("请输入密码", exact=True).fill(password, timeout=5000)
                    consent = page.get_by_role("checkbox")
                    if not consent.is_checked():
                        consent.locator("..").locator(".arco-checkbox-mask").click(timeout=5000)
                    if not consent.is_checked():
                        return {"state": "unconfirmed", "message": "番茄协议勾选未成功，请检查登录页面。"}
                    page.get_by_role("button", name="登录", exact=True).click(timeout=5000)
                    used_credentials = True
                    try:
                        page.wait_for_function(
                            """() => !location.pathname.includes('/login') ||
                                /验证码|安全验证|密码错误|账号不存在|登录失败/.test(
                                    Array.from(document.querySelectorAll('[role="alert"], [role="dialog"]'))
                                        .map(node => node.innerText).join(' ')
                                )""",
                            timeout=7000,
                        )
                    except TimeoutError:
                        pass
                    state = check_writer_page(page)
                    if state == "login_required":
                        state, message = login_feedback(page)
                        return {"state": state, "message": message}
                messages = {
                    "signed_in": "已登录番茄作家后台。",
                    "login_required": "还未登录，或会话已过期。",
                    "verification_required": "番茄需要进一步验证。",
                    "unconfirmed": "尚未确认是否进入番茄工作台。",
                }
                return {"state": state, "message": messages[state], "usedCredentials": used_credentials}
            finally:
                context.close()
    except (Error, OSError):
        # Browser exceptions may include locator input. Return a fixed message.
        return {"state": "unavailable", "message": "番茄登录页面或浏览器暂不可用。"}
    finally:
        LOCK.release()
