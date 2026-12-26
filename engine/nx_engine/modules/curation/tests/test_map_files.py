"""Concept maps as CSV, RDF and OWL (CUR-12). Everything here is made up."""

from __future__ import annotations

import socket
import time
from collections.abc import Iterable
from dataclasses import replace
from typing import Any

import pytest

from nx_engine.modules.curation.concepts.files import (
    LARGEST,
    Columns,
    MapFileError,
    MapFormat,
    read_file,
    write_file,
)
from nx_engine.modules.curation.concepts.terms import (
    FileLink,
    FileMap,
    FileTerm,
    LinkKind,
    Name,
    NameRole,
)

HEAD = """@prefix skos: <http://www.w3.org/2004/02/skos/core#> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .
@prefix ex: <http://example.com/terms/> .
"""


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """A file may name addresses, and none of them may be opened."""

    def refuse(*_: Any, **__: Any) -> None:
        raise AssertionError("the import tried to open a connection")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


def read(data: str | bytes, name: str, **more: Any) -> FileMap:
    found, _ = read_file(
        data.encode() if isinstance(data, str) else data, name, language=None, **more
    )
    assert found is not None
    return found


def by_label(content: FileMap) -> dict[str, FileTerm]:
    return {term.label: term for term in content.terms}


def links(content: FileMap) -> set[tuple[str, str, str]]:
    names = [term.label for term in content.terms]
    return {(names[it.source], it.kind.value, names[it.target]) for it in content.links}


SKOS = f"""{HEAD}
ex:claim a skos:Concept ; skos:prefLabel "claim"@en, "Schadensfall"@de ;
  skos:altLabel "request for payment"@en ; skos:hiddenLabel "clam"@en ;
  skos:definition "A request to be paid for a loss."@en .
ex:dental a skos:Concept ; skos:prefLabel "dental claim"@en ; skos:broader ex:claim .
ex:form a skos:Concept ; skos:prefLabel "claim form"@en ; skos:related ex:claim .
ex:claim skos:related ex:form ; skos:narrower ex:motor .
ex:motor a skos:Concept ; skos:prefLabel "motor claim"@en ; skos:broader <http://elsewhere.example/x> .
"""


def test_skos_keeps_identifiers_languages_and_kinds_of_names() -> None:
    content = read(SKOS, "glossary.ttl")
    claim = by_label(content)["claim"]
    assert (claim.identifier, claim.language) == ("http://example.com/terms/claim", "en")
    assert claim.definition == "A request to be paid for a loss."
    assert set(claim.names) == {
        Name("Schadensfall", "de", NameRole.LABEL),
        Name("request for payment", "en", NameRole.SYNONYM),
        Name("clam", "en", NameRole.HIDDEN),
    }
    assert links(content) == {
        ("dental claim", "broader", "claim"),
        ("motor claim", "broader", "claim"),
        ("claim", "related", "claim form"),
    }
    assert content.left_out == {"Links to terms that are not in the file": 1}
    german, _ = read_file(SKOS.encode(), "glossary.ttl", language="de")
    assert german is not None
    assert "Schadensfall" in by_label(german)


OWL = """<?xml version="1.0"?>
<!DOCTYPE rdf:RDF [
  <!ENTITY owl "http://www.w3.org/2002/07/owl#">
  <!ENTITY far SYSTEM "http://127.0.0.1:9/secret">
  <!ENTITY near SYSTEM "file:///etc/hostname">
]>
<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" xmlns:owl="&owl;"
         xmlns:rdfs="http://www.w3.org/2000/01/rdf-schema#" xmlns:obo="http://purl.obolibrary.org/obo/"
         xmlns:go="http://www.geneontology.org/formats/oboInOwl#">
  <owl:Ontology rdf:about="http://example.com/o">
    <owl:imports rdf:resource="http://example.com/other.owl"/>
  </owl:Ontology>
  <owl:Class rdf:about="http://example.com/o#ClaimForm">
    <rdfs:label>claim form&far;&near;</rdfs:label><rdfs:comment>The paper of a claim.</rdfs:comment>
    <go:hasExactSynonym>form C-12</go:hasExactSynonym>
  </owl:Class>
  <owl:Class rdf:about="http://example.com/o#CoverSheet">
    <rdfs:subClassOf rdf:resource="http://example.com/o#Paper"/>
    <rdfs:subClassOf><owl:Restriction>
      <owl:onProperty rdf:resource="http://purl.obolibrary.org/obo/BFO_0000050"/>
      <owl:someValuesFrom rdf:resource="http://example.com/o#ClaimForm"/>
    </owl:Restriction></rdfs:subClassOf>
    <rdfs:subClassOf><owl:Restriction>
      <owl:onProperty rdf:resource="http://example.com/o#hasPages"/>
      <owl:cardinality>1</owl:cardinality>
    </owl:Restriction></rdfs:subClassOf>
  </owl:Class>
  <owl:Class rdf:ID="Paper"/>
  <owl:Class rdf:about="http://example.com/o#Paper"><rdfs:label>paper</rdfs:label></owl:Class>
  <owl:ObjectProperty rdf:about="http://example.com/o#hasPages"/>
</rdf:RDF>"""


