"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

class Element {
  constructor() {
    this.dataset = {};
    this.children = [];
    this.hidden = false;
    this.value = "";
    this.attributes = new Map();
    this.events = new Map();
    const classes = new Set();
    this.classList = {
      add: (...names) => names.forEach((name) => classes.add(name)),
      remove: (...names) => names.forEach((name) => classes.delete(name)),
      toggle: (name, on) => on ? classes.add(name) : classes.delete(name),
      contains: (name) => classes.has(name)
    };
  }

  get textContent() {
    return this.children.map((child) => child.textContent ?? child).join("");
  }

  set textContent(text) { this.replaceChildren(String(text)); }
  replaceChildren(...children) { this.children = children; }
  append(child) { this.children.push(child); }
  contains(child) { return this.children.includes(child); }
  add(option) { this.append(option); if (this.value === "") this.value = option.value; }
  addEventListener(name, callback) { this.events.set(name, callback); }
  fire(name, fields = {}) { return this.events.get(name)?.({preventDefault() {}, ...fields}); }
  setAttribute(name, value) { this.attributes.set(name, value); }
  removeAttribute(name) { this.attributes.delete(name); }
  focus() {}
  select() {}
}

function browser({saved, fetch, sprites = [], motion = false, clock = performance} = {}) {
  const elements = new Map();
  const element = (id) => {
    if (!elements.has(id)) elements.set(id, new Element());
    return elements.get(id);
  };
  const body = element("body");
  body.dataset.scene = "arriving";
  const window = new Element();
  window.matchMedia = () => Object.assign(new Element(), {matches: motion});
  window.location = {protocol: "http:"};
  const context = vm.createContext({
    document: {
      body, getElementById: element, createElement: () => new Element(),
      createTextNode: (text) => text,
      querySelectorAll: (selector) => selector === ".horse-sprite" ? sprites : [],
      querySelector: (selector) => selector === ".replay-controls" ? element(selector) : null,
      addEventListener() {}
    },
    window, fetch, setTimeout, clearTimeout, performance: clock, AbortSignal,
    Option: function (label, value) { Object.assign(this, {label, value}); },
    sessionStorage: {getItem: () => saved, setItem: (_, id) => { saved = id; }}
  });
  return {
    element, body, window,
    run(file) {
      const code = fs.readFileSync(path.join(__dirname, "../static", file), "utf8");
      vm.runInContext(code, context, {filename: file});
    }
  };
}

function liveVisit(overrides = {}) {
  return {
    id: "visit-id", state: "awaiting_answer", round: 1,
    answers: [], events: [], hints: [],
    verse: {line1: "A little crumb fell to the floor.", line2: "Please open up the door.", target: "door", source: "bank"},
    horse: {ornament_count: 0, ornaments: [], brain: {configured: false}},
    ...overrides
  };
}

function response(payload, status = 200, headers = {}) {
  return {ok: status < 400, status, json: async () => payload, headers: {get: (name) => headers[name] ?? null}};
}

function slowSprites() {
  let arrive;
  const late = new Promise((resolve) => { arrive = resolve; });
  return {sprites: [{decode: () => Promise.resolve()}, {decode: () => late}], arrive};
}

async function until(predicate, ms = 1800) {
  const end = performance.now() + ms;
  while (!predicate()) {
    assert.ok(performance.now() < end, "Timed out waiting for the screen to update");
    await new Promise((resolve) => setTimeout(resolve, 10));
  }
}

test("a fresh game opens while one horse image is still pending", async () => {
  const {sprites, arrive} = slowSprites();
  const page = browser({sprites, fetch: async () => response(liveVisit(), 201)});
  page.run("horse-art.js");
  page.run("play.js");
  await until(() => page.body.dataset.scene === "waiting");
  assert.equal(page.element("send").attributes.get("aria-disabled"), "false");
  const line = page.element("line-two").textContent;
  assert.match(line, /door/);
  arrive();
  await new Promise(setImmediate);
  assert.equal(page.element("line-two").textContent, line);
});

