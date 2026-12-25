"""Finding personal data and secrets. All people, numbers and keys are made up."""

from __future__ import annotations

import importlib.util
import time

import pytest

from nx_engine.contracts.sources import FormField, PassageKind
from nx_engine.fakes.sources import FakeSources, Line
from nx_engine.modules.curation.privacy import checksums
from nx_engine.modules.curation.privacy.detect import Detector, try_pattern
from nx_engine.modules.curation.privacy.languages import languages_of, unsupported
from nx_engine.modules.curation.privacy.rules import (
    CustomPattern,
    ExceptionWord,
    PrivacyAction,
    PrivacyRules,
    RuleError,
    WordList,
)
from nx_engine.modules.curation.privacy.secrets import PROVIDER_KEYS
from nx_engine.modules.curation.privacy.structure import COVERAGE, hints_for
from nx_engine.modules.curation.privacy.types import DataType, Finding

from .privacy_samples import KEY_FORMS, make_key, private_key

DETECTOR = Detector(PrivacyRules())


def values(text: str, detector: Detector = DETECTOR) -> list[tuple[str, str]]:
    return [(str(item.type), text[item.start : item.end]) for item in detector.find(text)]


# ---- Keys and passwords ---------------------------------------------------------------


def test_the_fixture_has_a_key_of_every_form() -> None:
    assert set(KEY_FORMS) == {name for name, _ in PROVIDER_KEYS}


@pytest.mark.parametrize("form", sorted(KEY_FORMS))
@pytest.mark.parametrize("place", ["The key is {}.", 'token = "{}"', "{}", "a|{}|b", "see\n{}\n"])
def test_finds_keys_of_every_common_form(form: str, place: str) -> None:
    for seed in range(5):
        key = make_key(form, seed)
        text = place.format(key)
        found = DETECTOR.find(text)
        # The fixed word in front of a storage key is no secret.
        start = text.index(key) + (len("AccountKey=") if form == "azure_storage" else 0)
        end = text.index(key) + len(key)
        assert any(item.start <= start and item.end >= end for item in found), (form, text)


def test_finds_a_private_key_also_when_its_end_is_missing() -> None:
    block = private_key()
    assert values(f"Key:\n{block}\nThanks") == [("private_key", block)]
    cut = block.rsplit("\n", 1)[0]
    [(type, value)] = values(f"Key:\n{cut}")
    assert type == "private_key"
    assert value == cut


@pytest.mark.parametrize(
    ("text", "password"),
    [
        ("Password: Winter#2025", "Winter#2025"),
        ("password = 'two words, one'", "two words, one"),
        ("The password is hunter2.", "hunter2"),
        ("Das Passwort lautet Sommer!2025, bitte ändern.", "Sommer!2025"),
        ("Mot de passe : Hiver!2025", "Hiver!2025"),
        ("La contraseña es Verano!2025", "Verano!2025"),
        ("DB_PASSWORD=s3cr3t-value", "s3cr3t-value"),
        ("postgres://report:Tr0ub4dor@db/claims", "report:Tr0ub4dor"),
    ],
)
def test_finds_passwords(text: str, password: str) -> None:
    assert ("password", password) in values(text)


@pytest.mark.parametrize(
    "text",
    [
        "A password must have 12 characters.",
        "Password: required",
        "The password is wrong.",
        "Password: ********",
        "The token expires after one hour.",
        "Das Passwort ist abgelaufen.",
        "The secret of good bread is time.",
        "api_key: see the manual",
        "See commit 3f786850e387550fdab836ed7e6dc881de23001b.",
    ],
)
def test_leaves_sentences_about_secrets_alone(text: str) -> None:
    assert values(text) == []


