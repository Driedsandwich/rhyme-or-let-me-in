"use strict";

const byId = (id) => document.getElementById(id);
const door = document.body;
const answerInput = byId("answer");
const feedbackBox = byId("feedback");
const hintsBox = byId("hint-words");
const skip = byId("skip");
const again = byId("again");
const bolts = [...document.querySelectorAll(".bolt")];
const actionButtons = [byId("send"), byId("hint"), byId("let-in")];
const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
const sessionKey = "mari-visit";
let visit;
let busy = false;
let knockTimer;
let plateTimer;
const cakeBiteTime = 1100;

// Hooks down the mane and cape, clear of the eyes, nostrils and teeth.
const ornamentHooks = [
  [75, 26], [22, 38], [77, 40], [27, 23],
  [17, 49], [71, 17], [76, 59], [24, 57],
  [38, 15], [87, 32], [16, 30], [66, 62],
  [84, 49], [31, 62], [87, 56], [16, 58]
];

async function request(path, method = "GET", data) {
  const options = {method};
  if (data !== undefined) {
    options.headers = {"Content-Type": "application/json"};
    options.body = JSON.stringify(data);
  }
  const response = await fetch(path, options);
  const result = await response.json();
  if (!response.ok) {
    const error = new Error(result.error.message);
    error.status = response.status;
    throw error;
  }
  return result;
}

function setBusy(value) {
  busy = value;
  const ready = !busy && visit?.state === "awaiting_answer";
  actionButtons.forEach((button) => button.setAttribute("aria-disabled", String(!ready)));
  again.setAttribute("aria-disabled", String(busy));
}

function announce(text, tone = "", verse) {
  feedbackBox.dataset.tone = tone;
  feedbackBox.textContent = text;
  if (verse) {
    const song = document.createElement("span");
    song.className = "sr-only";
    song.textContent = ` ${verse.line1} ${verse.line2}`;
    feedbackBox.append(song);
  }
}

function openPeephole(focusAnswer = false) {
  clearTimeout(knockTimer);
  door.classList.remove("shutter-closed", "knocking");
  skip.hidden = true;
  if (visit?.state === "awaiting_answer") {
    door.dataset.scene = "waiting";
    byId("scene-status").textContent = "Mari is at the door";
    if (focusAnswer) answerInput.focus();
  }
}

function startKnock() {
  clearTimeout(knockTimer);
  if (reducedMotion.matches) {
    openPeephole();
    return;
  }
  door.dataset.scene = "arriving";
  byId("scene-status").textContent = "Someone’s knocking";
  door.classList.add("shutter-closed", "knocking");
  skip.hidden = false;
  knockTimer = setTimeout(() => openPeephole(document.activeElement === skip), 360);
}

function setPlate(empty) {
  clearTimeout(plateTimer);
  door.dataset.empty = String(empty);
  byId("plate-label").textContent = empty ? "Empty plate" : "Welsh cakes";
}

function react(reaction) {
  if (door.dataset.reaction === reaction) {
    delete door.dataset.reaction;
    void door.offsetWidth;
  }
  door.dataset.reaction = reaction;
}

function highlight(line, target) {
  const lineTwo = byId("line-two");
  const index = line.toLowerCase().lastIndexOf(target);
  const word = document.createElement("mark");
  word.textContent = line.slice(index, index + target.length);
  lineTwo.replaceChildren(line.slice(0, index), word, line.slice(index + target.length));
}

function renderRhymeHelp(current) {
  const hint = current.hints.findLast((entry) => entry.round === current.round);
  const words = hint ? `Try ${hint.words.join(", ")}.` : "";
  if (hintsBox.textContent !== words) hintsBox.textContent = words;
}

let shownOrnaments = 0;