test("replay opens and steps forward while one horse image is still pending", () => {
  const {sprites, arrive} = slowSprites();
  const page = browser({sprites});
  page.element(".replay-controls").hidden = true;
  page.element("stage").hidden = true;
  page.run("replay_data.js");
  page.run("horse-art.js");
  page.run("replay.js");
  assert.equal(page.element(".replay-controls").hidden, false);
  assert.equal(page.element("stage").hidden, false);
  page.element("next").fire("click");
  assert.match(page.element("step-counter").textContent, /Step 2 /);
  arrive();
});

test("a reload during writing polls until the next song and blocks extra answers", async () => {
  const requests = [];
  const oldVisit = liveVisit({writing_next_verse: true});
  const nextVisit = liveVisit({
    round: 2, writing_next_verse: false,
    verse: {line1: "I sailed a tiny paper boat.", line2: "Now please come take my coat.", target: "coat", source: "model"}
  });
  const page = browser({
    saved: "visit-id",
    fetch: async (url, options) => {
      requests.push([url, options.method]);
      return response(requests.length === 1 ? oldVisit : nextVisit);
    }
  });
  page.run("horse-art.js");
  page.run("play.js");
  await until(() => page.body.dataset.thinking === "true");
  assert.match(page.element("feedback").textContent, /writing the next song/);
  assert.equal(page.element("verse").attributes.get("aria-busy"), "true");
  assert.equal(page.element("send").attributes.get("aria-disabled"), "true");
  page.element("answer").value = "The ice has split the floor.";
  page.element("answer-form").fire("submit");
  await until(() => page.element("send").attributes.get("aria-disabled") === "false");
  assert.match(page.element("line-two").textContent, /coat/);
  assert.equal(page.element("rule").textContent,
    "Use at least four words. End on a rhyme for “coat”. Three rhymes bolt the door. Two misses and she's in.");
  assert.equal(page.element("rule").children[1].textContent, "“coat”");
  assert.equal(page.element("verse").attributes.has("aria-busy"), false);
  assert.deepEqual(requests, Array(2).fill(["/api/visits/visit-id", "GET"]));
});

test("a song that never arrives gives the player a way to try again", async () => {
  let now = 0;
  const signals = [];
  const page = browser({
    saved: "visit-id",
    clock: {now: () => now},
    fetch: async (_, options) => {
      signals.push(options.signal);
      if (signals.length === 1) return response(liveVisit({writing_next_verse: true}));
      now += 50000;
      throw new Error("timed out");
    }
  });
  page.run("horse-art.js");
  page.run("play.js");
  await until(() => page.element("outcome-title").textContent === "The door is stuck.");
  assert.equal(page.element("again").attributes.get("aria-disabled"), "false");
  assert.equal(signals[0], undefined);
  assert.ok(signals.slice(1).every((signal) => signal instanceof AbortSignal));
});

test("pageshow refetches the saved visit when restored from history", async () => {
  let reads = 0;
  const page = browser({
    saved: "visit-id",
    fetch: async (url, {method}) => {
      assert.equal(url, "/api/visits/visit-id");
      assert.equal(method, "GET");
      reads++;
      return response(liveVisit({answers: Array(reads - 1).fill("rhyme")}));
    }
  });
  page.run("horse-art.js");
  page.run("play.js");
  await until(() => page.element("send").attributes.get("aria-disabled") === "false");
  const input = page.element("answer");
  input.value = "my draft";
  page.window.fire("pageshow", {persisted: false});
  assert.equal(reads, 1);
  page.window.fire("pageshow", {persisted: true});
  await until(() => page.element("round").textContent === "1 of 3 bolted");
  assert.equal(reads, 2);
  assert.equal(input.value, "my draft");
});

