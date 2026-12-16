"""Admin > Drinks: the list, loading the bundled recipes, the bottle planner and the drink editor."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from ..db import recipes
from ..db.menu import (
    NON_ALCOHOLIC,
    can_make,
    categories_of,
    category_of,
    load_drinks,
    missing_for,
    pumped_and_on_hand,
    suggest_bottles,
)
from ..db.models import Drink, Ingredient, RecipeItem
from .site import SiteDep, field, one_line

BLANK_EDITOR_ROWS = 2  # empty ingredient rows the editor starts with

router = APIRouter()


@router.get("/admin/drinks")
def admin_drinks(request: Request, site: SiteDep):
    with site.sessions() as s:
        drinks = s.scalars(select(Drink)
                           .options(selectinload(Drink.items).selectinload(RecipeItem.ingredient))
                           .order_by(func.lower(Drink.name))).all()
        pumped, on_hand = pumped_and_on_hand(s, site.bot.dispenser_count)
        names = dict(s.execute(select(Ingredient.id, Ingredient.name)).all())
        rows = []  # (drink, its menu sections, why it is or isn't on the menu)
        for d in drinks:
            if can_make(d, pumped, on_hand):
                state = "on the menu" if d.enabled else "switched off"
            else:
                missing = sorted(names[i] for i, _ in missing_for(d, pumped, on_hand))
                state = "needs " + ", ".join(missing) if missing else "nothing to pump"
            rows.append((d, ", ".join(categories_of(d)), state))
        n_classics = len(recipes.read().get("drink", []))
        return site.page(request, "admin/drinks.html", rows=rows, n_classics=n_classics,
                         loaded=request.query_params.get("loaded"))


@router.post("/admin/recipes/load")
def load_recipes(site: SiteDep):
    with site.sessions() as s:
        report = recipes.load(s)
    return RedirectResponse(f"/admin/drinks?loaded={report.counts['drinks added']}", status_code=303)


@router.get("/admin/plan")
def admin_plan(request: Request, site: SiteDep, pumps: int = 3):
    pumps = max(1, min(15, pumps))
    with site.sessions() as s:
        bottles, drinks = suggest_bottles(s, pumps)
        return site.page(request, "admin/plan.html", pumps=pumps, bottles=bottles, drinks=drinks)


# ---------------------------------------------------------------- the editor

@router.get("/admin/drink/{drink_id}")
def admin_drink(request: Request, drink_id: str, site: SiteDep):
    with site.sessions() as s:
        if drink_id == "new":
            drink = Drink(name="", enabled=True, popular=False, items=[])
        else:
            drink = s.get(Drink, int(drink_id))
        if drink is None:
            return RedirectResponse("/admin/drinks", status_code=303)
        ingredients = s.scalars(select(Ingredient).order_by(func.lower(Ingredient.name))).all()
        categories = sorted({category_of(d) for d in load_drinks(s, enabled_only=False)} | {NON_ALCOHOLIC})
        return site.page(request, "admin/drink.html", drink=drink, ingredients=ingredients,
                         categories=categories, units=recipes.EDITOR_UNITS, blank_rows=BLANK_EDITOR_ROWS,
                         created=request.query_params.get("created", ""))


@router.post("/admin/drink/{drink_id}")
async def save_drink(request: Request, drink_id: str, site: SiteDep):
    form = await request.form()
    with site.sessions() as s:
        if form.get("delete"):
            if drink_id != "new" and (d := s.get(Drink, int(drink_id))):
                s.delete(d)
                s.commit()
            return RedirectResponse("/admin/drinks", status_code=303)

        drink = Drink() if drink_id == "new" else s.get(Drink, int(drink_id))
        drink.name = field(form, "name") or "Unnamed drink"
        drink.sort_name = field(form, "sort_name")
        drink.description = field(form, "description")
        size = field(form, "size_ml")
        drink.size_ml = int(size) if size else None
        drink.popular = bool(form.get("popular"))
        drink.enabled = bool(form.get("enabled"))
        drink.glass = field(form, "glass")
        drink.instructions = field(form, "instructions")
        drink.finish = field(form, "finish")
        drink.category = field(form, "category")
        try:
            lines, created = _recipe_lines(s, form)
        except BadRow as e:
            return JSONResponse({"error": str(e)}, status_code=400)  # nothing is saved

        s.add(drink)
        drink.items.clear()
        s.flush()  # delete the old rows first: (drink, ingredient) is unique
        drink.items = [RecipeItem(ingredient_id=ingredient_id, parts=parts, amount=amount, unit=unit,
                                  step=step, position=position)
                       for position, (ingredient_id, (parts, amount, unit, step)) in enumerate(lines.items())]
        s.commit()
        if created:  # back to the editor, which says which ingredients are new
            return RedirectResponse(f"/admin/drink/{drink.id}?created=" + ", ".join(created),
                                    status_code=303)
    return RedirectResponse("/admin/drinks", status_code=303)


class BadRow(Exception):
    """An ingredient row from the editor can't be saved; str() says why, for the page."""


