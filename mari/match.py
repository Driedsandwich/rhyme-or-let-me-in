"""Apply the rules of one visit."""

from collections.abc import Set
from dataclasses import dataclass, replace
from typing import Literal

from .rhyme import RHYMES, Lexicon, _words, last_word


STOP_WORDS = {
    "a", "an", "the", "i", "i'm", "my", "me", "you", "your", "to", "of", "in", "on",
    "at", "is", "it", "and", "but", "for", "so", "we", "our",
}

_State = Literal["awaiting_answer", "awaiting_verse", "awaiting_ornament", "over"]
_Seconds = int | float


class WrongState(RuntimeError):
    pass


class BadVerse(ValueError):
    pass


@dataclass(frozen=True)
class Verse:
    line1: str
    line2: str
    source: Literal["model", "bank", "visitor"]

    def __post_init__(self) -> None:
        if self.source not in ("model", "bank", "visitor"):
            raise ValueError("Invalid verse source")

    @property
    def target(self) -> str | None:
        return last_word(self.line2)


@dataclass(frozen=True)
class Match:
    id: str
    house: str
    state: _State
    round: int
    verse: Verse
    answers: tuple[str, ...]
    stumbled: bool
    outcome: Literal["turned_away", "came_in", "stopped", "expired"] | None
    reason: str | None
    ornament: str | None
    started_at: _Seconds
    last_at: _Seconds


@dataclass(frozen=True)
class Event:
    kind: Literal["knock", "verse", "answer", "stumble", "turned_away", "came_in", "stopped", "expired"]
    round: int
    text: str | None = None
    reason: str | None = None


_Result = tuple[Match, tuple[Event, ...]]


def _require_state(match: Match, state: _State) -> None:
    if match.state != state:
        raise WrongState(f"Expected {state}, got {match.state}")


def _verse_target(verse: Verse, lexicon: Lexicon) -> str:
    if not isinstance(verse, Verse) or not (
        isinstance(verse.line1, str) and isinstance(verse.line2, str)
    ):
        raise BadVerse("Expected a verse with two lines of text")
    first = last_word(verse.line1)
    target = verse.target
    if first is None or target is None or lexicon.verdict(first, target) not in RHYMES:
        raise BadVerse("The verse must end in rhyming words")
    return target


def _verse_event(verse: Verse, round: int) -> Event:
    return Event("verse", round, f"{verse.line1}\n{verse.line2}")


def new(id: str, house: str, verse: Verse, lexicon: Lexicon, now: _Seconds) -> _Result:
    _verse_target(verse, lexicon)
    match = Match(
        id=id,
        house=house,
        state="awaiting_answer",
        round=1,
        verse=verse,
        answers=(),
        stumbled=False,
        outcome=None,
        reason=None,
        ornament=None,
        started_at=now,
        last_at=now,
    )
    return match, (Event("knock", match.round, house), _verse_event(verse, match.round))


def _repeats_excuse(words: set[str], answers: tuple[str, ...]) -> bool:
    if not words:
        return False
    for answer in answers:
        previous = set(_words(answer)) - STOP_WORDS
        if previous and 5 * len(words & previous) >= 3 * len(words | previous):
            return True
    return False


def _check_answer(match: Match, line: str, lexicon: Lexicon, blocked: Set[str]) -> str:
    words = tuple(_words(line))
    if not blocked.isdisjoint(words):
        return "not_polite"
    if len(line) > 160:
        return "too_long"
    if len(words) < 4:
        return "too_short"

    ending = words[-1]
    target = match.verse.target
    if target is None:
        return "unknown_word"
    verdict = lexicon.verdict(ending, target)
    if verdict == "unknown":
        return "unknown_word"
    if verdict == "same_word":
        return "same_word"
    if any(ending == last_word(accepted) for accepted in match.answers):
        return "used_word"
    if _repeats_excuse(set(words) - STOP_WORDS, match.answers):
        return "used_excuse"
    return "no_rhyme" if verdict == "none" else verdict


def answer(match: Match, line: str, lexicon: Lexicon, blocked: Set[str], now: _Seconds,
           *, free_retry=True) -> _Result:
    _require_state(match, "awaiting_answer")
    line = line.strip()
    reason = _check_answer(match, line, lexicon, blocked)
    if reason == "not_polite":
        updated = replace(match, state="over", outcome="stopped", reason=reason, last_at=now)
        return updated, (Event("stopped", match.round),)
    retry = reason in ("unknown_word", "too_long")
    if retry and free_retry:
        return replace(match, last_at=now), (Event("stumble", match.round, reason=reason),)
    if reason in RHYMES:
        answers = (*match.answers, line)
        event = Event("answer", match.round, line, reason)
        if match.round == 3:
            updated = replace(match, state="over", outcome="turned_away", answers=answers, last_at=now)
            return updated, (event, Event("turned_away", match.round))
        return replace(match, state="awaiting_verse", answers=answers, last_at=now), (event,)

    event = Event("stumble", match.round, None if retry else line, "retry_limit" if retry else reason)
    if match.stumbled:
        updated = replace(match, state="awaiting_ornament", reason="out_of_excuses", last_at=now)
        return updated, (event,)
    return replace(match, stumbled=True, last_at=now), (event,)


def next_verse(match: Match, verse: Verse, lexicon: Lexicon, now: _Seconds) -> _Result:
    _require_state(match, "awaiting_verse")
    if _verse_target(verse, lexicon) == match.verse.target:
        raise BadVerse("The new verse must have a different target")
    updated = replace(match, state="awaiting_answer", round=match.round + 1, verse=verse, last_at=now)
    return updated, (_verse_event(verse, updated.round),)


def let_in(match: Match, now: _Seconds) -> _Result:
    _require_state(match, "awaiting_answer")
    return replace(match, state="awaiting_ornament", reason="invited", last_at=now), ()


def pin(match: Match, ornament: str, now: _Seconds) -> _Result:
    _require_state(match, "awaiting_ornament")
    if not isinstance(ornament, str) or not ornament.strip():
        raise ValueError("The ornament must be a non-blank string")
    updated = replace(match, state="over", outcome="came_in", ornament=ornament, last_at=now)
    return updated, (Event("came_in", match.round, ornament, match.reason),)


def expire(match: Match, now: _Seconds) -> _Result:
    if match.state == "over":
        raise WrongState("The match is over")
    if now - match.last_at > 600:
        updated = replace(match, state="over", outcome="expired")
        return updated, (Event("expired", match.round),)
    return match, ()
