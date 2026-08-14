"""
Mock bank back-office app — the target surface for the computer-use agent.

Deliberately old-school: server-rendered HTML, plain tables, no CSS
framework, no test IDs/data-* hooks, no client-side framework. Stands in
for the "legacy web app" case described in the assignment brief. Not a
real security boundary anywhere — this is a fake app for exercising
automation, not a system to harden.

Fault hooks (see FAULT_MODES below) let later milestones deterministically
trigger the runtime conditions a replay has to handle: not-found, forced
validation error, permission denial, an unexpected confirmation dialog, a
slow/hanging load, an outright app error, a session that's gone stale, and
(M9) an unrecognized full-page interstitial a recorded artifact has no
locator for at all — the scenario a human actually needs to unblock live,
as opposed to "dialog", which the replay engine already auto-dismisses on
its own (M6) since a JS confirm() is a generically handleable case.
They're driven by a global in-memory toggle set via /admin/fault, kept
separate from the app's real (also-implemented) business validation, e.g.
the $25 minimum deposit check.
"""

from __future__ import annotations

import asyncio
import secrets

from fastapi import FastAPI, Form, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.responses import HTMLResponse

from mock_bank import data

app = FastAPI(title="Mock Bank Back Office")
templates = Jinja2Templates(directory="mock_bank/templates")

# session_id -> username. In-memory only; resets on restart.
SESSIONS: dict[str, str] = {}

FAULT_MODES = {
    "none",
    "validation",
    "permission_denied",
    "dialog",
    "slow",
    "error",
    "session_expired",
    "interstitial",
}
FAULT = {"mode": "none"}

MIN_INITIAL_DEPOSIT = 25.00


def _current_user(request: Request) -> str | None:
    if FAULT["mode"] == "session_expired":
        return None
    sid = request.cookies.get("session_id")
    if not sid:
        return None
    return SESSIONS.get(sid)


def _require_login(request: Request) -> RedirectResponse | str:
    """Returns the username, or a redirect response if not logged in."""
    user = _current_user(request)
    if not user:
        return RedirectResponse(f"/login?next={request.url.path}", status_code=303)
    return user


# ---------------------------------------------------------------- routing --


@app.get("/")
def root(request: Request):
    if _current_user(request):
        return RedirectResponse("/search", status_code=303)
    return RedirectResponse("/login", status_code=303)


@app.get("/login", response_class=HTMLResponse)
def login_form(request: Request, next: str = "/search"):
    return templates.TemplateResponse(
        request, "login.html", {"next": next, "error": None}
    )


@app.post("/login", response_class=HTMLResponse)
def login_submit(request: Request, username: str = Form(...), password: str = Form(...), next: str = Form("/search")):
    # Fake auth: any non-empty username/password is accepted.
    if not username or not password:
        return templates.TemplateResponse(
            request, "login.html", {"next": next, "error": "Username and password are required."}
        )
    session_id = secrets.token_hex(16)
    SESSIONS[session_id] = username
    resp = RedirectResponse(next or "/search", status_code=303)
    resp.set_cookie("session_id", session_id, httponly=True)
    return resp


@app.get("/logout")
def logout(request: Request):
    sid = request.cookies.get("session_id")
    if sid:
        SESSIONS.pop(sid, None)
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie("session_id")
    return resp


@app.get("/search", response_class=HTMLResponse)
def search_form(request: Request):
    user = _require_login(request)
    if isinstance(user, RedirectResponse):
        return user
    return templates.TemplateResponse(request, "search.html", {"user": user})


@app.post("/search")
def search_submit(request: Request, member_id: str = Form(...)):
    user = _require_login(request)
    if isinstance(user, RedirectResponse):
        return user
    return RedirectResponse(f"/members/{member_id.strip()}", status_code=303)


@app.get("/members/{member_id}", response_class=HTMLResponse)
async def member_detail(request: Request, member_id: str, ack: str = "0"):
    user = _require_login(request)
    if isinstance(user, RedirectResponse):
        return user

    if FAULT["mode"] == "slow":
        await asyncio.sleep(6)
    if FAULT["mode"] == "error":
        raise RuntimeError("Simulated outright app error (core banking timeout)")

    member = data.MEMBERS.get(member_id)
    if member is None:
        return templates.TemplateResponse(
            request, "not_found.html", {"user": user, "member_id": member_id}
        )
    if member.restricted or FAULT["mode"] == "permission_denied":
        return templates.TemplateResponse(
            request, "permission_denied.html", {"user": user, "member_id": member_id}
        )
    if FAULT["mode"] == "interstitial" and ack != "1":
        # A full-page gate a recorded artifact has no locator for at all —
        # same URL path (so it doesn't trip the M7 allowlist), but the
        # member-detail table genuinely isn't in the DOM until acknowledged.
        # Stateless by design: no session flag, just the query param.
        return templates.TemplateResponse(
            request, "interstitial_gate.html", {"user": user, "member_id": member_id}
        )
    return templates.TemplateResponse(
        request, "member_detail.html", {"user": user, "member": member}
    )


