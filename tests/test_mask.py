import re

import pytest

from readers_digest.mask import PATTERN_KIND, PATTERNS, Masker

ALL = [("email", PATTERNS["email"]), ("phone", PATTERNS["phone"])]


def found(kind: str, text: str) -> list[str]:
    return [m[0] for m in PATTERNS[kind].finditer(text)]


@pytest.mark.parametrize("text", [
    "+49 30 1234567", "+49 (0)30 123 456 78", "+1 (555) 123-4567", "+43 1 5321234", "+44 20 7946 0958",
    "030 1234567", "(0221) 12 34 56", "0171/1234567", "089 123456-99", "555-123-4567", "(555) 123-4567",
])
def test_phone_numbers_are_found_whole(text):
    assert found("phone", f"Call {text}, thanks.") == [text]


@pytest.mark.parametrize("text", [
    "2026-11-27", "02/12/2026", "30.11.2026 08:30", "2026-11-27T08:01", "OPS-1301", "#48213", "1234567",
    "ticket 0004711", "10.0.0.1", "v0.2.0", "UTC+01:00", "+1 555", "100-200-300",
])
def test_dates_ids_and_versions_are_not_phone_numbers(text):
    assert found("phone", text) == []


def test_email_addresses_are_found_without_their_brackets():
    assert found("email", "Sam <sam.ex+ops@mail.example.co.uk> and @team") == ["sam.ex+ops@mail.example.co.uk"]


def test_a_value_keeps_its_placeholder_across_texts_and_numbers_count_per_kind():
    m = Masker(ALL)
    assert m.mask("From: a@x.com\nCall 030 1234567 or b@x.com") == "From: ⟦email 1⟧\nCall ⟦phone 1⟧ or ⟦email 2⟧"
    assert m.mask("Reply to b@x.com") == "Reply to ⟦email 2⟧"


def test_restore_puts_back_what_mask_took_and_leaves_other_placeholders():
    m = Masker(ALL)
    m.mask("a@x.com, 030 1234567")
    assert m.restore("Write ⟦email 1⟧ or call ⟦phone 1⟧; ⟦email 9⟧ ⟦phone⟧") == \
        "Write a@x.com or call 030 1234567; ⟦email 9⟧ ⟦phone⟧"


def test_brackets_in_the_text_cannot_pass_for_a_placeholder():
    m = Masker(ALL)
    assert m.mask("a@x.com ⟦email 1⟧") == "⟦email 1⟧ [email 1]"


def test_a_later_pattern_never_reaches_into_a_placeholder():
    m = Masker([("email", PATTERNS["email"]), (PATTERN_KIND, re.compile(r"email \d|\d"))])
    assert m.mask("a@x.com 7") == "⟦email 1⟧ ⟦private 1⟧"


def test_without_masks_the_text_goes_as_it_is():
    assert Masker([]).mask("a@x.com 030 1234567") == "a@x.com 030 1234567"
