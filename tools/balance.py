"""Compare miss allowances using the referee and the bundled verse bank."""

from collections import Counter
from dataclasses import dataclass, replace
import json
from math import comb
from pathlib import Path
from random import Random
import sys

ROOT = Path(__file__).resolve().parents[1]
if not __package__:
    sys.path.insert(0, str(ROOT))

from mari import match, rhyme


SEED = 2370
GAMES = 20_000
WINS_NEEDED = 3
ALLOWANCES = (0, 1, 2)
REASONS = ("no_rhyme", "too_short", "same_word", "used_word")
EXCUSES = ("My landlord misplaced the", "We painted stripes around the",
           "Grandma keeps buttons behind the")
BLOCKED = frozenset()


@dataclass(frozen=True)
class Profile:
    name: str
    success: float
    misses: tuple[str, ...]

    def miss_reasons(self, accepted: int) -> tuple[str, ...]:
        if accepted:
            return self.misses
        return tuple("same_word" if reason == "used_word" else reason for reason in self.misses)


PROFILES = (
    Profile("novice", .40, ("no_rhyme", "no_rhyme", "too_short")),
    Profile("learner", .60, ("no_rhyme", "same_word")),
    Profile("regular", .75, ("used_word",)),
    Profile("expert", .90, ("used_word", "too_short")),
)


def simulate(profile, allowance, seed, lexicon, verses, hints):
    rng = Random(seed)
    wins = attempts = 0
    failures = Counter()
    for game in range(GAMES):
        start = game % len(verses)
        current, _ = match.new(str(game), "The house", verses[start], lexicon, 0)
        endings = []
        misses = 0
        # Draw the same rolls for a game under each allowance.
        rolls = [(rng.random(), rng.random()) for _ in range(WINS_NEEDED + max(ALLOWANCES))]
        for turn, (success_roll, miss_roll) in enumerate(rolls, 1):
            target = current.verse.target
            accepted = len(current.answers)
            if success_roll < profile.success:
                word = next(word for word in hints[target] if word not in endings)
                expected = "perfect"
            else:
                reasons = profile.miss_reasons(accepted)
                expected = reasons[int(miss_roll * len(reasons))]
                if expected == "used_word":
                    word = endings[-1]
                else:
                    word = target if expected == "same_word" else "apple"
            line = "Too short" if expected == "too_short" else f"{EXCUSES[accepted]} {word}"

            if allowance != 1:
                # The referee's boolean means the next counted miss ends the visit.
                current = replace(current, stumbled=misses >= allowance)
            current, events = match.answer(current, line, lexicon, BLOCKED, turn)
            result = events[0]
            if result.reason != expected:
                raise AssertionError(f"{target!r}: {line!r} gave {result.reason}, expected {expected}")
            if result.kind == "answer":
                endings.append(word)
            else:
                misses += 1
                failures[result.reason] += 1

            if current.state == "awaiting_verse":
                verse = verses[(start + current.round) % len(verses)]
                current, _ = match.next_verse(current, verse, lexicon, turn)
            elif current.state == "awaiting_ornament":
                current, _ = match.pin(current, "simulation", turn)
            if current.state == "over":
                wins += current.outcome == "turned_away"
                attempts += turn
                break
        else:
            raise AssertionError("The visit did not finish within the allowed attempts")

    return wins / GAMES, attempts / GAMES, shares(failures)


def shares(counts):
    total = sum(counts.values())
    return {reason: counts[reason] / total for reason in REASONS}


def exact(profile, allowance):
    p = profile.success
    wins = sum(comb(WINS_NEEDED - 1 + misses, misses) * p ** WINS_NEEDED * (1 - p) ** misses
               for misses in range(allowance + 1))
    attempts = 0.0
    failures = Counter()
    for accepted in range(WINS_NEEDED):
        reasons = profile.miss_reasons(accepted)
        for misses in range(allowance + 1):
            # Each reachable (accepted, misses) state contributes one attempt.
            reach = comb(accepted + misses, misses) * p ** accepted * (1 - p) ** misses
            attempts += reach
            for reason in reasons:
                failures[reason] += reach * (1 - p) / len(reasons)
    return wins, attempts, shares(failures)


def main():
    bank = json.loads((ROOT / "data" / "bank.json").read_text(encoding="utf-8"))
    lexicon = rhyme.load(ROOT / "data" / "cmudict.dict")
    verses = tuple(match.Verse(*lines, "bank") for lines in bank["verses"])
    print(f"{GAMES:,} visits per profile and allowance. Seeds start at {SEED}.")
    print("Each cell is simulated / exact. Attempts count answer requests, including misses.")
    print("Reason percentages are shares of all counted misses across each group.")
    print("profile   hit  allow       win %        attempts       no_rhyme %     too_short %"
          "     same_word %     used_word %")
    max_win_gap = max_attempt_gap = max_reason_gap = 0.0
    for index, profile in enumerate(PROFILES):
        for allowance in ALLOWANCES:
            wins, attempts, failures = simulate(profile, allowance, SEED + index, lexicon,
                                                 verses, bank["hints"])
            win_expected, attempts_expected, failure_expected = exact(profile, allowance)
            print(f"{profile.name:<8} {profile.success:>4.0%} {allowance:>5}"
                  f"   {wins * 100:6.2f}/{win_expected * 100:5.2f}"
                  f"    {attempts:5.3f}/{attempts_expected:5.3f}", end="")
            for reason in REASONS:
                observed, expected = failures[reason], failure_expected[reason]
                print(f"   {observed * 100:6.2f}/{expected * 100:6.2f}", end="")
                max_reason_gap = max(max_reason_gap, abs(observed - expected))
            print()
            max_win_gap = max(max_win_gap, abs(wins - win_expected))
            max_attempt_gap = max(max_attempt_gap, abs(attempts - attempts_expected))
    print(f"Maximum gaps: {max_win_gap * 100:.2f} percentage points for wins, "
          f"{max_attempt_gap:.3f} attempts, "
          f"{max_reason_gap * 100:.2f} percentage points for miss shares.")


if __name__ == "__main__":
    main()
