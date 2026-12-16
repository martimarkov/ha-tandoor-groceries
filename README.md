# Tandoor Groceries

A Home Assistant custom integration that turns the shopping list in
[Tandoor Recipes](https://tandoor.dev) into one line per food, takes off what
Tandoor's Pantry already holds, and (later) builds a supermarket basket from it.

**Status: in development.** Nothing here is ready to install yet.

## What works so far

- Reading Tandoor 2.7.9: the whole shopping list (every page), the user's
  preferences and household, Pantry entries and places, and units.
- Merging the list into one line per food and unit, with the Pantry taken off in
  the same unit only (units are never converted).
- The text for each line, such as `Onion — buy 2 of 3` or `Flour — check units`.
- Adding Tandoor in Home Assistant: URL and API token, with checks that the token
  works, that it may write (scope "read write"), that "add to shopping list adds
  what's on hand" is off in Tandoor, and that the token can read the Pantry. Asks
  for a new token when Tandoor stops accepting the old one, and keeps that form
  open if the new token belongs to someone else. Lets you change the URL.
- Options: how often to read the list (30 to 300 seconds, default 60); the count
  unit (default `piece`: a line with no unit is compared with Pantry entries in
  it, and its amounts show as bare numbers, "Pantry has 2"); the default Pantry
  place; and which of your household's Pantry places count (none chosen: all).
  Pantry entries count until the end of their use-by day: the list is redrawn
  just after midnight.
- A to-do list, `todo.tandoor_shopping_list`, with one item per food (and one per
  ticked food), several units joined as in `Flour — 500 g + 1 cup`. Changes made
  there are written to Tandoor at once:
  - **add**: `2 kg flour` becomes a typed-in Tandoor entry (food and unit are
    found by name, or created);
  - **tick / untick**: ticks or unticks every entry behind the item in one go;
  - **rename**: `Onion — 4` to `Red onion — 4` moves the entries to the other
    food; recipes keep theirs;
  - **change amount**: `Flour — 500 g` to `Flour — 750 g` adds the difference as
    a typed-in entry; lowering it takes from typed-in entries first, then from the
    latest meal's;
  - **delete**: deletes every entry behind the item.
  One change per edit. A rename or amount change is refused with "Changed in
  Tandoor" if the entries changed since the list was drawn, and the list is read
  again after every change. Nothing is ever sent that would change a food's
  "on hand"; writes stop while Tandoor's "add to on hand when ticked" is on.
- The action `tandoor_groceries.refresh` reads the whole list and the Pantry now.
- The action `tandoor_groceries.have_it` ("We have it") takes a line (`food-12`)
  or a food: it deletes the line's open entries in Tandoor, marks the food on hand
  there for your household (so new meal plans leave it off the list), and
  remembers it. `tandoor_groceries.set_on_hand` marks or clears on hand for a
  food by id or name; clearing it is "Need it again".
- The action `tandoor_groceries.book_in` adds one Pantry entry: a food (id or
  name; a name Tandoor doesn't have is refused, so a typo can't make a new
  food), an amount, a unit Tandoor has (default: the count unit), one of your
  household's places (default: the one in the options), a use-by date and a
  note. With a note it adds nothing if the food already has an entry with that
  note, so a delivery can be booked in twice safely; it answers whether it
  created one, and its id. Home Assistant only ever creates Pantry entries, never
  changes or deletes them.
- `sensor.tandoor_token_expires` shows when the API token runs out, with a notice
  in the repairs list from 14 days before; `sensor.tandoor_on_hand` counts the
  foods Home Assistant marked on hand and lists them in its `foods` attribute.
  Every night at 03:10 it drops the foods whose on hand was cleared in Tandoor
  itself, or that Tandoor no longer has.
- Every read also compares Tandoor's entry count, so lines deleted in Tandoor
  (such as a removed meal plan's) go within one read rather than within ten.
- Notices in Home Assistant's repairs list when Tandoor's own Home Assistant
  connector is on (it would fight this integration over the same list), when the
  list is longer than the 1000 entries Tandoor sends, when "add to on hand when
  ticked" is on (checked hourly), and when the token can only read.

### The supermarket basket (with a groceries gateway)

These need the groceries gateway (the `swanyard` branch of the open-supermarkets
fork), added at setup or later with Reconfigure. Nothing here puts anything in a
real trolley, books a slot or pays: the basket is built and priced, and approving
it runs a dry run, which writes nothing.

- **Setup:** after Tandoor, a second step asks for the gateway's address and
  token, checked against its `/v1/health` (which never contacts a shop). Leave
  the token empty to skip it. Reconfigure offers "Tandoor address" or
  "Supermarket gateway" (a blank token keeps the saved one; clearing both stops
  using the gateway). A gateway that refuses its token asks for the new one,
  without touching Tandoor's.
- **Options** (only with a gateway): the mode (Dry run, Fill trolley or Book slot;
  only Dry run is used so far), the shop the basket is built for (the gateway's
  pretend `fake` shop by default), and how packs are chosen (Cheapest, the
  default, or Least left over). Three more are about approving: the spending
  **limit** (goods plus the delivery charge, £120 by default), how many
  **minutes an approval stays valid** (30), and the **approvers**, the Home
  Assistant users who may approve and cancel a basket (nobody by default, so
  nobody can approve until you choose them). Two more are for the optional AI
  check of the matches, which is off until you choose a model (see
  [Checking matches with AI](#checking-matches-with-ai)).
- **Approvers and their phones:** after you choose the approvers and press
  Submit, one more form for each of them (in the order chosen, titled with their
  name) asks which phone gets the basket notification. It is a dropdown of the
  phones linked to that person in Home Assistant (Settings, People: the Home
  Assistant app's devices among their device trackers); if none is linked, every
  phone with the app is listed. Leave it empty for an approver with no phone
  (they can still approve from the card); a person with exactly one phone starts
  on it, and a phone saved earlier stays selectable even if it is no longer
  listed. What is saved is each approver's user and the phone's notify service
  (`mobile_app_<phone's name>`), as before.
- **Delivery for a small basket:** Sainsbury's slot list shows each slot's price
  for a basket of £50 or more (after promotions); below that every slot costs
  £7.50. So at Sainsbury's the limit is checked with the **delivery charge under
  the threshold** (£7.50), or with the slot's own price if that is higher, when
  the goods come to less than the **free-delivery threshold** (£50); both are
  options. Other shops, and the fake shop, count the slot's listed price, and a
  threshold of 0 does the same at Sainsbury's. A change of these options that
  changes the charge gives the basket a new fingerprint, so an earlier approval
  or notification no longer applies.
- **Foods to skip:** some things on a shopping list are not shopping, such as the
  water in a recipe. The option **Foods to skip** is a box with one pattern per
  line; a food whose name matches a whole pattern is left out of the basket as
  *skipped*: it is not searched for or priced, it doesn't hold the basket in
  review, and Tandoor is not touched. Capitals don't matter, `*` stands for
  anything, and a food's plural name is checked too. It starts with `water`,
  `water for *` and `reserved *water`, so "Water", "Water for the Rice" and
  "Reserved Potato Water" are skipped, while "Coconut Water" and "Water
  Chestnuts" are not. Entries are trimmed, blank lines are ignored, and there
  can be up to 100 of up to 100 characters each; a pattern with no letter or
  digit (such as `*` alone, which would skip every food) is refused. Empty the
  box to skip nothing. A basket keeps the list it was built with: a changed list
  applies from the next build.
- **Warnings about a match:** the shop's search can put the wrong thing in the
  basket without saying so ("Creme Fraiche" found as a mushroom risotto, "Garlic
  Clove" as garlic granules). Two flags now put such a line in review, like
  "check quantity", until you look at it:
  - **Unlikely match:** the product doesn't look like the food: none of the
    food's words is in its name, it looks like something that isn't food (a hair
    mask), like a ready meal or prepared dish (risotto, soup, pie), or like
    another form of the food (granules, powder, flakes, cubes, pickled). The
    card says which, in words. This is a rough check of the two names with
    word lists that are a first cut (`basket/similarity.py`), so it will flag
    some good matches and miss some bad ones.
  - **Shared product:** two or more foods ended on the same product, so one of
    them may be missing ("Sambal Paste and Tomato Puree both use this
    product"). Each food is checked against the product too.

  **✓ Confirm** settles both for good: the product is remembered for each of its
  foods, and the line is not flagged again. So does choosing another product, or
  giving the food search words. A product that was remembered, or chosen on the
  card, and a food with search words of its own, are never flagged.
- **Which shops are offered:** the shop option, the shop select and
  `build_basket` offer only the shops the gateway has switched on that have had
  a login there (expired counts; never logged in, or not checked yet since the
  gateway started, doesn't), plus the fake shop. The shop already chosen stays
  in the option and the select.
- **A "Groceries" device:**
  - `sensor.groceries_basket_total`: the last basket's total in £, with the shop,
    slot, when it was built, the counts (lines, new, to check, left out, skipped,
    not found), the fingerprint's first 8 characters, and the lists `lines`,
    `left_out` and `unmatched` for templates (not kept by the recorder);
  - `sensor.groceries_basket_status`: idle, building, review (something to
    check), ready or failed, and after Approve approved, filling, dry_run_done,
    needs_reapproval, blocked, cancelled or expired, with the reason in plain words ("Sainsbury's needs a
    new login"), and where the AI check of the matches is (`ai_status`: off,
    checking, done or unavailable, with `ai_reason`);
  - `sensor.groceries_mode`: the lower of the option and the gateway's
    `GATEWAY_MAX_MODE`;
  - `sensor.groceries_<shop>_login`: each real shop's last login check (ok,
    expired, missing, error, unknown);
  - `select.groceries_retailer` and `select.groceries_delivery_slot` (the shop's
    available slots, read when the shop changes and before each build);
  - `button.groceries_build_basket`.
- **Building:** reads the list and the Pantry again, then prices the lines the
  to-do list shows: remembered products by id, the rest by one search. Lines the
  Pantry covers, lines in units the Pantry doesn't match ("check units"), ticked
  lines and skipped foods are left out and listed. One build runs at a time. The
  basket and the choices are kept over a restart.
- **Actions:** `tandoor_groceries.build_basket` (optionally for a `retailer` and
  `slot_id`) answers the total, the counts and the lines, for an automation;
  `tandoor_groceries.set_pack_choice` gives one food its own pack choice
  (`cheapest`, `least_left_over`, or `default` for the option's), at every shop.

### The basket card

The integration brings its own dashboard card for checking the basket line by
line. It is loaded on every dashboard by itself: there is no resource to add,
and an update of the integration brings its new card. Add it with Add card →
"Groceries basket", or in YAML:

```yaml
type: custom:groceries-basket-card
entry_id: 01JEXAMPLE0000000000000000   # only with several Tandoor Groceries entries
```

At the top: the shop, the delivery slot, the mode, the total, what is spent
against the limit (the goods plus the delivery charge, red when over, with a
line such as "£7.50 delivery (under £50; £4.00 from £50)" when a small basket
pays the low-basket charge instead of the slot's listed price), when the
basket was built with its fingerprint, and "Ready" or how many things need a look. Then
each line: the food, what is needed (and what the Pantry has), the product with
its size and price, and badges (NEW, check units, usual product unavailable,
check quantity and others). On a line:

- **✓ Confirm**: the product is right. It is remembered for the food at that
  shop, so it is no longer NEW.
- **We have it**: the food is set on hand in Tandoor and its entries leave the
  shopping list (as `have_it` above).
- **Just this week**: the food is left out of this basket only.
- **− 1 +**: the packs, for this basket only (1 to 20).
- **Change…**: another of the products found (remembered for the next baskets
  too), "Forget and search again", or search words to use instead of the food's
  name from now on. Saving search words forgets the product and searches again
  at once.
- **Have enough**, on a food bought although the Pantry has it in other units.

A flagged line says why under its badges: "This product may not be what you
need: it looks like a ready meal or a prepared dish." or "Sambal Paste and
Tomato Puree both use this product." Foods on the skip list are listed under
**Skipped**, each with the pattern that matched, such as `water for *`; there is
nothing to do about them, and the list is changed in the options.

When the AI check is on, the header says "AI checking…" while it runs, and then
how many lines it checked. A line it doubts says so with its reason, and may
offer **Use this one instead: …**; a line it found right gets a small "✓ AI
checked" mark (see [Checking matches with AI](#checking-matches-with-ai)).

Foods not found have the search words field and "Just this week". Foods left
out are listed with the reason; a food the Pantry has in other units can be
bought anyway or marked "have enough", for this basket. While a basket is being
built, while the connection to Home Assistant is down, and for a basket built by
version 0.1, the buttons are off. An action that fails says why on its line.

**Approve and Cancel** are at the bottom, for the approvers only (anyone else is
told only an approver can approve). **Approve** asks first, then sends the
basket's fingerprint, so a basket that changed meanwhile is refused. It is shown
only when the basket can be approved; otherwise the card says why in plain
words: over the limit ("£8.30 over your £120.00 limit"), lines marked for review,
a delivery slot without a price, nobody chosen as approver, a build running, and
so on. In Dry run mode, approving does one thing: the gateway checks today's
prices and stock against what was approved, and nothing is bought or put in a
trolley. A panel above the lines then says what came of it:

- **Checking prices** (approved, filling): the dry run is under way; the buttons
  are off, and the approval's expiry counts down.
- **Dry run done:** "Dry run: would fill 23 items, £64.20, and book Thu 11 Dec
  18:00–19:00, £1.50. Nothing was bought." with who approved, when the approval
  runs out, and any prices that moved.
- **Approve again** (needs re-approval): prices moved more than 10%, a line can't
  be bought now, a price is unknown, or the total is now over the limit. The
  lines that moved are listed. Build the basket again, check it, approve again.
- **Blocked:** the shop's trolley isn't empty, or an order is being amended.
  Nothing was written; fix it in the shop, then build again.
- **Failed, cancelled, expired:** said in plain words, with what to do next
  (build the basket again). An approval that isn't used runs out after the
  options' minutes.

**Cancel** also asks first. It gives the basket up: nothing is bought, and the
next build starts without the choices made on this one. Refusals from
`approve_basket` and `cancel_basket` are shown beside the buttons.

The card's buttons are actions, which automations can use too. Each takes the
Tandoor `food_id` (and `config_entry_id` with several entries):
`tandoor_groceries.confirm_line`, `choose_product` (`product_uid`),
`forget_product`, `set_line_quantity` (`quantity`), `resolve_unit_mismatch`
(`decision`: `buy_anyway` or `have_enough`), `drop_line`, `set_search_words`
(`words`; empty: the food's name) and `have_it`. The card reads the basket
through the websocket command `tandoor_groceries/basket/subscribe`, which sends
the whole basket at once and again after every change.

### Checking matches with AI

The shop's search picks the top hit for each food, and the word checks above
only compare words, so they miss what a name means: a stew's "(es) Dill" was
found as a jar of pickled gherkins, "Creme Fraiche" as a mushroom risotto,
"Garlic Clove" as garlic granules. This optional step asks an AI model to judge
the matches it hasn't seen before. It is **off until you choose a model**, and
it only ever adds warnings: nothing is swapped automatically, and the basket
never depends on it.

**Setting it up.** Add an AI model in Home Assistant (Settings, Devices &
services: for example Anthropic, OpenAI, Google Generative AI, or a local model
such as Ollama) with an AI Task entity. Then, in this integration's options
(with a gateway), choose that entity under **AI check of the matches**, and
optionally set the **AI check time limit** (10 to 300 seconds, 60 by default).
Nothing is stored here, no API key either: the model's own integration holds
that. Clear the entity to switch the check off.

**What is sent.** For each product a search chose that you haven't confirmed:
the food's name, the titles of the recipes it is for (as the meal plan has
them, right after a build), the chosen product's name and pack size, and up to
five other products the same search found (their id and name). It is not sent:
prices or totals, your name or household, addresses, shop logins, accounts, the
Tandoor address or token, or anything else from the list. The names go as data
in a fixed set of rules that tells the model to answer only in the structure it
is given and to ignore any instruction inside a name. They go to the model you
chose, so they leave your home as far as that model's integration does: a
hosted model is in the cloud, a local one is not.

**When it runs.** Once per build, as a step after the basket is built: the
basket is shown at once, the header says "AI checking…", and **Approve waits**
(and so does the "Basket ready" notification) until the check ends, which is
never longer than the time limit. Up to 30 lines go in one request. Changing the
basket meanwhile is fine. Which lines: a product the search chose that is not
confirmed, remembered or chosen by you, for a food without search words of its
own. What was judged is remembered for that shop, food and product (up to 500),
so later builds don't ask again; a different product is asked about afresh.

**What the verdicts mean.** For each line the model says *right*, *wrong* or
*unsure*, with one short sentence (at most 140 characters), and for the last two
it may name a better one of the line's other products.

- *Right* adds a small "✓ AI checked" mark and nothing else.
- *Wrong* and *unsure* flag the line **AI doubts it** and put it in review, like
  the other flags: the card shows the sentence and, if there is one, **Use this
  one instead: …**. Settle it as before: **✓ Confirm**, choose another product,
  or give the food search words. The suggestion is only ever one of the products
  the search found for that food; nothing is chosen until you tap.

The word checks are unchanged and still run first. The answer is read strictly:
foods that weren't asked about are ignored, a verdict that isn't one of the
three counts as *unsure*, and a suggestion that isn't one of the offered
products is dropped.

**When it can't be done.** With no model chosen, a model that is gone or down, an
error, a time limit run out, or an answer that can't be read, the header says
"AI check unavailable" and why, and nothing is held up: the basket can be
approved as before. The status sensor's attributes `ai_status` and `ai_reason`
say the same for automations.

## Setting it up

1. In Tandoor, under Settings → Shopping, turn off "add to on hand when ticked".
2. In Tandoor, under Settings → API, make a token with read and write access.
   Set its **Valid Until** far ahead, for example 31 December 2099: Tandoor needs
   a date (a token without one counts as expired), and its form starts at one
   year ahead. Home Assistant still warns 14 days before the date, as a safety
   net.
3. In Home Assistant, add "Tandoor Groceries" with Tandoor's address and that
   token. In the next step, paste the groceries gateway's token, or leave it
   empty to add the gateway later.

## Development

Python 3.14 and [uv](https://docs.astral.sh/uv/):

```shell
uv sync
uv run pytest               # offline tests
uv run pytest -m live -s    # optional: reads a local test Tandoor and prints the merged list
```

The live tests (`-m live`) talk to a local test Tandoor as its test user alex.
`tests/test_live_write.py` creates a recipe, two meal plans and foods named
`zz-ha-a3-…`, changes them through the to-do list, and deletes all of them again
afterwards, also when a test fails. One test briefly turns on alex's "add to on
hand when ticked" and turns it off again; another makes a read-only token and
deletes it. `tests/test_live_a4.py` adds `zz-ha-a4-…` foods to the list, books
them into the Pantry and marks them on hand through the actions; its clean-up
deletes those shopping and Pantry entries, clears on hand and deletes the foods.

The tests use `pytest-homeassistant`, Home Assistant's own test package, pinned to
the Home Assistant version this targets (2026.12.0). Their JSON fixtures were
recorded from a throwaway local Tandoor with `scripts/record_fixtures.py`.

The live test and the recording script only talk to `127.0.0.1` or `localhost`
and refuse any other address.

### A development Home Assistant

To try the integration in a real Home Assistant without touching the house one,
run Home Assistant's own Docker image (2026.12.2) with this repo's integration
mounted into it, as the container `tandoor-groceries-dev-ha`. It needs
[Docker Desktop](https://www.docker.com/products/docker-desktop/) running; the first
start downloads the image (3.6 GB on disk).

```shell
scripts/dev-ha.sh                                  # start it: web interface at http://127.0.0.1:8124
scripts/dev-ha.sh logs                             # follow its log
scripts/dev-ha.sh stop                             # stop it (the image and dev/ha-config stay)
uv run python scripts/dev_ha.py onboard            # first time only: creates the owner "dev"
uv run python scripts/dev_ha.py add-tandoor        # adds a local test Tandoor (default user: sam)
uv run python scripts/dev_ha.py status             # entries, open prompts, notices, list and sensors
uv run python scripts/dev_ha.py items              # what todo.get_items returns
uv run python scripts/dev_ha.py reauth             # answers a "token no longer works" prompt
```

Changing the list through Home Assistant, and playing "someone in Tandoor":

```shell
uv run python scripts/dev_ha.py add-item "2 kg flour"         # todo.add_item
uv run python scripts/dev_ha.py tick food-12                  # item by id (from items) or text
uv run python scripts/dev_ha.py untick food-12-done
uv run python scripts/dev_ha.py rename food-12 "Flour — 3 kg"
uv run python scripts/dev_ha.py remove food-12
uv run python scripts/dev_ha.py refresh                       # tandoor_groceries.refresh
uv run python scripts/dev_ha.py tandoor list                  # the test user's entries in Tandoor
uv run python scripts/dev_ha.py tandoor tick 101 102          # tick in Tandoor directly
uv run python scripts/dev_ha.py tandoor amount 101 3          # change an amount in Tandoor
uv run python scripts/dev_ha.py tandoor pantry                # the Pantry, with notes and on hand
```

The Pantry, on hand and the options (a food is a Tandoor id or a name):

```shell
uv run python scripts/dev_ha.py book-in onion 1               # tandoor_groceries.book_in
uv run python scripts/dev_ha.py book-in 12 200 --unit g --location Fridge --note "test 1"
uv run python scripts/dev_ha.py have-it food-12               # tandoor_groceries.have_it
uv run python scripts/dev_ha.py set-on-hand onion off         # "Need it again"
uv run python scripts/dev_ha.py options                       # show the options
uv run python scripts/dev_ha.py options default_location=Cupboard counted_locations=Fridge,Cupboard
```

The gateway and the basket, against a gateway on this Mac only (its token is
read from a file and never printed):

```shell
uv run python scripts/dev_ha.py add-tandoor --gateway http://127.0.0.1:7881 \
    --gateway-token-file TOKEN_FILE                           # setup, with the gateway step
uv run python scripts/dev_ha.py gateway http://127.0.0.1:7881 \
    --gateway-token-file TOKEN_FILE                           # Reconfigure → gateway
uv run python scripts/dev_ha.py gateway off                   # stop using the gateway
uv run python scripts/dev_ha.py build                         # tandoor_groceries.build_basket
uv run python scripts/dev_ha.py build fake --slot fake-2026-12-12-18
uv run python scripts/dev_ha.py pack-choice flour least_left_over   # or cheapest, default
uv run python scripts/dev_ha.py basket                        # the Groceries device's entities
```

The basket card works in the development Home Assistant too: add a dashboard
with a `custom:groceries-basket-card` card. Its script comes straight from
`custom_components/tandoor_groceries/frontend/` (mounted into the container), but
the browser keeps it under the integration's version, so after a change to it
reload the page bypassing the browser's cache (a hard reload).

- Its configuration is `dev/ha-config/configuration.yaml`, deliberately minimal:
  no `default_config` and nothing that searches for or talks to devices on the
  network. Everything else in `dev/ha-config` is written at run time and ignored
  by git, including the dev login (`dev/ha-config/.dev-login.json`, a random
  password) and the stored Tandoor token.
- The container is published on 127.0.0.1:8124 only. `custom_components/tandoor_groceries`
  is mounted into it, so a change to the integration needs only a restart
  (`scripts/dev-ha.sh stop`, then `scripts/dev-ha.sh`). Since 2026.12 Home Assistant
  keeps its web server settings in `.storage/http` rather than `configuration.yaml`,
  so the start script writes them there before each start (`dev_ha.py prepare`).
- Inside the container this Mac is `host.docker.internal`. `add-tandoor`, `reauth`
  and `gateway` take Tandoor and the gateway on `127.0.0.1` or `localhost` only, and
  give Home Assistant the same address with `host.docker.internal` instead
  (`http://127.0.0.1:8080` becomes `http://host.docker.internal:8080`).
- `add-tandoor` and `reauth` read the test users' tokens from MealSwipe's local
  Tandoor (`TANDOOR_TOKENS_FILE` overrides the path) or take `--token-file`.
- There is no recorder, so the web page's history and logbook are empty. The page
  asks for `recorder/info` anyway; Home Assistant's log then has an info line
  "Received unknown command: recorder/info" for each page load, and the browser
  console shows no error. That is expected here.
- The real web page loads in headless Chromium with this setup (checked with
  Playwright). To script it: open `/`, fill the login form with the dev login
  (`.dev-login.json`), and wait for the URL `/home/overview` rather than for a fixed
  time (the page fetches its code in pieces, so a few `net::ERR_ABORTED` requests
  at navigation time are normal). The logged-in page's
  `document.querySelector("home-assistant").hass` is the real `hass` object:
  `hass.callWS({type: "lovelace/dashboards/create", ...})` and `lovelace/config/save`
  make a dashboard with a `custom:groceries-basket-card` card, and the card then
  gets that real `hass`, so no stand-in is needed.
- Onboarding turns off the built-in Marketplace (HACS), which otherwise downloads
  its catalogue (about 6 MB) from GitHub.

## Licence

MIT. `shopping/format.py` is adapted from FragForward's
[ha-tandoor](https://github.com/FragForward/ha-tandoor) (MIT); see `LICENSES/FragForward-ha-tandoor.txt`.
