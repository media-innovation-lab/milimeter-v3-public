"""Require one team password for all members before opening the shared tracker."""

from collections import deque
import hashlib
import hmac
import os
import re
from threading import Lock
from time import monotonic
import unicodedata

import streamlit as st
from registry import Registry, new_id
from model import actor_name


def secret(k):
    if os.getenv(k):
        return os.environ[k].strip()
    try:
        return str(st.secrets.get(k, "")).strip()
    except (KeyError, FileNotFoundError):
        return ""


_VERIFIER = re.compile(r"pbkdf2_sha256\$600000\$([0-9a-f]{32})\$([0-9a-f]{64})")
_attempts = deque()
_attempt_lock = Lock()


def settings():
    return secret("MILIMETER_DATABASE_URL"), secret("MILIMETER_PASSWORD_HASH")


def configured(cfg):
    url, verifier = cfg
    return bool(url and _VERIFIER.fullmatch(verifier))


def revision(cfg):
    # A change to either setting revokes the session on its next use.
    return hashlib.sha256("\0".join(cfg).encode("utf-8")).digest()


def check_password(candidate, verifier):
    match = _VERIFIER.fullmatch(verifier)
    if not match or not isinstance(candidate, str) or not 15 <= len(candidate) <= 256:
        return False
    password = unicodedata.normalize("NFC", candidate)
    if len(password) < 15:
        return False
    actual = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), bytes.fromhex(match.group(1)), 600_000
    )
    return hmac.compare_digest(actual, bytes.fromhex(match.group(2)))


def permit_attempt(s):
    # Process-wide burst limit plus a tighter limit in each session.
    with _attempt_lock:
        now = monotonic()
        local = [t for t in s.get("_attempt_times", ()) if now - t < 60]
        while _attempts and now - _attempts[0] >= 60:
            _attempts.popleft()
        if len(local) >= 5 or len(_attempts) >= 60:
            return False
        _attempts.append(now)
        s["_attempt_times"] = local + [now]
        return True


class Approval:
    """Server-only, scoped to this browser session. No password stored."""

    def __init__(self, cfg):
        self.revision = revision(cfg)
        self.revoked = False

    def current(self, cfg):
        if self.revoked or not hmac.compare_digest(self.revision, revision(cfg)):
            self.revoked = True
            return False
        return True


def signed_in():
    approval = st.session_state.get("_approval")
    return bool(
        st.session_state.get("actor")
        and isinstance(approval, Approval)
        and approval.current(settings())
    )


def guarded_download(build):
    # The deferred download runs on a worker thread without session_state.
    if not signed_in():
        raise PermissionError("Please reopen the workspace.")
    approval = st.session_state["_approval"]

    def download():
        if not approval.current(settings()):
            raise PermissionError("Please reopen the workspace.")
        data = build()
        if not approval.current(settings()):
            raise PermissionError("Please reopen the workspace.")
        return data

    return download


def clear_access():
    s = st.session_state
    approval = s.get("_approval")
    if isinstance(approval, Approval):
        approval.revoked = True
    s.clear()


def _unlock():
    s = st.session_state
    candidate = s.pop("_password_entry", "")
    cfg = settings()
    if not configured(cfg):
        return
    if not permit_attempt(s):
        s["_auth_message"] = "Too many attempts. Please wait a minute and try again."
    elif not check_password(candidate, cfg[1]):
        s["_auth_message"] = "That password didn’t work. Check with your coordinator and try again."
    else:
        clear_access()
        s["_approval"] = Approval(cfg)


def password_form():
    _, center, _ = st.columns([1, 1.55, 1])
    with center:
        with st.container(border=True, key="team_unlock"):
            st.html("""<div class="mil-access"><svg width="19" height="19" viewBox="0 0 24 24"
            fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
            <rect x="5" y="10" width="14" height="11" rx="2.5"/>
            <path d="M8 10V7a4 4 0 0 1 8 0v3M12 14v3"/></svg> TEAM ACCESS</div>""")
            st.subheader("Unlock the workspace")
            st.write("Enter the shared password to open the MIL and TSCS manuscript tracker.")
            with st.form("unlock_form", clear_on_submit=True, border=False):
                st.text_input(
                    "Team password",
                    type="password",
                    max_chars=256,
                    key="_password_entry",
                    autocomplete="current-password",
                )
                st.form_submit_button("Unlock", type="primary", width="stretch", on_click=_unlock)
            message = st.session_state.pop("_auth_message", "")
            if message:
                st.error(message)
            st.caption("Need the password? Contact your team coordinator.")
    st.stop()


def access():
    s = st.session_state
    cfg = settings()
    url, _ = cfg
    if not configured(cfg):
        clear_access()
        st.info("The workspace is locked until the coordinator finishes setup.")
        st.stop()
    approval = s.get("_approval")
    if approval is not None and (not isinstance(approval, Approval) or not approval.current(cfg)):
        clear_access()
        approval = None
    if approval is None:
        password_form()
        st.stop()
    reg = Registry(url)
    mode = "Team workspace"
    if not s.get("actor"):
        _, center, _ = st.columns([1, 2.2, 1])
        with center:
            with st.container(border=True):
                st.subheader("Who’s working today?")
                st.caption("One shared tracker for all team members")
                st.write(
                    "Opening the tracker records your name and the time of your visit. "
                    "Everyone in this workspace can see the visit history."
                )
                with st.form("choose_name"):
                    name = st.text_input("Full name", placeholder="First and last name", max_chars=100)
                    if st.form_submit_button("Open tracker", type="primary", width="stretch"):
                        try:
                            actor = actor_name(name)
                            # A connection may drop after commit. Retry with the same event ID.
                            if s.get("_pending_name") != actor:
                                s._pending_name = actor
                                s._pending_visit = new_id()
                            reg.record_visit(actor, s._pending_visit)
                        except ValueError as exc:
                            st.error(str(exc))
                        except Exception:
                            st.error("We couldn't confirm your visit. Try opening the tracker again.")
                        else:
                            s.actor = actor
                            s.pop("_pending_name", None)
                            s.pop("_pending_visit", None)
                            st.rerun()
                st.caption(
                    "Everyone can view, edit and download shared work. Your name appears on uploads, edits and file requests."
                )
                st.button("Sign out", on_click=clear_access, key="lock_after_name")
        st.stop()
    return reg, mode
