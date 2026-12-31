# David's ideas: the simple fixes (plan, 2026-12-15)

**Status: approved and built 2026-12-15** (all 8 groups). Changes from the plan: #7 and #8 use a
floating Save / Back bar at the bottom of the screen instead of a second row of buttons at the top
(Kevin); the main stylesheet and scripts now load with `?v=` so a tablet doesn't keep old copies
after an update.

From [Davids-ideas.md](../../Davids-ideas.md): the open items that are small, clear changes
(wording, layout, a default, a button), grouped by page. Items that need a decision or real design
work are listed at the end and are not part of this plan.

## Guest pages

1. **Home screen wording:** "the essentials" -> "Our Favorites", "the menu" -> "Cocktail
   Categories"; capitalize the guest headings ("Ingredients", "Size", "Strength", "Then:"
   stays); center the home screen's headings. A party page keeps its own title.
2. **Taster button on by default:** the button exists but the "show taster" option is off. Turn
   the default on (bots that never changed it get the button; Admin > Options can still hide it).
3. **Sweeter / tarter control** on the drink page, like Strength: the pour already supports it
   (tartness raises tart ingredients and lowers sweet ones); only the buttons are missing. Shown
   only when the drink has a tart or sweet ingredient (a Margarita has lime and triple sec), and
   with a new option "show tartness" (on by default) next to "show strength".
4. **"Place cup under spout" pop-up** with a big OK before every pour: Pour Drink, Taster and
   shots. OK pours, the background or a Cancel closes it. For drinks with a before-the-pour step
   (absinthe rinse, muddled mint) it joins that existing checklist, so there's one pop-up, not two.

## Admin

5. **Dispensers:** "#3" -> "Pump 3"; hide the "ticks/ml" box (flow calibration isn't used: ratios
   matter, per the 2026-12-12 decision; a value already set still shows); "N drink(s)" opens a
   list of those drinks, each linking to the drink editor (David's bonus point).
6. **Drinks list:** "Now" -> "Status"; a "Can make now" button that shows only drinks on the
   menu; click a column heading to sort by it. Same sorting on the Ingredients list.
7. **Drink editor:** a "New recipe" / "Edit recipe" heading; Save / Back / Duplicate / Delete at
   the top as well as the bottom; "Cancel" -> "Back". (The Save guard from 46a9217 works with
   either Save.)
8. **Ingredients:** "Kind" -> "Type", "Brand of" / "A brand of" -> "Kind of"; ABV centered under
   its heading; Save / Back / Delete at the top too; "Cancel" -> "Back".

Tests: the web tests check the new wording, the taster default, the tartness plan, the sort and
filter don't break the page; then a look in the simulator preview (portrait and landscape).
About a day's work; each group can ship on its own.

## Not in this plan (need a decision or more design)

- **Design for portrait orientation:** pages already stack on narrow screens; a real portrait
  layout needs the bot's screen size (Waveshare 10.1" in portrait?) and a look together.
- **Six top drinks and six categories; descriptions inside the buttons; shots laid out like the
  cocktails:** layout changes to try side by side in the preview.
- **On/off toggle buttons instead of tick boxes** (everywhere, and the Menu column): a style
  change across Admin; easy to do with CSS, but worth a look first.
- **"On hand" -> "Refinements"; remove "On hand" from the ingredient page:** naming and where
  on-hand lives - Kevin's call.
- **Delete the Duplicate button on the Drinks list:** easy, but it's the quick way to copy a
  drink without opening it - Kevin's call.
- **Recipe editor: eliminate the Unit column, glass size, menu section and the two tick boxes;
  amount -> parts:** each removes a feature (counted units like dashes and ice, per-drink sizes,
  menu sections, on the menu / favorites from the editor). Parts is now the default unit.
- **Grey out "before / after" for ingredients that are never added by hand:** whether a line is
  by hand depends on what's loaded at pour time, so it can't be greyed out reliably.
- **Ingredient types Alcohol / Mixer / Sweet / Sour / Garnish as toggle buttons:** a redesign of
  the ingredient form ("Garnish" would be today's "never on a pump").
- **Toggle to enable or disable glass and instructions:** unclear whether that's per drink or for
  the whole bot - ask David.
