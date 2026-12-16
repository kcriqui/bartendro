import os
from pathlib import Path

import pytest
from sqlalchemy import func, select

from bartendro.db import copy_database, open_db, recipes
from bartendro.db.importer import import_legacy
from bartendro.db.menu import (
    LIQUEURS,
    NON_ALCOHOLIC,
    _best_bottles,
    _pumped_needs,
    by_category,
    categories_of,
    category_of,
    display_name,
    load_drinks,
    makeable_drinks,
    one_bottle_away,
    spirit_of,
    suggest_bottles,
)
from bartendro.db.models import PUMP_ML, Dispenser, Drink, Ingredient

DEFAULT_DB = Path(__file__).parent.parent / "ui" / "bartendro.db.default"


@pytest.fixture
def session(tmp_path):
    Session = open_db(tmp_path / "r.db")
    with Session() as s:
        yield s


def ing(s, name):
    return s.scalar(select(Ingredient).where(Ingredient.name == name))


def drink(s, name):
    return s.scalar(select(Drink).where(Drink.name == name))


def test_bundled_file_is_valid_and_simple():
    data = recipes.read()
    assert len(data["drink"]) >= 50
    manual = {i["name"] for i in data["ingredient"] if i.get("manual")}
    for d in data["drink"]:
        # the bot pours a few liquids; the guest does the rest by hand, before or after
        pumped = [(a, u, n) for a, u, n, *_ in d["ingredients"] if u in recipes.MIX_UNITS and n not in manual]
        assert 1 <= len(pumped) <= 8 and len(d["ingredients"]) >= 2, d["name"]
        after = [n for a, u, n, *s in d["ingredients"]
                 if (u not in recipes.MIX_UNITS or n in manual) and s != ["before"]]
        assert pumped, d["name"]
        # ratios like the old bot's recipes: whole-number parts, poured at the bot's glass size
        mix = [(a, u) for a, u, *_ in d["ingredients"] if u in recipes.MIX_UNITS]
        assert all(u == "parts" and isinstance(a, int) for a, u in mix), d["name"]
        for _a, u, n, *_ in d["ingredients"]:
            if u not in recipes.MIX_UNITS and u not in PUMP_ML:
                assert n in manual, (d["name"], n)  # leaves, wedges, ice: never pumped
        text = (d.get("instructions", "") + " " + d.get("description", "")).lower()
        for word in ("shake ", "strain", "blend"):
            assert word not in text, (d["name"], word)  # those belong in `finish`
        if after or "shaker" in text or "mixing glass" in text:
            assert d.get("finish"), d["name"]  # say what to do after the pour
        prep = [n for a, u, n, *step in d["ingredients"] if step == ["before"] and u != "fill"]
        if prep:
            assert d.get("instructions"), d["name"]  # say what to do with the rinse / muddle
        assert "over ice" not in d.get("instructions", "").lower(), d["name"]  # ice is a checklist line


def test_sazerac(session):
    recipes.load(session)
    saz = drink(session, "Sazerac")
    measured = [(i.ingredient.name, i.parts) for i in saz.items if i.parts is not None]
    counted = [(i.ingredient.name, i.hand_text, i.step) for i in saz.items if i.parts is None]
    assert measured == [("Whiskey, Rye", 8), ("Simple Syrup", 1)]
    assert counted == [("Absinthe", "1 dash", "before"), ("Bitters, Peychaud's", "3 dashes", "after")]
    assert saz.size_ml is None and "absinthe" in saz.instructions.lower()  # the bot's glass size
    session.add_all([Dispenser(number=1, ingredient=ing(session, "Whiskey, Rye")),
                     Dispenser(number=2, ingredient=ing(session, "Simple Syrup"))])
    session.commit()
    # the bitters and absinthe need no dispenser, but must be on hand
    assert "Sazerac" not in {d.name for d in makeable_drinks(session)}
    away = {i.name: (by_hand, {d.name for d in ds}) for i, by_hand, ds in one_bottle_away(session, limit=50)}
    assert "Sazerac" not in away.get("Absinthe", (None, set()))[1]  # needs two things
    ing(session, "Absinthe").on_hand = True
    session.commit()
    away = {i.name: (by_hand, {d.name for d in ds}) for i, by_hand, ds in one_bottle_away(session, limit=50)}
    assert away["Bitters, Peychaud's"] == (True, {"Sazerac", "Sazerac, on the Rocks"})
    ing(session, "Bitters, Peychaud's").on_hand = True
    session.commit()
    assert "Sazerac" in {d.name for d in makeable_drinks(session)}