function renderHorse(horse, entering = false, award) {
  const count = horse.ornament_count;
  // Replies can arrive out of order, and the horse never loses an ornament.
  if (count < shownOrnaments) return;
  shownOrnaments = count;
  byId("ornament-count").textContent = `${count} ${count === 1 ? "ornament" : "ornaments"}`;
  const container = byId("ornaments");
  const currentIds = horse.ornaments.map((ornament) => ornament.id);
  if (container.dataset.ids === currentIds.join()) return;
  container.dataset.ids = currentIds.join();
  const hooks = new Map();
  const pieces = currentIds.map((id, index) => {
    if (!hooks.has(id)) hooks.set(id, {slot: hooks.size, copies: 0});
    const hook = hooks.get(id);
    const [x, y] = ornamentHooks[hook.slot % ornamentHooks.length];
    const copy = hook.copies++;
    const offset = Math.min(4, copy * 2.2);
    const direction = copy % 2 ? 1 : -1;
    const size = Math.max(.55, 1 - copy * .13);
    const piece = document.createElement("span");
    piece.className = "trinket";
    piece.dataset.ornament = id;
    piece.style.left = `${x + direction * offset}%`;
    piece.style.top = `${y + offset * .55}%`;
    piece.style.width = `${13 * size}%`;
    piece.style.height = `${8.7 * size}%`;
    piece.style.rotate = `${(x < 50 ? -13 : 15) + direction * offset * 5}deg`;
    if (entering && index === currentIds.lastIndexOf(award.id)) {
      piece.classList.add("fresh");
    }
    return piece;
  });
  container.replaceChildren(...pieces);
}

function render(current, animate = false) {
  visit = current;
  const over = current.state === "over";
  const entering = animate && !reducedMotion.matches && current.outcome === "came_in";
  byId("challenge").hidden = over;
  byId("outcome").hidden = !over;
  byId("horse").setAttribute("aria-hidden", String(over && current.outcome !== "came_in"));
  byId("round").textContent = `${current.answers.length} of 3 bolted`;
  byId("stumbles").textContent = current.stumbled ? "1 of 2 misses" : "0 of 2 misses";
  bolts.forEach((bolt, index) => {
    const closed = index < current.answers.length;
    bolt.classList.toggle("is-set", closed);
    bolt.lastElementChild.textContent = `Bolt ${index + 1} ${closed ? "set" : "open"}`;
  });
  byId("stumbles").hidden = over;
  byId("erasure-note").hidden = current.horse.keep_words === true;
  byId("model-note").hidden = !current.horse.brain.configured;
  door.classList.toggle("horse-nearer", current.events.some((event) => event.kind === "stumble"));
  renderHorse(current.horse, entering, current.award);

  if (over) {
    renderOutcome(current, entering, animate && !reducedMotion.matches);
    return;
  }
  door.classList.remove("entering", "departing");
  setPlate(false);
  if (door.dataset.scene !== "arriving") openPeephole();
  const {line1, line2, target, source} = current.verse;
  byId("line-one").textContent = line1;
  highlight(line2, target);
  byId("verse-source").textContent = source === "model"
    ? "Mari made this up just now." : "From her old songbook.";
  const rhymeWord = document.createElement("strong");
  rhymeWord.textContent = `“${target}”`;
  byId("rule").replaceChildren(
    "Sing back one line that rhymes with ", rhymeWord, ". Any excuse will do. Three rhymes bolt the door; two misses and she’s in."
  );
  renderRhymeHelp(current);
}

function renderOutcome(current, entering, animate) {
  openPeephole();
  const endings = {
    turned_away: ["away", "Mari has left", "You turned her away!"],
    came_in: ["inside", "Mari came in", "Mari took the cakes!"],
    stopped: ["away", "The visit stopped", "The visit stopped."],
    expired: ["away", "The visit ended", "Mari wandered off."]
  };
  const [scene, status, title] = endings[current.outcome];
  const inside = scene === "inside";
  door.dataset.scene = scene;
  door.classList.toggle("entering", entering);
  door.classList.toggle("departing", animate && current.outcome === "turned_away");
  byId("scene-status").textContent = status;
  setPlate(inside && !entering);
  if (entering) plateTimer = setTimeout(() => setPlate(true), cakeBiteTime);
  byId("outcome-title").textContent = title;
  byId("farewell").textContent = current.farewell || "";
  byId("award").hidden = !current.award;
  if (current.award) {
    byId("award-art").dataset.ornament = current.award.id;
    byId("award-name").textContent = `New ornament: ${current.award.name}`;
    byId("award-story").textContent = current.award.story;
  }
  again.textContent = "Another knock";
}

