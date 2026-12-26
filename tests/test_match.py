import dataclasses
import random
import tempfile
import unittest
from pathlib import Path


DICTIONARY = """\
BEE B IY1
BOAT B OW1 T
BRIGHT B R AY1 T
CAP K AE1 P
CAT K AE1 T
DON'T D OW1 N T
FREE F R IY1
GOAT G OW1 T
KITE K AY1 T
KNIGHT N AY1 T
LANE L EY1 N
LIGHT L AY1 T
LITE L AY1 T
ME M IY1
NIGHT N AY1 T
NOTE N OW1 T
RAIN R EY1 N
SEA S IY1
STONE S T OW1 N
TRAIN T R EY1 N
TREE T R IY1
WE W IY1
"""

FIRST = "Wolves guard the quiet light."
SECOND = "Sparrows shelter inside the train."
THIRD = "Otters painted a tiny boat."
UNKNOWN = "The fox hid one copycat."
RUDE = "  HooLIGAN! Kindly spare this light.  "
SHORT = "Please leave light."
ORNAMENT = "a silver ribbon"
STOP_WORDS = (
    "a", "an", "the", "i", "i'm", "my", "me", "you", "your", "to", "of",
    "in", "on", "at", "is", "it", "and", "but", "for", "so", "we", "our",
)


@dataclasses.dataclass
class TraceStep:
    action: str
    now: int
    before: object
    after: object
    events: tuple
    error: Exception | None
    inputs_before: tuple | None
    inputs_after: tuple | None