def test_specific_spirits_are_not_replaced_by_generic(session):
    recipes.load(session)
    tequila, reposado = ing(session, "Tequila"), ing(session, "Tequila, Reposado")
    assert reposado.generic is tequila
    for name in ("Agave Syrup",):
        session.add(Dispenser(number=2, ingredient=ing(session, name)))
    ing(session, "Bitters, Angostura").on_hand = True
    session.add(Dispenser(number=1, ingredient=tequila))
    session.commit()
    names = {d.name for d in makeable_drinks(session)}
    assert "Old Fashioned, Tequila" not in names  # asks for reposado: plain tequila won't do
    session.get(Dispenser, 1).ingredient = reposado
    session.commit()
    names = {d.name for d in makeable_drinks(session)}
    assert "Old Fashioned, Tequila" in names
    session.add(Dispenser(number=3, ingredient=ing(session, "Orange Juice")))
    session.add(Dispenser(number=4, ingredient=ing(session, "Grenadine")))
    session.commit()
    assert "Tequila Sunrise" in {d.name for d in makeable_drinks(session)}  # reposado does for tequila


def test_ice_and_both_sazeracs(session):
    recipes.load(session)
    assert ing(session, "Ice").on_hand and not ing(session, "Ice, Crushed").on_hand
    screwdriver = drink(session, "Screwdriver")
    first = screwdriver.items[0]
    assert (first.ingredient.name, first.by_hand, first.step, first.hand_text) == \
        ("Ice", True, "before", "fill the glass with")
    assert first.parts is None  # ice isn't part of the mix
    assert screwdriver.size_ml is None
    neat, rocks = drink(session, "Sazerac"), drink(session, "Sazerac, on the Rocks")
    assert "Ice" not in {i.ingredient.name for i in neat.items}
    assert [i.ingredient.name for i in rocks.items if i.step == "before"] == ["Absinthe", "Ice"]
    assert "No ice" in neat.instructions


def test_muddled_drinks_have_before_steps(session):
    recipes.load(session)
    mojito = drink(session, "Mojito")
    before = [(i.ingredient.name, i.hand_text) for i in mojito.items if i.by_hand and i.step == "before"]
    assert before == [("Mint", "6 leaves"), ("Ice", "fill the glass with")]
    caip = drink(session, "Caipirinha")
    assert [(i.ingredient.name, i.hand_text) for i in caip.items if i.by_hand] == \
        [("Lime", "4 wedges"), ("Sugar", "2 tsp"), ("Ice, Crushed", "fill the glass with")]
    wr = drink(session, "White Russian")
    cream = next(i for i in wr.items if i.ingredient.name == "Half and Half")
    assert cream.pumpable and cream.parts == 3 and cream.step == "after"  # pumped or by hand
    assert not ing(session, "Half and Half").manual and not ing(session, "Half and Half").on_hand


def test_load_into_empty_database(session):
    report = recipes.load(session)
    n = len(recipes.read()["drink"])
    assert report.counts["drinks added"] == n
    screwdriver = drink(session, "Screwdriver")
    assert screwdriver.source == "classics" and screwdriver.popular and screwdriver.glass == "highball"
    assert screwdriver.size_ml is None and drink(session, "Godmother").size_ml is None
    assert [(i.ingredient.name, i.parts, i.amount, i.unit) for i in screwdriver.items] == \
        [("Ice", None, 1, "fill"), ("Vodka", 1, None, ""), ("Orange Juice", 2, None, "")]
    assert ing(session, "Whiskey, Scotch").generic is ing(session, "Whiskey")
    # loading again changes nothing
    again = recipes.load(session)
    assert again.counts["drinks added"] == 0 and again.counts["drinks already there"] == n
    assert again.counts["ingredients added"] == 0
    assert session.scalar(select(func.count()).select_from(Drink)) == n