@app.get("/members/{member_id}/open-subaccount", response_class=HTMLResponse)
def open_subaccount_form(request: Request, member_id: str):
    user = _require_login(request)
    if isinstance(user, RedirectResponse):
        return user
    member = data.MEMBERS.get(member_id)
    if member is None or member.restricted:
        return RedirectResponse(f"/members/{member_id}", status_code=303)
    return templates.TemplateResponse(
        request,
        "open_subaccount.html",
        {"user": user, "member": member, "error": None, "account_type": "Savings", "initial_deposit": ""},
    )


@app.post("/members/{member_id}/open-subaccount", response_class=HTMLResponse)
def open_subaccount_submit(
    request: Request,
    member_id: str,
    account_type: str = Form(...),
    initial_deposit: str = Form(...),
):
    user = _require_login(request)
    if isinstance(user, RedirectResponse):
        return user
    member = data.MEMBERS.get(member_id)
    if member is None or member.restricted:
        return RedirectResponse(f"/members/{member_id}", status_code=303)

    def _rerender_with_error(message: str):
        return templates.TemplateResponse(
            request,
            "open_subaccount.html",
            {
                "user": user,
                "member": member,
                "error": message,
                "account_type": account_type,
                "initial_deposit": initial_deposit,
            },
        )

    if FAULT["mode"] == "validation":
        return _rerender_with_error(
            "Validation error: the core system rejected this deposit amount. Please re-enter and retry."
        )

    try:
        deposit_amount = float(initial_deposit)
    except ValueError:
        return _rerender_with_error("Initial deposit must be a number.")

    if deposit_amount < MIN_INITIAL_DEPOSIT:
        return _rerender_with_error(f"Initial deposit must be at least ${MIN_INITIAL_DEPOSIT:.2f}.")

    return templates.TemplateResponse(
        request,
        "confirm_subaccount.html",
        {
            "user": user,
            "member": member,
            "account_type": account_type,
            "initial_deposit": f"{deposit_amount:.2f}",
            "confirm_dialog_fault": FAULT["mode"] == "dialog",
        },
    )


@app.post("/members/{member_id}/open-subaccount/confirm", response_class=HTMLResponse)
def open_subaccount_confirm(
    request: Request,
    member_id: str,
    account_type: str = Form(...),
    initial_deposit: str = Form(...),
):
    user = _require_login(request)
    if isinstance(user, RedirectResponse):
        return user
    member = data.MEMBERS.get(member_id)
    if member is None or member.restricted:
        return RedirectResponse(f"/members/{member_id}", status_code=303)

    deposit_amount = float(initial_deposit)
    account_number = data.next_account_number()
    member.sub_accounts.append(
        data.SubAccount(account_number=account_number, account_type=account_type, initial_deposit=deposit_amount)
    )
    return templates.TemplateResponse(
        request,
        "success.html",
        {
            "user": user,
            "member": member,
            "account_number": account_number,
            "account_type": account_type,
            "initial_deposit": f"{deposit_amount:.2f}",
        },
    )


# ---------------------------------------------------------- admin / fault --
# Not part of the app a human teller would see — a side channel later
# milestones' test harness uses to deterministically inject fault
# conditions before a discovery or replay run.


@app.get("/admin/fault", response_class=HTMLResponse)
def admin_fault_view(request: Request):
    return templates.TemplateResponse(
        request, "admin_fault.html", {"modes": sorted(FAULT_MODES), "current": FAULT["mode"]}
    )


@app.post("/admin/fault")
def admin_fault_set(mode: str = Form(...)):
    if mode not in FAULT_MODES:
        return RedirectResponse("/admin/fault", status_code=303)
    FAULT["mode"] = mode
    return RedirectResponse("/admin/fault", status_code=303)


@app.post("/admin/reset")
def admin_reset():
    data.reset()
    SESSIONS.clear()
    FAULT["mode"] = "none"
    return RedirectResponse("/admin/fault", status_code=303)
