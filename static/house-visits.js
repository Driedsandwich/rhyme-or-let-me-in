"use strict";

{
  const section = byId("night-visits");
  const select = byId("night-house");
  const send = byId("night-send");
  const log = byId("night-lines");
  const feedback = byId("night-feedback");
  const endpoint = "/api/house-visits";
  const endings = {
    turned_away: "The house bolted the door.",
    came_in: "Mari came in for cakes.",
    stopped: "The visit stopped.",
    no_answer: "Nobody came to the door.",
    interrupted: "The visit never finished."
  };
  let houses = [];
  let viewing = 0;
  let activePoll;

  function appendLine(text, speaker, live) {
    const atEnd = live && log.scrollHeight - log.scrollTop - log.clientHeight < 10;
    const line = document.createElement("li");
    if (speaker) {
      const name = document.createElement("strong");
      name.textContent = `${speaker}: `;
      line.append(name);
    }
    line.append(document.createTextNode(text));
    log.append(line);
    if (atEnd) log.scrollTop = log.scrollHeight;
  }

  function eventLines(event, visit) {
    switch (event.kind) {
      case "knock": return [["Mari knocks."]];
      case "verse": return event.text.split("\n").map((line) => [line, "Mari"]);
      case "answer": return [[event.text, visit.house.name]];
      case "stumble": {
        const lines = event.text ? [[event.text, visit.house.name]] : [];
        if (event.reason === "too_long") lines.push(["That line was too long. Try again."]);
        else if (event.reason === "unknown_word") lines.push(["Mari didn’t know that last word. Try again."]);
        else lines.push(["Mari leans closer. A missed rhyme."]);
        return lines;
      }
      case "came_in": return [[`${endings.came_in} She pinned on ${visit.award.name}.`]];
      default: return [[endings[event.kind]]];
    }
  }

  function showHistory(visits) {
    byId("night-history").hidden = visits.length === 0;
    const list = byId("night-history-list");
    const active = document.activeElement;
    const focusedId = list.contains(active) ? active.dataset.visitId : undefined;
    let focusedButton;
    const entries = visits.map((visit) => {
      const item = document.createElement("li");
      const button = document.createElement("button");
      button.type = "button";
      button.className = "quiet-button";
      button.dataset.visitId = String(visit.id);
      if (button.dataset.visitId === focusedId) focusedButton = button;
      const time = new Date(visit.started_at * 1000).toLocaleString([], {
        month: "short", day: "numeric", hour: "numeric", minute: "2-digit"
      });
      button.textContent = `${visit.house.name} · ${time}`;
      button.addEventListener("click", () => showVisit(visit.id, visit.house.name));
      const result = document.createElement("span");
      result.textContent = endings[visit.outcome] || "At the door…";
      item.append(button, result);
      return item;
    });
    list.replaceChildren(...entries);
    focusedButton?.focus({preventScroll: true});
  }

  async function showVisit(id, name, live = false) {
    const token = ++viewing;
    if (live || activePoll?.id === id) activePoll = {id, token};
    let shown = 0;
    byId("night-destination").textContent = `At ${name}`;
    byId("night-visit").hidden = false;
    log.replaceChildren();
    log.scrollTop = 0;
    feedback.textContent = "";

    async function poll() {
      try {
        if (token !== viewing && activePoll?.token !== token) return;
        const visit = await request(`${endpoint}/${id}`);
        if (token !== viewing && activePoll?.token !== token) return;
        if (visit.outcome === null) activePoll = {id, token};
        if (token === viewing) {
          const lines = visit.events.slice(shown).flatMap((event) => eventLines(event, visit));
          const live = activePoll?.token === token;
          for (const [line, speaker] of lines) {
            appendLine(line, speaker, live);
            if (live) await new Promise((resolve) => setTimeout(resolve, 220));
            if (token !== viewing) break;
          }
          shown = visit.events.length;
        }
        if (activePoll?.token !== token) return;
        if (visit.outcome === null) {
          if (token === viewing) feedback.textContent = "Listening at the door…";
          setTimeout(poll, 700);
        } else {
          activePoll = undefined;
          if (token === viewing) feedback.textContent = "";
          const [{visits}, horse] = await Promise.all([request(endpoint), request("/api/horse")]);
          renderHorse(horse);
          if (!activePoll) showHistory(visits);
        }
      } catch (error) {
        if (token === viewing) feedback.textContent = error.status ? error.message : "Open the visit to read it again.";
      }
    }

    await poll();
  }

  async function showCooldown(house, error) {
    let id = error.visitId;
    if (id == null) {
      const history = await request(endpoint).catch(() => null);
      id = history?.visits.find((visit) => visit.house.id === house.id && visit.outcome)?.id;
    }
    if (id != null) {
      showVisit(id, house.name);
      feedback.textContent = `${house.name} is resting. Watch Mari's last visit.`;
    } else {
      const minutes = Math.ceil(Number(error.retryAfter) / 60);
      const retry = minutes > 0 && Number.isFinite(minutes)
        ? ` Try again in ${minutes} ${minutes === 1 ? "minute" : "minutes"}.` : "";
      feedback.textContent = `${house.name} is resting.${retry}`;
    }
  }

  select.addEventListener("change", () => {
    byId("night-intro").textContent = houses.find((house) => house.id === select.value).intro;
  });

  byId("night-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    if (send.disabled) return;
    send.disabled = true;
    const house = houses.find((house) => house.id === select.value);
    try {
      const {id} = await request(endpoint, "POST", {house: house.id});
      showVisit(id, house.name, true);
      const {visits} = await request(endpoint);
      showHistory(visits);
    } catch (error) {
      if (error.code === "house_cooldown") await showCooldown(house, error);
      else feedback.textContent = error.status ? error.message : "Try sending Mari again.";
    } finally {
      send.disabled = false;
    }
  });

  async function openRoster() {
    const roster = await request(endpoint);
    houses = roster.houses;
    if (!houses.length) return;
    select.replaceChildren(...houses.map((house) => new Option(house.name, house.id)));
    byId("night-intro").textContent = houses[0].intro;
    showHistory(roster.visits);
    section.hidden = false;
    const active = roster.visits.find((visit) => visit.outcome === null);
    if (active) showVisit(active.id, active.house.name, true);
  }

  openRoster().catch(() => {});
}
