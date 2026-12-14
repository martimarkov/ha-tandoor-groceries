/*
 * Renders the basket card's body to HTML text in Node, for tests/test_card.py: the card's own
 * code, with a stand-in for the browser's custom elements and shadow DOM. Nothing is subscribed
 * and nothing is sent; the basket is the event as the integration's websocket makes it.
 *
 *     node card_render.js <the card's file> <a file holding the basket event as JSON>
 */
"use strict";
const fs = require("fs");

const [cardFile, basketFile] = process.argv.slice(2);

class Element {
  attachShadow() {
    return { addEventListener() {}, innerHTML: "" };
  }
}
globalThis.HTMLElement = Element;
globalThis.window = globalThis;
const registry = new Map();
globalThis.customElements = {
  get: (name) => registry.get(name),
  define: (name, element) => registry.set(name, element),
};

new Function(fs.readFileSync(cardFile, "utf8"))();
const Card = registry.get("groceries-basket-card");
const card = new Card();
card._config = { type: "custom:groceries-basket-card" };
card._basket = JSON.parse(fs.readFileSync(basketFile, "utf8"));
card._live = true;
card._hass = { language: "en", locale: { language: "en-GB" } };
process.stdout.write(card._body());