def _recipe_lines(s: Session, form) -> tuple[dict[int, tuple], list[str]]:
    """The editor's ingredient rows as {ingredient id: (parts, amount, unit, step)}, in the order
    they were entered, and the names of the ingredients made on the way: a name no ingredient
    has becomes a new one. Rows without a name are skipped. Raises BadRow."""
    by_name = {i.name.lower(): i for i in s.scalars(select(Ingredient))}
    lines: dict[int, tuple] = {}
    mix_units = []  # the units of the rows that are part of the mix, to catch parts beside ml
    created = []
    rows = zip(form.getlist("ing_name"), form.getlist("amount"), form.getlist("unit"),
               form.getlist("step"), strict=True)
    for name, amount, unit, step in rows:
        name = one_line(name)
        if not name:
            continue
        try:
            parts, amount, unit, step = recipes.row_line(str(amount), str(unit), str(step))
        except ValueError as e:
            raise BadRow(f"{name}: {e}") from None
        if parts is not None:
            mix_units.append(unit)
            if recipes.mixes_parts_and_ml(mix_units):
                raise BadRow(recipes.MIXED_UNITS)
        ing = by_name.get(name.lower())
        if ing is None:  # new ingredient: a mixer until edited under Ingredients
            ing = by_name[name.lower()] = Ingredient(name=name, alcoholic=False)
            s.add(ing)
            s.flush()  # gives it its id
            created.append(name)
        earlier = lines.get(ing.id)
        if earlier and earlier[0] is not None and parts is not None:  # listed twice in the mix
            parts, amount, unit = _added_up(earlier, (parts, amount, unit))
        lines[ing.id] = (parts, amount, unit, step)
    return lines, created


def _added_up(earlier: tuple, row: tuple) -> tuple[float, float | None, str]:
    """Two mix rows of one ingredient as one (parts, amount, unit). The sum keeps the unit:
    saved as plain parts beside the recipe's other oz rows, the drink would be parts mixed
    with ml, which the editor refuses the next time it is saved."""
    parts, amount, unit = row
    total = earlier[0] + parts
    if not unit:                 # parts + parts
        return total, None, ""
    if unit == earlier[2]:       # 0.5 oz + 0.5 oz = 1 oz
        return total, earlier[1] + amount, unit
    return total, round(total, 1), "ml"  # 1 oz + 20 ml: in ml, which the parts of both are in


@router.post("/admin/drink/{drink_id}/duplicate")
def duplicate_drink(drink_id: int, site: SiteDep):
    with site.sessions() as s:
        d = s.get(Drink, drink_id)
        if d is None:
            return RedirectResponse("/admin/drinks", status_code=303)
        copy = Drink(name=f"{d.name} (copy)", sort_name="", description=d.description, popular=False,
                     enabled=False, size_ml=d.size_ml, instructions=d.instructions, glass=d.glass,
                     finish=d.finish, category=d.category, source="",
                     items=[RecipeItem(ingredient_id=i.ingredient_id, parts=i.parts, amount=i.amount,
                                       unit=i.unit, step=i.step, position=i.position) for i in d.items])
        s.add(copy)
        s.commit()
        return RedirectResponse(f"/admin/drink/{copy.id}", status_code=303)


@router.post("/admin/drink/{drink_id}/toggle/{field_name}")
def toggle_drink(drink_id: int, field_name: str, site: SiteDep):
    """Flip a drink's "enabled" or "popular" tick box from the drinks list."""
    if field_name not in ("enabled", "popular"):
        return JSONResponse({"error": "bad field"}, status_code=400)
    with site.sessions() as s:
        d = s.get(Drink, drink_id)
        setattr(d, field_name, not getattr(d, field_name))
        s.commit()
        return {field_name: getattr(d, field_name)}