# ---- Contact data and numbers -------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "type", "value"),
    [
        ("Write to mara.example@example.com.", "email", "mara.example@example.com"),
        ("mara [at] example [dot] com", "email", "mara [at] example [dot] com"),
        ("Call +49 (0)30 5550100 now", "phone", "+49 (0)30 5550100"),
        ("Call 217-555-0143 now", "phone", "217-555-0143"),
        ("Tel. 0221 / 471 08-15", "phone", "0221 / 471 08-15"),
        ("DE89370400440532013000", "bank_account", "DE89370400440532013000"),
        ("DE89 3704 0044 0532 0130 01", "bank_account", "DE89 3704 0044 0532 0130 01"),  # typo
        ("Pay 4111-1111-1111-1111 now", "payment_card", "4111-1111-1111-1111"),
        ("SSN 219-09-9999", "id_number", "219-09-9999"),
        ("DNI 12345678Z", "id_number", "12345678Z"),
        ("Born on 3 May 1980 in York", "date_of_birth", "3 May 1980"),
        ("Host 10.2.3.4 is down", "ip_address", "10.2.3.4"),
        ("Host 2001:db8::8a2e:370:7334 is down", "ip_address", "2001:db8::8a2e:370:7334"),
        ("Go to 14 Willow Lane, Leeds LS1 4AP", "address", "14 Willow Lane, Leeds LS1 4AP"),
        ("Hauptstraße 12a, 10115 Berlin", "address", "Hauptstraße 12a, 10115 Berlin"),
    ],
)
def test_finds_contact_data_and_numbers(text: str, type: str, value: str) -> None:
    assert values(text) == [(type, value)]


@pytest.mark.parametrize(
    "text",
    [
        "Order 4111 1111 1111 1112 was sent.",  # wrong check digit
        "Version 4.2.0.17 is out.",
        "On 01.02.2024 we paid 1.000.000 euros.",
        "The meeting is on 3 May 2026.",
        "Part number 300-4410-22",
        "It runs on 127.0.0.1 with the mask 255.255.255.0.",
        "Section 3.2.1 and table 12",
    ],
)
def test_leaves_other_numbers_alone(text: str) -> None:
    assert values(text) == []


def test_check_digits() -> None:
    assert checksums.luhn("4111111111111111")
    assert not checksums.luhn("4111111111111112")
    assert checksums.iban("GB82WEST12345698765432")
    assert not checksums.iban("GB82WEST12345698765433")
    assert checksums.german_tax_id("86095742719")  # an example of the tax office
    assert not checksums.german_tax_id("86095742718")
    assert checksums.french_social_number("185057800608491")
    assert checksums.spanish_id("12345678Z")
    assert checksums.spanish_id("X1234567L")
    assert not checksums.spanish_id("12345678A")
    assert checksums.verhoeff("2363")  # the example of the published method
    assert checksums.aba_routing("021000021")


# ---- Corner case: a value is split across lines or written with spaces ------------------


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("Write to mara@exam-\nple.com today", "mara@exam-\nple.com"),
        ("Write to mara@exam\n   ple.com today", "mara@exam\n   ple.com"),
        ("Write to mara.exam-\nple@example.com today", "mara.exam-\nple@example.com"),
        ("DE89 3704 0044\n0532 0130 00", "DE89 3704 0044\n0532 0130 00"),
        ("4111 1111\n1111 1111", "4111 1111\n1111 1111"),
        ("mara @ example . com", "mara @ example . com"),
        ("mara\u200b.example@exam\u00adple.com", "mara\u200b.example@exam\u00adple.com"),
        ("４１１１ １１１１ １１１１ １１１１", "４１１１ １１１１ １１１１ １１１１"),
    ],
)
def test_finds_values_with_breaks_and_spaces(text: str, value: str) -> None:
    assert [found for _, found in values(text)] == [value]


def test_does_not_join_a_word_to_the_address_on_the_next_line() -> None:
    assert values("Write to\nmara@example.com\nToday") == [("email", "mara@example.com")]


# ---- Names ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("Ask Mara Beispiel about it.", ["Mara Beispiel"]),
        ("Frau Dr. Anke Müller-Lüdenscheidt kommt.", ["Frau Dr. Anke Müller-Lüdenscheidt"]),
        ("Thanks to Mr Osei-Bonsu, it works.", ["Mr Osei-Bonsu"]),
        ("Hello Mei-Ling Chou!", ["Mei-Ling Chou"]),
        ("Signed by: Zuzanna Novákova", ["Zuzanna Novákova"]),
        ("Will Smith wrote it.", ["Will Smith"]),
        (
            "Mara Beispiel left. Beispiel came back, and so did Mara.",
            ["Mara Beispiel", "Beispiel", "Mara"],
        ),
    ],
)
def test_finds_names(text: str, names: list[str]) -> None:
    assert values(text) == [("person", name) for name in names]


