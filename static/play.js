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
let resumeOnIdle = false;
let knockTimer;
let plateTimer;
const cakeBiteTime = 1100;
// Mari stops writing after nine seconds, so a longer wait means a lost connection.
const writingLimit = 45000;
const pollLimit = 15000;

async function request(path, method = "GET", data, wait) {
  const options = {method};
  if (wait) options.signal = AbortSignal.timeout(wait);
  if (data !== undefined) {
    options.headers = {"Content-Type": "application/json"};
    options.body = JSON.stringify(data);
  }
  const response = await fetch(path, options);
  const result = await response.json();
  if (!response.ok) {
    const error = new Error(result.error.message);
    error.status = response.status;
    error.code = result.error.code;
    error.retryAfter = response.headers.get("Retry-After");
    error.visitId = result.error.visit_id;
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

function showWriting(writing) {
  if (writing) {
    door.dataset.thinking = "true";
    byId("verse").setAttribute("aria-busy", "true");
    announce("Mari is writing the next song…");
  } else {
    delete door.dataset.thinking;
    byId("verse").removeAttribute("aria-busy");
  }
}

async function watchWriting(current) {
  showWriting(true);
  try {
    const path = `/api/visits/${current.id}`;
    const giveUp = performance.now() + writingLimit;
    while (current.writing_next_verse) {
      if (performance.now() > giveUp) throw new Error("The next song never arrived.");
      await new Promise((resolve) => setTimeout(resolve, 500));
      try {
        current = await request(path, "GET", undefined, pollLimit);
      } catch (error) {
        if (error.status && error.status < 500 && error.status !== 429) throw error;
      }
    }
    render(current);
    announce("");
  } finally {
    showWriting(false);
  }
}

function finishOperation() {
  setBusy(false);
  if (resumeOnIdle) {
    resumeOnIdle = false;
    start(true);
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

function renderExcuse(current) {
  const quote = byId("verse-excuse");
  const line = current.state !== "over" && current.verse.source === "model" && current.answers.at(-1);
  quote.hidden = !line;
  quote.textContent = "";
  if (line) {
    const characters = Array.from(line.replace(/\s+/g, " "));
    const excerpt = characters.length > 72 ? `${characters.slice(0, 71).join("").trimEnd()}…` : line;
    quote.textContent = `You said “${excerpt}”`;
  }
}

let shownOrnaments = 0;
let shownOrnamentIds = [];

function renderHorse(horse, inside = door.dataset.scene === "inside", entering = false, award) {
  const count = horse.ornament_count;
  // Replies can arrive out of order, and the horse never loses an ornament.
  if (count >= shownOrnaments) {
    shownOrnaments = count;
    shownOrnamentIds = horse.ornaments.map((ornament) => ornament.id);
    byId("ornament-count").textContent = `${count} ${count === 1 ? "ornament" : "ornaments"}`;
  }
  const container = byId("ornaments");
  const signature = JSON.stringify([shownOrnamentIds, inside]);
  if (container.dataset.ids === signature) return;
  container.dataset.ids = signature;
  const freshIndex = entering && award ? shownOrnamentIds.lastIndexOf(award.id) : -1;
  paintTrinkets(container, shownOrnamentIds, inside, freshIndex);
}

function render(current, animate = false) {
  visit = current;
  const over = current.state === "over";
  const inside = current.outcome === "came_in";
  const entering = animate && !reducedMotion.matches && inside;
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
  renderHorse(current.horse, inside, entering, current.award);
  renderExcuse(current);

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
    "Use at least four words. End on a rhyme for ", rhymeWord, ". Three rhymes bolt the door. Two misses and she's in."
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
    if (current.outcome === "came_in") {
      const award = current.award ? `She added a ${current.award.name}.` : "";
      const help = result?.kind === "stumble" ? `Next visit: ${result.help}` : "";
      text = [award, help].filter(Boolean).join(" ");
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
  if (!resume) answerInput.value = "";
  try {
    let saved;
    if (resume) {
      try { saved = sessionStorage.getItem(sessionKey); } catch {}
      saved ||= visit?.id;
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
      if (current.writing_next_verse) await watchWriting(current);
      if (visit.outcome === "expired") announce("Mari wandered off. Start another visit.");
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
    finishOperation();
  }
}

async function act(action, data) {
  if (busy || visit?.state !== "awaiting_answer") return;
  setBusy(true);
  const thinking = action === "answer" && visit.horse.brain.configured;
  if (thinking) showWriting(true);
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
        if (visit.writing_next_verse) {
          await watchWriting(visit);
          return;
        }
        if (visit.state === "over") again.focus();
      } catch {
        announce("Reload to check the visit.", "stumble");
        return;
      }
    }
    announce(error.status ? error.message : "Try again or reload to check the visit.", "stumble");
  } finally {
    if (thinking) showWriting(false);
    finishOperation();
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
window.addEventListener("pageshow", (event) => {
  if (!event.persisted) return;
  if (busy) resumeOnIdle = true;
  else start(true);
});
reducedMotion.addEventListener("change", () => {
  if (!reducedMotion.matches) return;
  if (door.dataset.scene === "arriving") openPeephole(document.activeElement === skip);
  if (door.dataset.scene === "inside") setPlate(true);
  door.classList.remove("entering", "departing");
  document.querySelector(".trinket.fresh")?.classList.remove("fresh");
});
start(true);