def test_update_refreshes_only_classics(session):
    recipes.load(session)
    d = drink(session, "Screwdriver")
    d.items[1].parts = 99
    d.description = "changed"
    d.size_ml = 150  # as loaded before the bundled drinks were ratios
    session.commit()
    recipes.load(session)  # without update: left alone
    assert drink(session, "Screwdriver").description == "changed"
    report = recipes.load(session, update=True)
    assert report.counts["drinks updated"] == len(recipes.read()["drink"])
    d = drink(session, "Screwdriver")
    assert d.description != "changed" and d.items[1].parts == 1 and d.size_ml is None


def test_load_into_imported_old_database(session):
    import_legacy(DEFAULT_DB, session)
    before = {d.id for d in makeable_drinks(session)}
    report = recipes.load(session)
    assert report.counts["drinks already there"] >= 5   # Screwdriver, Cape Cod, ... kept as they were
    assert drink(session, "Screwdriver").source == "legacy"
    assert "using your 'Rum, Light' for 'Rum, White'" in report.notes
    assert ing(session, "Kahlua").generic.name == "Coffee Liqueur"
    assert ing(session, "Cointreau").generic.name == "Triple Sec"
    assert ing(session, "Rum, White") is None             # matched, not duplicated
    # Kahlua on #2 now counts as Coffee Liqueur; Amaretto on #11: these classics are makeable
    after = {d.name for d in makeable_drinks(session)}
    assert {"Godmother", "Madras"} <= after
    assert len(after) > len(before)


def test_drinks_matched_by_old_name(session):
    session.add(Drink(name="Dry Martini", enabled=True, source="legacy"))
    session.commit()
    report = recipes.load(session)
    assert report.counts["drinks already there"] == 1
    assert drink(session, "Martini, Dry") is None   # "Dry Martini" is an alias: not added again


def test_bad_recipe_files(tmp_path):
    base = '[[ingredient]]\nname = "Vodka"\n[[ingredient]]\nname = "Cola"\n'
    cases = {
        'name = "X"\ningredients = [[50, "pint", "Vodka"]]': "unit",
        'name = "X"\ningredients = [[2, "dash", "Vodka"]]': "nothing for the pumps",
        'name = "X"\ningredients = [[50, "ml", "Gin"]]': "not an",
        'name = "X"\ningredients = [[50, "ml", "Vodka"], [10, "ml", "vodka"]]': "twice",
        'name = "X"\ningredients = [[-5, "ml", "Vodka"]]': "amount",
        'name = "X"': "needs a name",
        'name = "X"\ningredients = [[1, "parts", "Vodka"], [90, "ml", "Cola"]]': "not both",
    }
    for body, msg in cases.items():
        f = tmp_path / "bad.toml"
        f.write_text(base + "[[drink]]\n" + body + "\n")
        with pytest.raises(recipes.RecipeFileError, match=msg):
            recipes.read(f)


def test_suggest_bottles_for_a_small_bot(session):
    recipes.load(session)
    bottles, drinks = suggest_bottles(session, 3)
    assert len(bottles) == 3 and len(drinks) >= 3
    needed = {i.ingredient_id for d in drinks for i in d.items if not i.by_hand}
    assert needed <= {b.id for b in bottles}  # every suggested drink runs on those 3 pumps
    tequila = ing(session, "Tequila").id
    bottles, drinks = suggest_bottles(session, 3, keep=[tequila])
    assert bottles[0].name == "Tequila" and len(drinks) >= 1


