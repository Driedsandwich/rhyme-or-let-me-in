import itertools
import re
import tempfile
import unittest
from pathlib import Path


# Each line gives one pronunciation. Weak and secondary-stress forms are
# included to exercise the fallback rules independently of primary stress.
PRONUNCIATIONS = {
    "a": ("AH0",),
    "an": ("AH0 N",),
    "ask": ("AE1 S K",),
    "axe": ("AE1 K S",),
    "bat": ("B AE1 T",),
    "bough": ("B AW1",),
    "bright": ("B R AY1 T",),
    "cap": ("K AE1 P",),
    "cat": ("K AE1 T",),
    "cattle": ("K AE1 T AH0 L",),
    "chapel": ("CH AE1 P AH0 L",),
    "close": ("K L OW1 S", "K L OW1 Z"),
    "cough": ("K AO1 F",),
    "daylight": ("D EY1 L AY2 T",),
    "don't": ("D OW1 N T",),
    "door": ("D AO1 R",),
    "downtown": ("D AW1 N T AW1 N",),
    "gnat": ("N AE1 T",),
    "hat": ("HH AE1 T",),
    "hmm": ("HH M",),
    "jaw": ("JH AO1",),
    "knight": ("N AY1 T",),
    "light": ("L AY1 T",),
    "mm": ("M",),
    "night": ("N AY1 T",),
    "on": ("AA1 N",),
    "read": ("R EH1 D", "R IY1 D"),
    "reed": ("R IY1 D",),
    "rose": ("R OW1 Z",),
    "seed": ("S IY1 D",),
    "shh": ("SH",),
    "stone": ("S T OW1 N",),
    "tat": ("T AE1 T",),
    "that'll": ("DH AE2 T AH0 L",),
    "town": ("T AW1 N",),
    "uh": ("AH1",),
    "upon": ("AH0 P AA0 N",),
    "which": ("HH W IH1 CH", "W IH1 CH"),
    "witch": ("W IH1 CH",),
}


def _dictionary_text():
    lines = [";;; GHOST G OW1 S T", "", "   "]
    # Put entries in reverse alphabetical order so the rhymes test checks
    # sorting independently of the dictionary order.
    for word, variants in reversed(list(PRONUNCIATIONS.items())):
        for number, phones in enumerate(variants, 1):
            label = word.upper()
            if number > 1:
                label += f"({number})"
            comment = " # chat 🐴" if word == "cat" else ""
            lines.append(f"{label} {phones}{comment}")
    return "\n".join(lines) + "\n"


def _reference_verdict(pronunciations, first, second):
    if first == second:
        return "same_word"
    if first not in pronunciations or second not in pronunciations:
        return "unknown"

    def full(phones):
        return tuple(phone.rstrip("012") for phone in phones)

    def part(phones):
        primary = [index for index, phone in enumerate(phones) if phone.endswith("1")]
        secondary = [index for index, phone in enumerate(phones) if phone.endswith("2")]
        vowels = [index for index, phone in enumerate(phones) if phone[-1] in "012"]
        start = (primary or secondary or vowels or [0])[-1]
        return (
            full(phones[start:]),
            full(phones[index] for index in vowels if index >= start),
            tuple(phone for phone in phones[start:] if not re.search(r"[012]$", phone)),
        )

    def edit_distance(left, right):
        row = list(range(len(right) + 1))
        for i, left_phone in enumerate(left, 1):
            previous_row = row
            row = [i]
            for j, right_phone in enumerate(right, 1):
                row.append(min(
                    row[-1] + 1,
                    previous_row[j] + 1,
                    previous_row[j - 1] + (left_phone != right_phone),
                ))
        return row[-1]

    left = [variant.split() for variant in pronunciations[first]]
    right = [variant.split() for variant in pronunciations[second]]
    if any(full(a) == full(b) for a, b in itertools.product(left, right)):
        return "same_word"

    parts = list(itertools.product(map(part, left), map(part, right)))
    if any(a[0] == b[0] for a, b in parts):
        return "perfect"
    if any(a[1] == b[1] and edit_distance(a[2], b[2]) == 1 for a, b in parts):
        return "near"
    return "none"


class LastWordTests(unittest.TestCase):
    def setUp(self):
        from mari.rhyme import last_word

        self.last_word = last_word

    def test_unit_last_word_ignores_surrounding_punctuation(self):
        self.assertEqual(self.last_word("…the door!!"), "door")

    def test_unit_last_word_takes_the_final_run(self):
        self.assertEqual(self.last_word("rock 'n' roll"), "roll")

    def test_unit_last_word_normalizes_both_curly_apostrophes(self):
        for line in ("DON’T", "DON‘T"):
            with self.subTest(line=line):
                self.assertEqual(self.last_word(line), "don't")

    def test_unit_last_word_strips_outer_apostrophes(self):
        self.assertEqual(self.last_word("  ‘''DON’T'’  "), "don't")

    def test_unit_last_word_skips_apostrophe_only_runs(self):
        self.assertEqual(self.last_word("Door '’’'"), "door")

    def test_unit_last_word_accepts_a_one_letter_run(self):
        self.assertEqual(self.last_word("…'I'"), "i")

    def test_unit_last_word_ignores_trailing_digits(self):
        self.assertEqual(self.last_word("room 101"), "room")

    def test_unit_last_word_digits_separate_runs(self):
        self.assertEqual(self.last_word("room101Door"), "door")

    def test_unit_last_word_non_ascii_letters_separate_runs(self):
        self.assertEqual(self.last_word("FAÇADE"), "ade")

    def test_unit_last_word_ignores_non_ascii_case_equivalents(self):
        self.assertEqual(self.last_word("torch Kİıſ"), "torch")

    def test_unit_last_word_ignores_emoji_and_numbers(self):
        self.assertIsNone(self.last_word("🐴 42"))

    def test_unit_last_word_empty_input(self):
        self.assertIsNone(self.last_word(""))