class MatchTests(unittest.TestCase):
    def setUp(self):
        from mari import match, rhyme

        self.game = match
        self.rhyme = rhyme
        self.dictionary = tempfile.TemporaryDirectory()
        self.addCleanup(self.dictionary.cleanup)
        self.lexicon = self._load("fixture.dict", DICTIONARY)
        self.verse1 = match.Verse(
            "The stars are shining bright.", "I knock upon your door at night.", "bank"
        )
        self.verse2 = match.Verse(
            "I wandered down the lane.", "My ribbons glitter in the rain.", "model"
        )
        self.verse3 = match.Verse(
            "The river took my little note.", "I heard you singing to a goat.", "visitor"
        )

    def _load(self, name, contents):
        path = Path(self.dictionary.name) / name
        path.write_text(contents, encoding="utf-8")
        return self.rhyme.load(path)

    def _new(self, verse=None, now=100):
        if verse is None:
            verse = self.verse1
        return self.game.new("visit-1", "red house", verse, self.lexicon, now)

    def _answer(self, match, line, now=101, blocked=None):
        if blocked is None:
            blocked = set()
        return self.game.answer(match, line, self.lexicon, blocked, now)

    def _round_two(self, first=FIRST, verse=None, initial=None):
        if verse is None:
            verse = self.verse2
        if initial is None:
            initial, _ = self._new()
        between, _ = self._answer(initial, first, now=102)
        return self.game.next_verse(between, verse, self.lexicon, 103)[0]

    def _round_three(self):
        round_two = self._round_two()
        between, _ = self._answer(round_two, SECOND, now=104)
        return self.game.next_verse(between, self.verse3, self.lexicon, 105)[0]

    def _assert_failure(self, match, line, reason, blocked=None, now=104):
        updated, events = self._answer(match, line, now=now, blocked=blocked)
        self.assertEqual([(event.kind, event.reason) for event in events], [("stumble", reason)])
        return updated, events[0]

    def _assert_accepted(self, match, line, verdict="perfect", now=104):
        updated, events = self._answer(match, line, now=now)
        self.assertEqual((events[0].kind, events[0].text, events[0].reason),
                         ("answer", line.strip(), verdict))
        self.assertEqual(updated.answers, (*match.answers, line.strip()))
        return updated, events

    def test_unit_verse_target_uses_the_second_lines_last_word(self):
        verse = self.game.Verse("Turn back at night", "  I said ‘DON’T!’  ", "visitor")
        self.assertEqual(verse.target, "don't")

    def test_unit_verse_target_can_be_none(self):
        self.assertIsNone(self.game.Verse("at night", "🐴 42", "visitor").target)

    def test_unit_verse_preserves_lines_and_each_source(self):
        for source in ("model", "bank", "visitor"):
            with self.subTest(source=source):
                verse = self.game.Verse(" Look bright ", " At night. ", source)
                self.assertEqual(
                    (verse.line1, verse.line2, verse.source),
                    (" Look bright ", " At night. ", source),
                )

    def test_unit_verse_is_a_frozen_dataclass(self):
        self.assertTrue(dataclasses.is_dataclass(self.verse1))
        with self.assertRaises(dataclasses.FrozenInstanceError):
            self.verse1.line2 = "a changed line"

    def test_unit_match_is_a_frozen_dataclass(self):
        match, _ = self._new()
        self.assertTrue(dataclasses.is_dataclass(match))
        with self.assertRaises(dataclasses.FrozenInstanceError):
            match.round = 9

    def test_unit_event_is_a_frozen_dataclass(self):
        event = self.game.Event(kind="knock", round=1, text=None, reason=None)
        self.assertTrue(dataclasses.is_dataclass(event))
        self.assertEqual((event.kind, event.round, event.text, event.reason),
                         ("knock", 1, None, None))
        with self.assertRaises(dataclasses.FrozenInstanceError):
            event.kind = "stopped"

    def test_unit_new_initializes_the_match(self):
        match, _ = self._new(now=12.5)
        self.assertEqual(
            (match.id, match.house, match.state, match.round, match.verse,
             match.answers, match.outcome, match.ornament, match.started_at, match.last_at),
            ("visit-1", "red house", "awaiting_answer", 1, self.verse1,
             (), None, None, 12.5, 12.5),
        )
        self.assertIs(match.stumbled, False)
        self.assertIsInstance(match.answers, tuple)

    def test_unit_new_returns_knock_then_verse(self):
        _, events = self._new()
        self.assertIsInstance(events, tuple)
        self.assertEqual(tuple(event.kind for event in events), ("knock", "verse"))

    def test_unit_new_rejects_blank_line1(self):
        with self.assertRaises(self.game.BadVerse):
            self._new(self.game.Verse(" \t ", "At night!", "bank"))

    def test_unit_new_rejects_empty_line2(self):
        with self.assertRaises(self.game.BadVerse):
            self._new(self.game.Verse("Look bright!", "", "bank"))

    def test_unit_new_rejects_a_line_without_a_target_word(self):
        with self.assertRaises(self.game.BadVerse):
            self._new(self.game.Verse("I shine bright", "🐴 42", "bank"))

    def test_unit_new_rejects_each_verdict_outside_rhymes(self):
        for end in ("copycat", "night", "knight", "stone"):
            with self.subTest(end=end), self.assertRaises(self.game.BadVerse):
                self._new(self.game.Verse(f"Outside is {end}", "At night!", "bank"))

    def test_unit_new_accepts_a_near_rhyme(self):
        verse = self.game.Verse("A sleeping cat", "My paper cap", "visitor")
        match, _ = self._new(verse)
        self.assertEqual(match.verse, verse)

    def test_unit_answer_accepts_exactly_four_words(self):
        match, _ = self._new()
        self._assert_accepted(match, "Wolves guard quiet light")

    def test_unit_answer_rejects_exactly_three_words(self):
        match, _ = self._new()
        self._assert_failure(match, SHORT, "too_short")

    def test_unit_answer_accepts_160_characters_after_trimming(self):
        match, _ = self._new()
        line = "Wolves guard quiet " + "🐴" * 135 + " light"
        self.assertEqual(len(line), 160)
        self._assert_accepted(match, " \t" + line + "\n ")

    def test_unit_answer_rejects_161_characters(self):
        match, _ = self._new()
        line = "Wolves guard quiet " + "🐴" * 136 + " light"
        self.assertEqual(len(line), 161)
        self._assert_failure(match, line, "too_long")

    def test_unit_answer_stores_and_reports_only_the_trimmed_line(self):
        match, _ = self._new()
        self._assert_accepted(match, " \t Wolves  guard quiet light! \n")

    def test_unit_answer_accepts_near_and_reports_its_verdict(self):
        verse = self.game.Verse("A sleeping cat", "My paper cap", "bank")
        match, _ = self._new(verse)
        self._assert_accepted(match, "Wolves might chase that cat.", verdict="near")

    def test_unit_answer_empty_line_is_too_short(self):
        match, _ = self._new()
        self._assert_failure(match, "", "too_short")

    def test_unit_answer_whitespace_only_is_too_short(self):
        match, _ = self._new()
        self._assert_failure(match, " \t\n ", "too_short")

    def test_unit_answer_emoji_only_is_too_short(self):
        match, _ = self._new()
        self._assert_failure(match, "🐴 💡 ✨ 🎀", "too_short")

    def test_unit_answer_apostrophe_only_runs_do_not_count_as_words(self):
        match, _ = self._new()
        self._assert_failure(match, "Please ’''‘ leave light", "too_short")

    def test_unit_answer_inner_curly_apostrophe_keeps_one_word(self):
        match, _ = self._new()
        self._assert_failure(match, "Don’t chase light", "too_short")

    def test_unit_answer_punctuation_and_digits_separate_words(self):
        match, _ = self._new()
        self._assert_accepted(match, "Wolves🐴guard101quiet—light")

    def test_unit_answer_homophone_of_target_is_same_word(self):
        match, _ = self._new()
        self._assert_failure(match, "We can spare one knight", "same_word")

    def test_unit_answer_unknown_word_is_distinct_from_no_rhyme(self):
        match, _ = self._new()
        self._assert_failure(match, UNKNOWN, "unknown_word")

    def test_unit_answer_same_word_uses_verdict_even_if_word_is_unknown(self):
        match, _ = self._new()
        without_night = self._load(
            "no-night.dict", DICTIONARY.replace("\nNIGHT N AY1 T\n", "\n")
        )
        _, events = self.game.answer(
            match, "Please spare the quiet night.", without_night, set(), 101
        )
        self.assertEqual([(event.kind, event.reason) for event in events],
                         [("stumble", "same_word")])

    def test_unit_answer_no_rhyme_for_known_unrelated_word(self):
        match, _ = self._new()
        self._assert_failure(match, "Please spare the quiet stone.", "no_rhyme")

    def test_unit_answer_blocked_words_are_case_insensitive_whole_words(self):
        match, _ = self._new()
        stopped, _ = self._answer(match, RUDE, blocked={"hooligan"})
        self.assertEqual(stopped.outcome, "stopped")

    def test_unit_answer_blocked_words_do_not_match_substrings(self):
        match, _ = self._new()
        updated, _ = self._answer(match, FIRST, blocked={"wolf", "guarded", "lightly", "igh"})
        self.assertEqual(updated.answers, (FIRST,))

    def test_unit_answer_normalizes_curly_blocked_words_and_outer_quotes(self):
        match, _ = self._new()
        stopped, _ = self._answer(
            match, "‘DON’T’ wake the quiet light.", blocked={"don't"}
        )
        self.assertEqual(stopped.outcome, "stopped")

    def test_unit_priority_1_not_polite_before_2_too_long(self):
        match, _ = self._new()
        line = "Hooligan keep your " + "🐴" * 160 + " light"
        result, events = self._answer(match, line, blocked={"hooligan"})
        self.assertEqual((result.outcome, result.reason), ("stopped", "not_polite"))
        self.assertEqual(tuple(event.kind for event in events), ("stopped",))

    def test_unit_priority_2_too_long_before_3_too_short(self):
        match, _ = self._new()
        self._assert_failure(match, "Please spare " + "🐴" * 160 + " light", "too_long")

    def test_unit_priority_3_too_short_before_4_unknown_word(self):
        match, _ = self._new()
        self._assert_failure(match, "Please spare copycat.", "too_short")

    def test_unit_priority_5_same_word_before_6_used_word(self):
        verse = self.game.Verse("A paper kite", "A candle light", "bank")
        match = self._round_two(verse=verse)
        self._assert_failure(match, "Please follow that light!", "same_word")

    def test_unit_priority_6_used_word_before_7_used_excuse(self):
        verse = self.game.Verse("The sky is bright", "A paper kite", "bank")
        match = self._round_two(verse=verse)
        self._assert_failure(match, "Quiet wolves guard the light!", "used_word")

    def test_unit_priority_7_used_excuse_before_8_no_rhyme(self):
        match = self._round_two()
        self._assert_failure(match, "Wolves guard the quiet stone.", "used_excuse")

    def test_unit_used_word_includes_round_one_when_checking_round_three(self):
        match = self._round_three()
        self._assert_failure(match, "Please follow that LIGHT!", "used_word", now=106)

    def test_unit_used_word_checks_only_the_last_word(self):
        match = self._round_two()
        self._assert_accepted(match, "Light might spare this train.")

    def test_unit_used_word_compares_words_rather_than_homophones(self):
        verse = self.game.Verse("The sky is bright", "A paper kite", "bank")
        match = self._round_two(verse=verse)
        self._assert_accepted(match, "A billboard advertises Miller Lite.")

    def test_unit_used_excuse_rejects_jaccard_at_exactly_point_six(self):
        match = self._round_two()
        self._assert_failure(match, "Quiet WOLVES guard the train.", "used_excuse")

    def test_unit_used_excuse_accepts_jaccard_just_under_point_six(self):
        shared = "Foxes guard quiet gardens where bright ribbons flutter beside lanterns"
        match = self._round_two(first=shared + " while sleepy owls light")
        # Ten shared words out of seventeen distinct words.
        self._assert_accepted(match, shared + " near small train")

    def test_unit_used_excuse_checks_all_earlier_answers(self):
        match = self._round_three()
        self._assert_failure(match, "Wolves guard the quiet boat.", "used_excuse", now=106)

    def test_unit_used_excuse_uses_sets_not_word_counts(self):
        match = self._round_two(first="Wolves wolves wolves guard light.")
        self._assert_accepted(match, "Wolves wolves wolves guard train.")

    def test_unit_used_excuse_removes_each_listed_stop_word(self):
        for stop_word in STOP_WORDS:
            with self.subTest(stop_word=stop_word):
                match = self._round_two(first=f"Foxes guard {stop_word} light.")
                self._assert_accepted(match, f"Foxes guard {stop_word} train.")

    def test_unit_used_excuse_normalizes_curly_apostrophes_before_removing_stop_words(self):
        match = self._round_two(first="Foxes guard I’m light.")
        self._assert_accepted(match, "Foxes guard I‘m train.")

    def test_unit_used_excuse_passes_when_previous_set_is_empty(self):
        first_verse = self.game.Verse("A busy bee", "A crooked tree", "bank")
        second_verse = self.game.Verse("The birds fly free", "Across the sea", "model")
        initial, _ = self._new(first_verse)
        match = self._round_two(first="I and you and me", verse=second_verse, initial=initial)
        self._assert_accepted(match, "Only sparrows know we.")

    def test_unit_used_excuse_passes_when_current_set_is_empty(self):
        first_verse = self.game.Verse("A busy bee", "A crooked tree", "bank")
        second_verse = self.game.Verse("The birds fly free", "Across the sea", "model")
        initial, _ = self._new(first_verse)
        match = self._round_two(
            first="Bees shelter inside with me.", verse=second_verse, initial=initial
        )
        self._assert_accepted(match, "You and I and we.")

    def test_unit_used_excuse_passes_when_both_sets_are_empty(self):
        first_verse = self.game.Verse("A busy bee", "A crooked tree", "bank")
        second_verse = self.game.Verse("The birds fly free", "Across the sea", "model")
        initial, _ = self._new(first_verse)
        match = self._round_two(first="I and you and me", verse=second_verse, initial=initial)
        self._assert_accepted(match, "You and I and we.")

    def test_unit_good_answer_round_one_or_two_waits_for_verse(self):
        first_round, _ = self._new()
        for match, line in ((first_round, FIRST), (self._round_two(), SECOND)):
            with self.subTest(round=match.round):
                updated, events = self._assert_accepted(match, line)
                self.assertEqual((updated.state, updated.round), ("awaiting_verse", match.round))
                self.assertIsNone(updated.outcome)
                self.assertEqual(tuple(event.kind for event in events), ("answer",))

    def test_unit_answer_does_not_check_expiry_itself(self):
        match, _ = self._new(now=100)
        self._assert_accepted(match, FIRST, now=701)

    def test_unit_soft_failure_does_not_consume_an_excuse(self):
        initial, _ = self._new()
        stumbled, _ = self._answer(initial, SHORT)
        for input_match in (initial, stumbled):
            for line, reason in ((UNKNOWN, "unknown_word"), ("x" * 161, "too_long")):
                with self.subTest(stumbled=input_match.stumbled, reason=reason):
                    updated, _ = self._assert_failure(input_match, line, reason, now=120)
                    self.assertEqual(updated, dataclasses.replace(input_match, last_at=120))

    def test_unit_soft_failure_does_not_repeat_line_in_event(self):
        match, _ = self._new()
        for line, reason in ((UNKNOWN, "unknown_word"), ("x" * 161, "too_long")):
            with self.subTest(reason=reason):
                _, event = self._assert_failure(match, line, reason)
                self.assertNotIn(line, repr(dataclasses.astuple(event)))

    def test_unit_first_hard_failure_records_a_stumble_and_trimmed_line(self):
        match, _ = self._new()
        line = "  Kindly spare this stone. \n"
        updated, event = self._assert_failure(match, line, "no_rhyme", now=124)
        self.assertEqual(updated, dataclasses.replace(match, last_at=124, stumbled=True))
        self.assertEqual(event.text, line.strip())

    def test_unit_second_hard_failure_requests_an_ornament(self):
        match, _ = self._new()
        stumbled, _ = self._answer(match, SHORT)
        updated, event = self._assert_failure(stumbled, SHORT, "too_short", now=132)
        self.assertEqual(updated, dataclasses.replace(
            stumbled, last_at=132, state="awaiting_ornament", reason="out_of_excuses"
        ))
        self.assertEqual(event.text, SHORT)

    def test_unit_not_polite_stops_regardless_of_stumbled(self):
        untouched = self._round_two()
        stumbled, _ = self._answer(untouched, "Please spare train.", now=104)
        for match in (untouched, stumbled):
            with self.subTest(stumbled=match.stumbled):
                updated, events = self._answer(match, RUDE, now=107, blocked={"hooligan"})
                self.assertEqual((updated.state, updated.outcome, updated.reason),
                                 ("over", "stopped", "not_polite"))
                self.assertEqual(updated.answers, (FIRST,))
                self.assertEqual(updated.last_at, 107)
                self.assertEqual(tuple(event.kind for event in events), ("stopped",))

    def test_unit_not_polite_leaves_no_trace_of_the_line(self):
        untouched = self._round_two()
        stumbled, _ = self._answer(untouched, "Please spare train.", now=104)
        for match in (untouched, stumbled):
            with self.subTest(stumbled=match.stumbled):
                updated, events = self._answer(match, RUDE, now=107, blocked={"hooligan"})
                stored = repr((dataclasses.astuple(updated),
                               tuple(dataclasses.astuple(event) for event in events))).lower()
                for fragment in ("hooligan", "kindly spare", RUDE.strip().lower()):
                    self.assertNotIn(fragment, stored)

    def test_unit_awaiting_verse_rejects_answer(self):
        match, _ = self._new()
        between, _ = self._answer(match, FIRST)
        with self.assertRaises(self.game.WrongState):
            self._answer(between, SECOND)

    def test_unit_next_verse_advances_the_round_and_reopens_answers(self):
        match, _ = self._new()
        between, _ = self._answer(match, FIRST)
        updated, events = self.game.next_verse(between, self.verse2, self.lexicon, 117)
        self.assertEqual(updated, dataclasses.replace(
            between, round=2, verse=self.verse2, state="awaiting_answer", last_at=117
        ))
        self.assertIsInstance(events, tuple)
        self.assertEqual(tuple(event.kind for event in events), ("verse",))

    def test_unit_next_verse_rejects_invalid_couplets(self):
        match, _ = self._new()
        between, _ = self._answer(match, FIRST)
        for line1, line2 in (
            (" \t", "rain"), ("lane", " "), ("🐴 42", "rain"),
            ("copycat", "rain"), ("train", "train"), ("lane", "stone"),
        ):
            with self.subTest(line1=line1, line2=line2), self.assertRaises(self.game.BadVerse):
                self.game.next_verse(
                    between, self.game.Verse(line1, line2, "bank"), self.lexicon, 117
                )

    def test_unit_next_verse_rejects_same_normalized_target(self):
        match, _ = self._new()
        between, _ = self._answer(match, FIRST)
        with self.assertRaises(self.game.BadVerse):
            self.game.next_verse(
                between, self.game.Verse("look bright", "at ‘NIGHT’!", "bank"), self.lexicon, 117
            )

    def test_unit_next_verse_accepts_near(self):
        match, _ = self._new()
        between, _ = self._answer(match, FIRST)
        verse = self.game.Verse("A sleeping cat", "My paper cap", "model")
        updated, _ = self.game.next_verse(between, verse, self.lexicon, 117)
        self.assertEqual(updated.verse, verse)

    def test_unit_next_verse_allows_target_from_a_noncurrent_round(self):
        second = self._round_two()
        between, _ = self._answer(second, SECOND, now=104)
        updated, _ = self.game.next_verse(between, self.verse1, self.lexicon, 105)
        self.assertEqual((updated.round, updated.verse), (3, self.verse1))

    def test_unit_let_in_sets_pending_reason_without_an_event(self):
        match, _ = self._new()
        pending, events = self.game.let_in(match, 130)
        self.assertEqual(pending, dataclasses.replace(
            match, state="awaiting_ornament", reason="invited", last_at=130
        ))
        self.assertEqual(events, ())

    def test_unit_pin_rejects_a_blank_ornament(self):
        match, _ = self._new()
        pending, _ = self.game.let_in(match, 130)
        for ornament in ("", " \t\n "):
            with self.subTest(ornament=ornament), self.assertRaises(ValueError):
                self.game.pin(pending, ornament, 131)

    def test_unit_pin_rejects_a_nonstring_ornament(self):
        match, _ = self._new()
        pending, _ = self.game.let_in(match, 130)
        for ornament in (None, 42):
            with self.subTest(ornament=ornament), self.assertRaises(ValueError):
                self.game.pin(pending, ornament, 131)

    def test_unit_expire_at_exactly_600_seconds_uses_last_at(self):
        initial, _ = self._new(now=100)
        recent, _ = self._answer(initial, UNKNOWN, now=250)
        self.assertEqual(self.game.expire(recent, 850), (recent, ()))

    def test_unit_expire_at_601_seconds_is_terminal(self):
        match, _ = self._new(now=100)
        expired, events = self.game.expire(match, 701)
        self.assertEqual((expired.state, expired.outcome), ("over", "expired"))
        self.assertEqual(tuple(event.kind for event in events), ("expired",))

    def test_unit_expire_just_beyond_600_accepts_fractional_seconds(self):
        match, _ = self._new(now=100.25)
        expired, _ = self.game.expire(match, 700.5)
        self.assertEqual(expired.outcome, "expired")

    def test_unit_expire_accepts_each_live_state(self):
        ready, _ = self._new()
        between, _ = self._answer(ready, FIRST)
        pending, _ = self.game.let_in(ready, 102)
        for match in (ready, between, pending):
            with self.subTest(state=match.state):
                self.assertEqual(self.game.expire(match, match.last_at + 599), (match, ()))
                expired, events = self.game.expire(match, match.last_at + 601)
                self.assertEqual((expired.state, expired.outcome), ("over", "expired"))
                self.assertEqual(tuple(event.kind for event in events), ("expired",))

    def test_unit_wrong_state_for_every_disallowed_live_operation(self):
        ready, _ = self._new()
        between, _ = self._answer(ready, FIRST)
        pending, _ = self.game.let_in(ready, 102)
        forbidden = (
            (ready, "next_verse", (self.verse2, self.lexicon)),
            (ready, "pin", (ORNAMENT,)),
            (between, "answer", (SECOND, self.lexicon, set())),
            (between, "let_in", ()),
            (between, "pin", (ORNAMENT,)),
            (pending, "answer", (FIRST, self.lexicon, set())),
            (pending, "next_verse", (self.verse2, self.lexicon)),
            (pending, "let_in", ()),
        )
        for match, name, args in forbidden:
            with self.subTest(state=match.state, action=name):
                with self.assertRaises(self.game.WrongState):
                    getattr(self.game, name)(match, *args, 105)

    def test_flow_three_distinct_accepted_excuses_turn_the_visitor_away(self):
        match = self._round_three()
        result, events = self._assert_accepted(match, THIRD, now=106)
        self.assertEqual((result.state, result.outcome, result.round), ("over", "turned_away", 3))
        self.assertEqual(result.answers, (FIRST, SECOND, THIRD))
        self.assertEqual(tuple(event.kind for event in events), ("answer", "turned_away"))
        self.assertEqual(result.started_at, 100)
        self.assertEqual(result.last_at, 106)

    def test_flow_invitation_finishes_only_when_an_ornament_is_pinned(self):
        match, _ = self._new()
        pending, _ = self.game.let_in(match, 130)
        result, events = self.game.pin(pending, ORNAMENT, 131)
        self.assertEqual((result.state, result.outcome, result.reason, result.ornament),
                         ("over", "came_in", "invited", ORNAMENT))
        self.assertEqual(result.last_at, 131)
        self.assertEqual([(event.kind, event.text, event.reason) for event in events],
                         [("came_in", ORNAMENT, "invited")])

    def test_flow_stumble_carries_into_the_next_round_and_leads_to_entry(self):
        initial, _ = self._new()
        stumbled, _ = self._answer(initial, SHORT)
        second = self._round_two(initial=stumbled)
        self.assertIs(second.stumbled, True)
        pending, _ = self._assert_failure(second, "Please save train.", "too_short")
        self.assertEqual((pending.state, pending.reason), ("awaiting_ornament", "out_of_excuses"))
        result, events = self.game.pin(pending, ORNAMENT, 105)
        self.assertEqual((result.state, result.outcome, result.ornament),
                         ("over", "came_in", ORNAMENT))
        self.assertEqual(result.answers, (FIRST,))
        self.assertEqual([(event.kind, event.text, event.reason) for event in events],
                         [("came_in", ORNAMENT, "out_of_excuses")])

    def test_flow_stumble_still_allows_three_good_answers(self):
        initial, _ = self._new()
        stumbled, _ = self._answer(initial, SHORT)
        second = self._round_two(initial=stumbled)
        between, _ = self._answer(second, SECOND, now=104)
        third, _ = self.game.next_verse(between, self.verse3, self.lexicon, 105)
        result, _ = self._answer(third, THIRD, now=106)
        self.assertEqual((result.outcome, result.answers, result.stumbled),
                         ("turned_away", (FIRST, SECOND, THIRD), True))

    def test_flow_waiting_for_an_ornament_can_end_in_expiry(self):
        match = self._round_two()
        pending, _ = self.game.let_in(match, 250)
        still_pending, _ = self.game.expire(pending, 850)
        result, events = self.game.expire(still_pending, 851)
        self.assertEqual((result.state, result.outcome, result.answers, result.ornament),
                         ("over", "expired", (FIRST,), None))
        self.assertEqual(tuple(event.kind for event in events), ("expired",))

    def _snapshot_inputs(self, args):
        snapshots = []
        for value in args:
            if value is self.lexicon:
                words = ("night", "knight", "rain", "goat", "light", "train", "boat", "copycat")
                snapshots.append(tuple(
                    (self.lexicon.known(word), self.lexicon.verdict(word, "night"),
                     tuple(self.lexicon.rhymes(word, 5)))
                    for word in words
                ))
            elif dataclasses.is_dataclass(value):
                snapshots.append(dataclasses.astuple(value))
            elif isinstance(value, set):
                snapshots.append(frozenset(value))
            else:
                snapshots.append(value)
        return tuple(snapshots)

    def _trace_step(self, before, action, value, now, capture_inputs):
        if action == "new":
            args = (value, "red house", self.verse1, self.lexicon, now)
        else:
            payload = {
                "answer": (value, self.lexicon, {"hooligan"}),
                "next_verse": (value, self.lexicon),
                "let_in": (),
                "pin": (value,),
                "expire": (),
            }
            args = (before, *payload[action], now)
        inputs_before = self._snapshot_inputs(args) if capture_inputs else None
        error = None
        try:
            after, events = getattr(self.game, action)(*args)
        except (self.game.WrongState, self.game.BadVerse, ValueError) as exc:
            after, events, error = before, (), exc
        inputs_after = self._snapshot_inputs(args) if capture_inputs else None
        return TraceStep(action, now, before, after, events, error, inputs_before, inputs_after)

    def _traces(self, capture_inputs=False):
        rng = random.Random(20261226)
        win = (
            ("answer", FIRST), ("next_verse", self.verse2), ("answer", SECOND),
            ("next_verse", self.verse3), ("answer", THIRD),
        )
        plans = (
            win,
            (("answer", SHORT), *win),
            (("let_in", None), ("pin", ORNAMENT)),
            (("answer", SHORT), ("answer", FIRST), ("next_verse", self.verse2),
             ("answer", SHORT), ("pin", ORNAMENT)),
            (("answer", RUDE),),
            (("answer", SHORT), ("answer", RUDE)),
            (("expire", 601),),
            (("answer", FIRST), ("expire", 601)),
            (("let_in", None), ("expire", 601)),
            (),
        )
        disruptions = (("answer", UNKNOWN), ("pin", ""), ("expire", None))
        extra_calls = (
            *disruptions, ("answer", FIRST), ("answer", SECOND), ("answer", THIRD),
            ("answer", SHORT), ("answer", RUDE), ("next_verse", self.verse1),
            ("next_verse", self.verse2), ("next_verse", self.verse3),
            ("let_in", None), ("pin", ORNAMENT), ("expire", 601),
        )
        after_over = (
            ("answer", FIRST), ("next_verse", self.verse2), ("let_in", None),
            ("pin", ORNAMENT), ("expire", None),
        )
        plan_order = [index % len(plans) for index in range(224)]
        rng.shuffle(plan_order)
        for case, plan_index in enumerate(plan_order):
            now = rng.randrange(10, 1000)
            initial = self._trace_step(None, "new", f"visit-{case}", now, capture_inputs)
            if initial.error is not None:
                raise initial.error
            steps = [initial]
            schedule = []
            for planned_call in plans[plan_index]:
                schedule.extend(rng.choices(disruptions, k=rng.randrange(3)))
                schedule.append(planned_call)
            schedule.extend(rng.choices(extra_calls, k=rng.randrange(3, 12)))
            tail = list(after_over)
            rng.shuffle(tail)
            for action, value in (*schedule, *tail):
                previous = steps[-1].after
                now += rng.randrange(1, 20)
                if action == "expire" and value == 601:
                    now = max(now, previous.last_at + value)
                step = self._trace_step(previous, action, value, now, capture_inputs)
                steps.append(step)
            yield case, steps

    def test_prop_turned_away_requires_three_distinct_accepted_last_words(self):
        wins = 0
        for case, steps in self._traces():
            for index, step in enumerate(steps):
                match = step.after
                if match.outcome == "turned_away":
                    wins += 1
                    with self.subTest(case=case, step=index):
                        endings = [self.rhyme.last_word(line) for line in match.answers]
                        self.assertEqual(len(endings), 3)
                        self.assertNotIn(None, endings)
                        self.assertEqual(len(set(endings)), 3)
        self.assertGreater(wins, 0)

    def test_prop_ornament_exists_exactly_for_came_in(self):
        entries = 0
        for case, steps in self._traces():
            for index, step in enumerate(steps):
                with self.subTest(case=case, step=index):
                    if step.after.outcome == "came_in":
                        entries += 1
                        self.assertIsInstance(step.after.ornament, str)
                        self.assertEqual(step.after.ornament, ORNAMENT)
                    else:
                        self.assertIsNone(step.after.ornament)
        self.assertGreater(entries, 0)

    def test_prop_every_match_operation_after_over_raises_wrong_state(self):
        checked = set()
        for case, steps in self._traces():
            for index, step in enumerate(steps):
                if step.before is not None and step.before.state == "over":
                    with self.subTest(case=case, step=index, action=step.action):
                        self.assertIsInstance(step.error, self.game.WrongState)
                    checked.add((step.before.outcome, step.action))
        self.assertEqual(checked, {
            (outcome, action)
            for outcome in ("turned_away", "came_in", "stopped", "expired")
            for action in ("answer", "next_verse", "let_in", "pin", "expire")
        })

    def test_prop_rounds_stay_in_range_and_never_decrease(self):
        for case, steps in self._traces():
            for index, step in enumerate(steps):
                with self.subTest(case=case, step=index):
                    self.assertIn(step.after.round, (1, 2, 3))
                    if step.before is not None:
                        self.assertGreaterEqual(step.after.round, step.before.round)

    def test_prop_no_sequence_can_accept_more_than_three_answers(self):
        for case, steps in self._traces():
            for index, step in enumerate(steps):
                with self.subTest(case=case, step=index):
                    self.assertLessEqual(len(step.after.answers), 3)

    def test_prop_calls_preserve_their_input_values_even_when_rejected(self):
        for case, steps in self._traces(capture_inputs=True):
            for index, step in enumerate(steps):
                with self.subTest(case=case, step=index, action=step.action):
                    self.assertEqual(step.inputs_before, step.inputs_after)

    def test_prop_successful_calls_return_tuples_of_events_and_answers(self):
        for case, steps in self._traces():
            for index, step in enumerate(steps):
                if step.error is None:
                    with self.subTest(case=case, step=index):
                        self.assertIsInstance(step.events, tuple)
                        self.assertTrue(all(isinstance(event, self.game.Event) for event in step.events))
                        self.assertIsInstance(step.after.answers, tuple)

    def test_prop_successful_timed_updates_use_caller_time(self):
        for case, steps in self._traces():
            started_at = steps[0].now
            for index, step in enumerate(steps):
                if step.error is None:
                    with self.subTest(case=case, step=index, action=step.action):
                        self.assertEqual(step.after.started_at, started_at)
                        if step.action != "expire":
                            self.assertEqual(step.after.last_at, step.now)
