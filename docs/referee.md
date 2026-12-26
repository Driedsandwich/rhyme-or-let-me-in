# SPEC — the referee (rhyme.py and match.py)

A horse-skull visitor comes to a door and sings a couplet. Whoever is inside must sing back an excuse that rhymes. Three good excuses and she leaves. Run out of excuses and she comes in, takes a treat, and pins one more tacky ornament on herself.

These two files decide who wins. They are pure: no network, no clock, no randomness, no files except the dictionary path given to `load`. Python 3.11+, standard library only.

```
mari/__init__.py   empty
mari/rhyme.py      pronunciation and rhyme verdicts
mari/match.py      the rules of one visit
```

Dictionary format (CMU Pronouncing Dictionary): UTF-8 text, one entry per line, `word P1 P2 ...`. Alternates are `word(2) P1 P2 ...`. Vowels end in a stress digit 0, 1 or 2 (`AO1`); consonants have no digit. Anything from ` #` to the end of a line is a comment. Lines that are blank or start with `;;;` are skipped. Words are lower-cased on load.

## 1. rhyme.py

`load(path) -> Lexicon`

`last_word(line: str) -> str | None`: the last run of ASCII letters and apostrophes that contains at least one letter, lower-cased. U+2018 and U+2019 count as apostrophes. Leading and trailing apostrophes are stripped. Everything else separates words. `"…the door!!"` → `door`; `"rock 'n' roll"` → `roll`; `"don’t"` → `don't`; `"room 101"` → `room`; `"🐴 42"` → `None`.

`Lexicon.known(word) -> bool`

`Lexicon.verdict(a, b) -> str`. Both arguments are words as returned by `last_word`. Returns the first that applies:
1. `same_word`: a == b.
2. `unknown`: either word is not in the dictionary. Spelling is never used to guess.
3. `same_word`: some pronunciation of a equals some pronunciation of b, ignoring stress digits (`knight`/`night`).
4. `perfect`: some pair of pronunciations has equal rhyme parts.
5. `near`: some pair of rhyme parts has the same vowel sequence, and consonant sequences at Levenshtein distance exactly 1 (`jaw`/`door`, `cat`/`cap`). The consonant sequence is all consonants of the rhyme part in order.
6. `none`.

Rhyme part: from the last vowel with stress 1 to the end. No stress 1: from the last vowel with stress 2. Neither: from the last vowel. No vowel at all: the whole pronunciation. Stress digits are removed after the part is cut.

`verdict` is symmetric. `RHYMES = {"perfect", "near"}`.

`Lexicon.rhymes(word, limit) -> list[str]`: words whose verdict with `word` is `perfect`, alphabetical, at most `limit`. Unknown word → `[]`. `limit` 0 → `[]`.

## 2. match.py

Immutable values (frozen dataclasses; tuples, not lists).

`Verse(line1, line2, source)`; `source` is `"model"`, `"bank"` or `"visitor"`. `Verse.target` is `last_word(line2)`.

`Match(id, house, state, round, verse, answers, stumbled, outcome, reason, ornament, started_at, last_at)`
- `answers`: tuple of accepted lines. `stumbled`: bool. `round`: 1 to 3.
- `state`: `awaiting_answer`, `awaiting_verse`, `awaiting_ornament`, `over`.
- `outcome`: `None` until `over`, then `turned_away`, `came_in`, `stopped` or `expired`.
- Times are numbers of seconds supplied by the caller.

`Event(kind, round, text, reason)`; `kind` is `knock`, `verse`, `answer`, `stumble`, `turned_away`, `came_in`, `stopped`, `expired`. `text` and `reason` may be `None`. Numbering belongs to storage, not here.

Every function returns `(new_match, tuple_of_events)` and never changes its input. A call that the state does not allow raises `WrongState`.