@pytest.mark.parametrize(
    "text",
    [
        "The Grace Period is 30 days.",
        "Will the company pay? Mark the invoice in May.",
        "Contact: Claims Team",
        "Virginia Beach and Paris are far apart.",
        "Bill Payment follows the Grant Agreement.",
        "Dear customer, dear colleagues,",
    ],
)
def test_leaves_ordinary_words_alone(text: str) -> None:
    assert values(text) == []


def test_a_name_in_an_email_address_reveals_the_same_name_in_the_text() -> None:
    text = "Qwentha Zorblat (qwentha.zorblat@example.com) agreed."
    assert ("person", "Qwentha Zorblat") in values(text)


# ---- Customer rules -------------------------------------------------------------------


needs_re2 = pytest.mark.skipif(
    importlib.util.find_spec("re2") is None, reason="google-re2 is not in the lockfile yet"
)


@needs_re2
def test_customer_patterns_and_word_lists() -> None:
    rules = PrivacyRules(
        patterns=(CustomPattern("customer number", r"KD-[0-9]{6}"),),
        word_lists=(
            WordList("staff", ("Rasheeda", "Colm  Byrne"), type="person"),
            WordList("projects", ("Blue Heron",)),
        ),
    )
    text = "rasheeda and Colm\nByrne moved KD-123456 to Blue Heron. Colman did not."
    assert values(text, Detector(rules)) == [
        ("person", "rasheeda"),
        ("person", "Colm\nByrne"),
        ("custom:customer number", "KD-123456"),
        ("custom:projects", "Blue Heron"),
    ]


@needs_re2
@pytest.mark.parametrize("pattern", ["", "(", "a*", "(?=x)y", "x" * 2000, r"(\d)\1"])
def test_refuses_a_pattern_that_cannot_work_and_says_why(pattern: str) -> None:
    with pytest.raises(RuleError) as error:
        PrivacyRules(patterns=(CustomPattern("mine", pattern),))
    assert "mine" in error.value.detail
    assert error.value.next_step


@needs_re2
def test_a_bad_customer_pattern_cannot_stop_the_app() -> None:
    detector = Detector(PrivacyRules(patterns=(CustomPattern("slow", r"(x+x+)+y"),)))
    started = time.perf_counter()
    detector.find("x" * 50_000)
    assert time.perf_counter() - started < 5


