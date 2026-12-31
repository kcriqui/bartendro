"""What can the bot make, how much of each ingredient goes in a glass, and menu sections."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from functools import lru_cache
from typing import NamedTuple

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from . import options
from .models import Dispenser, Drink, Ingredient, Kind, Level, RecipeItem

STRENGTH_STEP = 0.25  # each strength/tartness step changes those ingredients by 25% (old drink page)
# Menu sections for spirits, recognised by name (ABVs in old databases are unreliable: tequila
# and gin at 30%, Cointreau at 40%). Liqueur-style names never count as the spirit.
SPIRIT_WORDS = {"vodka": "Vodka", "gin": "Gin", "rum": "Rum", "tequila": "Tequila", "mezcal": "Mezcal",
                "whiskey": "Whiskey", "whisky": "Whiskey", "bourbon": "Whiskey", "scotch": "Whiskey",
                "rye": "Whiskey", "brandy": "Brandy", "cognac": "Brandy", "armagnac": "Brandy",
                "cachaca": "Cachaca", "cachaça": "Cachaca", "pisco": "Pisco"}
NOT_SPIRIT_WORDS = {"liqueur", "cream", "schnapps", "sloe", "creme", "crème"}
LIQUEURS = "Liqueurs & Wine"
NON_ALCOHOLIC = "Non-alcoholic"

PUMP, HAND = "pump", "hand"


def display_name(name: str) -> str:
    """How guests see a name. Kevin's names put the base first so variants sort together
    ("Margarita, Pineapple", "Tequila, Anejo"); menus read better the usual way round:
    "Pineapple Margarita", "Anejo Tequila", "Martini, Vodka, Dirty" -> "Dirty Vodka Martini".
    A qualifier starting in lower case stays after: "Sazerac, on the Rocks" -> "Sazerac on the Rocks"."""
    parts = [p.strip() for p in (name or "").split(",")]
    if len(parts) < 2 or not all(parts):
        return name
    base, rest = parts[0], parts[1:]
    front = [p for p in reversed(rest) if not p[0].islower()]
    back = [p for p in rest if p[0].islower()]
    return " ".join([*front, base, *back])


def _with_generics(parents: dict[int, int | None], ids: set[int]) -> set[int]:
    """`ids` plus every generic they belong to (Tito's -> Vodka; Tequila, Reposado -> Tequila).
    `parents`: {ingredient id: its generic's id, or None}."""
    have: set[int] = set()
    for ing in ids:
        while ing is not None and ing not in have:
            have.add(ing)
            ing = parents.get(ing)
    return have


class Bottle(NamedTuple):
    """A pump with a bottle on it."""
    number: int             # the dispenser's
    name: str               # the ingredient in the bottle
    chain: tuple[int, ...]  # that ingredient's id, then its generic's and so on up (Tito's, Vodka)
    out: bool               # empty, going by its level sensor (never with the sensors switched off)


@dataclass(frozen=True)
class Stock:
    """What the bot has to make drinks from (stock()): the ingredients the pumps can pour and
    the ones the guest can add by hand, each with the generics they stand in for, and the
    pumps with a bottle."""
    pumped: set[int]
    on_hand: set[int]
    bottles: list[Bottle]


def stock(session: Session, pumps: Collection[int] | None = None, sensors: bool | None = None) -> Stock:
    """Read what's on the pumps and on hand, in two queries. Pumped: on a dispenser (only the
    numbers in `pumps`, if given: the ones that answer; not bottles that are out when the level sensors are on).
    By hand: marked on hand. `sensors`: option use_liquid_level_sensors, if already read.
    Port of mixer.get_available_drink_list's booze list, plus the on-hand list."""
    if sensors is None:
        sensors = options.get(session, "use_liquid_level_sensors")
    ingredients = session.execute(select(Ingredient.id, Ingredient.generic_id, Ingredient.name,
                                         Ingredient.on_hand)).all()
    parents = {i.id: i.generic_id for i in ingredients}
    names = {i.id: i.name for i in ingredients}
    q = select(Dispenser.number, Dispenser.ingredient_id, Dispenser.level) \
        .where(Dispenser.ingredient_id.is_not(None)).order_by(Dispenser.number)
    if pumps is not None:
        q = q.where(Dispenser.number.in_(pumps))
    bottles = []
    for number, ingredient_id, level in session.execute(q):
        chain, ing = [], ingredient_id
        while ing is not None and len(chain) <= 10:  # 10 steps up at most, as a guard against a loop
            chain.append(ing)
            ing = parents.get(ing)
        bottles.append(Bottle(number, names[ingredient_id], tuple(chain), bool(sensors) and level is Level.OUT))
    return Stock(pumped=_with_generics(parents, {b.chain[0] for b in bottles if not b.out}),
                 on_hand=_with_generics(parents, {i.id for i in ingredients if i.on_hand}),
                 bottles=bottles)


def pumped_and_on_hand(session: Session, pumps: Collection[int] | None = None) -> tuple[set[int], set[int]]:
    """(ingredients the pumps can pour, ingredients the guest can add by hand): see stock()."""
    have = stock(session, pumps)
    return have.pumped, have.on_hand


def resolve_line(item: RecipeItem, pumped: set[int], on_hand: set[int]) -> str | None:
    """PUMP if the line can be pumped and its ingredient is on a dispenser, else HAND if it's on
    hand, else None (the drink can't be made). The bot may still move a tiny pumped amount to
    by hand (option min_pump_ml)."""
    if item.pumpable and item.ingredient_id in pumped:
        return PUMP
    if item.ingredient_id in on_hand:
        return HAND
    return None


def missing_for(drink: Drink, pumped: set[int], on_hand: set[int]) -> set[tuple[int, bool]]:
    """What `drink` lacks: {(ingredient id, get it for adding by hand?)} - by hand for things
    that can't be pumped and counted amounts (a dash of bitters), else load it on a pump."""
    return {(i.ingredient_id, i.by_hand or i.parts is None) for i in drink.items
            if resolve_line(i, pumped, on_hand) is None}


def can_make(drink: Drink, pumped: set[int], on_hand: set[int]) -> bool:
    """Everything available, and the pumps pour at least one line."""
    resolved = [resolve_line(i, pumped, on_hand) for i in drink.items]
    return bool(resolved) and None not in resolved and PUMP in resolved


def makeable_drinks(session: Session, pumps: Collection[int] | None = None,
                    enabled_only: bool = True, drinks: list[Drink] | None = None) -> list[Drink]:
    """Drinks the bot can make right now, sorted for a menu. `drinks`: load_drinks, if already loaded."""
    pumped, on_hand = pumped_and_on_hand(session, pumps)
    if drinks is None:
        drinks = load_drinks(session, enabled_only)
    return sorted((d for d in drinks if can_make(d, pumped, on_hand)), key=sort_key)


def sort_key(d: Drink) -> str:
    return (d.sort_name or d.name).lower()


def load_drinks(session: Session, enabled_only: bool = True) -> list[Drink]:
    """The drinks with their ingredients, in a few queries instead of several per drink (slow on a Pi)."""
    q = select(Drink).options(selectinload(Drink.items).selectinload(RecipeItem.ingredient))
    if enabled_only:
        q = q.where(Drink.enabled)
    return list(session.scalars(q))


def scale_recipe(drink: Drink, size_ml: float, strength: int = 0, tartness: int = 0,
                 include_manual: bool = True) -> dict[int, float]:
    """{ingredient id: ml} for a glass of `size_ml`, for every line that's part of the mix
    (counted amounts like "2 dash" aren't). strength/tartness are steps (-N..N, see option
    strength_steps): +1 makes alcoholic ingredients 25% more of the mix, tartness +1 does the
    same for tart ingredients and the opposite for sweet ones. Port of update_volumes() on the
    old drink page. `include_manual=False` leaves out never-pumped ingredients."""
    adjusted, never_pumped = {}, set()
    for item in drink.items:
        if item.parts is None:
            continue
        ing = item.ingredient
        step = strength if ing.alcoholic else {Kind.TART: tartness, Kind.SWEET: -tartness}.get(ing.kind, 0)
        adjusted[item.ingredient_id] = max(item.parts * (1 + STRENGTH_STEP * step), 0.0)
        if ing.manual:
            never_pumped.add(item.ingredient_id)
    total = sum(adjusted.values())
    if total <= 0:
        return {}
    return {i: size_ml * parts / total for i, parts in adjusted.items()
            if include_manual or i not in never_pumped}


ETHANOL_DENSITY = 0.789  # g/ml
STANDARD_DRINK_G = 14.0  # US standard drink: 14 g of alcohol


def strength_of(lines: list[tuple[Ingredient, float]]) -> tuple[float, float, float]:
    """(total ml, ABV %, standard drinks) for [(ingredient, ml)] - the measured lines of a pour."""
    total = sum(ml for _, ml in lines)
    ethanol = sum(ml * ing.abv / 100 for ing, ml in lines if ing.alcoholic)
    abv = 100 * ethanol / total if total else 0.0
    return total, abv, ethanol * ETHANOL_DENSITY / STANDARD_DRINK_G


def uses(drink: Drink, ingredient: Ingredient) -> bool:
    """Does the drink pour `ingredient` (or the generic it stands in for) from a pump?"""
    chain, ing, depth = set(), ingredient, 0
    while ing is not None and depth < 10:
        chain.add(ing.id)
        ing, depth = ing.generic, depth + 1
    return any(i.pumpable and i.ingredient_id in chain for i in drink.items)


# ------------------------------------------------------------------ categories

def root(ing: Ingredient) -> Ingredient:
    """The top-level generic: Tequila, Reposado -> Tequila, Whiskey, Rye -> Whiskey."""
    depth = 0
    while ing.generic is not None and depth < 10:
        ing, depth = ing.generic, depth + 1
    return ing


def spirit_of(ing: Ingredient) -> str | None:
    """The spirit section an ingredient belongs to ("Rum" for "Rum, White", "Rum, Dark" or a brand
    linked to Rum), or None for liqueurs, wine and mixers."""
    if not ing.alcoholic:
        return None
    for candidate in (root(ing), ing):
        words = "".join(c if c.isalnum() else " " for c in candidate.name.lower()).split()
        if NOT_SPIRIT_WORDS & set(words):
            return None
        for w in words:
            if w in SPIRIT_WORDS:
                return SPIRIT_WORDS[w]
    return None


def categories_of(drink: Drink) -> list[str]:
    """Menu sections, main one first: the override if set; else one per spirit in the drink
    (spirit_of: Whiskey, Tequila, Rum, ...) - a Long Island Iced Tea is under Vodka, Tequila,
    Rum and Gin - ordered by how much alcohol it brings; "Liqueurs & Wine" when its alcohol is
    all liqueur / wine; "Non-alcoholic" without alcohol. Dashes (bitters) don't count."""
    if drink.category:
        return [drink.category]
    ethanol: dict[str, float] = {}
    weaker = False
    for item in drink.items:
        ing = item.ingredient
        if not ing.alcoholic or item.parts is None:
            continue
        spirit = spirit_of(ing)
        if spirit:
            ethanol[spirit] = ethanol.get(spirit, 0.0) + item.parts * max(ing.abv, 1.0)
        else:
            weaker = True
    if ethanol:
        return sorted(ethanol, key=lambda name: (-ethanol[name], name))
    return [LIQUEURS] if weaker else [NON_ALCOHOLIC]


def category_of(drink: Drink) -> str:
    """The drink's main menu section (see categories_of)."""
    return categories_of(drink)[0]


def by_category(drinks: list[Drink], every_section: bool = True,
                sections: dict[int, list[str]] | None = None) -> dict[str, list[Drink]]:
    """{section: drinks}, sections alphabetical with Liqueurs & Wine and Non-alcoholic last. A
    drink with several spirits is in each of their sections (`every_section=False`: only its
    main one, e.g. for pickers that must list each drink once). `sections`: {drink id:
    categories_of(drink)}, if already worked out."""
    out: dict[str, list[Drink]] = {}
    for d in drinks:
        of = sections[d.id] if sections is not None else categories_of(d)
        for section in of if every_section else of[:1]:
            out.setdefault(section, []).append(d)
    order = sorted(out, key=lambda c: (c in (LIQUEURS, NON_ALCOHOLIC), c == NON_ALCOHOLIC, c.lower()))
    return {c: sorted(out[c], key=sort_key) for c in order}


# ------------------------------------------------------------------ planning helpers

def _pumped_needs(drinks: list[Drink]) -> dict[int, set[int]]:
    """{drink id: ingredient ids that need a pump} - measured, pumpable lines; counted amounts
    and never-pumped things are assumed to be added by hand."""
    return {d.id: needs for d in drinks
            if (needs := {i.ingredient_id for i in d.items if i.pumpable and i.parts is not None})}


def one_bottle_away(session: Session, pumps: Collection[int] | None = None,
                    limit: int = 5, drinks: list[Drink] | None = None,
                    ) -> list[tuple[Ingredient, bool, list[Drink]]]:
    """What to get next: [(ingredient, by hand?, the drinks it would make possible)], most
    drinks first. Counts drinks missing exactly that one thing - a bottle to load on a pump,
    or something to have on hand (Peychaud's for a Sazerac). `drinks`: load_drinks, if already loaded."""
    pumped, on_hand = pumped_and_on_hand(session, pumps)
    unlocks: dict[tuple[int, bool], list[Drink]] = {}
    for d in load_drinks(session) if drinks is None else drinks:
        missing = missing_for(d, pumped, on_hand)
        if len(missing) != 1:
            continue
        ing_id, by_hand = next(iter(missing))
        if not by_hand:
            ok = can_make(d, pumped | {ing_id}, on_hand)
        else:
            ok = can_make(d, pumped, on_hand | {ing_id})
        if ok:
            unlocks.setdefault((ing_id, by_hand), []).append(d)
    ranked = sorted(unlocks.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:limit]
    return [(session.get(Ingredient, ing_id), by_hand, sorted(unlocked, key=lambda d: d.name.lower()))
            for (ing_id, by_hand), unlocked in ranked]


def suggest_bottles(session: Session, pumps: int, keep: list[int] | None = None, beam: int = 30,
                    drinks: list[Drink] | None = None) -> tuple[list[Ingredient], list[Drink]]:
    """The bottles for `pumps` pumps that make the most drinks, and those drinks (_best_bottles).
    `drinks`: load_drinks, if already loaded."""
    if drinks is None:
        drinks = load_drinks(session)
    needs = _pumped_needs(drinks)
    start = tuple(dict.fromkeys(keep or []))[:pumps]
    order = _best_bottles(tuple(sorted(tuple(sorted(n)) for n in needs.values())), start, pumps, beam)
    bottles = {i.id: i for i in session.scalars(select(Ingredient).where(Ingredient.id.in_(order)))}
    made = [d for d in drinks if d.id in needs and needs[d.id] <= set(order)]
    return [bottles.get(i) for i in order], sorted(made, key=sort_key)


@lru_cache(maxsize=32)
def _best_bottles(recipes: tuple[tuple[int, ...], ...], start: tuple[int, ...], pumps: int,
                  beam: int) -> tuple[int, ...]:
    """Ingredient ids, best first. Remembered per set of recipes, so any change to what the
    drinks need is worked out afresh. `recipes`: the ids each drink needs.

    Pick `pumps` bottles that make the most (enabled) drinks. Beam search: keeps the `beam`
    best partial sets at each step (scored by drinks completed, then how close the rest are),
    so it isn't fooled by a bottle that completes one drink on its own. `start`: ingredient ids
    that must be among them. For planning a small bot; counted amounts and never-pumped
    things are assumed to be added by hand.

    Written for a slow computer (15 pumps took 10 s on a Pi 3B+ with sets of ids, 0.7 s like
    this): a set of bottles is one whole number with a bit per ingredient, and a bigger set's
    score comes from the score of the set it grew from, looking only at the drinks the added
    bottle is in."""
    candidates = sorted(set().union(*recipes))
    bit = {ing: 1 << n for n, ing in enumerate(sorted({*candidates, *start}))}
    needs = [sum(bit[i] for i in recipe) for recipe in recipes]  # each drink's bottles, as bits
    drinks_with = {c: [need for need in needs if need & bit[c]] for c in candidates}

    def score(chosen: int) -> tuple[int, int]:
        """(drinks these bottles make, bottles in hand for the drinks at most one bottle short)."""
        done = near = 0
        for need in needs:
            missing = need & ~chosen
            if not missing:
                done += 1
            if not missing & (missing - 1):  # nothing missing, or just one bottle
                near += (need & chosen).bit_count()
        return done, near

    def score_with(chosen: int, was: tuple[int, int], c: int) -> tuple[int, int]:
        """score() of `chosen` plus bottle c, given score(chosen): only drinks with c in them change."""
        done, near = was
        for need in drinks_with[c]:
            missing = need & ~chosen & ~bit[c]  # what the drink still lacks once c is there
            if not missing:                     # c was the last one (it counted as one short before)
                done += 1
                near += 1
            elif not missing & (missing - 1):   # one short now: it starts to count
                near += (need & chosen).bit_count() + 1
        return done, near

    first = 0
    for ing in start:
        first |= bit[ing]
    layer = {first: (start, score(first))}  # bottles as bits -> (their ids in the order picked, score)
    for _ in range(len(start), pumps):
        grown: dict[int, tuple[tuple[int, ...], tuple[int, int]]] = {}
        for chosen, (order, was) in layer.items():
            for c in candidates:
                more = chosen | bit[c]
                if more != chosen and more not in grown:
                    grown[more] = (order + (c,), score_with(chosen, was, c))
        if not grown:
            break
        layer = dict(sorted(grown.items(), key=lambda kv: kv[1][1], reverse=True)[:beam])
    return max(layer.values(), key=lambda picked: picked[1])[0]