| Function | Allowed in | Effect |
|---|---|---|
| `new(id, house, verse, lexicon, now)` | – | round 1, `awaiting_answer`; events `knock`, `verse` |
| `answer(match, line, lexicon, blocked, now)` | `awaiting_answer` | see below |
| `next_verse(match, verse, lexicon, now)` | `awaiting_verse` | round + 1, `awaiting_answer`; event `verse` |
| `let_in(match, now)` | `awaiting_answer` | `awaiting_ornament`, reason `invited`; no event yet |
| `pin(match, ornament, now)` | `awaiting_ornament` | `over`, outcome `came_in`; one `came_in` event carrying the ornament as `text` and the reason |
| `expire(match, now)` | any state but `over` | more than 600 s since `last_at`: `over`, outcome `expired`, one event. 600 s or less: the same match and no events |

`new` and `next_verse` raise `BadVerse` unless both lines are non-blank and the verdict of their last words is in `RHYMES`. `next_verse` also raises `BadVerse` if the target equals the target of the verse it replaces. `ornament` must be a non-blank string, else `ValueError`.

Every successful `new`, `answer`, `next_verse`, `let_in` and `pin` sets `last_at = now`. `answer` does not check for expiry itself; the caller calls `expire` first.

### Checking an answer
Trim the line first. The first check that fails is the reason:
1. `not_polite`: contains a word from `blocked` (a set of lower-case words; compared with the line's words, whole word only).
2. `too_long`: more than 160 characters.
3. `too_short`: fewer than 4 words. Words are found with the same definition as `last_word`.
4. `unknown_word`: the verdict of its last word with the target is `unknown`.
5. `same_word`: the verdict is `same_word`.
6. `used_word`: its last word is the last word of an accepted answer in this match.
7. `used_excuse`: Jaccard similarity of 0.6 or more with an accepted answer, on sets of words after removing `STOP_WORDS = {a, an, the, i, i'm, my, me, you, your, to, of, in, on, at, is, it, and, but, for, so, we, our}`. If either set is empty after removal, this check passes.
8. `no_rhyme`: the verdict is `none`.

| Result | Effect |
|---|---|
| good, round 1 or 2 | line appended to `answers`; `awaiting_verse`; event `answer` with the line and the verdict as reason |
| good, round 3 | line appended; `over`, `turned_away`; events `answer`, `turned_away` |
| `unknown_word` or `too_long` | nothing is used up: same state, `stumbled` unchanged; event `stumble` with the reason. The line is not repeated in the event |
| any other failure, `stumbled` is false | `stumbled` true, same round and verse; event `stumble` with the line and the reason |
| any other failure, `stumbled` is true | `awaiting_ornament`, reason `out_of_excuses`; event `stumble` with the line and the reason |
| `not_polite` (always, whatever `stumbled` is) | `over`, outcome `stopped`, reason `not_polite`; event `stopped`. The line appears nowhere in the match or the events |

`stumbled` lasts for the whole match, not one round.

## 3. What must stay true
- `turned_away` happens only after exactly 3 accepted answers, with 3 different last words.
- `came_in` always has exactly one ornament; every other outcome has none.
- After `over`, every function except a read raises `WrongState`.
- For any sequence of calls, `round` never decreases and `len(answers)` is at most 3.

## 4. Settled questions
- The state is checked before any argument: a call in the wrong state raises `WrongState` even if its arguments are also bad. `new` has no match, so it can only raise `BadVerse`.
- `used_excuse` compares pair by pair. An empty set makes only that pair pass; the other accepted answers are still compared.
- Every event's `round` is the match's round when the event happens (`verse` from `next_verse` carries the new round). `knock` has the house as `text`; `verse` has both lines joined by a newline. Fields not mentioned are `None`.
- An accepted line that is sent again later, after its word was added to `blocked`, stays in `answers`; only the refused submission is left out.
- `expire` returns an equal match when nothing happens, and leaves `last_at` unchanged when it ends the match.
- `limit` below 0 behaves like 0. `Verse` with a `source` outside the three values raises `ValueError`.