@pytest.mark.parametrize(
    "piece",
    ["a", "a.", "a@", "1 ", "1.", "Ab ", "Aa-", "a\n", "ey", "key: ", "Mr ", "4111 ", "GB82 ",
     "1 rue de la ", "employee no ", "ab://", "Smith, ", "-----BEGIN PRIVATE KEY-----"],
)  # fmt: skip
def test_no_text_makes_the_built_in_rules_slow(piece: str) -> None:
    text = piece * (30_000 // len(piece))
    started = time.perf_counter()
    DETECTOR.find(text)
    assert time.perf_counter() - started < 5


@needs_re2
def test_the_user_sees_what_a_pattern_finds_before_saving_it() -> None:
    assert try_pattern(CustomPattern("n", "[0-9]+"), "a 12 b 3") == ((2, 4), (7, 8))


# ---- Corner case: a name is also a normal word or a product ------------------------------


def test_exceptions() -> None:
    text = "The Allen Baxter pump is new. Write to info@example.com."
    assert values(text) == [("person", "Allen Baxter"), ("email", "info@example.com")]
    rules = PrivacyRules(
        exceptions=(
            ExceptionWord("allen baxter", DataType.PERSON),
            ExceptionWord("INFO@example.com"),
        )
    )
    assert values(text, Detector(rules)) == []
    assert values("Mr Allen Baxter agreed.", Detector(rules)) == [("person", "Mr Allen Baxter")]


def test_an_exception_can_be_for_one_type_only() -> None:
    rules = PrivacyRules(exceptions=(ExceptionWord("info@example.com", DataType.PERSON),))
    assert values("info@example.com", Detector(rules)) == [("email", "info@example.com")]


# ---- Corner case: tables, form fields, file names ----------------------------------------


def test_table_headers_and_field_names_help() -> None:
    sources = FakeSources(samples=False)
    rows = [["Employee", "Ext.", "Product"], ["qwentha zorblat".title(), "4417", "Brass tap"]]
    document = sources.add(
        "SAMPLE list.docx",
        [
            Line("", PassageKind.TABLE, rows=rows),
            Line("Phone: 4418", PassageKind.FORM_FIELD, field=FormField("Phone", "4418")),
            Line("Applicant: Xq Zz", PassageKind.FORM_FIELD, field=FormField("Applicant", "Xq Zz")),
        ],
    )
    text = sources.get_text(document.id)
    found = DETECTOR.find(text.text, hints_for(text))
    assert [(str(f.type), text.text[f.start : f.end]) for f in found] == [
        ("person", "Qwentha Zorblat"),
        ("phone", "4417"),
        ("phone", "4418"),
        ("person", "Xq Zz"),
    ]


def test_file_names() -> None:
    assert values("Contract Mara Beispiel 2026.pdf") == [("person", "Mara Beispiel")]


def test_says_where_it_does_not_look() -> None:
    assert any(not place.covered for place in COVERAGE)
    assert all(place.note for place in COVERAGE)


# ---- Corner case: the language is not supported ------------------------------------------


@pytest.mark.parametrize(
    ("text", "declared", "expected"),
    [
        ("The claim is paid to the customer by the bank.", (), ("en",)),
        ("Der Schaden ist nicht von der Versicherung gedeckt.", (), ("de",)),
        ("Il contratto è firmato da una società con sede nella città.", (), ("it",)),
        ("出張は事前に承認を受けてください。", (), ("ja",)),
        ("هذا نص تجريبي.", ("ar",), ("ar",)),
        ("The claim is paid. 出張は事前に承認を受けてください。", ("en",), ("en", "ja")),
        ("Bitte buchen Sie den Zug sieben Tage vorher.", (), ("de",)),
        ("Gracias por su carta. Le enviaremos una bomba nueva la próxima semana.", (), ("es",)),
        ("Tak for dit brev. Vi sender en ny pumpe, og du kan ringe til os.", (), ("da",)),
        ("4711 0815", (), ("und",)),
        ("Hello", ("en-GB",), ("en",)),
    ],
)
def test_knows_which_language_it_reads(
    text: str, declared: tuple[str, ...], expected: tuple[str, ...]
) -> None:
    assert languages_of(text, declared) == expected


def test_names_the_languages_without_support() -> None:
    assert unsupported(("en", "ja", "und")) == ("ja", "und")


# ---- Rules ----------------------------------------------------------------------------


@needs_re2
def test_rules_survive_storage_and_have_a_version() -> None:
    rules = PrivacyRules(
        actions={"person": PrivacyAction.STAND_IN, "custom:kd": PrivacyAction.HOLD},
        patterns=(CustomPattern("kd", "KD-[0-9]+", ignore_case=True),),
        word_lists=(WordList("staff", ("Mara",), "person"),),
        exceptions=(ExceptionWord("Allen", "person"), ExceptionWord("Baxter")),
    )
    again = PrivacyRules.from_dict(rules.as_dict())
    assert again == rules
    assert again.version == rules.version
    assert rules.version != PrivacyRules().version
    assert rules.action("custom:kd") is PrivacyAction.HOLD
    assert rules.action("email") is PrivacyAction.LABEL


def test_refuses_an_action_for_an_unknown_type() -> None:
    with pytest.raises(RuleError):
        PrivacyRules(actions={"custom:gone": PrivacyAction.KEEP})


def test_a_find_never_holds_the_value() -> None:
    assert set(Finding.__slots__) == {"start", "end", "type", "rule"}