def test_owl_gives_classes_and_parts_and_loads_nothing_from_outside() -> None:
    content = read(OWL, "claims.owl")
    terms = by_label(content)
    assert terms["claim form"].definition == "The paper of a claim."
    assert terms["claim form"].names == (Name("form C-12", None, NameRole.SYNONYM),)
    assert terms["Cover Sheet"].identifier == "http://example.com/o#CoverSheet"
    assert links(content) == {
        ("Cover Sheet", "is_a", "paper"),
        ("Cover Sheet", "part_of", "claim form"),
    }
    assert content.refers_to == ("http://example.com/other.owl",)
    assert content.left_out["Rules of OWL"] == 1
    assert content.left_out["Properties"] == 1
    assert content.left_out["Terms without a name, so the app took the end of the identifier"] == 2


CSV = (
    "Code;Begriff;Synonyme;Beschreibung;Oberbegriff;Teil von;Notiz\r\n"
    "S1;Schadensfall;Claim@en|Schadenfall;Ein Antrag auf Zahlung;;;alt\r\n"
    "S2;Zahnschaden;;Für den Zahnarzt;S1;;\r\n"
    "S3;Deckblatt;;;;Schadensformular;\r\n"
    ";Schadensformular;;;;;\r\n"
    "S5;;;Ohne Namen;;;\r\n"
    "S6;Auto;;;Fahrzeug;;\r\n"
)


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16", "cp1252"])
def test_a_table_with_the_heads_of_the_customer(encoding: str) -> None:
    content = read(CSV.encode(encoding), "Glossar.csv")
    terms = by_label(content)
    assert terms["Schadensfall"].identifier == "S1"
    assert terms["Schadensfall"].names == (Name("Claim", "en"), Name("Schadenfall"))
    assert terms["Zahnschaden"].definition == "Für den Zahnarzt"
    assert links(content) == {
        ("Zahnschaden", "broader", "Schadensfall"),
        ("Deckblatt", "part_of", "Schadensformular"),
    }
    assert content.left_out == {
        "Rows without a term": 1,
        "Links to terms that are not in the file": 1,
        "Column “Notiz”": 1,
    }


def test_a_person_chooses_the_columns_when_the_app_does_not_know_them() -> None:
    data = b"What,Also\nclaim,request\npolicy,contract"
    content, table = read_file(data, "list.csv", language="en")
    assert content is None and table is not None and table.heads == ("What", "Also")
    content = read(data, "list.csv", columns=Columns(term=0, synonyms=1))
    assert by_label(content)["claim"].names == (Name("request"),)


def everything() -> FileMap:
    """Each part that the app uses, with signs that could break a file."""
    terms = (
        FileTerm("claim", "http://example.com/t#1", "en", 'A "request",\nin two lines; done.', (
            Name("Schadensfall", "de", NameRole.LABEL), Name("a|b", "en"), Name("clam", "en", NameRole.HIDDEN),
            Name("team@en", "en"), Name("réclamation", "fr"),
        )),
        FileTerm("claim", "http://example.com/t#2", "en", "Something that a person says.", ()),
        FileTerm("=1+1", "C-12", None, "", (Name("-form", None),)),
        FileTerm("Deckblatt", "D 13 <ä>", "de", "Erste Seite", ()),
        FileTerm("保険金請求", "urn:nx:term:01900000-0000-7000-8000-000000000001", "ja", "", ()),
    )  # fmt: skip
    ends = (
        (1, LinkKind.IS_A, 0),
        (2, LinkKind.BROADER, 0),
        (3, LinkKind.PART_OF, 2),
        (0, LinkKind.RELATED, 4),
    )
    return FileMap(terms, tuple(FileLink(*it) for it in ends))


