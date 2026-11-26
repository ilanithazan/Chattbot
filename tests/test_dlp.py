"""All identifiers here are synthetic."""
from __future__ import annotations

import pytest

from app.dlp import patterns
from app.dlp.israeli_id import is_valid_israeli_id, with_check_digit
from app.dlp.known import ClientRecord, KnownIdentifiers, digit_variants_of_id, digit_variants_of_phone
from app.dlp.question import QuestionStatus, check_question
from app.dlp.scanner import DlpBlocked, DlpScanner
from app.dlp.stream import StreamGuard

VALID_ID = with_check_digit("31007919")  # synthetic
VALID_ID_LEADING_ZERO = with_check_digit("01234567")


def invalid(id_number: str) -> str:
    return id_number[:-1] + str((int(id_number[-1]) + 1) % 10)


# --- check digit -----------------------------------------------------------

def test_check_digit_known_vectors():
    assert is_valid_israeli_id("123456782")
    assert not is_valid_israeli_id("123456789")
    assert is_valid_israeli_id("000000018") and is_valid_israeli_id("18")
    assert not is_valid_israeli_id("000000000")
    assert not is_valid_israeli_id("12345678x") and not is_valid_israeli_id("1234567890")
    assert is_valid_israeli_id(VALID_ID) and not is_valid_israeli_id(invalid(VALID_ID))


# --- ID numbers ------------------------------------------------------------

@pytest.mark.parametrize(
    "text",
    [
        f"מה היתרה של {VALID_ID}?",
        f"ת.ז. {VALID_ID[:8]}-{VALID_ID[8]}",
        f"{VALID_ID[:3]} {VALID_ID[3:6]} {VALID_ID[6:]}",
        f"{VALID_ID[:3]}-{VALID_ID[3:6]}-{VALID_ID[6:]}",
        f"הלקוח{VALID_ID}ביקש",  # glued to letters, no word boundary
        f"abc{VALID_ID}xyz",
        f"ref#{VALID_ID}.",
        f"מספר {VALID_ID_LEADING_ZERO.lstrip('0')} בלי אפס מוביל",
        f"ID: {VALID_ID_LEADING_ZERO}",
        "".join("٠١٢٣٤٥٦٧٨٩"[int(d)] for d in VALID_ID),  # non-ASCII digits
        f"{VALID_ID[:5]}‏{VALID_ID[5:]}",  # invisible RTL mark inside
    ],
)
def test_id_number_is_found_wherever_it_hides(text):
    assert patterns.find_israeli_ids(text)


@pytest.mark.parametrize(
    "text",
    [
        f"מספר {invalid(VALID_ID)} אינו תקין",
        "יתרה 412345.67 ₪, הפקדה 2150 ₪, דמי ניהול 0.22%",
        "בשנים 2012-2018 הופקדו 1200 ₪ בחודש",
        "הצטרפות 3/2012, גיל 45",
        "1,234,567 ₪",
        "",
    ],
)
def test_ordinary_numbers_are_not_id_numbers(text):
    assert patterns.find_israeli_ids(text) == []


# --- phones and e-mail -----------------------------------------------------

@pytest.mark.parametrize(
    "text",
    [
        "052-5550001", "0525550001", "052 555 0001", "052-555-0001", "+972-52-5550001",
        "+972525550001", "972525550001", "+972 052 5550001", "03-5550001", "035550001",
        "077-5550001", "טלפון:0545550001.", "חייגו ל0525550001",
    ],
)
def test_phone_formats(text):
    assert patterns.find_phones(text)


@pytest.mark.parametrize("text", ["2150 ₪", "0.22%", "05-2012", "5550001", "0525550001234"])
def test_not_phones(text):
    assert patterns.find_phones(text) == []


def test_email():
    assert patterns.find_emails("שלחו ל synthetic1@example.test בבקשה")
    assert patterns.find_emails("a.b+c@sub.example.co.il")
    assert patterns.find_emails("דמי ניהול @ 0.22%") == []


@pytest.mark.parametrize(
    "text", ["נולדה ב-1971-02-02", "02/02/1971", "2.2.71", "תאריך לידה: 02.02.1971.", "1971/2/2"]
)
def test_full_dates_are_found(text):
    assert patterns.find_full_dates(text)


@pytest.mark.parametrize(
    "text",
    ["הצטרפות 3/2012", "03-2012", "דמי ניהול 0.22-0.65%", "בשנים 2012-2018", "1.49% ו-0.22%",
     "412345.67", "גרסה 45.13.2020", "2012-2018-2020"],
)
def test_month_year_and_ordinary_numbers_are_not_full_dates(text):
    assert patterns.find_full_dates(text) == []


# --- known identifiers -----------------------------------------------------

