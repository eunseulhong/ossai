"""Look for formatting and blank-looking characters in the original text."""

import re
import unicodedata


# Unicode 17.0 DerivedCoreProperties.txt, Default_Ignorable_Code_Point.
# Braille Pattern Blank is also included because it renders as an empty cell.
INVISIBLE = re.compile(
    r"[\u00ad\u034f\u061c\u115f-\u1160\u17b4-\u17b5\u180b-\u180f"
    r"\u200b-\u200f\u202a-\u202e\u2060-\u206f\u2800\u3164"
    r"\ufe00-\ufe0f\ufeff\uffa0\ufff0-\ufff8"
    r"\U0001bca0-\U0001bca3\U0001d173-\U0001d17a\U000e0000-\U000e0fff]"
)
DIRECTION_CONTROLS = frozenset("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")
DIRECTION_MARKS = frozenset("\u061c\u200e\u200f")
JOINERS = frozenset("\u200c\u200d")


def has_rtl_text(line):
    return any(
        unicodedata.category(character).startswith("L") and unicodedata.bidirectional(character) in {"R", "AL"}
        for character in line
    )


def joins_writing(line, index):
    if index == 0 or index + 1 == len(line):
        return False
    left, right = index - 1, index + 1
    # Ignore transparent combining marks when looking up the neighboring letters.
    # A virama immediately before a joiner is used in Indic conjuncts.
    if unicodedata.combining(line[left]) == 9 and unicodedata.category(line[right]).startswith("L"):
        return True
    while left >= 0 and unicodedata.category(line[left]).startswith("M"):
        left -= 1
    while right < len(line) and unicodedata.category(line[right]).startswith("M"):
        right += 1
    if left < 0 or right == len(line):
        return False
    return all(
        unicodedata.category(letter).startswith("L") and unicodedata.bidirectional(letter) == "AL"
        for letter in (line[left], line[right])
    )


def joins_emoji(line, index):
    left = index - 1
    while left >= 0 and (line[left] == "\ufe0f" or 0x1F3FB <= ord(line[left]) <= 0x1F3FF):
        left -= 1
    return (
        left >= 0 and index + 1 < len(line)
        and unicodedata.category(line[left]) == "So"
        and unicodedata.category(line[index + 1]) == "So"
    )


def invisible_reason(line, index, rtl_text):
    character = line[index]
    if character in DIRECTION_CONTROLS:
        return "direction_control"
    if character == "\t":
        return None
    if not INVISIBLE.fullmatch(character) and unicodedata.category(character) not in {"Cc", "Cs"}:
        return None
    if character in DIRECTION_MARKS and rtl_text:
        return None
    if character in JOINERS and (joins_writing(line, index) or (character == "\u200d" and joins_emoji(line, index))):
        return None
    if character in {"\ufe0e", "\ufe0f"} and index > 0:
        previous = line[index - 1]
        if unicodedata.category(previous) == "So" or previous in "©®™":
            return None
        if previous in "#*0123456789" and line[index + 1:index + 2] == "\u20e3":
            return None
    if character == "\u2800" and any(0x2801 <= ord(c) <= 0x28FF for c in line[max(0, index - 1):index + 2]):
        return None
    codepoint = ord(character)
    if index > 0 and (0xFE00 <= codepoint <= 0xFE0F or 0xE0100 <= codepoint <= 0xE01EF):
        if unicodedata.name(line[index - 1], "").startswith("CJK UNIFIED IDEOGRAPH"):
            return None
    return "invisible_character"
