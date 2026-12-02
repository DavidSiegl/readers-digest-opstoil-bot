import re
import time

import pytest

from readers_digest.mask import PATTERN_KIND, PATTERNS, Masker

ALL = [("email", PATTERNS["email"]), ("phone", PATTERNS["phone"])]


def found(kind: str, text: str) -> list[str]:
    return [m[0] for m in PATTERNS[kind].finditer(text)]


@pytest.mark.parametrize("text", [
    "+49 30 1234567", "+49 (0)30 123 456 78", "+1 (555) 123-4567", "+43 1 5321234", "+44 20 7946 0958",
    "030 1234567", "(0221) 12 34 56", "0171/1234567", "089 123456-99", "555-123-4567", "(555) 123-4567",
    "+49 (0)30 / 1234567", "0171 / 1234567", "+49 (0) 30 / 123 45 67", "+49 89 123456-0", "+4930123456789",
])
def test_phone_numbers_are_found_whole(text):
    assert found("phone", f"Call {text}, thanks.") == [text]


@pytest.mark.parametrize("text", [
    "2026-11-27", "02/12/2026", "30.11.2026 08:30", "2026-11-27T08:01", "OPS-1301", "#48213", "1234567",
    "ticket 0004711", "10.0.0.1", "v0.2.0", "UTC+01:00", "+1 555", "100-200-300", "02 / 12 / 2026",
    "0301234567890123456",
])
def test_dates_ids_and_versions_are_not_phone_numbers(text):
    assert found("phone", text) == []


@pytest.mark.parametrize("text", ["Order 030 12, 34567", "+1 555 12", "(555) 12"])
def test_fewer_than_7_digits_are_not_a_phone_number(text):
    assert found("phone", text) == []


@pytest.mark.parametrize("text", [
    " +1" + "2" * 4000 + "a", " 0301" + "2" * 4000 + "a", " +1" + " 22" * 16000 + "a", " 0301" * 16000 + "a",
    " 0301 /" * 8000 + " a", ("0" * 40 + " ") * 400,
])
def test_a_long_run_of_digits_is_searched_in_linear_time(text):
    # Exponential backtracking took seconds at 20 digits, and a quadratic
    # retry 17 s on the " 0301" run. Linear takes about 0.4 s on the slowest
    # of these, but 3 s under the gate's coverage tracing and parallel reruns.
    start = time.monotonic()
    list(PATTERNS["phone"].finditer(text))
    assert time.monotonic() - start < 10


@pytest.mark.parametrize("text, numbers", [
    ("+49 30 1234567 2026-12-02", ["+49 30 1234567 2026"]),
    ("+1 555 123 4567 2026 12 02", ["+1 555 123 4567 2026"]),
    ("Tel. +49 171 12345 67", ["+49 171 12345 67"]),
    ("0221 12345 67", ["0221 12345 67"]),
    ("Fax 030 555.123.4567", ["030 555.123.4567"]),
    ("Tel 030 123 45 67 / 030 123 45 68", ["030 123 45 67", "030 123 45 68"]),
    ("Tel: 0171 2345 678 0171 2345 679", ["0171 2345 678", "0171 2345 679"]),
    ("+44 20 7946 0958 2026 11 30", ["+44 20 7946", "0958 2026 11 30"]),
    ("Tel 020 7946 0958 / 020 7946 0959", ["020 7946 0958", "020 7946 0959"]),
    ("Tel: 030 1234567Fax: 030 7654321", ["030 1234567", "030 7654321"]),
    ("+49 30 1234 5678Fax", ["+49 30 1234 5678"]),
    ("Call (030 1234567) now", ["(030 1234567)"]),
    ("Tel+49 30 1234567", ["+49 30 1234567"]),
    ("Tel: 030 1234567Fax030 7654321", ["030 1234567", "030 7654321"]),
    ("0228 12 0171 2345678", ["0228 12", "0171 2345678"]),
    ("030 123 0171 2345678 99", ["030 123", "0171 2345678 99"]),
    ("Tel 030 123 045 67 2026 12 02", ["030 123", "045 67 2026 12 02"]),
    ("030 0123 4567 2026 12 02", ["030", "0123 4567 2026 12"]),
    ("(0228) 12 0171 2345678", ["(0228) 12", "0171 2345678"]),
    ("0221 12 0345 / 123456789", ["0221 12", "0345 / 123456789"]),
    ("030 12 0171 12345678901234", ["030 12 0171"]),
])
def test_no_part_of_a_number_is_left_out_even_if_digits_beside_it_go_too(text, numbers):
    assert found("phone", text) == numbers


@pytest.mark.parametrize("text", [
    "555 030 0171 2345678 0171 0171",
    "030 030 0345 1234567 0171 0800",
    "030 030 0800 2345678 0171 0800 12",
    "555 030 0800 123 1234 0800 030 555",
    "0221 123 0171 1234 030",
    "Tel 030 12 0171 2345678 0171 0171",
    "+49 30 0171 12345678",
])
def test_no_digit_of_a_number_whose_start_another_swallowed_is_left_out(text):
    masked = Masker([("phone", PATTERNS["phone"])]).mask(text)
    assert not re.search(r"\d", re.sub(r"⟦phone \d+⟧", "", masked)), masked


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


def test_an_email_address_holding_a_phone_number_is_masked_whole():
    m = Masker(list(PATTERNS.items()))
    assert m.mask("j.doe.0301234567@x.com or +4930123456789@sip.example.com") == "⟦email 1⟧ or ⟦email 2⟧"


def test_a_pattern_that_matches_empty_masks_nothing():
    assert Masker([(PATTERN_KIND, re.compile(r"\b|x*"))]).mask("hi there") == "hi there"


def test_without_masks_no_value_is_masked_and_only_brackets_change():
    assert Masker([]).mask("a@x.com 030 1234567 ⟦b⟧") == "a@x.com 030 1234567 [b]"
