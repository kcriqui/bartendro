# Drink and ingredient list for the Pi: review (2026-12-13)

**Approved as proposed and applied to the test Pi, 2026-12-13.** I1-I5 and D1-D6 as below (the old
bot's Corpse Reviver #2 stays on), with the old bot's dispenser list. Result: 197 drinks (193 on),
115 ingredients, the Pi's 3 pours and measured pump speeds kept. Also applied to the demo
database (`deploy/demo-bot.db`) and the build copy (without the Pi's pours and pump speeds); the
hosted demo picks it up at its next redeploy.

**Status: approved and applied 2026-12-13 (see above).**

## Starting point

There are two databases:

| | Bot database (`build/bartendro.db`, also the demo's) | Pi today |
|---|---|---|
| Drinks | 200: 150 from the old bot (Lunarville), 50 bundled | 62 bundled |
| Ingredients | 117 | 56 |
| Dispensers | 15, the old bot's bottles | 2 (Vodka, Coffee Liqueur) |
| Parties | Halloween, Yurtville Weekend, Bar2D2 | the same 3 (copied today) |

The bot database is already the merged list. It was built on 2026-10-02 by these rules:
- For same-name drinks, the old bot's recipe wins. Kevin chose this for 11 drinks: Black Russian,
  Cape Cod, Whiskey Sour, Greyhound, Cosmopolitan, Kamikaze, Fuzzy Navel, Amaretto Sour, Hairy
  Navel, White Russian and Screwdriver. Tequila Sunrise was identical either way.
- Manhattan is the exception: the web version won.
- The 6 drinks the old default database had and Lunarville didn't were added.
- Retired drinks were deleted.

Every one of the Pi's 62 drinks is in it. The bundled recipe file hasn't changed since then.

So the proposal is to **start the Pi from the bot database, with the fixes below**, rather than
merge again. It follows the same "old bot first" rule.

### Old-bot recipes are usable

The old-bot recipes have no ml amounts, which made them look empty. They are stored as **parts**
(e.g. Amaretto Sour = 15 : 4 : 2), and the app scales parts to the drink size (100 ml, Lunarville's
setting). So they all pour. None of the 150 is unusable.

### Decided 2026-12-13: every recipe is ratios

Kevin prefers the old scheme: ratios, not absolute amounts. The bundled drinks were converted from
ml to exact whole-number parts (Margarita 50 / 20 / 15 ml -> 10 : 4 : 3; no rounding needed) and
no longer have their own glass size, so every drink pours the bot's `drink_size`. Counted by-hand
lines (dashes, leaves, ice) are unchanged. The bot database (`deploy/demo-bot.db` and the build
copy) was converted with `bartendro-db load-recipes --update`: only the 50 bundled drinks' parts
and sizes changed (it also moved the schema to 0008).

## Proposed changes

### Ingredients

| # | Change | Why |
|---|---|---|
| I1 | Merge **Rum, Light** (7 drinks) into **Rum, White** | Same thing: the bundled file already lists "Rum, Light" as another name for Rum, White. |
| I2 | Fix strengths: Gin, Tequila and Whiskey 30% → 40%; Patron Citronge 20% → 40% | The old bot had 30%. 40% is the US minimum for gin, whiskey and tequila. Strength matters for the strength button and standard drinks. |
| I3 | Rename **"Curaco, Dry, Pierre Ferrand"** → **"Curaçao, Dry, Pierre Ferrand"**, and mark it alcoholic, 40% | The spelling was off, and it was marked non-alcoholic at 0%. It's 40%. |
| I4 | Rename **"Tangerine juice"** → **"Tangerine Juice"**; delete **"zzz Tangerine juice"** (used by no drink) | Name style; leftover duplicate. |
| I5 | Keep the old bot's names **Agave Nectar** and **Lillet** | The bundled file calls them Agave Syrup and Lillet Blanc, but it lists these names as alternatives, so reloading the bundled recipes won't duplicate them. |

The other 17 ingredients no drink uses stay, for shots and future drinks. They include
Jägermeister, Margarita Mix, Mango Juice, Peppermint Schnapps, pear nectar, Blavad Black vodka and
Cream.

### Drinks

| # | Change | Why |
|---|---|---|
| D1 | Delete **"Baileys only!"** (already switched off) | A single ingredient: the Shots page does it. |
| D2 | Delete **"Manhattan, Blood Orange"** (switched off) | Exactly the same recipe as "Manhattan, Jacks". |
| D3 | Delete **"Tequila Sunrise, Black Rock"** (switched off) | Near-copy of "Black Rock Sunrise": 18 : 18 : 4 vs 24 : 18 : 3. |
| D4 | Switch off the bundled **Gimlet** and keep **"Gimlet, Gin"** (16 : 6 : 3) | The same drink twice; the old bot's wins. Switched off, not deleted, so reloading the bundled recipes doesn't bring it back. |
| D5 | Switch off the bundled **"Martini, Dry"** and keep the old bot's **"Martini"** (18 : 4) | The same reason. |
| D6 | **Corpse Reviver**: keep the old bot's **"#2"** and switch off the bundled **"No. 2"** | The same rule. Note: the old bot's version uses **lime** juice and no absinthe; the classic uses lemon and a dash of absinthe. Your call. |

Unchanged:
- **"Cosmopolitan, Count Drac's"** stays switched off, as you left it.
- Both margarita lines stay. The bundled **Margarita** is the IBA standard (50 : 20 : 15). The old
  bot's 19 margaritas are your house versions ("Margarita, SND" and the others).

### For a look, not changing

- **Fuzzy Navel** (your October pick) is 8 parts peach schnapps to 1 part orange juice. That's
  nearly a shot; the classic is 1 : 3. It may have been entered the wrong way round in the old bot.
- **Whiskey Sour** (old bot) uses Sweet and Sour Mix. "Whiskey Sour, Classic" (old bot) uses fresh
  lemon and lime.
- The old bot's drinks have no "Ice" line before the pour; the bundled ones do. Adding ice lines
  to 150 drinks would be a separate job.

## Settings, history and parties

- **Kept from the Pi:**
  - the 3 test pours in its pour log
  - its database version (the bot database gets upgraded when the app opens it)
- **From the bot database:**
  - drink size 100 ml (Lunarville's; the app's default is otherwise used)
  - the 3 parties, identical to the ones copied today
- **Hardware settings** (max pump speed, ports) are in the config file. They don't change.

## Dispensers (the old bot's 15-pump setup)

| # | Bottle | # | Bottle | # | Bottle |
|---|---|---|---|---|---|
| 1 | Pineapple Juice | 6 | Simple Syrup | 11 | Lime Juice |
| 2 | Apple Juice | 7 | Triple Sec | 12 | Grapefruit Juice |
| 3 | *empty* | 8 | Bourbon | 13 | Gin |
| 4 | Ginger Syrup | 9 | Tequila | 14 | Lemon Juice |
| 5 | Vermouth, Sweet | 10 | Orange Juice | 15 | *empty* |

These are imported as they are. The app only uses as many as it finds dispensers. On the desk rig
(2 dispensers), pumps 1 and 2 would show Pineapple Juice and Apple Juice instead of today's Vodka
and Coffee Liqueur: set them back in Admin > Dispensers for a desk test. In the 15-pump bot all 15
apply.

## Question for Kevin

Is this Lunarville's dispenser list the one for the 15-pump bot you'll test with? (Approved as
proposed: it was imported.)

## How it would be applied

1. Stop the web app and back up the Pi's database.
2. Put the bot database in place with the changes you approve, and the Pi's pour log.
3. Start the web app (it upgrades the database to the current version), then check the drink and
   ingredient counts and the parties.

Later: the same fixes could go into `build/bartendro.db`, and then the demo (`deploy/demo-bot.db`).
