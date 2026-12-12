"""Browser + SSO access to the Red Hat Customer Portal (access.redhat.com).

Vendored subset of the personal rhkb tool (launch / api_get / is_restricted /
login_and_wait / article_id) so docs-url-check is self-contained. The portal
KB frontend (a Nuxt SPA at /kb/<id>) is auth-walled and Akamai-blocked for
non-browser clients, so everything goes through a real Chrome with a
persistent profile that keeps the SSO session across runs.
"""

import re
import sys
import time
from pathlib import Path

# Shared with the personal rhkb/rhcase tools on purpose: one SSO session for
# all of them (which also means only one of them can run at a time - the
# profile has a SingletonLock).
PROFILE_DIR = Path.home() / ".cache" / "rhkb-chrome-profile"
API_URL = "https://access.redhat.com/kb/api/data"
LOGIN_URL = "https://access.redhat.com/login"
LOGIN_TIMEOUT_S = 600
POLL_INTERVAL_S = 2


def article_id(arg: str) -> str:
    m = re.search(r"(?:kb|solutions|articles)/(\d+)", arg)
    if m:
        return m.group(1)
    if re.fullmatch(r"\d+", arg):
        return arg
    sys.exit(f"error: cannot extract an article ID from {arg!r}")


def api_get(context, aid: str):
    resp = context.request.get(f"{API_URL}?route=/kb/{aid}")
    if resp.status != 200:
        return {"_status": resp.status}
    try:
        return resp.json()
    except Exception:
        return {"_status": resp.status, "_parse_error": True}


def is_restricted(data: dict) -> bool:
    user = data.get("userData") or {}
    return bool(user.get("contentRestricted", True)) or "kbase" not in data


def _minimize_window(ctx) -> bool:
    """Minimize the context's Chrome window via CDP (Browser.setWindowBounds).
    --start-minimized is ignored on Wayland desktops; CDP works everywhere."""
    try:
        if not ctx.pages:
            return False
        sess = ctx.new_cdp_session(ctx.pages[0])
        try:
            info = sess.send("Target.getTargetInfo")
            target_id = info["targetInfo"]["targetId"]
        except Exception:
            targets = sess.send("Target.getTargets")["targetInfos"]
            target_id = next((t["targetId"] for t in targets
                              if t["type"] == "page"), None)
            if not target_id:
                return False
        win = sess.send("Browser.getWindowForTarget", {"targetId": target_id})
        sess.send("Browser.setWindowBounds",
                  {"windowId": win["windowId"],
                   "bounds": {"windowState": "minimized"}})
        return True
    except Exception:
        return False


def launch(pw, headless: bool, minimized: bool = True):
    """Launch the shared Chrome profile (system Chrome via channel="chrome").
    Headful windows start minimized unless minimized=False - the SSO login
    flow needs a visible window."""
    args = ["--no-first-run", "--no-default-browser-check"]
    if minimized and not headless:
        args.append("--start-minimized")
    ctx = pw.chromium.launch_persistent_context(
        str(PROFILE_DIR),
        channel="chrome",
        headless=headless,
        args=args,
    )
    if minimized and not headless:
        if not _minimize_window(ctx):
            # no page yet - minimize as soon as the first one opens
            ctx.once("page", lambda _pg: _minimize_window(ctx))
    return ctx


def fill_username(page, username: str) -> int:
    """Auto-fill the SSO username into every visible, empty username field.

    The Red Hat SSO page carries several same-named inputs (main form plus
    alternate flows); filling all visible+empty ones is idempotent and
    covers whichever step is currently shown (also re-fills if the form
    re-appears after a session-expired re-login).
    """
    n = 0
    try:
        # fill happens in the page so it is visible in the real window too
        n = page.evaluate(
            """u => {
                let c = 0;
                for (const e of document.querySelectorAll(
                        'input[name="username"]')) {
                    if (e.offsetParent && !e.value) {
                        e.value = u;
                        e.dispatchEvent(new Event('input', {bubbles: true}));
                        c++;
                    }
                }
                return c;
            }""", username)
    except Exception:
        pass
    return n


def login_and_wait(pw, aid: str, sso_user: str = None) -> dict:
    """Open a visible Chrome on the SSO login page; poll until logged in.

    sso_user is mandatory at login time (arg --sso-user or env
    RHKB_SSO_USER): the username is auto-filled on the SSO form; the
    password and 2FA are always entered by the human.
    """
    if not sso_user:
        sys.exit(
            "error: SSO login needed (session missing/expired) but no "
            "--sso-user given; re-run with --sso-user <your Red Hat username> "
            "or set RHKB_SSO_USER in the environment")
    print(
        f"[docs-url-check] session missing/expired for kb/{aid} -> "
        "opening Chrome on the Red Hat login page.\n"
        "[docs-url-check] log in there (SSO/2FA); this script continues "
        "automatically.",
        file=sys.stderr,
    )
    context = launch(pw, headless=False, minimized=False)  # user must see it
    try:
        page = context.new_page()
        target = f"{LOGIN_URL}?redirectTo=/kb/{aid}" if aid else LOGIN_URL
        page.goto(target)
        filled_total = 0
        deadline = time.monotonic() + LOGIN_TIMEOUT_S
        while time.monotonic() < deadline:
            time.sleep(POLL_INTERVAL_S)
            n = fill_username(page, sso_user)
            if n and filled_total == 0:
                print(f"[docs-url-check] username auto-filled ({sso_user}); "
                      "enter your password + 2FA in the Chrome window.",
                      file=sys.stderr)
            filled_total += n
            try:
                data = api_get(context, aid)
            except Exception:
                data = {}
            if not is_restricted(data):
                print("[docs-url-check] login detected, continuing.",
                      file=sys.stderr)
                return data
            if not context.pages:
                print("[docs-url-check] browser closed before login; "
                      "aborting.", file=sys.stderr)
                sys.exit(1)
        print("[docs-url-check] timed out waiting for login; aborting.",
              file=sys.stderr)
        sys.exit(1)
    finally:
        context.close()
