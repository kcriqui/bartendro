# Bartendro Software Comments   
## General   
- [x] Properly capitalize all headings
  Done (2026-12-15): guest headings capitalized (Our Favorites, Cocktail Categories, Ingredients, Size, Strength, Sweet / Tart).
- [x] Design for portrait orientation   
  Done (2026-12-16): on a tablet held upright (checked at 800 x 1280) the home screen uses most of the height, with bigger buttons. The other pages already fit the width.
- [x] When pouring drinks, pumps should be pulsed to maximize mixing
  Done (2026-10-31, 69b1426; 2026-12-12, b110a16): Admin > Options > pour mixing. The default, "matched", runs every pump at once, each slowed to finish with the longest pour, so the mix is even from top to bottom; "pulsed" pours the shorter ingredients in bursts spread over the longest one.
###   
###   
## Cocktail Screen  
- [x] Change “the essentials” to “Our Favorites”
  Done (2026-12-15), also in Admin (the Drinks list's "Favorite" column, the drink editor, parties).
- [x] Change “the menu” to “Cocktail Categories”
  Done (2026-12-15).
- [x] Center justify headings
  Done (2026-12-15): the home screen's headings and a party's welcome line are centered.
- [x] Have six top drinks and six categories   
  Done (2026-12-16): six favorites, and the category buttons in rows of three in portrait. How many categories there are follows the bottles loaded.
- [x] A place to control basic customization of this screen might be good
  Done: Admin > Parties. A party sets this screen's title, welcome text, colours, logo or LED sign, robot picture, and its own drink list with featured drinks in place of Our Favorites.
- [x] Put the description inside the buttons?   
  Done (2026-12-16): the whole card is the button, with the name, ingredients and description in it. Phones show just the names of the favorites.
  
## Pour Screen  
- [x] The taster button is missing
  Done (2026-12-15): the Taster button now shows by default (Admin > Options > show taster).
- [x] Something is wrong with a stronger weaker calculation
  Done (rewrite): each strength step makes the alcoholic ingredients 25% more (or less) of the mix, then the drink is scaled back to the chosen size, so the glass stays the same size. Tested; the old app's calculation isn't used any more.
- [x] Sweeter tartar is missing on the margarita
  Done (2026-12-15): a Sweet / Tart control on drinks with a sweet or tart ingredient (set under Ingredients). Tarter adds tart ingredients and takes away sweet ones; Admin > Options > show tartness hides it.
- [x] Strength should adjust only amounts of things that are defined as alcohol and not mixers
  Done: strength changes only ingredients marked Alcoholic under Admin > Ingredients; mixers follow only because the glass size stays the same.
- [x] Add a pop-up box that says “place cup under spout” with a big OK button. Clicking OK clears the pop-up.
  Done (2026-12-15): before every drink, taster and shot. OK pours; Cancel closes it. Drinks with something to do first (ice, muddled mint) list it in the same pop-up.
- [ ] Add a toggle to the menu definition section to enable or disable glass and instructions  
  Open. To ask: one switch for the whole bot, or per party or drink?
  
## Shot Screen  
- [x] Use the same layout as on cocktails screen, i.e. multiple columns with the descriptions below the buttons or inside the buttons.   
  Done (2026-12-16): the same cards as the cocktails, in green, with the description inside.
  
## Admin  
### General  
- [x] Duplicate the save and other buttons at the top of each screen
  Done differently (2026-12-15): on the drink and ingredient editors, Save / Back / Duplicate / Delete float at the bottom of the screen while the form scrolls, so they're always in reach.
- [x] Change tick boxes to on/off buttons  
  Done (2026-12-16): every tick box in Admin is an on/off switch (except "remove the logo").
  
### Dispensers  
- [ ] Change “on hand” to “Refinements”  
  Open. To ask: is "Refinements" the list of things added by hand (ice, bitters, mint, limes)?
- [x] Add dropdown for ingredient selection
  Done: each pump's bottle box suggests ingredients as you type (a dropdown list), and saves as soon as it changes.
- [x] Why “tics/ml”? Not needed
  Done (2026-12-15): hidden. Flow calibration isn't used (ratios matter); it only shows on a pump that already has a value.
- [x] Make the number of drinks a button or flyover that lists the name of the drinks.
  Done (2026-12-15): click "N drink(s)" on a pump to list them.
    - [x] Bonus points if clicking on a drink opens the drink editor.
      Done (2026-12-15): each drink in the list links to its editor.
- [x] Add “Pump” in front of “#”
  Done (2026-12-15): "Pump 3".
- [x] Test size should be determined by in drink option setting.
  Done: the Test button pours the "test dispense ml" setting under Admin > Options (10 ml by default).
  
### Drinks  
- [ ] Change to “Recipes”?  
  Open: the tab is still "Drinks"; the editor already says "Edit recipe".
- [x] Add update button at top
  Done differently: the Menu and Favorite switches on this page save as soon as they're clicked, so there's nothing to update.
- [x] Add sort feature for all columns
  Done (2026-12-15): click a heading to sort, again to reverse.
- [x] Add show only drinks that can be made button
  Done (2026-12-15): a "Can make now" button next to the filter box.
- [x] Change “Now” to “Status”
  Done (2026-12-15).
- [x] Change “Menu” to On/Off toggle button  
  Done (2026-12-16), and "Favorite" too.
- [x] Delete duplicate button, redundant  
  Done (2026-12-16): Duplicate is only in the drink editor now.
  
### Recipe Creation   
- [x] Add a “Modify Recipe” header
  Done (2026-12-15): "Edit recipe" ("New recipe" for a new drink).
- [ ] Eliminate unit column  
  Open. To decide: new recipes are in parts, but by-hand lines need a unit (2 dashes, 1 wedge).
- [x] Change amount to parts  
  Done (2026-12-13): amounts are parts (ratios) by default; ml, cl and oz are still possible.
- [x] Eliminate by hand column, or make it automatic as it’s defined in ingredients
  Done: whether a line is pumped or added by hand is now worked out when the drink is poured (on a pump: pumped; never-on-a-pump ingredients, or not on a pump but on hand: by hand). The column now only says when a by-hand line goes in: before or after the pour.
    - [ ] This should be great out and unchangeable if the ingredient is not meant to be added by hand  
      Open. To decide: "before" also works on a pumped line (it is poured first, like an absinthe rinse), so greying it out would remove that.
- [x] Eliminate glass size  
  Done (2026-12-16): hidden. It only shows on a drink that already has its own size.
- [ ] Define menu selection. Why?  
  Open. "Menu section" puts a drink in a category by hand; left empty, the main spirit decides.
- [ ] The two menu tick boxes are redundant with previous. Eliminate   
  Open: On the menu and In "Our Favorites" are both here and on the Drinks list.
- [x] Duplicate saved, cancel, duplicate, and delete buttons to top of window
  Done differently (2026-12-15): they float at the bottom of the screen while the form scrolls.
- [x] Change cancel button to back
  Done (2026-12-15), on the drink and ingredient editors.
  
### Ingredients   
- [x] Change kind to Type
  Done (2026-12-15).
- [ ] Ingredient Types are:  
  Open: now an "Alcoholic" tick box, a type (sweet, tart or other) and a "Never on a pump" tick box, which covers garnishes.
    - [ ] Alcohol  
    - [ ] Mixer  
    - [ ] Sweet  
    - [ ] Sour  
    - [ ] Garnish  
- [x] Ingredients might be both a mixer and sweet or sour, but cannot be sweet and sour at the same time
  Done in the data: an ingredient is alcoholic or a mixer (a tick box), and separately sweet, tart or neither (one choice, so never both). The toggle buttons below aren't done.
    - [ ] Change pulldown to buttons that toggle off and on to define ingredient type  
- [x] Add sort functionality by each column
  Done (2026-12-15): click a heading to sort, again to reverse.
- [x] Change brand of to kind of
  Done (2026-12-15), on the list and the ingredient page.
- [x] Center ABV results under the ABV heading
  Done (2026-12-15).
- [x] Duplicate safe canceled delete buttons at top of page
  Done differently (2026-12-15): Save / Back / Delete float at the bottom of the screen while the form scrolls.
- [x] Change the cancel button to a back button
  Done (2026-12-15).
- [ ] Remove on hand checkbox. This functionality should be added to the custom menu set up screens  
  Open: it is here and in the "On hand" list under Dispensers. Party pages don't have it.
