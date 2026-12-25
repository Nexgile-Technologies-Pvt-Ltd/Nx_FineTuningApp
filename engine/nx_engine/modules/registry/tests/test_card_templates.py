"""REG-10: the customer has a template of their own, and the fields can be matched to it."""

from __future__ import annotations

import csv
import re
import zipfile
from io import BytesIO, StringIO
from xml.etree import ElementTree

import pytest

from nx_engine.modules.registry.card_pages import fields_for, model_page
from nx_engine.modules.registry.card_templates import (
    MAX_TEMPLATE,
    CardTemplate,
    TemplateFormat,
    TemplateNotFoundError,
    TemplateNotUsableError,
    fill,
    fill_list,
    find_places,
    guess,
)
from nx_engine.modules.registry.cards import CardKind, CardTexts

from .support import World

MODEL = CardKind.MODEL
W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
# Word splits a place where the spelling check or a new format begins.
DOCUMENT = (
    f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document {W} '
    'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" mc:Ignorable="w14">'
    "<w:body><w:p><w:pPr/><w:r><w:t>Zweck: {</w:t></w:r><w:proofErr/><w:r><w:rPr><w:b/></w:rPr>"
    '<w:t>{ Zwe</w:t></w:r><w:r><w:t xml:space="preserve">ck }} &amp; mehr </w:t></w:r></w:p>'
    "<w:p><w:r><w:t>{{ Owner }}</w:t><w:tab/><w:t>{{Kostenstelle}}</w:t></w:r></w:p>"
    "<w:p><w:r><w:t>{{ not a</w:t></w:r></w:p><w:p><w:r><w:t>place }}</w:t></w:r></w:p>"
    "<w:p><w:r><w:t> untouched\u00a0</w:t></w:r></w:p></w:body></w:document>"
)


def word(document: str = DOCUMENT, **more: str) -> bytes:
    target = BytesIO()
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", document)
        archive.writestr("word/media/logo.png", b"\x89PNG not a text")
        for name, content in more.items():
            archive.writestr(f"word/{name}.xml", content)
    return target.getvalue()


def part(data: bytes, name: str = "word/document.xml") -> str:
    with zipfile.ZipFile(BytesIO(data)) as archive:
        assert archive.testzip() is None
        return archive.read(name).decode()


def add(world: World, file_name: str, data: bytes, kind: CardKind = MODEL) -> CardTemplate:
    return world.service.card_templates.add(kind, "", file_name, data, fields_for(kind))


# Word


def test_places_in_a_word_document_are_found_also_when_word_split_them() -> None:
    header = f"<w:hdr {W}><w:p><w:r><w:t>{{{{ Version }}}}</w:t></w:r></w:p></w:hdr>"
    found = find_places(MODEL, "Unsere Vorlage.DOCX", word(header1=header))
    assert found == (TemplateFormat.WORD, ["Zweck", "Owner", "Kostenstelle", "Version"])


def test_a_word_document_is_filled_and_nothing_else_changes() -> None:
    data = word()
    values = {"purpose": "Sorts <claims> & more\nSecond line\x00", "owner": "Dana"}
    matches = {"Zweck": "purpose", "Owner": "owner", "Kostenstelle": None}
    filled = fill(TemplateFormat.WORD, data, matches, values)
    text = part(filled)
    assert "Sorts &lt;claims&gt; &amp; more</w:t><w:br/>" in text
    assert "Second line" in text and "\x00" not in text
    assert "&amp; mehr " in text
    assert "{{Kostenstelle}}" in text, "a place without a field waits for a person"
    assert "<w:t>{{ not a</w:t>" in text and "<w:t> untouched\u00a0</w:t>" in text
    assert "<w:rPr><w:b/></w:rPr>" in text and 'mc:Ignorable="w14"' in text
    assert re.sub(r"<[^>]+>", "", text).startswith("Zweck: Sorts")
    with zipfile.ZipFile(BytesIO(filled)) as archive:
        assert archive.read("word/media/logo.png") == b"\x89PNG not a text"
        assert archive.namelist()[0] == "[Content_Types].xml"
    ElementTree.fromstring(text)


# Text, Markdown and web pages


@pytest.mark.parametrize("name", ["card.md", "card.txt", "card.html"])
def test_a_text_is_filled(name: str) -> None:
    source = b"# {{Purpose}}\n{{ Model }}, {{Our number}}\n"
    format, places = find_places(MODEL, name, source)
    assert places == ["Purpose", "Model", "Our number"]
    matches = guess(places, fields_for(MODEL))
    assert matches == {"Purpose": "purpose", "Model": "model_name", "Our number": None}
    values = {"purpose": "a < b\nsecond", "model_name": "Triage"}
    text = fill(format, source, matches, values).decode()
    purpose = "a &lt; b<br>second" if name.endswith("html") else "a < b\nsecond"
    assert text == f"# {purpose}\nTriage, {{{{Our number}}}}\n"