def _best_bottles_plainly(recipes, start, pumps, beam):
    """The bottle planner as it was first written, with sets of ingredient ids: easy to check by
    eye, and 15 times slower than menu._best_bottles (10 s for 15 pumps on a Pi 3B+)."""
    needs = [frozenset(r) for r in recipes]
    candidates = sorted(set().union(*needs))

    def score(chosen):
        done = sum(1 for n in needs if n <= chosen)
        near = sum(len(n & chosen) for n in needs if len(n - chosen) <= 1)
        return done, near

    layer = {frozenset(start): start}
    for _ in range(len(start), pumps):
        grown = {}
        for chosen, order in layer.items():
            for c in candidates:
                if c not in chosen:
                    grown.setdefault(chosen | {c}, order + (c,))
        if not grown:
            break
        layer = dict(sorted(grown.items(), key=lambda kv: score(kv[0]), reverse=True)[:beam])
    return layer[max(layer, key=score)]


@pytest.mark.parametrize("database", ["the bundled recipes", "the bot's database"])
def test_the_fast_bottle_planner_picks_what_the_plain_one_does(tmp_path, database):
    """Same bottles in the same order, whatever is asked: equal scores must fall the same way."""
    if database == "the bundled recipes":
        Session = open_db(tmp_path / "r.db")
        with Session() as s:
            recipes.load(s)
    else:
        copy_database(Path(__file__).parent.parent / "deploy" / "demo-bot.db", tmp_path / "bot.db")
        Session = open_db(tmp_path / "bot.db")
    with Session() as s:
        needs = tuple(sorted(tuple(sorted(n)) for n in _pumped_needs(load_drinks(s)).values()))
    ids = sorted(set().union(*needs))
    asked = 0
    for pumps, beams in ((1, (1, 30)), (2, (1, 4, 30)), (3, (1, 4, 30)), (5, (4, 30)), (9, (30,)), (15, (30,))):
        for start in ((), (ids[3],), (ids[10], ids[1]), (10**6,), (ids[0], 10**6)):  # 10**6: in no drink
            for beam in beams:
                if len(start) <= pumps:
                    assert _best_bottles(needs, start, pumps, beam) == \
                        _best_bottles_plainly(needs, start, pumps, beam), (pumps, start, beam)
                    asked += 1
    assert asked > 40
    assert _best_bottles((), (), 3, 30) == () and _best_bottles((), (7,), 3, 30) == (7,)  # no drinks at all


def test_bundled_count_reads_the_file_only_when_it_changed(tmp_path, monkeypatch):
    """Admin > Drinks shows it on a button: reading the file each time was 43 ms on a Pi 3B+."""
    copy = tmp_path / "classics.toml"
    copy.write_bytes(recipes.bundled_path().read_bytes())
    reads = []
    read = recipes.read
    monkeypatch.setattr(recipes, "bundled_path", lambda: copy)
    monkeypatch.setattr(recipes, "read", lambda path=None: reads.append(path) or read(path))
    n = recipes.bundled_count()
    assert n == len(read()["drink"]) and recipes.bundled_count() == n and len(reads) == 1
    text = copy.read_text(encoding="utf-8")
    copy.write_text(text + '\n[[drink]]\nname = "One More"\ningredients = [[1, "parts", "Vodka"], [2, "parts", "Orange Juice"]]\n',
                    encoding="utf-8")
    os.utime(copy, ns=(copy.stat().st_atime_ns, copy.stat().st_mtime_ns + 1_000_000))  # whatever the clock's steps
    assert recipes.bundled_count() == n + 1 and len(reads) == 2


def test_one_bottle_away(session):
    recipes.load(session)
    vodka = ing(session, "Vodka")
    session.add(Dispenser(number=1, ingredient=vodka))
    session.commit()
    away = {i.name: {d.name for d in ds} for i, _, ds in one_bottle_away(session, limit=50)}
    assert away["Orange Juice"] == {"Screwdriver"}
    assert away["Tonic Water"] == {"Vodka Tonic"}
    assert "Gin" not in away  # gin drinks need more than one more bottle


