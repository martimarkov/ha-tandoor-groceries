/*
 * groceries-basket-card: the supermarket basket Tandoor Groceries built, to review line by line.
 *
 * The integration serves this file and loads it on every dashboard, so there is no resource to
 * add. On a dashboard:
 *
 *     type: custom:groceries-basket-card
 *     entry_id: 01JEXAMPLE0000000000000000   # only needed with several Tandoor Groceries entries
 *
 * The card subscribes to "tandoor_groceries/basket/subscribe" (websocket.py): the whole basket
 * at once, then again after every change. It changes the basket with the integration's actions
 * (services.yaml) and shows their errors on the line they were for. While a build runs, or
 * while the connection to Home Assistant is down, its buttons are off.
 *
 * The header's spend line counts the delivery charge the integration counts, and says when that is
 * the low-basket charge for a small basket, not the slot's listed price.
 *
 * A line the build doubts says why under its badges: "This product may not be what you need: ..."
 * for a product that looks unlikely for a food (the event's "doubts", keys the card words), and
 * "A and B both use this product" when foods share one. Confirming the line settles both. Foods on
 * the options' skip list (recipe water) are listed under "Skipped"; they are never searched.
 *
 * When the options name an AI model, the header says "AI checking…" while the check of the
 * matches runs (Approve waits for it), then how many lines it checked, or why it was unavailable
 * (the event's "ai"). A line the AI doubts says why under its badges, in the AI's own words
 * (shown as text, never as markup), and offers "Use this one instead: <product>" when the AI
 * names one of the line's other products. A line it found right gets a small "AI checked" mark.
 * Nothing is ever switched without a tap.
 *
 * At the bottom, approvers get Approve and Cancel (the actions approve_basket and cancel_basket,
 * each after a confirm step), or the reason Approve isn't possible; above the lines, a panel says
 * what came of an approval (a dry run's answer, prices that moved, a blocked trolley). Their
 * errors show beside the buttons.
 *
 * Plain JavaScript: a custom element with a shadow DOM and Home Assistant's theme colours, no
 * imports and no build step.
 */
