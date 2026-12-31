"""Typed settings stored in the `option` table. Defaults and names from ui/bartendro/options.py;
missing keys read as their default, so a new option needs no migration."""

from __future__ import annotations

import hashlib
import hmac
import os

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Option

DEFAULTS: dict[str, bool | int | str] = {
    "use_liquid_level_sensors": False,
    "must_login_to_dispense": False,
    "login_name": "bartendro",
    "login_password_hash": "",  # empty: no admin password, Admin is open (see set_password)
    "metric": False,
    "drink_size": 150,      # ml
    "taster_size": 30,      # ml
    "shot_size": 30,        # ml
    "test_dispense_ml": 10,
    "min_pump_ml": 1,       # smaller pumped amounts are added by hand instead, if on hand
    "show_strength": True,
    "show_tartness": True,  # New: sweeter / tarter buttons, on drinks with a sweet or tart ingredient
    "show_size": True,
    "show_taster": True,    # the old default was off; David missed the button
    "strength_steps": 2,
    "use_shotbot_ui": True,  # the Shots page (the old default was off)
    "show_feeling_lucky": False,  # a button on the menu that opens a random drink
    # New: how a drink's pumps share the pour (hw.driver.pour_schedule). "matched": every pump
    # starts at once, each at the speed that makes it finish with the longest; "pulsed": the
    # shorter pours in bursts spread over the longest; "together": they start late and all end
    # together; "off": all start at once (the old app - the top of the glass is the longest pour).
    "pour_mixing": "matched",
    "pour_pulses": 6,
    "pump_ticks_per_second": 27,  # unmeasured pumps' speed at full speed, for timing (26-29 dry)
    # New: the fastest a pump runs for drinks and shots (PWM duty 128-255; priming and cleaning
    # always run at full speed). The old app ran at 255, which splashes.
    "pump_max_speed": 192,
    # New: time every pump at a few speeds while cleaning, for matched pours (Admin > Dispensers
    # shows the result). Off: cleaning is the old 10 s at full speed.
    "calibrate_when_cleaning": True,
}

CHOICES: dict[str, tuple[str, ...]] = {"pour_mixing": ("matched", "pulsed", "together", "off")}


def parse(key: str, text: str) -> bool | int | str:
    default = DEFAULTS[key]
    if isinstance(default, bool):
        return text.strip().lower() in ("1", "true", "yes", "on")
    if isinstance(default, int):
        return int(float(text))
    if key in CHOICES and text not in CHOICES[key]:
        raise ValueError(f"{key} must be one of {', '.join(CHOICES[key])}")
    return text


def _format(value: bool | int | str) -> str:
    if isinstance(value, bool):
        return "1" if value else "0"
    return str(value)


def _value(key: str, stored: str | None) -> bool | int | str:
    """An option's value from what the table holds for it: its default if it holds nothing, or
    something that can't be read as the option's type."""
    if stored is None:
        return DEFAULTS[key]
    try:
        return parse(key, stored)
    except ValueError:
        return DEFAULTS[key]


def get(session: Session, key: str) -> bool | int | str:
    if key not in DEFAULTS:
        raise KeyError(f"unknown option {key!r}")
    row = session.get(Option, key)
    return _value(key, None if row is None else row.value)


def get_all(session: Session) -> dict[str, bool | int | str]:
    """Every option, in one read of the table: asking for them one by one is a query each, and
    that was half the time of a simple page on a Pi 3B+ (33 ms; this takes 2)."""
    stored = dict(session.execute(select(Option.key, Option.value)).all())
    return {key: _value(key, stored.get(key)) for key in DEFAULTS}


def set(session: Session, key: str, value: bool | int | str) -> None:
    if key not in DEFAULTS:
        raise KeyError(f"unknown option {key!r}")
    value = parse(key, _format(value))  # validate / normalise the type
    row = session.get(Option, key)
    if row is None:
        session.add(Option(key=key, value=_format(value)))
    else:
        row.value = _format(value)


# The old app kept the admin password in plain text; it is stored hashed now.
def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"scrypt${salt.hex()}${digest.hex()}"


def check_password(session: Session, password: str) -> bool:
    stored = str(get(session, "login_password_hash"))
    try:
        scheme, salt, digest = stored.split("$")
    except ValueError:
        return False
    if scheme != "scrypt":
        return False
    test = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1)
    return hmac.compare_digest(test.hex(), digest)


def set_password(session: Session, password: str) -> None:
    """An empty one removes it: Admin is open again."""
    set(session, "login_password_hash", hash_password(password) if password else "")
