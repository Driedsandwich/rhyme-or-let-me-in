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

function announce(text, tone = "") {
  feedbackBox.dataset.tone = tone;
  feedbackBox.textContent = text;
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
  knockTimer = setTimeout(() => openPeephole(document.activeElement === skip), 640);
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

function renderOrnaments(current, entering) {
  const container = byId("ornaments");
  const currentIds = current.horse.ornaments.map((ornament) => ornament.id);
  if (container.dataset.ids === currentIds.join()) return;
  container.dataset.ids = currentIds.join();
  const pieces = currentIds.map((id, index) => {
    const piece = document.createElement("span");
    piece.className = "trinket";
    piece.dataset.ornament = id;
    if (entering && index === currentIds.lastIndexOf(current.award.id)) {
      piece.classList.add("fresh");
    }
    return piece;
  });
  container.replaceChildren(...pieces);
}

function render(current, entering = false) {
  visit = current;
  const over = current.state === "over";
  byId("challenge").hidden = over;
  byId("outcome").hidden = !over;
  byId("horse").setAttribute("aria-hidden", String(over && current.outcome !== "came_in"));
  byId("round").textContent = `Round ${current.round} of 3`;
  byId("stumbles").textContent = current.stumbled ? "No stumbles left" : "1 stumble left";
  bolts.forEach((bolt, index) => {
    const closed = index < current.answers.length;
    bolt.classList.toggle("is-set", closed);
    bolt.lastElementChild.textContent = `Bolt ${index + 1} ${closed ? "set" : "open"}`;
  });
  door.classList.toggle("horse-nearer", current.events.some((event) => event.kind === "stumble"));
  renderOrnaments(current, entering);

  if (over) {
    renderOutcome(current);
    return;
  }
  door.classList.remove("door-swing");
  byId("plate-label").textContent = "Welsh cakes";
  if (door.dataset.scene !== "arriving") openPeephole();
  const {line1, line2, target} = current.verse;
  byId("line-one").textContent = line1;
  highlight(line2, target);
  const rhymeWord = document.createElement("strong");
  rhymeWord.textContent = `“${target}”`;
  byId("rule").replaceChildren(
    "Sing back an excuse that rhymes with ", rhymeWord, ". Three good ones and she leaves. Two bad ones and she’s in."
  );
  renderRhymeHelp(current);
}

function renderOutcome(current) {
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
  door.classList.toggle("door-swing", inside);
  byId("scene-status").textContent = status;
  byId("plate-label").textContent = inside ? "Empty plate" : "Welsh cakes";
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
    const rhyme = result.reason === "perfect" ? "Perfect rhyme" : "Near rhyme";
    text = `${rhyme}: ${result.ending} / ${target}. Bolt ${result.round} set.`;
    tone = "good";
  } else if (result?.kind === "stumble") {
    door.classList.remove("laughing");
    void door.offsetWidth;
    door.classList.add("laughing");
    const retry = result.reason === "too_long" || result.reason === "unknown_word";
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
  announce(text, tone);
  // The outcome card already shows this; keep it for screen readers only.
  feedbackBox.classList.toggle("sr-only", current.state === "over" && tone !== "stumble");
}

async function start(resume = false) {
  if (busy) return;
  setBusy(true);
  announce("");
  feedbackBox.classList.remove("sr-only");
  hintsBox.textContent = "";
  answerInput.value = "";
  try {
    const saved = resume ? sessionStorage.getItem(sessionKey) : null;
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
    sessionStorage.setItem(sessionKey, current.id);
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
  const {id, verse: {target}} = visit;
  try {
    const current = await request(`/api/visits/${id}/${action}`, "POST", data);
    render(current, current.outcome === "came_in");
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
    setBusy(false);
  }
}

byId("answer-form").addEventListener("submit", (event) => {
  event.preventDefault();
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
  if (reducedMotion.matches && door.dataset.scene === "arriving") openPeephole();
});
start(true);