(() => {
  "use strict";

  const CARD = "groceries-basket-card";
  const DOMAIN = "tandoor_groceries";
  const SUBSCRIBE = `${DOMAIN}/basket/subscribe`;
  /** The version of the basket event this card reads (websocket.py MESSAGE_VERSION). */
  const VERSION = 2;
  /** The most packs a line can be set to (runner.py MAX_LINE_QUANTITY). */
  const MAX_QUANTITY = 20;
  /** Stepper presses within this many milliseconds are sent as one change. */
  const QUANTITY_DELAY = 700;
  /** The product drop-down's "Forget and search again". */
  const FORGET = "__forget__";
  /** A card taken off the page keeps its subscription this long, in case it comes straight back. */
  const LEAVE_DELAY = 1000;

  /** The mode, as the options name it, and its colour. */
  const MODES = {
    dry: ["Dry run", "info"],
    trolley: ["Fill trolley", "warning"],
    live: ["Book slot", "error"],
  };
  /** A line's flags as badges. */
  const FLAGS = {
    new: ["NEW", "primary"],
    check_quantity: ["Check quantity", "warning"],
    many_packs: ["Many packs", "warning"],
    usual_unavailable: ["Usual product unavailable", "error"],
    stock_unknown: ["Stock unknown", "warning"],
    sold_by_weight: ["Sold by weight", "warning"],
    unlikely_match: ["Unlikely match", "warning"],
    shared_product: ["Shared product", "warning"],
    ai_doubt: ["AI doubts it", "warning"],
  };
  /** Flags that confirming the line's product settles (builder.py CONFIRM_FLAGS). */
  const CONFIRMABLE = [
    "new",
    "usual_unavailable",
    "stock_unknown",
    "unlikely_match",
    "shared_product",
    "ai_doubt",
  ];
  /** Why a product looks unlikely for a food, by the event's reason (similarity.py). */
  const DOUBTS = {
    no_common_word: "it has no word in common with the food",
    not_food: "it looks like something that isn't food",
    ready_meal: "it looks like a ready meal or a prepared dish",
    different_form:
      "it looks like a different form of the food, such as granules, flakes, cubes or pickled",
  };
  /** Why the AI check was unavailable, by the event's ai.reason (basket/ai_check.py AiReason). */
  const AI_REASONS = {
    no_entity: "no AI model is chosen in the options",
    entity_missing: "the AI model chosen in the options isn't there or isn't available",
    timeout: "the AI model took longer than the time limit in the options",
    error: "the AI model returned an error",
    bad_answer: "the AI model's answer couldn't be read",
  };
  /** What the AI check said about a doubted line, by verdict. */
  const AI_VERDICTS = {
    wrong: "The AI thinks this isn't what you need",
    unsure: "The AI isn't sure this is what you need",
  };
  /** Why a food was left out, in the order they are listed. */
  const LEFT_OUT = {
    check_units: "Check units: the Pantry has it, but in other units",
    have_enough: "Have enough",
    this_week: "Just this week",
    on_hand: "We have it",
    covered: "The Pantry has enough",
    ticked: "Ticked in Tandoor",
    skipped: "On your skip list",
  };
  /** Skipped foods are listed apart from the rest that was left out. */
  const SKIPPED = "skipped";
  const SKIPPED_HELP =
    "These are never searched or priced, and Tandoor is not touched. " +
    "Change the list in the Tandoor Groceries options.";
  /** Statuses in which an approval is running, or ended, or the basket was given up. */
  const CLOSED = ["cancelled", "expired"];
  const APPROVING = ["approved", "filling"];
  /** The key of the approval's own action and error. */
  const APPROVAL = "approval";
  /** What can't be approved now, in plain words, by the refusal's key (strings.json). */
  const REASONS = {
    build_running: "The basket is being built. Approve is possible once the build is done.",
    ai_checking:
      "The AI is still checking the matches. Approve is possible once it is done, which " +
      "takes no longer than the time limit in the options.",
    no_basket: "There is no basket yet. Build one first.",
    basket_closed: "This basket was cancelled or its approval ran out. Build it again.",
    approval_running: "The basket is being approved right now.",
    basket_outdated: "This basket was built by an older version of Tandoor Groceries. Build it again.",
    no_approvers:
      "Nobody can approve baskets yet. Choose the approvers in the Tandoor Groceries options.",
    already_approved: "This basket was approved already and its dry run is done.",
    empty_basket: "There is nothing in the basket to approve.",
    slot_price_unknown:
      "The delivery slot has no price, so the total can't be checked against the limit. " +
      "Choose another slot and build the basket again.",
    not_an_approver: "Only an approver can approve.",
  };
  /** Subscribing is tried again after these errors: they pass once Home Assistant is ready. */
  const RETRY_CODES = ["unknown_command", "not_found", "home_assistant_error", "unknown_error"];

  const STYLE = `
    :host { display: block; }
    ha-card { padding: 16px; box-sizing: border-box; }
    .tone-primary { --tone: var(--primary-color, #03a9f4); }
    .tone-info { --tone: var(--info-color, #039be5); }
    .tone-success { --tone: var(--success-color, #43a047); }
    .tone-warning { --tone: var(--warning-color, #ffa600); }
    .tone-error { --tone: var(--error-color, #db4437); }
    .tone-neutral { --tone: var(--secondary-text-color, #727272); }
    .header { display: grid; gap: 2px; }
    .row {
      display: flex; align-items: center; justify-content: space-between; gap: 8px;
      flex-wrap: wrap;
    }
    .title { font-size: var(--ha-font-size-xl, 20px); font-weight: 500; line-height: 1.3; }
    .total {
      font-size: var(--ha-font-size-3xl, 28px); font-weight: 600; line-height: 1.2;
      margin-top: 4px; font-variant-numeric: tabular-nums;
    }
    .dim { color: var(--secondary-text-color); }
    .small { font-size: var(--ha-font-size-s, 12px); }
    .fingerprint { font-family: var(--ha-font-family-code, ui-monospace, monospace); }
    .chip, .badge {
      display: inline-flex; align-items: center; gap: 6px; border-radius: 999px;
      white-space: nowrap; color: var(--primary-text-color);
      background: var(--secondary-background-color, rgba(127, 127, 127, 0.12));
      background: color-mix(in srgb, var(--tone) 16%, transparent);
    }
    .chip::before, .badge::before {
      content: ""; flex: none; border-radius: 50%; background: var(--tone);
    }
    .chip { padding: 3px 10px; font-size: var(--ha-font-size-s, 12px); font-weight: 500; }
    .chip::before { width: 8px; height: 8px; }
    .chip.big { padding: 4px 12px; font-size: var(--ha-font-size-m, 14px); }
    .badge { padding: 1px 8px; font-size: 11px; font-weight: 600; letter-spacing: 0.02em; }
    .badge::before { width: 6px; height: 6px; }
    .badges { display: flex; flex-wrap: wrap; gap: 4px; }
    .why { display: grid; gap: 2px; font-size: var(--ha-font-size-s, 12px); }
    .banner {
      margin-top: 12px; padding: 8px 12px; border-radius: 8px;
      border-left: 4px solid var(--tone);
      background: var(--secondary-background-color, rgba(127, 127, 127, 0.12));
      background: color-mix(in srgb, var(--tone) 12%, transparent);
      display: flex; align-items: flex-start; justify-content: space-between; gap: 8px;
    }
    .section { margin-top: 20px; }
    .section-title {
      display: flex; align-items: baseline; gap: 8px; padding-bottom: 6px;
      font-size: var(--ha-font-size-l, 16px); font-weight: 500;
    }
    .entry { display: grid; gap: 6px; padding: 12px 0; border-top: 1px solid var(--divider-color); }
    .entry.look { box-shadow: inset 3px 0 0 var(--warning-color, #ffa600); padding-left: 12px; }
    .entry.compact { padding: 8px 0; gap: 2px; }
    .head { display: flex; align-items: baseline; justify-content: space-between; gap: 12px; }
    .name { font-weight: 600; overflow-wrap: anywhere; }
    .money { font-weight: 600; white-space: nowrap; font-variant-numeric: tabular-nums; }
    .product { overflow-wrap: anywhere; }
    .food {
      display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
      gap: 6px 8px;
    }
    .buttons { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
    button {
      font: inherit; font-size: var(--ha-font-size-m, 14px); font-weight: 500; line-height: 1;
      min-height: 36px; padding: 0 14px; border-radius: 18px; cursor: pointer;
      border: 1px solid var(--divider-color, rgba(127, 127, 127, 0.4));
      background: none; color: var(--primary-color); -webkit-tap-highlight-color: transparent;
    }
    button:hover:not(:disabled) {
      background: color-mix(in srgb, var(--primary-color) 8%, transparent);
    }
    button.filled {
      background: var(--primary-color); border-color: var(--primary-color);
      color: var(--text-primary-color, #fff);
    }
    button.filled:hover:not(:disabled) {
      background: color-mix(in srgb, var(--primary-color) 85%, black);
    }
    button[aria-expanded="true"] {
      background: color-mix(in srgb, var(--primary-color) 12%, transparent);
    }
    button:disabled { opacity: 0.4; cursor: default; }
    button:focus-visible, select:focus-visible, input:focus-visible {
      outline: 2px solid var(--primary-color); outline-offset: 2px;
    }
    .stepper {
      display: inline-flex; align-items: center; border-radius: 18px;
      border: 1px solid var(--divider-color, rgba(127, 127, 127, 0.4));
    }
    .stepper button { border: 0; min-width: 40px; padding: 0; font-size: 20px; }
    .stepper .qty {
      min-width: 28px; text-align: center; font-weight: 600; font-variant-numeric: tabular-nums;
    }
    .stepper .qty.pending { color: var(--primary-color); }
    .change {
      display: grid; gap: 12px; padding: 12px; border-radius: 12px;
      background: var(--secondary-background-color, rgba(127, 127, 127, 0.08));
    }
    .field { display: grid; gap: 4px; }
    .search { display: flex; gap: 8px; }
    .search input { flex: 1; }
    select, input {
      font: inherit; font-size: 16px; color: var(--primary-text-color);
      background: var(--card-background-color, var(--ha-card-background, #fff));
      border: 1px solid var(--divider-color, rgba(127, 127, 127, 0.4)); border-radius: 8px;
      min-height: 40px; padding: 0 10px; width: 100%; min-width: 0; box-sizing: border-box;
    }
    select:disabled, input:disabled { opacity: 0.5; }
    .error {
      display: flex; align-items: flex-start; justify-content: space-between; gap: 8px;
      color: var(--error-color, #db4437); font-size: var(--ha-font-size-m, 14px);
    }
    .error button, .banner button {
      min-height: 28px; padding: 0 8px; border: 0; color: inherit; font-size: 18px;
    }
    .working { color: var(--secondary-text-color); font-size: var(--ha-font-size-s, 12px); }
    .empty { color: var(--secondary-text-color); padding: 12px 0 4px; }
    .footer {
      margin-top: 16px; padding-top: 12px; border-top: 1px solid var(--divider-color);
      display: grid; gap: 10px;
    }
    .spend { margin-top: 2px; font-variant-numeric: tabular-nums; }
    .spend.over { color: var(--error-color, #db4437); font-weight: 600; }
    .meter {
      height: 6px; border-radius: 3px; margin-top: 4px; overflow: hidden;
      background: var(--divider-color, rgba(127, 127, 127, 0.3));
    }
    .meter > span { display: block; height: 100%; background: var(--tone); }
    .panel {
      margin-top: 12px; padding: 12px; border-radius: 8px; display: grid; gap: 6px;
      border-left: 4px solid var(--tone);
      background: var(--secondary-background-color, rgba(127, 127, 127, 0.12));
      background: color-mix(in srgb, var(--tone) 12%, transparent);
    }
    .panel .lead { font-weight: 600; }
    .panel ul { margin: 0; padding-left: 20px; }
    .confirm {
      padding: 12px; border-radius: 12px; display: grid; gap: 8px;
      border: 1px solid var(--divider-color, rgba(127, 127, 127, 0.4));
      background: var(--secondary-background-color, rgba(127, 127, 127, 0.08));
    }
    .reason { color: var(--secondary-text-color); }
    .reason.over { color: var(--error-color, #db4437); font-weight: 600; }
    button.danger { color: var(--error-color, #db4437); }
  `;

  // -- small helpers ---------------------------------------------------------------------------

  const ESCAPES = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };

  /** Text made safe for HTML, also inside attributes. */
  function esc(value) {
    return String(value ?? "").replace(/[&<>"']/g, (c) => ESCAPES[c]);
  }

  function lineKey(line) {
    return `line:${line.product.uid}:${line.food_ids.join(",")}`;
  }

  /** The needs of a line or a list, one entry per food: [{food_id, food, needs}]. */
  function byFood(items) {
    const foods = new Map();
    for (const item of items) {
      let food = foods.get(item.food_id);
      if (!food) {
        food = { food_id: item.food_id, food: item.food, needs: [] };
        foods.set(item.food_id, food);
      }
      food.needs.push(item);
    }
    return [...foods.values()];
  }

  /** Names in a sentence: "A", "A and B", "A, B and C". */
  function namesList(names) {
    if (names.length < 2) {
      return names.join("");
    }
    return `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
  }

  /** What is doubted about a line, in plain words: one sentence for each thing, or none. */
  function doubtsText(line) {
    const notes = [];
    const merged = line.food_ids.length > 1;
    for (const doubt of line.doubts || []) {
      const reason = DOUBTS[doubt.reason] || "it doesn't look like the food";
      notes.push(
        `This product may not be what you need${merged ? ` for ${doubt.food}` : ""}: ${reason}.`,
      );
    }
    const shared = line.shared_foods || [];
    if (line.flags.includes("shared_product") && shared.length > 1) {
      notes.push(`${namesList(shared)} ${shared.length === 2 ? "both" : "all"} use this product.`);
    }
    return notes;
  }

  /** What the AI check said about a line, in plain words; empty for a line it found right. */
  function aiText(line) {
    const ai = line.ai;
    if (!ai || !AI_VERDICTS[ai.verdict]) {
      return "";
    }
    const need = (line.needs || []).find((item) => item.food_id === ai.food_id);
    const merged = line.food_ids.length > 1;
    const head = `${AI_VERDICTS[ai.verdict]}${merged && need ? ` for ${need.food}` : ""}`;
    const reason = String(ai.reason || "").trim();
    return reason ? `${head}: ${sentence(reason)}` : `${head}.`;
  }

  function chip(text, tone, big = false) {
    return `<span class="chip tone-${tone}${big ? " big" : ""}">${esc(text)}</span>`;
  }

  function badge([text, tone]) {
    return `<span class="badge tone-${tone}">${esc(text)}</span>`;
  }

  /** A button; ``data`` becomes its data attributes, and says which element to focus again. */
  function button(action, label, data, disabled, extra = "") {
    const attrs = Object.entries(data)
      .map(([name, value]) => ` data-${name}="${esc(value)}"`)
      .join("");
    const id = [action, data.key ?? "", data.food ?? "", data.decision ?? ""].join("|");
    return (
      `<button type="button" data-action="${action}" data-id="${esc(id)}"${attrs}${extra}` +
      `${disabled ? " disabled" : ""}>${label}</button>`
    );
  }

  /** A message as a sentence, with a full stop at its end. */
  function sentence(text) {
    const trimmed = String(text).trim();
    return /[.!?…]$/.test(trimmed) ? trimmed : `${trimmed}.`;
  }

  function plural(count, one, many = `${one}s`) {
    return `${count} ${count === 1 ? one : many}`;
  }

  // -- the card --------------------------------------------------------------------------------

  class GroceriesBasketCard extends HTMLElement {
    constructor() {
      super();
      this._config = undefined;
      this._hass = undefined;
      /** The last basket event. */
      this._basket = undefined;
      /** Why subscribing failed (a websocket error), while it is tried again. */
      this._failure = undefined;
      this._offline = false;
      this._attached = false;
      /** Raised whenever the subscription is dropped: older answers and events are ignored. */
      this._generation = 0;
      /** The generation being subscribed, while its answer is awaited. */
      this._subscribing = undefined;
      this._unsubscribe = undefined;
      /** Events of this generation arrive: the basket shown is current. */
      this._live = false;
      /** Raised when the websocket closes: an older subscription must not be unsubscribed. */
      this._epoch = 0;
      this._retry = undefined;
      this._retries = 0;
      this._watched = undefined;
      /** The timer that drops the subscription of a card taken off the page. */
      this._leaving = undefined;
      /** Keys (a line, or a food in a list) with an action under way. */
      this._busy = new Set();
      /** Key → {text, what}: the last action's error, until dismissed or tried again. */
      this._errors = new Map();
      /** Food id → the search words being typed. */
      this._drafts = new Map();
      /** The confirm step open at the bottom: {kind: "approve" | "cancel", fingerprint}. */
      this._asking = undefined;
      /** The timer that keeps the approval's countdown running. */
      this._clock = undefined;
      /** The ``data-id`` of the button to focus after the next render (a confirm step opened). */
      this._focusNext = undefined;
      /** Line keys whose "Change" part is open. */
      this._open = new Set();
      /** Line key → the packs chosen with the stepper, not sent yet. */
      this._quantities = new Map();
      this._timers = new Map();
      this._formats = { locale: null };

      const root = this.attachShadow({ mode: "open" });
      root.addEventListener("click", (ev) => this._click(ev));
      root.addEventListener("change", (ev) => this._change(ev));
      root.addEventListener("input", (ev) => this._input(ev));
      root.addEventListener("keydown", (ev) => this._keydown(ev));
      this._onReady = () => {
        this._offline = false;
        this._retries = 0;
        this._subscribe();
        this._render();
      };
      this._onDisconnected = () => {
        this._offline = true;
        this._lost();
        this._render();
      };
    }

    static getStubConfig() {
      return {};
    }

    setConfig(config) {
      if (!config || typeof config !== "object") {
        throw new Error("Invalid configuration");
      }
      const entryId = config.entry_id;
      if (entryId != null && (typeof entryId !== "string" || !entryId.trim())) {
        throw new Error("entry_id must be the id of a Tandoor Groceries config entry");
      }
      const before = this._config;
      this._config = { ...config, entry_id: entryId ? entryId.trim() : undefined };
      if (before && before.entry_id !== this._config.entry_id) {
        this._drop();
        this._basket = undefined;
        this._failure = undefined;
      }
      this._subscribe();
      this._render();
    }

    set hass(hass) {
      const before = this._hass;
      this._hass = hass;
      if (before && before.connection !== hass.connection) {
        this._drop();
      }
      if (!before || before.connection !== hass.connection) {
        this._subscribe();
        this._render();
      }
    }

    get hass() {
      return this._hass;
    }

    connectedCallback() {
      this._attached = true;
      clearTimeout(this._leaving);
      this._leaving = undefined;
      this._subscribe();
      this._render();
    }

    disconnectedCallback() {
      this._attached = false;
      clearInterval(this._clock);
      this._clock = undefined;
      for (const key of [...this._timers.keys()]) {
        this._sendQuantity(key); // a change chosen just before leaving still counts
      }
      // A dashboard takes its cards off the page and puts them back whenever it lays them out
      // again (the window or the sidebar changed size): a card that is back at once keeps its
      // subscription, and its buttons stay on.
      clearTimeout(this._leaving);
      this._leaving = setTimeout(() => {
        this._leaving = undefined;
        if (!this._attached) {
          this._drop();
          this._unwatch();
        }
      }, LEAVE_DELAY);
    }

    getCardSize() {
      const basket = this._basket;
      if (!basket || !basket.available) {
        return 2;
      }
      return Math.min(
        50,
        4 + 3 * basket.lines.length + 2 * basket.unmatched.length + basket.left_out.length,
      );
    }

    getGridOptions() {
      return { columns: 12, min_columns: 6 };
    }

    // -- the subscription ------------------------------------------------------------------

    _subscribe() {
      clearTimeout(this._retry);
      this._retry = undefined;
      const hass = this._hass;
      if (!this._attached || !hass || !this._config || !hass.connection) {
        return;
      }
      if (this._unsubscribe || this._subscribing === this._generation) {
        return;
      }
      const connection = hass.connection;
      this._watch(connection);
      if (connection.connected === false) {
        this._offline = true; // "ready" subscribes again
        return;
      }
      const generation = this._generation;
      const epoch = this._epoch;
      this._subscribing = generation;
      const message = { type: SUBSCRIBE };
      if (this._config.entry_id) {
        message.entry_id = this._config.entry_id;
      }
      connection
        .subscribeMessage(
          (event) => {
            if (generation === this._generation) {
              this._event(event);
            }
          },
          message,
          // After a reconnect the card subscribes again itself: Home Assistant may not have set
          // up Tandoor Groceries yet, and a resubscription that fails would be lost.
          { resubscribe: false },
        )
        .then(
          (unsubscribe) => {
            if (generation !== this._generation) {
              if (epoch === this._epoch) {
                Promise.resolve().then(unsubscribe).catch(() => {});
              }
              return;
            }
            this._subscribing = undefined;
            this._unsubscribe = unsubscribe;
            this._failure = undefined;
            this._retries = 0;
          },
          (err) => {
            if (generation !== this._generation) {
              return;
            }
            this._subscribing = undefined;
            this._failure = err || {};
            this._render();
            if (RETRY_CODES.includes(this._failure.code) && !this._wrongEntry()) {
              const seconds = Math.min(60, 5 * 2 ** this._retries);
              this._retries += 1;
              this._retry = setTimeout(() => this._subscribe(), seconds * 1000);
            }
          },
        );
    }

    /** The card names an entry that doesn't exist: only its configuration can change that. */
    _wrongEntry() {
      const failure = this._failure;
      return Boolean(failure && failure.code === "not_found" && this._config?.entry_id);
    }

    /** Stop the subscription (the card left the page, or its entry or connection changed). */
    _drop() {
      this._generation += 1;
      this._subscribing = undefined;
      this._live = false;
      clearTimeout(this._retry);
      this._retry = undefined;
      const unsubscribe = this._unsubscribe;
      this._unsubscribe = undefined;
      if (unsubscribe) {
        Promise.resolve().then(unsubscribe).catch(() => {});
      }
    }

    /** The websocket closed, and Home Assistant forgot the subscription with it. */
    _lost() {
      this._epoch += 1;
      this._unsubscribe = undefined; // its id may belong to something else after a reconnect
      this._drop();
    }

    _watch(connection) {
      if (this._watched === connection) {
        return;
      }
      this._unwatch();
      this._watched = connection;
      connection.addEventListener("ready", this._onReady);
      connection.addEventListener("disconnected", this._onDisconnected);
    }

    _unwatch() {
      const connection = this._watched;
      this._watched = undefined;
      if (connection) {
        connection.removeEventListener("ready", this._onReady);
        connection.removeEventListener("disconnected", this._onDisconnected);
      }
    }

    _event(event) {
      if (!event || typeof event !== "object") {
        return;
      }
      this._basket = event;
      if (this._asking && this._asking.fingerprint !== event.fingerprint) {
        this._asking = undefined; // the basket changed under the question: ask again
      }
      this._failure = undefined;
      this._offline = false;
      this._live = true;
      const keys = this._keys();
      for (const key of [...this._open]) {
        if (!keys.has(key)) {
          this._open.delete(key);
        }
      }
      this._render();
    }

    // -- actions -----------------------------------------------------------------------------

    /** Run the actions one after another for ``key``; show the first error on it. */
    async _act(key, calls, what) {
      const basket = this._basket;
      if (!basket || !this._hass || this._busy.has(key)) {
        return false;
      }
      this._busy.add(key);
      this._errors.delete(key);
      this._render();
      try {
        for (const [service, data] of calls) {
          await this._hass.callService(
            DOMAIN,
            service,
            { config_entry_id: basket.entry_id, ...data },
            undefined,
            false, // the error is shown on the card, not as a notification
          );
        }
        return true;
      } catch (err) {
        this._errors.set(key, { text: await this._errorText(err), what });
        return false;
      } finally {
        this._busy.delete(key);
        this._render();
      }
    }

    async _errorText(err) {
      if (err && (err.code === 3 || (err.error && err.error.code === 3))) {
        return "The connection to Home Assistant was lost. Try again.";
      }
      const hass = this._hass;
      if (err && err.translation_key && hass && typeof hass.loadBackendTranslation === "function") {
        try {
          const domain = err.translation_domain || DOMAIN;
          const localize = await hass.loadBackendTranslation("exceptions", domain);
          const text = localize(
            `component.${domain}.exceptions.${err.translation_key}.message`,
            err.translation_placeholders || {},
          );
          if (text) {
            return text;
          }
        } catch (_err) {
          // the message below says it too
        }
      }
      const message = (err && err.message) || String(err);
      return message.replace(/^Validation error: /, "");
    }

    _line(key) {
      return (this._basket?.lines || []).find((line) => lineKey(line) === key);
    }

    /** Open the confirm step for "approve" or "cancel", for the basket as it is now. */
    _ask(kind) {
      const basket = this._basket;
      if (!basket || !basket.fingerprint) {
        return;
      }
      this._asking = { kind, fingerprint: basket.fingerprint };
      this._errors.delete(APPROVAL);
      this._focusNext = `unask|||${kind}`;
      this._render();
    }

    /** Approve the basket the question was asked about (its fingerprint, not a newer one). */
    async _approve() {
      const asking = this._asking;
      if (!asking || asking.kind !== "approve") {
        return;
      }
      const done = await this._act(
        APPROVAL,
        [["approve_basket", { fingerprint: asking.fingerprint }]],
        "Approve",
      );
      if (this._asking === asking || done) {
        this._asking = undefined;
        this._render();
      }
    }

    async _cancel() {
      const asking = this._asking;
      if (!asking || asking.kind !== "cancel") {
        return;
      }
      await this._act(APPROVAL, [["cancel_basket", {}]], "Cancel");
      if (this._asking === asking) {
        this._asking = undefined;
        this._render();
      }
    }

    _foodName(foodId) {
      const basket = this._basket;
      for (const item of [
        ...(basket?.lines || []).flatMap((line) => line.needs),
        ...(basket?.unmatched || []),
        ...(basket?.left_out || []),
      ]) {
        if (item.food_id === foodId) {
          return item.food;
        }
      }
      return String(foodId);
    }

    _confirm(key) {
      const line = this._line(key);
      if (line) {
        this._act(
          key,
          [["confirm_line", { food_id: line.food_ids[0], product_uid: line.product.uid }]],
          line.foods.join(" + "),
        );
      }
    }

    _step(key, delta) {
      const line = this._line(key);
      if (!line) {
        return;
      }
      const current = this._quantities.get(key) ?? line.qty;
      const next = Math.max(1, Math.min(MAX_QUANTITY, current + delta));
      if (next === current) {
        return;
      }
      this._quantities.set(key, next);
      clearTimeout(this._timers.get(key));
      this._timers.set(
        key,
        setTimeout(() => this._sendQuantity(key), QUANTITY_DELAY),
      );
      this._render();
    }

    async _sendQuantity(key) {
      clearTimeout(this._timers.get(key));
      this._timers.delete(key);
      const quantity = this._quantities.get(key);
      const line = this._line(key);
      if (quantity === undefined) {
        return;
      }
      if (!line || quantity === line.qty) {
        this._quantities.delete(key);
        this._render();
        return;
      }
      if (this._busy.has(key)) {
        // Another change to the line is under way: send this one after it.
        this._timers.set(
          key,
          setTimeout(() => this._sendQuantity(key), QUANTITY_DELAY),
        );
        return;
      }
      await this._act(
        key,
        [
          [
            "set_line_quantity",
            { food_id: line.food_ids[0], quantity, product_uid: line.product.uid },
          ],
        ],
        line.foods.join(" + "),
      );
      if (!this._timers.has(key)) {
        this._quantities.delete(key); // the basket shows the packs now (or the old ones)
        this._render();
      }
    }

    _searchWords(key, foodId) {
      const typed = this._drafts.get(foodId);
      const words = typed !== undefined ? typed : this._words(foodId) || "";
      this._act(
        key,
        [["set_search_words", { food_id: foodId, words: words.trim() }]],
        this._foodName(foodId),
      ).then((done) => {
        if (done) {
          this._drafts.delete(foodId);
          this._render();
        }
      });
    }

    /** The food's search words, as the basket has them. */
    _words(foodId) {
      const basket = this._basket;
      for (const need of [
        ...(basket?.lines || []).flatMap((line) => line.needs),
        ...(basket?.unmatched || []),
      ]) {
        if (need.food_id === foodId && need.search_words) {
          return need.search_words;
        }
      }
      return null;
    }

    _click(ev) {
      const target = ev.target.closest ? ev.target.closest("button[data-action]") : null;
      if (!target || target.disabled) {
        return;
      }
      const { action, key, decision } = target.dataset;
      const foodId = target.dataset.food ? Number(target.dataset.food) : undefined;
      switch (action) {
        case "confirm":
          this._confirm(key);
          break;
        case "less":
          this._step(key, -1);
          break;
        case "more":
          this._step(key, 1);
          break;
        case "toggle":
          if (this._open.has(key)) {
            this._open.delete(key);
          } else {
            this._open.add(key);
          }
          this._render();
          break;
        case "have_it":
          this._act(key, [["have_it", { food_id: foodId }]], this._foodName(foodId));
          break;
        case "drop":
          this._act(key, [["drop_line", { food_id: foodId }]], this._foodName(foodId));
          break;
        case "units":
          this._act(
            key,
            [["resolve_unit_mismatch", { food_id: foodId, decision }]],
            this._foodName(foodId),
          );
          break;
        case "use_better":
          this._act(
            key,
            [["choose_product", { food_id: foodId, product_uid: target.dataset.product }]],
            this._foodName(foodId),
          );
          break;
        case "search":
          this._searchWords(key, foodId);
          break;
        case "dismiss":
          this._errors.delete(key);
          this._render();
          break;
        case "ask":
          this._ask(decision);
          break;
        case "unask":
          this._asking = undefined;
          this._render();
          break;
        case "approve":
          this._approve();
          break;
        case "cancel":
          this._cancel();
          break;
        default:
          break;
      }
    }

    _change(ev) {
      const select = ev.target;
      if (!select || !select.dataset || select.dataset.action !== "product") {
        return;
      }
      const key = select.dataset.key;
      const line = this._line(key);
      const uid = select.value;
      if (!line || !uid) {
        return;
      }
      // Several foods on one line: each gets the product, so the line stays one.
      const calls = line.food_ids.map((foodId) =>
        uid === FORGET
          ? ["forget_product", { food_id: foodId }]
          : ["choose_product", { food_id: foodId, product_uid: uid }],
      );
      this._act(key, calls, line.foods.join(" + "));
    }

    _input(ev) {
      const input = ev.target;
      if (input && input.dataset && input.dataset.action === "words") {
        this._drafts.set(Number(input.dataset.food), input.value);
      }
    }

    _keydown(ev) {
      if (ev.key === "Escape" && this._asking) {
        this._asking = undefined;
        this._render();
        return;
      }
      const input = ev.target;
      if (ev.key !== "Enter" || !input || !input.dataset || input.dataset.action !== "words") {
        return;
      }
      ev.preventDefault();
      if (!input.disabled) {
        this._searchWords(input.dataset.key, Number(input.dataset.food));
      }
    }

    // -- formatting --------------------------------------------------------------------------

    _locale() {
      const hass = this._hass;
      return (hass && ((hass.locale && hass.locale.language) || hass.language)) || undefined;
    }

    _formatters() {
      const locale = this._locale();
      if (this._formats.locale !== locale || !this._formats.money) {
        const make = (options) => {
          try {
            return new Intl.NumberFormat(locale, options);
          } catch (_err) {
            return new Intl.NumberFormat(undefined, options);
          }
        };
        this._formats = {
          locale,
          money: make({ style: "currency", currency: "GBP" }),
          whole: make({ style: "currency", currency: "GBP", minimumFractionDigits: 0 }),
          number: make({ maximumFractionDigits: 2 }),
        };
      }
      return this._formats;
    }

    _money(value) {
      return value == null ? "" : this._formatters().money.format(value);
    }

    /** A round amount without pence: £50, not £50.00 (the free-delivery threshold). */
    _wholeMoney(value) {
      return value == null ? "" : this._formatters().whole.format(value);
    }

    /**
     * Which delivery charge counts, when it isn't the slot's own price: a small basket pays the
     * low-basket charge ("£7.50 delivery (under £50; £4.00 from £50)"). The numbers are the
     * event's: delivery, delivery_listed and delivery_threshold (websocket.py). Empty otherwise.
     */
    _deliveryNote(basket) {
      if (basket.delivery_note !== "low_basket" || basket.delivery == null) {
        return "";
      }
      if (basket.delivery_threshold == null || basket.delivery_listed == null) {
        return `${this._money(basket.delivery)} delivery (a small basket pays more)`;
      }
      const threshold = this._wholeMoney(basket.delivery_threshold);
      return (
        `${this._money(basket.delivery)} delivery (under ${threshold}; ` +
        `${this._money(basket.delivery_listed)} from ${threshold})`
      );
    }

    /** An amount in a unit: "500 g"; the count unit isn't shown: "3", not "3 piece". */
    _amount(value, unit) {
      const number = this._formatters().number.format(value);
      return !unit || unit === "piece" ? number : `${number} ${unit}`;
    }

    _needText(need, { units = true } = {}) {
      if (!need.need) {
        return "No amount";
      }
      let text = `Need ${this._amount(need.need, need.unit)}`;
      if (need.check_units && units) {
        text += " · bought anyway: the Pantry has it, but in other units";
      } else if (need.have > 0) {
        text += ` · have ${this._amount(need.have, need.unit)}`;
        if (need.buy > 0) {
          text += ` · buy ${this._amount(need.buy, need.unit)}`;
        }
      }
      return text;
    }

    _needsText(needs, options) {
      return needs.map((need) => this._needText(need, options)).join(" + ");
    }

    _unitPrice(product) {
      const unit = product.unit_price;
      if (!unit || unit.price == null) {
        return "";
      }
      const price = this._money(unit.price);
      return unit.measure === "each" ? `${price} each` : `${price}/${unit.measure}`;
    }

    _when(iso) {
      const date = new Date(iso);
      if (Number.isNaN(date.getTime())) {
        return "";
      }
      const options = {
        weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit",
      };
      const zone = this._hass && this._hass.config && this._hass.config.time_zone;
      try {
        return date.toLocaleString(this._locale(), zone ? { ...options, timeZone: zone } : options);
      } catch (_err) {
        return date.toLocaleString(undefined, options);
      }
    }

    // -- rendering ---------------------------------------------------------------------------

    _render() {
      const root = this.shadowRoot;
      const active = root.activeElement;
      const focus = active && active.dataset && active.dataset.id
        ? {
          id: active.dataset.id,
          start: active.selectionStart,
          end: active.selectionEnd,
        }
        : null;
      root.innerHTML = `<style>${STYLE}</style><ha-card>${this._body()}</ha-card>`;
      if (this._focusNext) {
        const wanted = this._focusNext;
        this._focusNext = undefined;
        const target = [...root.querySelectorAll("[data-id]")].find(
          (el) => el.dataset.id === wanted,
        );
        if (target) {
          target.focus();
          return this._startClock();
        }
      }
      if (focus) {
        const again = [...root.querySelectorAll("[data-id]")].find(
          (el) => el.dataset.id === focus.id,
        );
        if (again && !again.disabled) {
          again.focus();
          if (typeof focus.start === "number" && typeof again.setSelectionRange === "function") {
            try {
              again.setSelectionRange(focus.start, focus.end);
            } catch (_err) {
              // not a text field
            }
          }
        }
      }
      this._startClock();
    }

    /** Keep the countdown running while the card shows one, and only then. */
    _startClock() {
      const counting = Boolean(this.shadowRoot.querySelector("[data-countdown]"));
      if (counting && !this._clock && this._attached) {
        this._clock = setInterval(() => this._tick(), 1000);
      } else if (!counting && this._clock) {
        clearInterval(this._clock);
        this._clock = undefined;
      }
    }

    _tick() {
      for (const el of this.shadowRoot.querySelectorAll("[data-countdown]")) {
        el.textContent = this._remaining(el.dataset.countdown);
      }
    }

    /** How long until ``iso``: "14 min 05 s", "40 s". */
    _remaining(iso) {
      const ms = new Date(iso).getTime() - Date.now();
      if (Number.isNaN(ms)) {
        return "";
      }
      const seconds = Math.max(0, Math.round(ms / 1000));
      if (seconds === 0) {
        return "0 s";
      }
      const hours = Math.floor(seconds / 3600);
      const minutes = Math.floor((seconds % 3600) / 60);
      const rest = String(seconds % 60).padStart(2, "0");
      if (hours) {
        return `${hours} h ${String(minutes).padStart(2, "0")} min`;
      }
      return minutes ? `${minutes} min ${rest} s` : `${seconds % 60} s`;
    }

    /** The keys of everything the basket shows (its lines, and the foods in its lists). */
    _keys() {
      const basket = this._basket;
      const keys = new Set([APPROVAL]); // the approval's errors are shown beside its buttons
      if (basket && basket.available) {
        for (const line of basket.lines) {
          keys.add(lineKey(line));
        }
        for (const item of basket.unmatched) {
          keys.add(`missing:${item.food_id}`);
        }
        for (const item of basket.left_out) {
          keys.add(`out:${item.food_id}`);
        }
      }
      return keys;
    }

    _body() {
      if (!this._config) {
        return "";
      }
      const basket = this._basket;
      if (!basket) {
        if (this._failure) {
          return `<div class="title">Basket</div>${this._failureBanner()}`;
        }
        return `<div class="title">Basket</div><div class="empty">Loading the basket…</div>`;
      }
      if (basket.version !== VERSION) {
        return (
          `<div class="title">Basket</div>` +
          `<div class="banner tone-warning">This card can't read this basket (version ` +
          `${esc(basket.version)}). Reload the page to load the card that came with Tandoor ` +
          `Groceries.</div>`
        );
      }
      if (!basket.available) {
        return (
          `<div class="title">Basket</div>${this._connectionBanner()}` +
          `<div class="empty">No basket here: Tandoor Groceries isn't set up yet, or has no ` +
          `supermarket gateway (add one with Reconfigure → Supermarket gateway).</div>`
        );
      }
      const can = this._live && !this._offline && basket.editable;
      return [
        this._header(basket),
        this._connectionBanner(),
        this._statusBanners(basket),
        this._approvalPanel(basket),
        this._orphanErrors(),
        this._lines(basket, can),
        this._unmatched(basket, can),
        this._leftOut(basket, can),
        this._skipped(basket),
        this._footer(basket),
      ].join("");
    }

    _header(basket) {
      const status = {
        ready: ["Ready", "success"],
        review: [`${basket.counts.to_check} to check`, "warning"],
        building: ["Building…", "info"],
        failed: [basket.approval ? "Dry run failed" : "Build failed", "error"],
        approved: ["Approving…", "info"],
        filling: ["Checking prices…", "info"],
        dry_run_done: ["Dry run done", "success"],
        needs_reapproval: ["Approve again", "warning"],
        blocked: ["Blocked", "error"],
        cancelled: ["Cancelled", "neutral"],
        expired: ["Expired", "neutral"],
      }[basket.status] || ["No basket yet", "neutral"];
      const mode = basket.mode
        ? MODES[basket.mode] || [basket.mode, "neutral"]
        : ["Gateway not answering", "error"];
      const counts = basket.counts;
      const parts = [];
      if (basket.total != null) {
        parts.push(plural(counts.lines, "line"));
        if (counts.new) {
          parts.push(`${counts.new} new`);
        }
        if (counts.unmatched) {
          parts.push(`${counts.unmatched} not found`);
        }
        const skipped = counts.skipped || 0;
        if (counts.left_out - skipped) {
          parts.push(`${counts.left_out - skipped} left out`);
        }
        if (skipped) {
          parts.push(`${skipped} skipped`);
        }
      }
      const built = [];
      if (basket.built_at) {
        built.push(`Built ${esc(this._when(basket.built_at))}`);
      }
      if (basket.fingerprint) {
        built.push(
          `<span class="fingerprint" title="Fingerprint">${esc(basket.fingerprint)}</span>`,
        );
      }
      const shop = basket.shop || basket.retailer || "";
      const slot = basket.slot || basket.slot_id;
      return `
        <div class="header">
          <div class="row"><div class="title">Basket</div>${chip(mode[0], mode[1])}</div>
          <div class="dim">${esc(shop)} · ${slot ? esc(slot) : "no delivery slot chosen"}</div>
          <div class="row">
            <div class="total">${basket.total != null ? this._money(basket.total) : ""}</div>
            ${chip(status[0], status[1], true)}
          </div>
          ${this._spend(basket)}
          ${parts.length ? `<div class="dim small">${parts.join(" · ")}</div>` : ""}
          ${this._aiNote(basket)}
          ${built.length ? `<div class="dim small">${built.join(" · ")}</div>` : ""}
        </div>`;
    }

    /** Where the AI check of the matches is: running, how it went, or why it wasn't made. */
    _aiNote(basket) {
      const ai = basket.ai;
      if (!ai || basket.total == null) {
        return "";
      }
      let text = "";
      if (ai.status === "checking") {
        text = "AI checking…";
      } else if (ai.status === "unavailable") {
        const why = AI_REASONS[ai.reason] || "it could not be done";
        text =
          `AI check unavailable: ${why}.` +
          `${ai.checked ? ` ${plural(ai.checked, "line")} checked before that.` : ""}` +
          ` It doesn't hold up the basket.`;
      } else if (ai.status === "done" && ai.checked) {
        text =
          `AI checked ${plural(ai.checked, "line")}` +
          `${ai.doubts ? `, ${ai.doubts} to look at` : ", no doubts"}`;
      }
      return text ? `<div class="dim small ai-note">${esc(text)}</div>` : "";
    }

    /** What is spent against the limit: the goods and the delivery charge, with a bar. */
    _spend(basket) {
      if (basket.spend == null || basket.limit == null) {
        return "";
      }
      const over = basket.over_by > 0;
      const detail = [`goods ${this._money(basket.total)}`];
      if (basket.delivery != null) {
        detail.push(`delivery ${this._money(basket.delivery)}`);
      } else if (basket.slot_id) {
        detail.push("delivery price unknown");
      }
      const text = over
        ? `${this._money(basket.over_by)} over your ${this._money(basket.limit)} limit: ` +
          `${this._money(basket.spend)} in all`
        : `${this._money(basket.spend)} of your ${this._money(basket.limit)} limit`;
      const share = basket.limit > 0 ? Math.min(100, (basket.spend / basket.limit) * 100) : 100;
      const note = this._deliveryNote(basket);
      return `
        <div class="spend small ${over ? "over" : "dim"}">${esc(text)}
          <span class="dim">(${esc(detail.join(" + "))})</span></div>
        ${note ? `<div class="dim small delivery-note">${esc(note)}</div>` : ""}
        <div class="meter tone-${over ? "error" : "primary"}" role="meter"
          aria-label="Spend against the limit" aria-valuemin="0" aria-valuemax="${basket.limit}"
          aria-valuenow="${basket.spend}"><span style="width: ${share.toFixed(1)}%"></span></div>`;
    }

    _failureBanner() {
      const err = this._failure || {};
      let text = sentence(err.message || "Can't read the basket");
      if (err.code === "unknown_command") {
        text = "Tandoor Groceries isn't loaded yet.";
      } else if (err.code === "invalid_format") {
        return (
          `<div class="banner tone-error"><span>${esc(text)} Add <b>entry_id:</b> and the id ` +
          `of the Tandoor Groceries entry to this card's configuration.</span></div>`
        );
      } else if (this._wrongEntry()) {
        return (
          `<div class="banner tone-error"><span>${esc(text)} Check <b>entry_id:</b> in this ` +
          `card's configuration.</span></div>`
        );
      }
      return `<div class="banner tone-warning">${esc(text)} Trying again…</div>`;
    }

    _connectionBanner() {
      if (this._offline) {
        return (
          `<div class="banner tone-warning">The connection to Home Assistant was lost. ` +
          `Reconnecting…</div>`
        );
      }
      return this._failure ? this._failureBanner() : "";
    }

    _statusBanners(basket) {
      const banners = [];
      if (basket.status === "failed" && basket.error && !basket.approval) {
        banners.push(
          `<div class="banner tone-error">The last build failed: ${esc(basket.error)}</div>`,
        );
      }
      if (basket.status === "building") {
        banners.push(
          `<div class="banner tone-info">Building the basket… It can be changed again ` +
            `once the build is done.</div>`,
        );
      } else if (
        basket.total != null &&
        !basket.editable &&
        !APPROVING.includes(basket.status) &&
        !CLOSED.includes(basket.status)
      ) {
        banners.push(
          `<div class="banner tone-info">This basket was built by an older version of ` +
            `Tandoor Groceries and can't be changed here. Build it again.</div>`,
        );
      }
      return banners.join("");
    }

    /** Errors of actions whose line or food isn't shown any more (it changed meanwhile). */
    _orphanErrors() {
      const keys = this._keys();
      return [...this._errors]
        .filter(([key]) => !keys.has(key))
        .map(
          ([key, error]) =>
            `<div class="banner tone-error"><span>${esc(error.what)}: ${esc(error.text)}</span>` +
            `${button("dismiss", "×", { key }, false, ' aria-label="Dismiss"')}</div>`,
        )
        .join("");
    }

    // -- approving ---------------------------------------------------------------------------

    /** The current user may approve and cancel (the websocket lists the approvers' ids). */
    _isApprover(basket) {
      const id = this._hass && this._hass.user && this._hass.user.id;
      return Boolean(id) && (basket.approvers || []).includes(id);
    }

    /** Why Approve isn't possible, as a sentence, from the refusal's key. */
    _reason(basket) {
      const key = basket.approve_reason;
      if (key === "over_limit") {
        return (
          `${this._money(basket.over_by)} over your ${this._money(basket.limit)} limit. ` +
          `Take something out, or raise the limit in the options.`
        );
      }
      if (key === "needs_a_look") {
        const count = basket.counts.to_check;
        return (
          `Check the ${count === 1 ? "line" : "lines"} marked for review first` +
          `${count ? ` (${count} to check)` : ""}.`
        );
      }
      if (key === "not_ready") {
        return "The basket isn't ready to approve. Build it again, or check it first.";
      }
      return REASONS[key] || "The basket can't be approved right now.";
    }

    /** The name of a product of the basket, for the lines a dry run says moved or went. */
    _productName(uid) {
      for (const line of this._basket?.lines || []) {
        if (line.product.uid === uid) {
          return line.foods.join(" + ");
        }
      }
      return uid ? String(uid) : "A line";
    }

    _percent(value) {
      const number = Number(value);
      return Number.isFinite(number)
        ? `${number > 0 ? "+" : ""}${this._formatters().number.format(number)}%`
        : "";
    }

    _expiry(approval) {
      return (
        `${esc(this._when(approval.expires_at))} ` +
        `(in <span data-countdown="${esc(approval.expires_at)}">` +
        `${esc(this._remaining(approval.expires_at))}</span>)`
      );
    }

    /** The lines a dry run found moved or gone, as a list. */
    _movedLines(result) {
      const items = [];
      for (const line of result?.moved || []) {
        items.push(
          `${esc(this._productName(line.product_uid))}: ${esc(this._money(line.from))} → ` +
            `${esc(this._money(line.to))}${line.pct != null ? ` (${esc(this._percent(line.pct))})` : ""}`,
        );
      }
      for (const line of result?.missing || []) {
        items.push(`${esc(this._productName(line.product_uid))}: can't be bought now`);
      }
      return items.length ? `<ul>${items.map((item) => `<li>${item}</li>`).join("")}</ul>` : "";
    }

    /** What the approval came to, above the lines (nothing before Approve). */
    _approvalPanel(basket) {
      const approval = basket.approval;
      const result = basket.result;
      const who = approval
        ? `Approved by ${esc(approval.approver_name || "an approver")}, ` +
          `${esc(this._when(approval.approved_at))}.`
        : "";
      const panel = (tone, lead, ...more) =>
        `<div class="panel tone-${tone}" role="status"><div class="lead">${lead}</div>` +
        `${more.filter(Boolean).map((text) => `<div>${text}</div>`).join("")}</div>`;
      switch (basket.status) {
        case "approved":
        case "filling":
          return approval
            ? panel(
              "info",
              "Checking today's prices with a dry run…",
              `${who} Nothing is bought, and nothing is put in a trolley. The buttons are off ` +
                `until it is done.`,
              `The approval runs out ${this._expiry(approval)}.`,
            )
            : "";
        case "dry_run_done": {
          const said = result
            ? result.summary.replace(/^Would/, "would")
            : "would fill the basket";
          const prices =
            result && result.difference
              ? `Prices now: ${this._money(result.total)} for the goods, against ` +
                `${this._money(result.approved_total)} approved ` +
                `(${this._percent(result.drift_pct)}).`
              : "";
          return panel(
            "success",
            `Dry run: ${esc(said)}. Nothing was bought.`,
            who,
            approval ? `The approval runs out ${this._expiry(approval)}.` : "",
            prices,
            this._movedLines(result),
          );
        }
        case "needs_reapproval":
          return panel(
            "warning",
            "Approve again: the basket needs another look.",
            esc(approval?.message || "Prices or stock changed since the basket was built."),
            this._movedLines(result),
            result && result.difference
              ? `${esc(this._money(result.approved_total))} approved, ` +
                `${esc(this._money(result.total))} now for the goods.`
              : "",
            "Nothing was bought. Build the basket again, check it, then approve it again.",
          );
        case "blocked":
          return panel(
            "error",
            "The shop's trolley can't be used right now.",
            esc(approval?.message || ""),
            "Either the shop's trolley isn't empty, or an order is being amended. Nothing was " +
              "written to the shop. Empty the trolley or finish the amendment in the shop " +
              "itself, then build the basket again.",
          );
        case "failed":
          return approval
            ? panel(
              "error",
              "The dry run failed. Nothing was bought.",
              esc(approval.message || basket.error || ""),
              "Build the basket again to try once more.",
            )
            : "";
        case "cancelled":
          return panel(
            "neutral",
            "This basket was cancelled. Nothing was bought.",
            "Build the basket again to start a new one. The choices made on this basket are " +
              "not carried over.",
          );
        case "expired":
          return panel(
            "neutral",
            "The approval ran out. Nothing was bought.",
            approval ? `It was approved ${esc(this._when(approval.approved_at))} by ` +
              `${esc(approval.approver_name || "an approver")} and ran out ` +
              `${esc(this._when(approval.expires_at))}.` : "",
            "Build the basket again, check it, and approve the new one.",
          );
        default:
          return "";
      }
    }

    /** The buttons at the bottom: Approve and Cancel for an approver, or why not. */
    _footer(basket) {
      if (basket.total == null) {
        return "";
      }
      const status = basket.status;
      const approver = this._isApprover(basket);
      const busy = this._busy.has(APPROVAL);
      const off = !this._live || this._offline || busy || APPROVING.includes(status);
      const working = busy || APPROVING.includes(status);
      const canCancel =
        ["ready", "review", "dry_run_done", "needs_reapproval", "blocked"].includes(status) ||
        (status === "failed" && Boolean(basket.approval)) ||
        APPROVING.includes(status);
      const asking = this._asking;
      let body = "";
      if (asking && asking.kind === "approve") {
        body = this._confirmApprove(basket, off);
      } else if (asking && asking.kind === "cancel") {
        body = this._confirmCancel(off);
      } else if (!["ready", "review"].includes(status)) {
        body = "";
      } else if (basket.can_approve && !approver) {
        body = `<div class="reason">${esc(REASONS.not_an_approver)}</div>`;
      } else if (!basket.can_approve) {
        body =
          `<div class="reason${basket.approve_reason === "over_limit" ? " over" : ""}">` +
          `${esc(this._reason(basket))}</div>`;
      }
      const buttons = [];
      if (!asking && approver) {
        if (basket.can_approve) {
          buttons.push(
            button(
              "ask",
              `Approve ${this._money(basket.spend)}`,
              { decision: "approve" },
              off,
              ' class="filled"',
            ),
          );
        }
        if (canCancel) {
          buttons.push(button("ask", "Cancel basket", { decision: "cancel" }, off, ' class="danger"'));
        }
        if (working) {
          buttons.push(`<span class="working">Working…</span>`);
        }
      }
      const actions = buttons.length ? `<div class="buttons">${buttons.join("")}</div>` : "";
      const error = this._error(APPROVAL);
      if (!body && !actions && !error) {
        return "";
      }
      return `<div class="footer">${body}${actions}${error}</div>`;
    }

    _confirmApprove(basket, off) {
      const slot = basket.slot || basket.slot_id;
      const detail = [`${this._money(basket.spend)} in all`];
      if (basket.delivery != null) {
        detail.push(`goods ${this._money(basket.total)} and delivery ${this._money(basket.delivery)}`);
      }
      const note = this._deliveryNote(basket);
      return `
        <div class="confirm" role="group" aria-label="Approve the basket?">
          <div class="name">Approve this basket?</div>
          <div>${esc(basket.shop || basket.retailer || "")}${slot ? ` · ${esc(slot)}` : ""}:
            ${esc(detail.join(", "))}, basket ${esc(basket.fingerprint)}.</div>
          ${note ? `<div class="dim small">${esc(sentence(note))}</div>` : ""}
          <div class="dim small">Approving runs a dry run: today's prices and stock are checked
            against what you approve, and nothing is bought or put in a trolley. If a price has
            moved a lot, or a product is gone, you will be asked to approve again.</div>
          <div class="buttons">
            ${button("approve", "Yes, approve", {}, off, ' class="filled"')}
            ${button("unask", "Not yet", { decision: "approve" }, false)}
          </div>
        </div>`;
    }

    _confirmCancel(off) {
      return `
        <div class="confirm" role="group" aria-label="Cancel the basket?">
          <div class="name">Cancel this basket?</div>
          <div class="dim small">The basket is given up and nothing is bought. The choices made on
            it are dropped; build the basket again to start over.</div>
          <div class="buttons">
            ${button("cancel", "Yes, cancel the basket", {}, off, ' class="danger"')}
            ${button("unask", "Keep it", { decision: "cancel" }, false)}
          </div>
        </div>`;
    }

    _error(key) {
      const error = this._errors.get(key);
      if (!error) {
        return "";
      }
      return (
        `<div class="error" role="alert"><span>${esc(error.text)}</span>` +
        `${button("dismiss", "×", { key }, false, ' aria-label="Dismiss"')}</div>`
      );
    }

    _lines(basket, can) {
      if (basket.total == null) {
        if (basket.status === "building") {
          return "";
        }
        return (
          `<div class="empty">No basket yet. Build one with the Build basket button of the ` +
          `Groceries device.</div>`
        );
      }
      const lines = basket.lines.map((line) => this._lineEntry(line, can)).join("");
      return `
        <div class="section">
          <div class="section-title">
            To buy <span class="dim small">${basket.lines.length}</span>
          </div>
          ${lines || `<div class="empty">Nothing to buy.</div>`}
        </div>`;
    }

    _lineEntry(line, can) {
      const key = lineKey(line);
      const busy = this._busy.has(key);
      const off = !can || busy;
      const product = line.product;
      const badges = line.flags.map((flag) => FLAGS[flag] || [flag.replace(/_/g, " "), "warning"]);
      if (line.needs.some((need) => need.check_units)) {
        badges.push(["Check units", "warning"]);
      }
      const foods = byFood(line.needs);
      const merged = foods.length > 1;
      const quantity = this._quantities.get(key) ?? line.qty;
      const open = this._open.has(key);
      const confirmable = !line.confirmed && line.flags.some((flag) => CONFIRMABLE.includes(flag));
      const price = [
        `${line.qty} × ${this._money(product.price)}`,
        this._unitPrice(product),
        product.in_stock === false ? "out of stock" : "",
      ].filter(Boolean);
      return `
        <div class="entry${line.needs_review ? " look" : ""}">
          <div class="head">
            <span class="name">${esc(line.foods.join(" + "))}</span>
            <span class="money">${this._money(line.line_total)}</span>
          </div>
          <div class="product">${esc(product.name)}${
            product.size ? `<span class="dim"> · ${esc(product.size)}</span>` : ""
          }</div>
          <div class="dim small">${esc(price.join(" · "))}</div>
          ${badges.length ? `<div class="badges">${badges.map(badge).join("")}</div>` : ""}
          ${this._why(line)}
          ${foods.map((food) => this._foodRow(key, food, merged, off)).join("")}
          <div class="buttons">
            <span class="stepper" role="group" aria-label="Packs">
              ${button("less", "−", { key }, off || quantity <= 1, ' aria-label="One pack less"')}
              <span class="qty${quantity !== line.qty ? " pending" : ""}">${quantity}</span>
              ${button(
                "more",
                "+",
                { key },
                off || quantity >= MAX_QUANTITY,
                ' aria-label="One pack more"',
              )}
            </span>
            ${this._better(key, line, off)}
            ${confirmable ? button("confirm", "✓ Confirm", { key }, off, ' class="filled"') : ""}
            ${button(
              "toggle",
              "Change…",
              { key },
              false,
              ` aria-expanded="${open}" title="Another product, or other search words"`,
            )}
            ${busy ? `<span class="working">Working…</span>` : ""}
          </div>
          ${open ? this._changePart(key, line, foods, off) : ""}
          ${this._error(key)}
        </div>`;
    }

    /** Under the badges: why the build doubts the product, who shares it, what the AI said. */
    _why(line) {
      const notes = doubtsText(line);
      const ai = aiText(line);
      if (ai) {
        notes.push(ai);
      }
      const checked =
        line.ai && line.ai.verdict === "right"
          ? `<span class="dim ai-ok" title="${esc(line.ai.reason || "")}">✓ AI checked</span>`
          : "";
      if (!notes.length && !checked) {
        return "";
      }
      return (
        `<div class="why">${notes.map((note) => `<span>${esc(note)}</span>`).join("")}` +
        `${checked}</div>`
      );
    }

    /** The AI's suggestion, when it named one of the line's other products: one tap to use it. */
    _better(key, line, off) {
      const better = line.ai && line.ai.better;
      if (!better || !line.flags.includes("ai_doubt")) {
        return "";
      }
      return button(
        "use_better",
        `Use this one instead: ${esc(better.name)}`,
        { key, food: line.ai.food_id, product: better.uid },
        off,
        ` title="Use this product for ${esc(this._foodName(line.ai.food_id))}"`,
      );
    }

    _foodRow(key, food, merged, off) {
      const name = merged ? `<span class="name">${esc(food.food)}</span> · ` : "";
      const checkUnits = food.needs.some((need) => need.check_units);
      const data = { key, food: food.food_id };
      return `
        <div class="food">
          <span class="dim">${name}${esc(this._needsText(food.needs))}</span>
          <span class="buttons">
            ${checkUnits
              ? button("units", "Have enough", { ...data, decision: "have_enough" }, off)
              : ""}
            ${button("have_it", "We have it", data, off)}
            ${button("drop", "Just this week", data, off)}
          </span>
        </div>`;
    }

    _changePart(key, line, foods, off) {
      const options = [`<option value="" selected>Choose another product…</option>`];
      for (const other of line.alternatives) {
        const product = other.product;
        const flags = other.flags
          .filter((flag) => flag !== "new")
          .map((flag) => (FLAGS[flag] || [flag])[0].toLowerCase());
        const text =
          `${product.name}${product.size ? ` (${product.size})` : ""} — ` +
          `${other.qty} × ${this._money(product.price)} = ${this._money(other.line_total)}` +
          `${flags.length ? ` · ${flags.join(", ")}` : ""}`;
        options.push(`<option value="${esc(product.uid)}">${esc(text)}</option>`);
      }
      if (!line.alternatives.length) {
        options.push(`<option value="" disabled>No other products were found</option>`);
      }
      options.push(`<option value="" disabled>──────────</option>`);
      options.push(`<option value="${FORGET}">Forget and search again</option>`);
      const words = foods
        .map((food) => {
          const placeholder = line.query || food.food;
          return this._wordsField(key, food.food_id, food.food, placeholder, off, foods.length > 1);
        })
        .join("");
      return `
        <div class="change">
          <label class="field">
            <span class="dim small">Product${foods.length > 1 ? " (for all its foods)" : ""}</span>
            <select data-action="product" data-key="${esc(key)}" data-id="${esc(`product|${key}`)}"
              ${off ? "disabled" : ""}>${options.join("")}</select>
          </label>
          ${words}
        </div>`;
    }

    _wordsField(key, foodId, food, placeholder, off, named) {
      const typed = this._drafts.get(foodId);
      const value = typed !== undefined ? typed : this._words(foodId) || "";
      const id = `words|${key}|${foodId}`;
      return `
        <div class="field">
          <span class="dim small">Search words${named ? ` for ${esc(food)}` : ""}, used instead
            of its name from now on (empty: its name)</span>
          <div class="search">
            <input type="search" enterkeyhint="search" autocomplete="off" data-action="words"
              data-key="${esc(key)}" data-food="${foodId}" data-id="${esc(id)}"
              value="${esc(value)}" placeholder="${esc(placeholder)}"
              aria-label="Search words for ${esc(food)}"${off ? " disabled" : ""}>
            ${button("search", "Search", { key, food: foodId }, off)}
          </div>
        </div>`;
    }

    _unmatched(basket, can) {
      if (!basket.unmatched.length) {
        return "";
      }
      const foods = byFood(basket.unmatched);
      const entries = foods.map((food) => {
        const first = food.needs[0];
        const key = `missing:${food.food_id}`;
        const off = !can || this._busy.has(key);
        const usual = food.needs.some((item) => (item.flags || []).includes("usual_unavailable"));
        return `
          <div class="entry look">
            <div class="head">
              <span class="name">${esc(food.food)}</span>
              <span class="dim small">${esc(this._needsText(food.needs))}</span>
            </div>
            <div class="dim small">${esc(first.message)}</div>
            ${usual ? `<div class="badges">${badge(FLAGS.usual_unavailable)}</div>` : ""}
            ${this._wordsField(key, food.food_id, food.food, first.query || food.food, off, false)}
            <div class="buttons">
              ${button("drop", "Just this week", { key, food: food.food_id }, off)}
              ${this._busy.has(key) ? `<span class="working">Working…</span>` : ""}
            </div>
            ${this._error(key)}
          </div>`;
      });
      return `
        <div class="section">
          <div class="section-title">Not found <span class="dim small">${foods.length}</span></div>
          ${entries.join("")}
        </div>`;
    }

    _leftOut(basket, can) {
      const left = basket.left_out.filter((item) => item.reason !== SKIPPED);
      if (!left.length) {
        return "";
      }
      const order = Object.keys(LEFT_OUT);
      const groups = new Map();
      for (const item of left) {
        const id = `${item.food_id}|${item.reason}`;
        if (!groups.has(id)) {
          groups.set(id, { ...item, needs: [] });
        }
        groups.get(id).needs.push(item);
      }
      const items = [...groups.values()].sort(
        (a, b) => order.indexOf(a.reason) - order.indexOf(b.reason),
      );
      const entries = items.map((item) => {
        const key = `out:${item.food_id}`;
        const off = !can || this._busy.has(key);
        const reason = LEFT_OUT[item.reason] || item.reason.replace(/_/g, " ");
        const data = { key, food: item.food_id };
        let buttons = "";
        if (item.reason === "check_units") {
          buttons =
            button("units", "Buy anyway", { ...data, decision: "buy_anyway" }, off) +
            button("units", "Have enough", { ...data, decision: "have_enough" }, off);
        } else if (item.reason === "have_enough") {
          buttons = button("units", "Buy anyway", { ...data, decision: "buy_anyway" }, off);
        }
        const look = item.reason === "check_units";
        return `
          <div class="entry${look ? " look" : ""}${buttons ? "" : " compact"}">
            <div class="head">
              <span class="name">${esc(item.food)}</span>
              <span class="dim small">${esc(this._needsText(item.needs, { units: false }))}</span>
            </div>
            <div class="dim small">${esc(reason)}</div>
            ${buttons
              ? `<div class="buttons">${buttons}${
                this._busy.has(key) ? `<span class="working">Working…</span>` : ""
              }</div>`
              : ""}
            ${this._error(key)}
          </div>`;
      });
      return `
        <div class="section">
          <div class="section-title">Left out <span class="dim small">${items.length}</span></div>
          ${entries.join("")}
        </div>`;
    }

    /** Foods on the options' skip list: never searched or priced, nothing to do about them. */
    _skipped(basket) {
      const skipped = basket.skipped || [];
      if (!skipped.length) {
        return "";
      }
      const entries = skipped.map(
        (item) => `
          <div class="entry compact">
            <div class="head"><span class="name">${esc(item.food)}</span></div>
            <div class="dim small">${esc(LEFT_OUT.skipped)}${
              item.pattern ? ` (${esc(item.pattern)})` : ""
            }</div>
          </div>`,
      );
      return `
        <div class="section">
          <div class="section-title">Skipped <span class="dim small">${skipped.length}</span></div>
          <div class="dim small">${esc(SKIPPED_HELP)}</div>
          ${entries.join("")}
        </div>`;
    }
  }

  if (!customElements.get(CARD)) {
    customElements.define(CARD, GroceriesBasketCard);
  }
  window.customCards = window.customCards || [];
  if (!window.customCards.some((card) => card.type === CARD)) {
    window.customCards.push({
      type: CARD,
      name: "Groceries basket",
      description:
        "The supermarket basket Tandoor Groceries built: check it line by line, change " +
        "products, packs and search words, or leave foods out; approvers can approve it (a dry " +
        "run) or cancel it.",
      preview: true,
      documentationURL: "https://github.com/martimarkov/ha-tandoor-groceries",
    });
  }
})();
