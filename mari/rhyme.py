"""Read CMU pronunciations and judge rhymes."""

import re
from collections import defaultdict
from collections.abc import Iterator
from itertools import chain, compress, filterfalse, islice, product
from os import PathLike
from typing import NamedTuple


RHYMES = {"perfect", "near"}

_WORD_RUN = re.compile(r"[A-Za-z'‘’]+")
_APOSTROPHES = str.maketrans("‘’", "''")
_ALTERNATE_SUFFIX = re.compile(r"\([0-9]+\)$")
_Phones = tuple[str, ...]


def _words(line: str) -> Iterator[str]:
    for run in _WORD_RUN.finditer(line):
        word = run[0].translate(_APOSTROPHES).strip("'").lower()
        if word:
            yield word


def last_word(line: str) -> str | None:
    last = None
    for word in _words(line):
        last = word
    return last


class _Pronunciation(NamedTuple):
    full: _Phones
    part: _Phones
    vowels: _Phones
    consonants: _Phones


def _pronunciation(phones: list[str]) -> _Pronunciation:
    vowels = [index for index, phone in enumerate(phones) if phone[-1] in "012"]
    start = next((index for index in reversed(vowels) if phones[index][-1] == "1"), None)
    if start is None:
        start = next(
            (index for index in reversed(vowels) if phones[index][-1] == "2"),
            vowels[-1] if vowels else 0,
        )
    full = tuple(phone.rstrip("012") for phone in phones)
    return _Pronunciation(
        full,
        full[start:],
        tuple(full[index] for index in vowels if index >= start),
        tuple(phone for phone in phones[start:] if phone[-1] not in "012"),
    )


def _one_edit(left: _Phones, right: _Phones) -> bool:
    if len(left) == len(right):
        return sum(a != b for a, b in zip(left, right)) == 1
    if len(left) > len(right):
        left, right = right, left
    if len(right) != len(left) + 1:
        return False
    for index, (a, b) in enumerate(zip(left, right)):
        if a != b:
            return left[index:] == right[index + 1:]
    return True


class Lexicon:
    def __init__(self, entries: dict[str, list[_Pronunciation]]) -> None:
        self._words = tuple(sorted(entries))
        self._word_ids = {word: index for index, word in enumerate(self._words)}
        self._entries = tuple(tuple(entries[word]) for word in self._words)
        self._by_part: dict[_Phones, list[int]] = defaultdict(list)
        self._by_full: dict[_Phones, set[int]] = defaultdict(set)
        for index, pronunciations in enumerate(self._entries):
            for part in {pronunciation.part for pronunciation in pronunciations}:
                self._by_part[part].append(index)
            for pronunciation in pronunciations:
                self._by_full[pronunciation.full].add(index)

        # Dense groups use one flag byte per word to combine candidates in bulk.
        self._part_masks: dict[_Phones, int] = {}
        for part, indices in self._by_part.items():
            if len(indices) * 8 >= len(self._words):
                flags = bytearray(len(self._words))
                for index in indices:
                    flags[index] = 1
                self._part_masks[part] = int.from_bytes(flags, "little")

    def known(self, word: str) -> bool:
        return word in self._word_ids

    def verdict(self, a: str, b: str) -> str:
        if a == b:
            return "same_word"
        first_id = self._word_ids.get(a)
        second_id = self._word_ids.get(b)
        if first_id is None or second_id is None:
            return "unknown"
        left = self._entries[first_id]
        if any(second_id in self._by_full[pronunciation.full] for pronunciation in left):
            return "same_word"

        pairs = tuple(product(left, self._entries[second_id]))
        if any(first.part == second.part for first, second in pairs):
            return "perfect"
        if any(
            first.vowels == second.vowels and _one_edit(first.consonants, second.consonants)
            for first, second in pairs
        ):
            return "near"
        return "none"

    def rhymes(self, word: str, limit: int) -> list[str]:
        word_id = self._word_ids.get(word)
        if word_id is None or limit <= 0:
            return []

        pronunciations = self._entries[word_id]
        first, *alternates = pronunciations
        homophones = self._by_full[first.full]
        if alternates:
            homophones = homophones.union(
                *(self._by_full[pronunciation.full] for pronunciation in alternates)
            )

        parts = {pronunciation.part for pronunciation in pronunciations}
        limit = min(limit, len(self._words))
        if parts & self._part_masks.keys():
            return self._dense_rhymes(parts, homophones, limit)

        matches: Iterator[int]
        if len(parts) == 1:
            indices = self._by_part[next(iter(parts))]
            filtered = filterfalse(homophones.__contains__, indices)
            matches = islice(filtered, limit)
        else:
            candidates = set(chain.from_iterable(self._by_part[part] for part in parts))
            candidates.difference_update(homophones)
            matches = iter(sorted(candidates)[:limit])
        return list(map(self._words.__getitem__, matches))

    def _dense_rhymes(self, parts: set[_Phones], homophones: set[int], limit: int) -> list[str]:
        mask = 0
        for part in parts:
            mask |= self._part_masks.get(part, 0)
        flags = bytearray(mask.to_bytes(len(self._words), "little"))
        for part in parts - self._part_masks.keys():
            for index in self._by_part[part]:
                flags[index] = 1
        for index in homophones:
            flags[index] = 0
        return list(islice(compress(self._words, flags), limit))


def load(path: str | PathLike[str]) -> Lexicon:
    entries: dict[str, list[_Pronunciation]] = defaultdict(list)
    with open(path, encoding="utf-8") as dictionary:
        for line in dictionary:
            content = line.partition(" #")[0].strip()
            if not content or content.startswith(";;;"):
                continue
            label, *phones = content.split()
            word = _ALTERNATE_SUFFIX.sub("", label).lower()
            entries[word].append(_pronunciation(phones))
    return Lexicon(entries)