def test_categories(session):
    recipes.load(session)
    cat = {d.name: category_of(d) for d in session.scalars(select(Drink))}
    assert cat["Screwdriver"] == "Vodka" and cat["Godmother"] == "Vodka"   # most alcohol wins
    assert cat["Margarita"] == "Tequila" and cat["Old Fashioned, Tequila"] == "Tequila"  # Reposado
    assert cat["Sazerac"] == "Whiskey" and cat["Rusty Nail"] == "Whiskey"  # Rye, Scotch
    assert cat["Cuba Libre"] == "Rum" and cat["Dark 'n' Stormy"] == "Rum"
    assert cat["Sidecar"] == "Brandy"
    assert cat["Kir"] == LIQUEURS and cat["Aperol Spritz"] == LIQUEURS and cat["Fuzzy Navel"] == LIQUEURS
    assert cat["Shirley Temple"] == NON_ALCOHOLIC and cat["Virgin Mary"] == NON_ALCOHOLIC
    d = drink(session, "Godmother")
    d.category = "Party specials"
    assert category_of(d) == "Party specials"
    sections = list(by_category(list(session.scalars(select(Drink)))))
    assert sections[-2:] == [LIQUEURS, NON_ALCOHOLIC] and sections[0] < sections[1]


def test_drinks_with_several_spirits_are_in_each_section(session):
    recipes.load(session)
    lit = drink(session, "Long Island Iced Tea")
    assert sorted(categories_of(lit)) == ["Gin", "Rum", "Tequila", "Vodka"]
    assert categories_of(drink(session, "Godfather")) == ["Whiskey"]  # amaretto is a liqueur
    assert categories_of(drink(session, "Black Russian")) == ["Vodka"]
    assert categories_of(drink(session, "Caipirinha")) == ["Cachaca"]
    sections = by_category(list(session.scalars(select(Drink))))
    for name in ("Vodka", "Tequila", "Rum", "Gin"):
        assert lit in sections[name]
    assert lit not in sections[LIQUEURS]
    once = by_category(list(session.scalars(select(Drink))), every_section=False)
    assert sum(len(ds) for ds in once.values()) == len(session.scalars(select(Drink)).all())
    lit.category = "Party specials"  # an override puts it in just that section
    assert categories_of(lit) == ["Party specials"]


def test_spirits_recognised_by_name_not_abv(session):
    # old databases: tequila and gin at 30%, Cointreau at 40%, names like "Rum, Dark"
    import_legacy(DEFAULT_DB, session)
    names = {i.name: i for i in session.scalars(select(Ingredient))}
    assert spirit_of(names["Tequila"]) == "Tequila" and names["Tequila"].abv == 30
    assert spirit_of(names["Gin"]) == "Gin"
    assert spirit_of(names["Rum, Dark"]) == "Rum" and spirit_of(names["Vodka, Bacon Infused"]) == "Vodka"
    assert spirit_of(names["Cointreau"]) is None and spirit_of(names["Baileys"]) is None
    assert spirit_of(names["Butterscotch Schnapps"]) is None and spirit_of(names["Orange Juice"]) is None


def test_non_alcoholic_drinks_have_no_alcohol():
    data = recipes.read()
    abv = {i["name"]: i.get("abv", 0) for i in data["ingredient"]}
    soft = [d for d in data["drink"] if not any(abv[n] for a, u, n, *_ in d["ingredients"])]
    assert len(soft) >= 7
    assert {"Shirley Temple", "Virgin Mary", "Nojito"} <= {d["name"] for d in soft}


def test_display_name():
    assert display_name("Margarita, Pineapple") == "Pineapple Margarita"
    assert display_name("Tequila, Anejo") == "Anejo Tequila"
    assert display_name("Martini, Vodka, Dirty") == "Dirty Vodka Martini"
    assert display_name("Sazerac, on the Rocks") == "Sazerac on the Rocks"
    assert display_name("Margarita, Tommy's") == "Tommy's Margarita"
    assert display_name("Gin and Tonic") == "Gin and Tonic"
    assert display_name("Odd,") == "Odd,"   # nothing after the comma: left alone
