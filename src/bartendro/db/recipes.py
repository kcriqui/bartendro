"""Load the bundled drinks (data/classics.toml) or another file in the same format.

Ingredients are matched to ones already in the database by name or alias (case-insensitive),
so loading into a database imported from an old bartendro.db reuses its bottles; brands listed
for an ingredient get linked to it (only if they aren't linked to something already). Drinks
that already exist (same name) are left alone, unless `update` and they came from this loader.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from functools import lru_cache
from importlib import resources
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import HAND_UNITS, STEPS, Drink, Ingredient, Kind, RecipeItem

SOURCE = "classics"
UNITS_ML = {"ml": 1.0, "cl": 10.0, "oz": 29.57}  # measured (pumped, or by hand for manual ingredients)
MIX_UNITS = ("parts", *UNITS_ML)  # part of the mix, scaled to the glass; the bundled file uses parts
MIXED_UNITS = "use parts or ml / cl / oz for the whole recipe, not both (an ml amount counts as that many parts)"


def mixes_parts_and_ml(units) -> bool:
    """Do these units of a recipe's mix lines use both parts ("parts" or "", as stored) and
    ml / cl / oz? Every mix line is a share of the glass, so 2 parts + 30 ml would be 2 : 30."""
    kinds = {"ml" if u in UNITS_ML else "parts" for u in units if u in ("", "parts") or u in UNITS_ML}
    return len(kinds) > 1
# HAND_UNITS (dash, leaf, wedge, tsp, ...): counted, always added by the guest


class RecipeFileError(Exception):
    pass


@dataclass
class LoadReport:
    counts: dict[str, int] = field(default_factory=lambda: {
        "drinks added": 0, "drinks updated": 0, "drinks already there": 0,
        "ingredients added": 0, "ingredients matched": 0, "brand links": 0})
    notes: list[str] = field(default_factory=list)


def bundled_path() -> Path:
    return Path(str(resources.files("bartendro") / "data" / "classics.toml"))


def read(path: str | Path | None = None) -> dict:
    p = Path(path) if path else bundled_path()
    try:
        data = tomllib.loads(p.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise RecipeFileError(f"{p}: {e}") from e
    _validate(data, p)
    return data


def bundled_count() -> int:
    """How many drinks the bundled file has, for the button on Admin > Drinks. The file is read
    again only when it has changed: reading and checking it takes 43 ms on a Pi 3B+."""
    p = bundled_path()
    return _count(p, p.stat().st_mtime_ns)


@lru_cache(maxsize=2)
def _count(path: Path, _changed: int) -> int:
    return len(read(path).get("drink", []))


def _validate(data: dict, p: Path) -> None:
    names, manual = set(), set()
    for ing in data.get("ingredient", []):
        if not ing.get("name"):
            raise RecipeFileError(f"{p}: an [[ingredient]] has no name")
        if ing.get("kind", "other") not in {k.value for k in Kind} | {"alcohol"}:
            raise RecipeFileError(f"{p}: {ing['name']}: unknown kind {ing['kind']!r}")
        names.add(ing["name"].lower())
        if ing.get("manual"):
            manual.add(ing["name"].lower())
    for ing in data.get("ingredient", []):
        if ing.get("generic") and ing["generic"].lower() not in names:
            raise RecipeFileError(f"{p}: {ing['name']}: generic {ing['generic']!r} is not an [[ingredient]]")
    for d in data.get("drink", []):
        if not d.get("name") or not d.get("ingredients"):
            raise RecipeFileError(f"{p}: a [[drink]] needs a name and ingredients")
        if len({str(i[2]).lower() for i in d["ingredients"] if len(i) >= 3}) != len(d["ingredients"]):
            raise RecipeFileError(f"{p}: {d['name']}: an ingredient is listed twice")
        for item in d["ingredients"]:
            if len(item) not in (3, 4):
                raise RecipeFileError(f"{p}: {d['name']}: ingredients are [amount, unit, name] "
                                      f"or [amount, unit, name, \"before\"/\"after\"]")
            amount, unit, name = item[:3]
            if len(item) == 4 and item[3] not in STEPS:
                raise RecipeFileError(f"{p}: {d['name']}: {name}: step must be before or after")
            if unit not in MIX_UNITS and unit not in HAND_UNITS:
                raise RecipeFileError(f"{p}: {d['name']}: unit {unit!r} "
                                      f"(use {', '.join([*MIX_UNITS, *HAND_UNITS])})")
            if not isinstance(amount, (int, float)) or amount <= 0:
                raise RecipeFileError(f"{p}: {d['name']}: bad amount {amount!r}")
            if name.lower() not in names:
                raise RecipeFileError(f"{p}: {d['name']}: {name!r} is not an [[ingredient]]")
        if mixes_parts_and_ml(i[1] for i in d["ingredients"]):
            raise RecipeFileError(f"{p}: {d['name']}: {MIXED_UNITS}")
        if not any(i[1] in MIX_UNITS and i[2].lower() not in manual for i in d["ingredients"]):
            raise RecipeFileError(f"{p}: {d['name']}: nothing for the pumps to pour")


EDITOR_UNITS = ["parts", *UNITS_ML, *HAND_UNITS]  # the unit choices in the drink editor


def row_line(amount: str, unit: str, step: str = "after") -> tuple[float | None, float | None, str, str]:
    """A drink-editor row -> (parts, amount, unit, step). "parts": a share of the mix; ml / cl /
    oz: parts in ml, amount kept as written; counted units (dash, leaf, fill, ...): not part of
    the mix. Raises ValueError for a bad amount or unit."""
    unit = unit.strip().lower() or "parts"
    step = step if step in STEPS else "after"
    if unit == "fill":
        return None, 1.0, "fill", step
    try:
        value = float(str(amount).strip())
    except ValueError:
        raise ValueError(f"amount {amount!r} isn't a number") from None
    if value <= 0:
        raise ValueError(f"amount {amount!r} must be more than 0")
    if unit == "parts":
        return value, None, "", step
    if unit in UNITS_ML:
        return value * UNITS_ML[unit], value, unit, step
    if unit in HAND_UNITS:
        return None, value, unit, step
    raise ValueError(f"unit {unit!r}: use one of {', '.join(EDITOR_UNITS)}")


def _norm(name: str) -> str:
    return " ".join(name.lower().split())


def load(session: Session, path: str | Path | None = None, update: bool = False) -> LoadReport:
    """Add the drinks in `path` (default: the bundled file) to the database and commit."""
    data = read(path)
    report = LoadReport()
    by_name = {_norm(i.name): i for i in session.scalars(select(Ingredient))}

    resolved: dict[str, Ingredient] = {}
    for spec in data.get("ingredient", []):
        found = None
        for candidate in [spec["name"], *spec.get("aliases", [])]:
            found = by_name.get(_norm(candidate))
            if found:
                break
        if found:
            report.counts["ingredients matched"] += 1
            if _norm(found.name) != _norm(spec["name"]):
                report.notes.append(f"using your {found.name!r} for {spec['name']!r}")
        else:
            kind = spec.get("kind", "other")
            abv = float(spec.get("abv", 0))
            found = Ingredient(name=spec["name"], kind=Kind.OTHER if kind == "alcohol" else Kind(kind),
                               abv=abv, alcoholic=bool(spec.get("alcoholic", abv > 0 or kind == "alcohol")),
                               manual=bool(spec.get("manual", False)),
                               on_hand=bool(spec.get("on_hand", False)))  # else tick it in Admin
            session.add(found)
            by_name[_norm(found.name)] = found
            report.counts["ingredients added"] += 1
        resolved[_norm(spec["name"])] = found
    session.flush()

    for spec in data.get("ingredient", []):
        generic = resolved[_norm(spec["name"])]
        if spec.get("generic"):  # e.g. Tequila, Reposado -> Tequila
            parent = resolved[_norm(spec["generic"])]
            if generic.generic_id is None and not _is_ancestor(generic, parent):
                generic.generic = parent
        for brand in spec.get("brands", []):
            ing = by_name.get(_norm(brand))
            if ing is None or ing is generic or ing.generic_id is not None:
                continue
            if _is_ancestor(ing, generic):  # don't create a loop
                continue
            ing.generic = generic
            report.counts["brand links"] += 1
            report.notes.append(f"{ing.name} is now a brand of {generic.name}")

    existing = {_norm(d.name): d for d in session.scalars(select(Drink))}
    for spec in data.get("drink", []):
        drink = next((existing[_norm(n)] for n in [spec["name"], *spec.get("aliases", [])]
                      if _norm(n) in existing), None)
        if drink is not None and not (update and drink.source == SOURCE):
            report.counts["drinks already there"] += 1
            continue
        if drink is None:
            drink = Drink(name=spec["name"], enabled=True, source=SOURCE,
                          popular=bool(spec.get("popular", False)))
            session.add(drink)
            report.counts["drinks added"] += 1
        else:
            report.counts["drinks updated"] += 1
        drink.description = spec.get("description", "")
        drink.instructions = spec.get("instructions", "")
        drink.finish = spec.get("finish", "")
        drink.glass = spec.get("glass", "")
        # Ratios, like the old bot's recipes: every drink pours the bot's glass size
        # (option drink_size); the size buttons still scale it.
        drink.size_ml = None
        drink.items.clear()
        session.flush()  # delete the old rows first: (drink, ingredient) is unique
        drink.items = [_item(resolved[_norm(item[2])], item, n) for n, item in enumerate(spec["ingredients"])]
    session.commit()
    return report


def _item(ing: Ingredient, item: list, position: int) -> RecipeItem:
    """[amount, unit, name(, step)] -> a recipe line: parts as they are, ml / cl / oz as ml
    parts (amount kept as written), counted units not part of the mix."""
    amount, unit = float(item[0]), item[1]
    step = item[3] if len(item) == 4 else "after"
    if unit == "parts":
        return RecipeItem(ingredient=ing, parts=amount, amount=None, unit="", step=step, position=position)
    return RecipeItem(ingredient=ing, parts=amount * UNITS_ML[unit] if unit in UNITS_ML else None,
                      amount=amount, unit=unit, step=step, position=position)


def _is_ancestor(candidate: Ingredient, of: Ingredient) -> bool:
    """Is `candidate` already `of` or one of its generics (Whiskey for Scotch)?"""
    ing, depth = of, 0
    while ing is not None and depth < 10:
        if ing is candidate:
            return True
        ing, depth = ing.generic, depth + 1
    return False