CLIENTS = [
    ClientRecord("client_aaaaaaaaaaaa", "דנה", "סינתטי"),
    ClientRecord("client_bbbbbbbbbbbb", "דנה", "בדיוני"),
    ClientRecord("client_cccccccccccc", "אוריאל", "בן פיקציה"),
    ClientRecord("client_dddddddddddd", "אור", "מדומה"),
    ClientRecord("client_eeeeeeeeeeee", "הראל", "דמיוני"),
    ClientRecord("client_ffffffffffff", "Dana", "Madeup"),
]
KNOWN = KnownIdentifiers(
    CLIENTS,
    digit_values=digit_variants_of_id(VALID_ID_LEADING_ZERO)
    | digit_variants_of_phone("052-5550001")
    | {"7700000111"},
    literals={"synthetic1@example.test", "AB-7700/11"},
)


def name_tokens(text: str) -> list[set[str]]:
    return [set(h.client_tokens) for h in KNOWN.find_names(text)]


def test_full_name_either_order_with_prefix_and_niqqud():
    assert name_tokens("מה היתרה של דנה סינתטי?") == [{"client_aaaaaaaaaaaa"}]
    assert name_tokens("סינתטי דנה") == [{"client_aaaaaaaaaaaa"}]
    assert name_tokens("תן לי את הנתונים לדנה סינתטי") == [{"client_aaaaaaaaaaaa"}]
    assert name_tokens("ולאוריאל בן-פיקציה") == [{"client_cccccccccccc"}]
    assert name_tokens("דָּנָה סינתטי") == [{"client_aaaaaaaaaaaa"}]
    assert name_tokens("what about DANA madeup") == [{"client_ffffffffffff"}]


def test_single_name_matches_every_client_who_has_it():
    assert name_tokens("מה עם דנה") == [{"client_aaaaaaaaaaaa", "client_bbbbbbbbbbbb"}]
    assert name_tokens("משפחת בדיוני") == [{"client_bbbbbbbbbbbb"}]
    assert name_tokens("של בן פיקציה") == [{"client_cccccccccccc"}]


def test_names_inside_other_words_or_tokens_do_not_match():
    assert name_tokens("הדנהיים") == []
    assert name_tokens("client_dada00000000 policy_3") == []
    assert name_tokens("מה דמי הניהול בכל המוצרים?") == []


def test_everyday_words_and_company_names_alone_are_not_names_but_full_names_are():
    assert name_tokens("לאור הנתונים, דמי הניהול גבוהים") == []
    assert name_tokens("כמה יש לו בהראל?") == []
    assert name_tokens("אור מדומה") == [{"client_dddddddddddd"}]
    assert name_tokens("הראל דמיוני") == [{"client_eeeeeeeeeeee"}]


def test_known_values_found_even_when_no_pattern_would_catch_them():
    assert KNOWN.find_values(f"מספר {VALID_ID_LEADING_ZERO.lstrip('0')}")
    assert KNOWN.find_values("525550001")  # phone without the leading zero
    assert KNOWN.find_values("פוליסה 7700000111")
    assert KNOWN.find_values("פוליסה 7700-0001-11")
    assert KNOWN.find_values("פוליסה ab-7700/11")
    assert KNOWN.find_values("SYNTHETIC1@EXAMPLE.TEST")
    assert KNOWN.find_values("יתרה 412345.67") == []


def test_scanner_reports_kinds_and_never_values():
    scanner = DlpScanner(KNOWN)
    text = f"דנה סינתטי {VALID_ID} 052-5550001 synthetic1@example.test"
    kinds = {f.kind for f in scanner.scan(text)}
    assert kinds == {"client_name", "israeli_id", "phone", "email", "known_value"}
    assert {f.kind for f in scanner.scan("נולדה ב-1971-02-02")} == {"full_date"}
    with pytest.raises(DlpBlocked) as exc:
        scanner.assert_clean(text, "outgoing")
    for secret in ("דנה", "סינתטי", VALID_ID, "5550001", "example.test"):
        assert secret not in str(exc.value) and secret not in repr(exc.value.reasons)
    assert not hasattr(scanner.scan(text)[0], "value")
    scanner.assert_clean("מה דמי הניהול ב-policy_1? 0.22% מתוך 412,345 ₪", "outgoing")


# --- the agent's question --------------------------------------------------

A, B = "client_aaaaaaaaaaaa", "client_bbbbbbbbbbbb"