function showResult(current, target) {
  const result = current.feedback;
  let text = "";
  let tone = "";
  if (result?.kind === "answer") {
    react("sulk");
    const rhyme = result.reason === "perfect" ? "Perfect rhyme" : "Near rhyme";
    text = `${rhyme}: ${result.ending} / ${target}. Bolt ${result.round} set.`;
    tone = "good";
  } else if (result?.kind === "stumble") {
    const retry = result.reason === "too_long" || result.reason === "unknown_word";
    if (!retry) react("laugh");
    const reaction = retry ? "Free retry." : "Mari laughs and leans closer.";
    text = `${reaction} ${result.help}`;
    tone = "stumble";
  } else if (result?.kind === "stopped") {
    text = result.help;
    tone = "stumble";
  }

  if (current.state === "over") {
    const title = byId("outcome-title").textContent;
    const award = current.award ? ` She added a ${current.award.name}.` : "";
    if (current.outcome === "came_in") {
      text = `${title}${award}`;
      if (result?.kind === "stumble") text += ` Next visit: ${result.help}`;
    } else {
      text = [title, text].filter(Boolean).join(" ");
    }
  }
  const nextVerse = result?.kind === "answer" && current.state !== "over" ? current.verse : undefined;
  announce(text, tone, nextVerse);
  // The outcome card already shows this; keep it for screen readers only.
  feedbackBox.classList.toggle("sr-only", current.state === "over" && tone !== "stumble");
}

async function start(resume = false) {
  if (busy) return;
  setBusy(true);
  delete door.dataset.reaction;
  document.querySelector(".trinket.fresh")?.classList.remove("fresh");
  announce("");
  feedbackBox.classList.remove("sr-only");
  hintsBox.textContent = "";
  answerInput.value = "";
  try {
    let saved;
    if (resume) {
      try { saved = sessionStorage.getItem(sessionKey); } catch {}
    }
    let current;
    if (saved) {
      try {
        current = await request(`/api/visits/${saved}`);
      } catch (error) {
        if (error.status !== 404) throw error;
      }
    }
    const fresh = !current;
    if (fresh) current = await request("/api/visits", "POST");
    try { sessionStorage.setItem(sessionKey, current.id); } catch {}
    render(current);
    if (fresh) {
      startKnock();
      if (!resume) answerInput.focus();
    } else {
      openPeephole();
      if (current.outcome === "expired") announce("Mari wandered off. Start another visit.");
    }
  } catch (error) {
    openPeephole();
    byId("challenge").hidden = true;
    byId("outcome").hidden = false;
    byId("outcome-title").textContent = "The door is stuck.";
    byId("farewell").textContent = "";
    byId("award").hidden = true;
    again.textContent = "Try again";
    announce(error.status ? error.message : "Reload or try knocking again.", "stumble");
  } finally {
    setBusy(false);
  }
}

async function act(action, data) {
  if (busy || visit?.state !== "awaiting_answer") return;
  setBusy(true);
  const thinking = action === "answer" && visit.horse.brain.configured;
  if (thinking) {
    door.dataset.thinking = "true";
    byId("verse").setAttribute("aria-busy", "true");
    announce("Mari is thinking…");
  }
  const {id, verse: {target}} = visit;
  try {
    const current = await request(`/api/visits/${id}/${action}`, "POST", {
      ...data, after: visit.events.length
    });
    render(current, action !== "hint");
    if (action !== "hint") showResult(current, target);
    if (current.state === "over") {
      again.focus();
    } else if (action === "answer") {
      if (current.feedback?.kind === "answer" && answerInput.value === data.line) {
        answerInput.value = "";
      }
      answerInput.focus();
      if (current.feedback?.kind === "stumble" && answerInput.value === data.line) {
        answerInput.select();
      }
    }
  } catch (error) {
    if (error.status === 409) {
      try {
        render(await request(`/api/visits/${id}`));
        if (visit.state === "over") again.focus();
      } catch {
        announce("Reload to check the visit.", "stumble");
        return;
      }
    }
    announce(error.status ? error.message : "Try again or reload to check the visit.", "stumble");
  } finally {
    if (thinking) {
      delete door.dataset.thinking;
      byId("verse").removeAttribute("aria-busy");
    }
    setBusy(false);
  }
}

byId("answer-form").addEventListener("submit", (event) => {
  event.preventDefault();
  if (busy || visit?.state !== "awaiting_answer") return;
  if (!answerInput.value) {
    announce("Type an excuse before you sing back.", "stumble");
    answerInput.focus();
    return;
  }
  act("answer", {line: answerInput.value});
});
byId("hint").addEventListener("click", () => act("hint"));
byId("let-in").addEventListener("click", () => act("let-in"));
skip.addEventListener("click", () => openPeephole(true));
again.addEventListener("click", () => start());
reducedMotion.addEventListener("change", () => {
  if (!reducedMotion.matches) return;
  if (door.dataset.scene === "arriving") openPeephole(document.activeElement === skip);
  if (door.dataset.scene === "inside") setPlate(true);
  door.classList.remove("entering", "departing");
  document.querySelector(".trinket.fresh")?.classList.remove("fresh");
});
start(true);