class LexiconTests(unittest.TestCase):
    def setUp(self):
        from mari import rhyme

        self.rhyme = rhyme
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fixture.dict"
            path.write_text(_dictionary_text(), encoding="utf-8")
            self.lexicon = rhyme.load(path)

    def test_unit_load_lowercases_entry_names(self):
        self.assertIs(self.lexicon.known("cat"), True)

    def test_unit_load_accepts_apostrophes_in_entry_names(self):
        self.assertIs(self.lexicon.known("don't"), True)

    def test_unit_load_skips_comment_lines(self):
        self.assertIs(self.lexicon.known("ghost"), False)

    def test_unit_load_ignores_inline_comments(self):
        self.assertEqual(self.lexicon.verdict("cat", "bat"), "perfect")

    def test_unit_load_alternate_suffix_is_not_part_of_a_word(self):
        self.assertIs(self.lexicon.known("read(2)"), False)

    def test_unit_known_returns_false_for_a_missing_word(self):
        self.assertIs(self.lexicon.known("copycat"), False)

    def test_unit_equal_unknown_words_are_same_word(self):
        self.assertEqual(self.lexicon.verdict("copycat", "copycat"), "same_word")

    def test_unit_unknown_words_do_not_rhyme_by_spelling(self):
        self.assertEqual(self.lexicon.verdict("copycat", "cat"), "unknown")

    def test_unit_homophones_are_same_word(self):
        self.assertEqual(self.lexicon.verdict("knight", "night"), "same_word")

    def test_unit_homophones_ignore_stress_digits(self):
        self.assertEqual(self.lexicon.verdict("a", "uh"), "same_word")

    def test_unit_second_pronunciation_can_be_perfect(self):
        self.assertEqual(self.lexicon.verdict("read", "seed"), "perfect")

    def test_unit_alternate_homophone_takes_precedence_over_perfect(self):
        self.assertEqual(self.lexicon.verdict("which", "witch"), "same_word")

    def test_unit_later_perfect_takes_precedence_over_near(self):
        self.assertEqual(self.lexicon.verdict("close", "rose"), "perfect")

    def test_unit_rhyme_part_starts_at_last_primary_stress(self):
        self.assertEqual(self.lexicon.verdict("downtown", "town"), "perfect")

    def test_unit_primary_stress_beats_a_later_secondary_stress(self):
        self.assertEqual(self.lexicon.verdict("daylight", "light"), "none")

    def test_unit_rhyme_part_uses_secondary_stress_when_no_primary(self):
        self.assertEqual(self.lexicon.verdict("that'll", "cattle"), "perfect")

    def test_unit_rhyme_part_uses_last_vowel_when_no_stress(self):
        self.assertEqual(self.lexicon.verdict("upon", "on"), "perfect")

    def test_unit_rhyme_part_uses_whole_pronunciation_when_no_vowels(self):
        self.assertEqual(self.lexicon.verdict("hmm", "mm"), "near")

    def test_unit_near_by_consonant_insertion(self):
        self.assertEqual(self.lexicon.verdict("jaw", "door"), "near")

    def test_unit_near_by_consonant_substitution(self):
        self.assertEqual(self.lexicon.verdict("cat", "cap"), "near")

    def test_unit_near_counts_consonants_between_vowels(self):
        self.assertEqual(self.lexicon.verdict("cattle", "chapel"), "near")

    def test_unit_consonant_transposition_is_two_edits(self):
        self.assertEqual(self.lexicon.verdict("ask", "axe"), "none")

    def test_unit_near_requires_the_same_vowel_sequence(self):
        self.assertEqual(self.lexicon.verdict("cough", "bough"), "none")

    def test_unit_rhymes_constant(self):
        self.assertEqual(self.rhyme.RHYMES, {"perfect", "near"})

    def test_unit_rhymes_returns_only_perfect_matches_in_alphabetical_order(self):
        self.assertEqual(self.lexicon.rhymes("cat", 10), ["bat", "gnat", "hat", "tat"])

    def test_unit_rhymes_applies_the_limit_after_sorting(self):
        self.assertEqual(self.lexicon.rhymes("cat", 2), ["bat", "gnat"])

    def test_unit_rhymes_can_use_a_candidate_alternate(self):
        self.assertEqual(self.lexicon.rhymes("seed", 10), ["read", "reed"])

    def test_unit_rhymes_excludes_alternate_homophones(self):
        self.assertEqual(self.lexicon.rhymes("read", 10), ["seed"])

    def test_unit_rhymes_unknown_word(self):
        self.assertEqual(self.lexicon.rhymes("copycat", 10), [])

    def test_unit_rhymes_zero_limit(self):
        self.assertEqual(self.lexicon.rhymes("cat", 0), [])

    def test_diff_verdict_agrees_with_independent_reference_in_both_orders(self):
        words = [*PRONUNCIATIONS, "copycat", "uphill"]
        for first, second in itertools.product(words, repeat=2):
            with self.subTest(first=first, second=second):
                self.assertEqual(
                    self.lexicon.verdict(first, second),
                    _reference_verdict(PRONUNCIATIONS, first, second),
                )
