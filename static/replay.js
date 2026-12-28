"use strict";

(() => {
  const byId = (id) => document.getElementById(id);
  const door = document.body;
  const picker = byId("recording");
  const playButton = byId("play");
  const bolts = [...document.querySelectorAll(".bolt")];
  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
  const liveLink = byId("live-link");
  if (window.location.protocol === "file:") liveLink.href = liveLink.dataset.liveUrl;

  const visits = Array.isArray(window.VISITS) ? window.VISITS : [];
  if (!visits.length) return;

  const endings = {
    turned_away: ["away", "Mari has left", "You turned her away!"],
    came_in: ["inside", "Mari came in", "Mari took the cakes!"],
    stopped: ["away", "The visit stopped", "The visit stopped."],
    expired: ["away", "The visit ended", "Mari wandered off."]
  };
  const songSources = new Map([
    ["bank", "Handwritten verse bank"],
    ["model", "Model"],
    ["visitor", "Visitor"]
  ]);
  const ornamentHooks = [
    [75, 26], [22, 38], [77, 40], [27, 23], [17, 49], [71, 17], [76, 59], [24, 57],
    [38, 15], [87, 32], [16, 30], [66, 62], [84, 49], [31, 62], [87, 56], [16, 58]
  ];
  const stepLengths = {knock: 1400, verse: 4100, answer: 3400, stumble: 4600};
  const timeLimit = 36000;
  let visit;
  let frames;
  let index = 0;
  let playing = false;
  let timer;
  let plateTimer;

  function buildFrames(recording) {
    let verse;
    let accepted = 0;
    let missed = false;
    let time = 0;
    const steps = recording.events.map((event) => {
      const {kind} = event;
      const freeRetry = event.reason === "too_long" || event.reason === "unknown_word";
      if (kind === "verse") {
        const [line1, line2 = ""] = event.text?.split("\n") ?? ["Song erased."];
        const finalVerse = event.round === recording.round && line1 === recording.verse?.line1 &&
          line2 === recording.verse?.line2 ? recording.verse : null;
        const target = lastWord(line2);
        verse = {
          line1, line2,
          target: finalVerse?.target || target,
          source: event.source ?? finalVerse?.source
        };
      }
      if (kind === "answer") accepted += 1;
      if (kind === "stumble" && !freeRetry) missed = true;
      const step = {event, verse, accepted, missed, freeRetry, time};
      time += stepLengths[kind] ?? 3000;
      return step;
    });
    const lastStepTime = steps.at(-1).time;
    const scale = lastStepTime > timeLimit ? timeLimit / lastStepTime : 1;
    steps.forEach((step) => { step.time *= scale; });
    return steps;
  }

  function lastWord(line) {
    return line.match(/[A-Za-z'‘’]+/g)?.map((word) =>
      word.replace(/[‘’]/g, "'").replace(/^'+|'+$/g, "").toLowerCase()
    ).filter(Boolean).at(-1);
  }

  function setText(id, value) {
    const element = byId(id);
    element.textContent = value || "";
    element.hidden = !value;
  }

  function highlight(line, target) {
    const lineTwo = byId("line-two");
    const start = target ? line.replace(/[‘’]/g, "'").toLowerCase().lastIndexOf(target) : -1;
    if (start < 0) {
      lineTwo.textContent = line;
      return;
    }
    const end = start + target.length;
    const mark = document.createElement("mark");
    mark.textContent = line.slice(start, end);
    lineTwo.replaceChildren(line.slice(0, start), mark, line.slice(end));
  }

  function renderOrnaments(inside, entering) {
    const container = byId("ornaments");
    const ids = (visit.horse?.ornaments || []).map(({id}) => id);
    const awardId = visit.award?.id;
    const awardIndex = awardId ? ids.lastIndexOf(awardId) : -1;
    if (!inside && awardIndex >= 0) ids.splice(awardIndex, 1);
    const signature = JSON.stringify([ids, entering]);
    if (container.dataset.ids === signature) return;
    container.dataset.ids = signature;

    const hooks = new Map();
    const pieces = ids.map((id, pieceIndex) => {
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
      piece.classList.toggle("fresh", entering && pieceIndex === awardIndex);
      return piece;
    });
    container.replaceChildren(...pieces);
  }

  function renderProgress({accepted, missed}, ended) {
    const progress = `${accepted} of 3 bolted`;
    byId("round").textContent = progress;
    const misses = missed ? "1 of 2 misses" : "0 of 2 misses";
    setText("stumbles", ended ? "" : misses);
    bolts.forEach((bolt, boltIndex) => {
      const closed = boltIndex < accepted;
      bolt.classList.toggle("is-set", closed);
      bolt.lastElementChild.textContent = `Bolt ${boltIndex + 1} ${closed ? "set" : "open"}`;
    });
    return ended ? progress : `${progress}. ${misses}`;
  }

  function setPlate(empty) {
    door.dataset.empty = String(empty);
    byId("plate-label").textContent = empty ? "Empty plate" : "Welsh cakes";
  }

  function renderEnding(title, kind) {
    byId("outcome-title").textContent = title;
    setText("farewell", visit.farewell);
    const award = kind === "came_in" ? visit.award : null;
    byId("award").hidden = !award;
    if (award) {
      byId("award-art").dataset.ornament = award.id;
      byId("award-name").textContent = `New ornament: ${award.name}`;
      byId("award-story").textContent = award.story;
    }
    const help = kind === "stopped" ? frames[index].event.help : "";
    setText("ending-feedback", help);
    return [title, visit.farewell, award && `New ornament: ${award.name}. ${award.story}`, help];
  }

  function renderSong({verse, event, accepted, freeRetry}) {
    byId("line-one").textContent = verse.line1;
    highlight(verse.line2, verse.target);
    const source = songSources.get(verse.source);
    const credit = source ? `Song source: ${source}` : "";
    setText("song-credit", credit);
    const showReply = event.kind === "answer" || event.kind === "stumble";
    byId("recorded-answer").hidden = !showReply || event.text == null;
    byId("answer-text").textContent = showReply ? event.text || "" : "";
    const hint = visit.hints?.findLast(({round}) => round === event.round);
    const hintText = hint?.words?.length && event.kind === "verse"
      ? `Recorded hint: ${hint.words.join(", ")}.` : "";
    setText("hint-words", hintText);

    let feedback = "";
    let tone = "";
    if (event.kind === "answer") {
      const rhyme = event.reason === "near" ? "Near rhyme" : "Perfect rhyme";
      const ending = event.ending || (event.text && event.text !== "[not shown]" && lastWord(event.text));
      const pair = ending && verse.target ? `: ${ending} / ${verse.target}` : "";
      feedback = `${rhyme}${pair}. Bolt ${accepted} set.`;
      tone = "good";
    } else if (event.kind === "stumble") {
      const reaction = freeRetry ? "Free retry." : "Mari laughs and leans closer.";
      feedback = [reaction, event.help].filter(Boolean).join(" ");
      tone = "stumble";
    }
    setText("feedback", feedback);
    byId("feedback").dataset.tone = tone;
    if (showReply) return [event.text != null && `Recorded reply: ${event.text}`, feedback];
    return [`Round ${event.round}. Mari sings:`, verse.line1, verse.line2, credit, hintText];
  }

  function render(animate = false) {
    const step = frames[index];
    const kind = step.event.kind;
    const ending = endings[kind];
    const [scene, status, title] = ending || (kind === "knock"
      ? ["arriving", "Someone’s knocking"] : ["waiting", "Mari is at the door"]);
    const motion = animate && !reducedMotion.matches;
    const entering = motion && kind === "came_in";

    clearTimeout(plateTimer);
    door.dataset.scene = scene;
    door.classList.toggle("shutter-closed", scene === "arriving");
    door.classList.toggle("knocking", playing && !reducedMotion.matches && scene === "arriving");
    door.classList.toggle("horse-nearer", step.missed);
    door.classList.toggle("entering", entering);
    door.classList.toggle("departing", motion && kind === "turned_away");
    const reaction = kind === "answer" ? "sulk" : kind === "stumble" && !step.freeRetry ? "laugh" : "";
    if (playing && reaction && door.dataset.reaction === reaction) {
      door.dataset.reaction = "";
      void door.offsetWidth;
    }
    door.dataset.reaction = reaction;
    byId("scene-status").textContent = status;
    byId("horse").setAttribute("aria-hidden", String(scene === "away" || scene === "arriving"));

    setPlate(scene === "inside" && !entering);
    if (entering) plateTimer = setTimeout(() => setPlate(true), 1100);
    renderOrnaments(scene === "inside", entering);
    const progress = renderProgress(step, Boolean(ending));

    byId("challenge").hidden = Boolean(ending) || !step.verse;
    byId("outcome").hidden = !ending;
    setText("replay-message", step.verse || ending ? "" : "Press Play to watch, or Next to step through.");

    let details = [status];
    if (ending) details = renderEnding(title, kind);
    else if (step.verse) details = renderSong(step);

    const counter = `Step ${index + 1} of ${frames.length}`;
    const state = playing ? "Playing" : index === frames.length - 1 ? "Finished" : index ? "Paused" : "Ready";
    byId("step-counter").textContent = `${counter} · ${state}`;
    playButton.textContent = playing ? "Pause" : "Play";
    byId("back").setAttribute("aria-disabled", String(index === 0));
    byId("next").setAttribute("aria-disabled", String(index === frames.length - 1));
    const message = [`${counter}. ${state}.`, ...details, `${progress}.`].filter(Boolean).join(" ");
    byId("announcement").textContent = message;
  }

  function setPlaying(value) {
    playing = value;
    door.dataset.playing = String(value);
    if (!value) clearTimeout(timer);
  }

  function goTo(step) {
    setPlaying(false);
    index = step;
    render();
  }

  function moveBy(offset) {
    const step = index + offset;
    if (step >= 0 && step < frames.length) goTo(step);
  }

  function togglePlayback() {
    if (playing) {
      goTo(index);
      return;
    }
    if (index === frames.length - 1) index = 0;
    setPlaying(true);
    render();
    const origin = performance.now() - frames[index].time;

    function advance() {
      const nextTime = origin + frames[index + 1].time;
      timer = setTimeout(() => {
        const elapsed = performance.now() - origin;
        index += 1;
        while (index < frames.length - 1 && frames[index + 1].time <= elapsed) index += 1;
        if (index === frames.length - 1) setPlaying(false);
        render(true);
        if (playing) advance();
      }, Math.max(0, nextTime - performance.now()));
    }
    if (frames.length > 1) advance();
    else goTo(0);
  }

  function chooseVisit() {
    visit = visits[Number(picker.value)];
    frames = buildFrames(visit);
    goTo(0);
  }

  visits.forEach((recording, recordingIndex) => {
    const title = recording.outcome === "turned_away"
      ? (recording.stumbled ? "Win after a miss" : "Win")
      : (endings[recording.outcome]?.[1] || "Unfinished visit");
    picker.add(new Option(`${recordingIndex + 1}. ${title}`, recordingIndex));
  });

  playButton.addEventListener("click", togglePlayback);
  byId("back").addEventListener("click", () => moveBy(-1));
  byId("next").addEventListener("click", () => moveBy(1));
  byId("restart").addEventListener("click", () => goTo(0));
  picker.addEventListener("change", chooseVisit);
  reducedMotion.addEventListener("change", () => render());

  document.addEventListener("keydown", (event) => {
    if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey ||
        event.target.closest?.("select, input, textarea, a, [contenteditable]")) return;
    if (event.key === "ArrowLeft") moveBy(-1);
    else if (event.key === "ArrowRight") moveBy(1);
    else if (event.key === "Home") goTo(0);
    else if (event.key === " " && !event.target.closest?.("button")) togglePlayback();
    else return;
    event.preventDefault();
  });

  chooseVisit();
  document.querySelector(".replay-controls").hidden = false;
  byId("stage").hidden = false;
  byId("threshold").hidden = false;
})();