def test_a_place_in_a_web_page_can_have_an_entity() -> None:
    source = b"<p>{{ Risk &amp; class }}</p>"
    format, places = find_places(MODEL, "a.html", source)
    assert places == ["Risk & class"]
    text = fill(format, source, {"Risk & class": "risk_class"}, {"risk_class": "High"})
    assert text == b"<p>High</p>"


def test_an_old_windows_text_is_read() -> None:
    _, places = find_places(MODEL, "a.txt", "{{ Prüfer }}".encode("cp1252"))
    assert places == ["Prüfer"]


# The list


def test_the_list_has_the_columns_of_the_customer(world: World) -> None:
    version = world.add()
    texts = CardTexts(owner="Dana; Sample")
    world.service.cards.change_texts(MODEL, version.id, texts)
    head = "Modell;Owner;Risikoklasse;Kostenstelle;\nAn old line;x;y;z\n".encode("utf-8-sig")
    found = add(world, "Inventar.csv", head, CardKind.INVENTORY)
    assert found.matches == {
        "Modell": None,
        "Owner": "owner",
        "Risikoklasse": None,
        "Kostenstelle": None,
    }
    matches = {"Modell": "model", "Risikoklasse": "risk_class"}
    found = world.service.card_templates.match(found.id, matches, fields_for(CardKind.INVENTORY))
    rows = world.service.cards.inventory(also_never_live=True)
    text = fill_list(head, found.matches, rows).decode("utf-8-sig")
    assert list(csv.reader(StringIO(text), delimiter=";")) == [
        ["Modell", "Owner", "Risikoklasse", "Kostenstelle", ""],
        ["Sample: Claims triage", "Dana; Sample", "Not filled in", "", ""],
    ]


# Kept, matched and removed


def test_a_template_is_kept_matched_and_removed(world: World) -> None:
    version = world.add()
    texts = CardTexts(purpose="Sample: sorts claims.")
    world.service.cards.change_texts(MODEL, version.id, texts)
    templates = world.service.card_templates
    added = add(world, "C:/Vorlagen/Karte.docx", word())
    assert (added.name, added.format, added.matches["Zweck"]) == ("Karte", "docx", None)
    assert templates.list(MODEL) == (added,)
    assert templates.list(CardKind.DATASET) == ()

    matched = templates.match(added.id, {"Zweck": "purpose"}, fields_for(MODEL))
    assert matched.matches == {"Zweck": "purpose", "Owner": "owner", "Kostenstelle": None}
    found, data = templates.read(added.id)
    values = model_page(world.service.cards.model_card(version.id)).values()
    text = part(fill(found.format, data, found.matches, values))
    assert "Sample: sorts claims." in text and "Sample Owner" in text

    assert any(it[1:3] == ("registry.card_template", added.id) for it in world.files.uses)
    templates.remove(added.id)
    assert not any(it[1] == "registry.card_template" for it in world.files.uses)
    with pytest.raises(TemplateNotFoundError):
        templates.get(added.id)
    actions = world.security.audit.actions()
    for action in ("added", "changed", "removed"):
        assert actions.count(f"registry.card_template_{action}") == 1


def test_a_wrong_match_is_refused(world: World) -> None:
    added = add(world, "a.md", b"{{ Purpose }}")
    for wrong in ({"Nowhere": "purpose"}, {"Purpose": "salary"}):
        with pytest.raises(TemplateNotUsableError):
            world.service.card_templates.match(added.id, wrong, fields_for(MODEL))


@pytest.mark.parametrize(
    ("kind", "name", "data", "says"),
    [
        (MODEL, "a.pdf", b"%PDF {{ Purpose }}", "Word"),
        (MODEL, "a.doc", b"{{ Purpose }}", "Word"),
        (MODEL, "a.csv", b"Purpose", "Word"),
        (CardKind.INVENTORY, "a.docx", word(), "CSV"),
        (MODEL, "a.md", b"no place at all", "found no place"),
        (CardKind.INVENTORY, "a.csv", b"\n", "no names of columns"),
        (CardKind.INVENTORY, "a.csv", b"a" * 201, "no names of columns"),
        (CardKind.INVENTORY, "a.csv", b'"' + b"a" * 1_000_000, "no names of columns"),
        (MODEL, "a.docx", b"{{ Purpose }}", "can read"),
        (MODEL, "a.docx", word()[:-200], "can read"),
        (MODEL, "a.md", b"{{ Purpose }}" + b" " * MAX_TEMPLATE, "5 MB"),
        (MODEL, "a.md", b"".join(b"{{ p%d }}" % n for n in range(201)), "at most 200"),
    ],
)
def test_what_cannot_be_a_template(kind: CardKind, name: str, data: bytes, says: str) -> None:
    with pytest.raises(TemplateNotUsableError, match=says) as found:
        find_places(kind, name, data)
    assert found.value.next_step


def test_a_document_that_grows_too_large_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("nx_engine.modules.registry.card_templates.MAX_UNPACKED", 100)
    with pytest.raises(TemplateNotUsableError, match="too large"):
        find_places(MODEL, "a.docx", word())