@pytest.mark.parametrize(
    "question, reason",
    [
        (f"מה היתרה של {VALID_ID}?", "israeli_id"),
        (f"הלקוח{VALID_ID[:4]} {VALID_ID[4:]}מבקש", "israeli_id"),
        ("תתקשר ל-052-5550001", "phone"),
        ("המייל שלו x@example.test", "email"),
        ("מה קורה בפוליסה 7700000111", "known_value"),
        ("היא נולדה ב-02/02/1971, מתי הפרישה?", "full_date"),
        ("מה היתרה של דנה?", "ambiguous_client_name"),
        ("מה היתרה של דנה בדיוני?", "name_of_unselected_client"),
    ],
)
def test_question_with_identifier_is_blocked(question, reason):
    check = check_question(question, KNOWN, {A})
    assert check.status is QuestionStatus.BLOCKED
    assert check.reason == reason and check.text is None


def test_selected_clients_name_is_replaced_by_the_token():
    check = check_question("מה דמי הניהול של דנה סינתטי, וגם לדנה סינתטי?", KNOWN, {A})
    assert check.status is QuestionStatus.OK
    assert check.text == f"מה דמי הניהול של {A}, וגם ל{A}?"
    assert "דנה" not in check.text and "סינתטי" not in check.text


def test_all_clients_mode_replaces_any_uniquely_named_visible_client():
    check = check_question("השווה בין דנה סינתטי לבין בדיוני", KNOWN, {A, B})
    assert check.status is QuestionStatus.OK
    assert check.text == f"השווה בין {A} לבין {B}"


def test_common_first_name_that_is_not_a_client_needs_confirmation():
    q = "האם להעביר את הכספים לבן שלה יונתן?"
    check = check_question(q, KNOWN, {A})
    assert check.status is QuestionStatus.NEEDS_CONFIRMATION and check.text is None
    assert check.reason == "possible_first_name"
    confirmed = check_question(q, KNOWN, {A}, name_warning_confirmed=True)
    assert confirmed.status is QuestionStatus.OK and confirmed.text == q
    assert check_question("מה לגבי החיסכון לדניאל?", KNOWN, {A}).status is QuestionStatus.NEEDS_CONFIRMATION


@pytest.mark.parametrize(
    "question",
    [
        "מה דמי הניהול בכל המוצרים?",
        "לאור הנתונים, האם דמי הניהול גבוהים?",
        "כמה כסף יש בקרן הפנסיה במנורה מבטחים ובהראל?",
        "מה היתרה הכוללת ומה ההפקדה החודשית?",
        "מי מעל 500000 ₪ ומה הכיסוי למקרה מוות?",
    ],
)
def test_ordinary_questions_pass_untouched(question):
    check = check_question(question, KNOWN, {A})
    assert check.status is QuestionStatus.OK and check.text == question


def test_confirming_the_name_warning_never_unblocks_an_identifier():
    check = check_question(f"יונתן {VALID_ID}", KNOWN, {A}, name_warning_confirmed=True)
    assert check.status is QuestionStatus.BLOCKED


# --- streaming -------------------------------------------------------------

def run_stream(chunks, holdback=96):
    guard = StreamGuard(DlpScanner(KNOWN), holdback=holdback)
    released = []
    try:
        for chunk in chunks:
            released.append(guard.feed(chunk))
        released.append(guard.finish())
    except DlpBlocked as exc:
        return "".join(released), exc
    return "".join(released), None


def test_clean_stream_comes_out_complete_and_in_order():
    text = "דמי הניהול ב-policy_1 הם 0.22% מהצבירה ו-1.49% מההפקדה. " * 12
    for size in (1, 7, 50, 1000):
        chunks = [text[i : i + size] for i in range(0, len(text), size)]
        out, blocked = run_stream(chunks)
        assert blocked is None and out == text


@pytest.mark.parametrize("secret", [VALID_ID, "052-5550001", "דנה סינתטי", "synthetic1@example.test"])
@pytest.mark.parametrize("split_at", [1, 3, 5])
def test_identifier_split_across_chunks_is_caught_before_any_of_it_is_released(secret, split_at):
    padding = "מילים רגילות לגמרי בתשובה. " * 10
    chunks = [padding + secret[:split_at], secret[split_at:] + " " + padding]
    out, blocked = run_stream(chunks)
    assert blocked is not None and blocked.stage == "response"
    assert secret[:split_at] not in out.replace(padding, "")
    assert secret not in out


def test_identifier_one_character_per_chunk():
    text = "התשובה היא " + VALID_ID + " וזהו. " + "עוד טקסט " * 30
    out, blocked = run_stream(list(text))
    assert blocked is not None
    assert not any(ch.isdigit() for ch in out)


def test_stream_releases_whole_words_only():
    guard = StreamGuard(DlpScanner(), holdback=10)
    out = guard.feed("alpha beta gamma delta epsi")
    assert out and out.endswith(" ") and (out + guard.finish()) == "alpha beta gamma delta epsi"