def comparable(content: FileMap, *, roles: bool = True) -> tuple[Any, ...]:
    ids = [term.identifier for term in content.terms]

    def names(found: Iterable[Name]) -> frozenset[Name]:
        if roles:
            return frozenset(found)
        # The table has one column for all names that are shown.
        shown = {NameRole.LABEL: NameRole.SYNONYM}
        return frozenset(replace(it, role=shown.get(it.role, it.role)) for it in found)

    return (
        {
            term.identifier: (term.label, term.language, term.definition, names(term.names))
            for term in content.terms
        },
        {
            (link.kind, frozenset((ids[link.source], ids[link.target])))
            if link.kind is LinkKind.RELATED
            else (link.kind, ids[link.source], ids[link.target])
            for link in content.links
        },
    )


@pytest.mark.parametrize("to", MapFormat)
def test_nothing_that_the_app_uses_is_lost_on_the_way_out_and_in(to: MapFormat) -> None:
    before = everything()
    ending = {MapFormat.CSV: "csv", MapFormat.SKOS_TURTLE: "ttl"}.get(to, "rdf")
    data = write_file(before, to)
    after, _ = read_file(data, f"map.{ending}", language="en")
    assert after is not None
    roles = to is not MapFormat.CSV
    assert comparable(after, roles=roles) == comparable(before, roles=roles)
    assert not after.left_out or set(after.left_out) == {"Properties"}
    assert (
        comparable(read(write_file(after, to), f"map.{ending}"), roles=roles)[1]
        == comparable(after)[1]
    )
    for source, name in ((SKOS, "a.ttl"), (OWL, "a.owl"), (CSV, "a.csv")):
        first = read(source, name)
        again = read(write_file(first, to), f"map.{ending}")
        named = [term for term in first.terms if term.identifier]
        assert {t.identifier for t in named} <= {t.identifier for t in again.terms}
        assert links(again) == links(first)


def test_a_cell_never_runs_in_a_table_program() -> None:
    text = write_file(everything(), MapFormat.CSV).decode("utf-8-sig")
    assert '"\'=1+1"' in text and '"=1+1"' not in text


@pytest.mark.parametrize(
    ("data", "name", "why"),
    [
        (b"  ", "a.csv", "empty"),
        (b"term\n", "a.csv", "no rows"),
        (b"\x00\x01", "a.ttl", "cannot be read"),
        (b"@prefix ex: <x> . ex:a ex:b", "a.ttl", "cannot be read"),
        (b"<html><body>Hi</body></html>", "a.rdf", "not RDF/XML"),
        (b'<Ontology xmlns="http://www.w3.org/2002/07/owl#"/>', "a.owl", "not RDF/XML"),
        (b"Prefix(:=<http://example.com/>)\nOntology()", "a.owl", "does not read this way"),
        (b'{"@context": "http://example.com/c.jsonld"}', "a.jsonld", "JSON-LD"),
        (f"{HEAD}ex:a rdfs:seeAlso ex:b .".encode(), "a.ttl", "no terms"),
        (b"x" * (LARGEST + 1), "a.csv", "larger than 20 MB"),
        (
            b'<!DOCTYPE r [<!ENTITY a "aaaaaaaaaa">'
            + b"".join(
                b'<!ENTITY a%d "%s">' % (n, (b"&a%d;" % (n - 1) if n else b"&a;") * 10)
                for n in range(12)
            )
            + b']><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" xmlns:s="urn:s#">'
            b'<rdf:Description rdf:about="urn:x"><s:l>&a11;</s:l></rdf:Description></rdf:RDF>',
            "bomb.rdf",
            "cannot be read",
        ),
    ],
)
def test_a_file_that_cannot_be_used_says_why_and_what_to_do(
    data: bytes, name: str, why: str
) -> None:
    with pytest.raises(MapFileError, match=why) as refused:
        read_file(data, name, language=None)
    assert refused.value.next_step


def test_a_text_in_a_million_pieces_does_not_keep_the_engine_busy() -> None:
    """Each line comes as pieces of its own. Adding them one by one to a string takes minutes."""
    text = b"a\n" * 1_000_000
    data = (
        b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"'
        b' xmlns:skos="http://www.w3.org/2004/02/skos/core#"><skos:Concept rdf:about="urn:x">'
        b"<skos:prefLabel>Claim</skos:prefLabel><skos:definition>%s</skos:definition>"
        b"</skos:Concept></rdf:RDF>" % text
    )
    began = time.monotonic()
    read_file(data, "long.rdf", language=None)
    assert time.monotonic() - began < 20
