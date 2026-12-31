"""The optional admin password. None set (how a bot starts): Admin is open to everyone on the
bot's Wi-Fi. One set (Admin > Options, or `bartendro-db set-password`): the Admin pages, and the API
calls their buttons make, need a login. Guests never do: the menu, drinks and shots stay open.

A router with `dependencies=[AdminOnly]` is behind the login. Logging in leaves a signed cookie,
good for LOGIN_HOURS; its key is the stored hash, so a new password logs every screen out, and a
restart of the app doesn't.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import threading
import time
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from ..db import options
from .site import Site, SiteDep

log = logging.getLogger(__name__)

LOGIN_COOKIE = "admin_login"
LOGIN_HOURS = 12           # a party's length: a tablet left logged in doesn't stay so for ever
WRONG_GUESS_SECONDS = 1.0  # one guess at a time, and this long for a wrong one

_checking = threading.Lock()  # checking a password is slow on purpose: never let guesses use up the Pi

router = APIRouter()


def _signature(stored_hash: str, until: str) -> str:
    return hmac.new(stored_hash.encode(), f"admin until {until}".encode(), hashlib.sha256).hexdigest()


def _stored_hash(s: Session) -> str:
    return str(options.get(s, "login_password_hash"))


def _log_in(request: Request, response: RedirectResponse, stored_hash: str) -> None:
    until = str(int(time.time()) + LOGIN_HOURS * 3600)
    # SameSite: another website can't make a logged-in browser press the bot's buttons
    response.set_cookie(LOGIN_COOKIE, f"{until}.{_signature(stored_hash, until)}", max_age=LOGIN_HOURS * 3600,
                        httponly=True, samesite="lax", secure=request.url.scheme == "https")


def is_admin(request: Request, site: Site) -> bool:
    """Whether this browser may use Admin: no password is set, or it has logged in."""
    stored = str(site.kept().opts["login_password_hash"])  # follows every change, also the command's
    if not stored:
        return True
    until, _, signature = request.cookies.get(LOGIN_COOKIE, "").partition(".")
    return (until.isascii() and until.isdigit() and len(until) <= 12 and int(until) > time.time()
            and hmac.compare_digest(signature.encode(), _signature(stored, until).encode()))


def _admin_only(request: Request, site: SiteDep) -> None:
    if is_admin(request, site):
        return
    path = request.url.path
    from_script = request.headers.get("content-type", "").startswith("application/json")
    if not path.startswith("/admin") or from_script:
        raise HTTPException(401, "Log in to Admin first")
    back = path + (f"?{request.url.query}" if request.url.query else "") if request.method == "GET" else "/admin"
    raise HTTPException(303, "Log in to Admin first", headers={"Location": f"/admin/login?next={quote(back, safe='/')}"})


AdminOnly = Depends(_admin_only)


def _back_to(address: str) -> str:
    """Where to go after the login: a page of Admin, never another website."""
    path = address.partition("?")[0]
    return address if path == "/admin" or path.startswith("/admin/") else "/admin"


@router.get("/admin/login")
def login_page(request: Request, site: SiteDep, next: str = "/admin"):
    if is_admin(request, site):
        return RedirectResponse(_back_to(next), status_code=303)
    return site.page(request, "admin/login.html", next=_back_to(next), error="")


@router.post("/admin/login")
def log_in(request: Request, site: SiteDep, password: Annotated[str, Form()] = "",
           next: Annotated[str, Form()] = "/admin"):
    back = _back_to(next)
    if is_admin(request, site):
        return RedirectResponse(back, status_code=303)
    error, status = "Someone else is logging in right now. Try again in a moment.", 429
    if _checking.acquire(blocking=False):
        try:
            with site.sessions() as s:
                stored, right = _stored_hash(s), options.check_password(s, password)
            if right:
                response = RedirectResponse(back, status_code=303)
                _log_in(request, response, stored)
                return response
            log.warning("Admin: wrong password from %s", request.client.host if request.client else "?")
            error, status = "That's not the password.", 401
            time.sleep(WRONG_GUESS_SECONDS)
        finally:
            _checking.release()
    response = site.page(request, "admin/login.html", next=back, error=error)
    response.status_code = status
    return response


@router.post("/admin/logout")
def log_out():
    response = RedirectResponse("/", status_code=303)
    response.delete_cookie(LOGIN_COOKIE)
    return response


@router.post("/admin/password", dependencies=[AdminOnly])
def set_password(request: Request, site: SiteDep, password: Annotated[str, Form()] = "",
                 again: Annotated[str, Form()] = ""):
    """Set, change or (both fields empty) remove the admin password. Every other screen is logged out."""
    if not site.allow_uploads:  # open to the internet: a visitor could lock everyone else out
        raise HTTPException(403, "not on this copy")
    if password != again:
        return RedirectResponse("/admin/options?saved=differ#password", status_code=303)
    with site.sessions() as s:
        options.set_password(s, password)
        s.commit()
        stored = _stored_hash(s)
    log.info("Admin: password %s", "set" if stored else "removed, Admin is open")
    response = RedirectResponse(f"/admin/options?saved={'set' if stored else 'removed'}#password", status_code=303)
    if stored:
        _log_in(request, response, stored)
    else:
        response.delete_cookie(LOGIN_COOKIE)
    return response