test("a model song quotes the last accepted line as text on reload and clears it at the end", async () => {
  const page = browser({
    saved: "visit-id",
    fetch: async (_url, {method}) => response(method === "GET" ? current : {
      ...current, state: "over", outcome: "came_in"
    })
  });
  const line = "<img src=x onerror=alert(1)> fell through the floor.";
  const opening = liveVisit();
  const current = liveVisit({
    answers: ["An earlier excuse", line],
    events: [{kind: "stumble", text: "An unrelated miss", round: 3}],
    verse: {...opening.verse, source: "model"}
  });
  page.run("horse-art.js");
  page.run("play.js");
  await until(() => page.element("send").attributes.get("aria-disabled") === "false");
  const quote = page.element("verse-excuse");
  assert.equal(quote.hidden, false);
  assert.deepEqual(quote.children, [`You said “${line}”`]);

  current.answers.push("🎁".repeat(72) + " floor.");
  page.window.fire("pageshow", {persisted: true});
  await until(() => quote.textContent.endsWith("…”"));
  assert.equal(quote.textContent, `You said “${"🎁".repeat(71)}…”`);

  current.verse = opening.verse;
  page.window.fire("pageshow", {persisted: true});
  await until(() => quote.hidden);
  assert.equal(quote.textContent, "");

  current.verse = {...opening.verse, source: "model"};
  page.window.fire("pageshow", {persisted: true});
  await until(() => !quote.hidden);
  await page.element("let-in").fire("click");
  assert.equal(quote.hidden, true);
  assert.equal(quote.textContent, "");
});

const kettle = {id: "kettle", name: "The Kettle", intro: "A light is on."};

async function cooldownPage(error, visits = []) {
  const opened = [];
  const page = browser({
    saved: "visit-id",
    fetch: async (url, {method}) => {
      if (url === "/api/visits/visit-id") return response(liveVisit());
      if (url === "/api/house-visits" && method === "GET") {
        return response({houses: [kettle], visits});
      }
      if (url === "/api/house-visits" && method === "POST") {
        return response({error}, 429, {"Retry-After": "61"});
      }
      opened.push(url);
      return response({house: kettle, outcome: "turned_away", events: [{kind: "knock"}]});
    }
  });
  page.element("night-house").value = kettle.id;
  page.element("night-visits").hidden = true;
  page.run("horse-art.js");
  page.run("play.js");
  page.run("house-visits.js");
  await until(() => !page.element("night-visits").hidden);
  await page.element("night-form").fire("submit");
  return {page, opened};
}

test("a cooldown opens the last completed visit and keeps the player's game open", async () => {
  const {page, opened} = await cooldownPage({code: "house_cooldown", visit_id: 42, message: "Cooldown."});
  await until(() => page.element("night-lines").children.length > 0);
  assert.deepEqual(opened, ["/api/house-visits/42"]);
  assert.equal(page.element("night-destination").textContent, "At The Kettle");
  assert.equal(page.element("night-feedback").textContent, "The Kettle is resting. Watch Mari's last visit.");
  assert.equal(page.element("send").attributes.get("aria-disabled"), "false");
});

test("without a completed visit the cooldown gives rounded-up minutes", async () => {
  const other = {id: "rose", name: "Rose Cottage"};
  const {page, opened} = await cooldownPage({code: "house_cooldown", message: "Cooldown."}, [
    {id: 3, house: other, outcome: "came_in", started_at: 100}
  ]);
  assert.deepEqual(opened, []);
  assert.equal(page.element("night-feedback").textContent, "The Kettle is resting. Try again in 2 minutes.");
});

test("losing shows the outcome heading once and keeps the next-visit help", async () => {
  const current = liveVisit({stumbled: true});
  const loss = {
    ...current, state: "over", outcome: "came_in",
    award: {id: "pink-bow", name: "Party Bow", story: "A very pink bow."},
    feedback: {kind: "stumble", reason: "too_short", help: "Use at least four words."}
  };
  const page = browser({
    saved: "visit-id", motion: true,
    fetch: async (_url, {method}) => response(method === "GET" ? current : loss)
  });
  page.run("horse-art.js");
  page.run("play.js");
  await until(() => page.element("send").attributes.get("aria-disabled") === "false");
  page.element("answer").value = "Go away!";
  page.element("answer-form").fire("submit");
  await until(() => page.element("outcome-title").textContent === "Mari took the cakes!");
  assert.equal(page.element("feedback").textContent, "She added a Party Bow. Next visit: Use at least four words.");
});
