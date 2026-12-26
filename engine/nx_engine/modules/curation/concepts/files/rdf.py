"""A glossary or an ontology as RDF: SKOS, and the classes of OWL.

`rdflib` reads and writes the files. It opens no address for these formats: `owl:imports` is a statement like
any other, and Python's XML parser skips entities from outside. JSON-LD is the exception, because it loads its
context from the web, so the app does not read it. See `docs/decisions/E10.7.md`.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Sequence
from typing import Any
from xml.sax.handler import ContentHandler

from rdflib import DCTERMS, OWL, RDF, RDFS, SKOS, BNode, Graph, Literal, Namespace, URIRef
from rdflib.parser import create_input_source
from rdflib.plugins.parsers.rdfxml import create_parser
from rdflib.term import Node

from ..terms import OWN, FileLink, FileMap, FileTerm, LinkKind, Name, NameRole
from .errors import MapFileError

THES = Namespace("http://purl.org/iso25964/skos-thes#")
OBO = Namespace("http://purl.obolibrary.org/obo/")
SYNONYM_OF_OBO = URIRef("http://www.geneontology.org/formats/oboInOwl#hasExactSynonym")
SCHEMA = ("https://schema.org/", "http://schema.org/")
XL = Namespace("http://www.w3.org/2008/05/skos-xl#")

_BASE = "http://file.invalid/"
"""The place of a file that does not name its own. It is taken off again."""

# From a term to another one: what the statement means, and whether it is read the other way round.
_LINKS: dict[URIRef, tuple[LinkKind, bool]] = {
    RDFS.subClassOf: (LinkKind.IS_A, False),
    THES.broaderGeneric: (LinkKind.IS_A, False),
    THES.narrowerGeneric: (LinkKind.IS_A, True),
    THES.broaderPartitive: (LinkKind.PART_OF, False),
    THES.narrowerPartitive: (LinkKind.PART_OF, True),
    DCTERMS.isPartOf: (LinkKind.PART_OF, False),
    DCTERMS.hasPart: (LinkKind.PART_OF, True),
    OBO.BFO_0000050: (LinkKind.PART_OF, False),
    OBO.BFO_0000051: (LinkKind.PART_OF, True),
    **{URIRef(f"{base}isPartOf"): (LinkKind.PART_OF, False) for base in SCHEMA},
    **{URIRef(f"{base}hasPart"): (LinkKind.PART_OF, True) for base in SCHEMA},
    SKOS.broader: (LinkKind.BROADER, False),
    SKOS.narrower: (LinkKind.BROADER, True),
    SKOS.related: (LinkKind.RELATED, False),
}
_LABELS = (SKOS.prefLabel, RDFS.label)
_DEFINITIONS = (SKOS.definition, OBO.IAO_0000115, DCTERMS.description, RDFS.comment, SKOS.scopeNote)
_CLASSES = (SKOS.Concept, OWL.Class, RDFS.Class)
_LEFT_OUT = {
    OWL.ObjectProperty: "Properties",
    OWL.DatatypeProperty: "Properties",
    OWL.AnnotationProperty: "Properties",
    OWL.NamedIndividual: "Single things, such as one office",
    SKOS.Collection: "Collections",
    SKOS.OrderedCollection: "Collections",
}
_RULES = "Rules of OWL"
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|[_\-+]+|%20")


def read_rdf(data: bytes, name: str, *, language: str | None = None) -> FileMap:
    graph = _parse(data, name)
    left_out: Counter[str] = Counter()
    subjects = sorted(
        {node for kind in _CLASSES for node in graph.subjects(RDF.type, kind)}
        | set(graph.subjects(SKOS.prefLabel, None)),
        key=str,
    )
    nodes = [it for it in subjects if isinstance(it, URIRef) and it not in (OWL.Thing, OWL.Nothing)]
    left_out["Terms without an identifier"] += sum(isinstance(it, BNode) for it in subjects)
    left_out[_RULES] += sum(1 for _ in graph.subjects(RDF.type, OWL.Restriction))
    for kind, title in _LEFT_OUT.items():
        left_out[title] += sum(1 for _ in graph.subjects(RDF.type, kind))
    if not nodes:
        raise MapFileError(
            "The file has no terms: no concept of SKOS and no class of OWL.",
            next_step="Export the glossary as SKOS, OWL or CSV, and choose that file.",
        )
    wanted = _languages(graph, nodes, language)
    terms = [_term(graph, node, wanted, left_out) for node in nodes]
    place = {node: number for number, node in enumerate(nodes)}
    links = _links(graph, place, left_out)
    left_out["Equal classes"] += sum(
        1
        for one, two in graph.subject_objects(OWL.equivalentClass)
        if one in place and two in place
    )
    refers_to = sorted({str(node) for node in graph.objects(None, OWL.imports)})
    return FileMap(
        tuple(terms), links, {key: n for key, n in left_out.items() if n}, tuple(refers_to)
    )


def _parse(data: bytes, name: str) -> Graph:
    start = data[:4000].lstrip(b"\xef\xbb\xbf \t\r\n")
    ending = name.casefold().rpartition(".")[2]
    if ending == "jsonld" or start.startswith((b"{", b"[")):
        raise MapFileError(
            "The app does not read JSON-LD, because such a file loads a part of itself from the web.",
            next_step="Save it as Turtle or RDF/XML, and choose that file.",
        )
    if start.startswith(b"<") and not start.startswith((b"<http", b"<urn")):
        if b"RDF" not in data[:20_000]:
            raise MapFileError(
                "This XML file is not RDF/XML.",
                next_step="In Protégé, save the ontology as “RDF/XML Syntax” or “Turtle Syntax”.",
            )
        how = "xml"
    elif start.startswith((b"Prefix(", b"Ontology(")) or b"Ontology: " in start[:2000]:
        raise MapFileError(
            "The app does not read this way of writing OWL.",
            next_step="In Protégé, save the ontology as “RDF/XML Syntax” or “Turtle Syntax”.",
        )
    else:
        how = "nt" if ending == "nt" else "turtle"
    graph = Graph(bind_namespaces="none")
    try:
        if how == "xml":
            _read_xml(data, graph)
        else:
            graph.parse(data=data, format=how, publicID=_BASE)
    except (Exception, RecursionError) as error:
        first = " ".join(str(error).split())[:200] or type(error).__name__
        raise MapFileError(
            f"The file cannot be read: {first}",
            next_step="Open it in the program that it comes from, and save it again.",
        ) from error
    return graph


def _read_xml(data: bytes, graph: Graph) -> None:
    source = create_input_source(data=data, publicID=_BASE)
    parser = create_parser(source, graph)
    parser.setContentHandler(_WholeTexts(parser.getContentHandler()))
    parser.parse(source)


class _WholeTexts(ContentHandler):
    """Hands on each text in one piece.

    The XML parser gives a new piece for each line and each entity, and `rdflib` adds each one to a string that
    grows. So a small file with a million pieces would keep the engine busy for minutes.
    """

    def __init__(self, to: Any) -> None:
        super().__init__()
        self._to = to
        self._pieces: list[str] = []

    def characters(self, content: str) -> None:
        self._pieces.append(content)

    def _hand_on(self) -> None:
        if self._pieces:
            self._to.characters("".join(self._pieces))
            self._pieces.clear()

    def startElementNS(self, name: Any, qname: Any, attrs: Any) -> None:
        self._hand_on()
        self._to.startElementNS(name, qname, attrs)

    def endElementNS(self, name: Any, qname: Any) -> None:
        self._hand_on()
        self._to.endElementNS(name, qname)

    def setDocumentLocator(self, locator: Any) -> None:
        self._to.setDocumentLocator(locator)

    def startDocument(self) -> None:
        self._to.startDocument()

    def endDocument(self) -> None:
        self._to.endDocument()

    def startPrefixMapping(self, prefix: str | None, uri: str) -> None:
        self._to.startPrefixMapping(prefix, uri)

    def endPrefixMapping(self, prefix: str | None) -> None:
        self._to.endPrefixMapping(prefix)

    def processingInstruction(self, target: str, data: str) -> None:
        self._to.processingInstruction(target, data)


def _languages(graph: Graph, nodes: Sequence[URIRef], wished: str | None) -> list[str]:
    """Which language a main name should have. First the one of the documents, then the most common one."""
    counted: Counter[str] = Counter()
    for node in nodes:
        for predicate in _LABELS:
            counted.update({_language(it) or "" for it in _literals(graph, node, predicate)})
    usual = [language for language, _ in sorted(counted.items(), key=lambda it: (-it[1], it[0]))]
    return [*([wished] if wished else []), *usual]


def _term(graph: Graph, node: URIRef, wanted: Sequence[str], left_out: Counter[str]) -> FileTerm:
    labels = [
        *_literals(graph, node, SKOS.prefLabel),
        *_long_labels(graph, node, XL.prefLabel),
    ]
    others = _literals(graph, node, RDFS.label)
    main = _best(labels or others, wanted)
    if main is None:
        left_out["Terms without a name, so the app took the end of the identifier"] += 1
        main = Literal(_from_identifier(node))
    names: dict[tuple[str, str | None], Name] = {}

    def add(values: Iterable[Literal], role: NameRole) -> None:
        for value in values:
            text = " ".join(str(value).split())
            key = (text, _language(value))
            if text and key != (label, _language(main)):
                names.setdefault(key, Name(text, key[1], role))

    label = " ".join(str(main).split())
    add([*labels, *others], NameRole.LABEL)
    add(_literals(graph, node, SKOS.altLabel), NameRole.SYNONYM)
    add(_long_labels(graph, node, XL.altLabel), NameRole.SYNONYM)
    add(_literals(graph, node, SYNONYM_OF_OBO), NameRole.SYNONYM)
    add(_literals(graph, node, SKOS.hiddenLabel), NameRole.HIDDEN)
    definitions = next((it for p in _DEFINITIONS if (it := _literals(graph, node, p))), [])
    definition = _best(definitions, [_language(main) or "", *wanted])
    left_out["Definitions in other languages"] += max(0, len(definitions) - 1)
    # The app writes the identifier of a term from a table like this, because it is no address.
    own = _literals(graph, node, DCTERMS.identifier) if str(node).startswith(OWN) else []
    return FileTerm(
        label=label,
        identifier=str(own[0]) if own else str(node).removeprefix(_BASE),
        language=_language(main),
        definition="" if definition is None else str(definition).strip(),
        names=tuple(names.values()),
    )


def _links(graph: Graph, place: dict[URIRef, int], left_out: Counter[str]) -> tuple[FileLink, ...]:
    links: dict[FileLink, None] = {}

    def add(one: Node, predicate: Node | None, two: Node) -> bool:
        kind, turned = _LINKS[predicate]  # type: ignore[index]
        source, target = (two, one) if turned else (one, two)
        if source not in place or target not in place:
            return False
        if source != target:
            links[FileLink(place[source], kind, place[target])] = None  # type: ignore[index]
        return True

    for predicate in _LINKS:
        for one, two in sorted(graph.subject_objects(predicate), key=str):
            if isinstance(two, BNode) and predicate == RDFS.subClassOf:
                # "Each part of a claim form": OBO writes most of its parts like this.
                what, whole = graph.value(two, OWL.onProperty), graph.value(two, OWL.someValuesFrom)
                if what in _LINKS and whole is not None and add(one, what, whole):
                    left_out[_RULES] -= 1
            elif not add(one, predicate, two) and one in place and two not in (OWL.Thing,):
                left_out["Links to terms that are not in the file"] += 1
    return _without_doubles(links)


def _without_doubles(links: Iterable[FileLink]) -> tuple[FileLink, ...]:
    """SKOS says "broader" next to the exact kind, and "related" in both directions."""
    all_links = list(links)
    exact = {
        (it.source, it.target) for it in all_links if it.kind in (LinkKind.IS_A, LinkKind.PART_OF)
    }
    kept: dict[tuple[LinkKind, int, int], FileLink] = {}
    for link in all_links:
        if link.kind is LinkKind.BROADER and (link.source, link.target) in exact:
            continue
        ends = (link.source, link.target)
        key = (link.kind, *(sorted(ends) if link.kind is LinkKind.RELATED else ends))
        kept.setdefault(key, link)  # type: ignore[arg-type]
    return tuple(kept.values())


def _literals(graph: Graph, node: Node, predicate: URIRef) -> list[Literal]:
    found = [it for it in graph.objects(node, predicate) if isinstance(it, Literal)]
    return sorted(found, key=lambda it: (_language(it) or "", str(it)))


def _long_labels(graph: Graph, node: Node, predicate: URIRef) -> list[Literal]:
    """SKOS-XL gives each name an address of its own."""
    return [
        value
        for label in sorted(graph.objects(node, predicate), key=str)
        for value in _literals(graph, label, XL.literalForm)
    ]


def _language(value: Literal) -> str | None:
    return str(value.language) if value.language else None


def _best(values: Sequence[Literal], wanted: Sequence[str]) -> Literal | None:
    def rank(value: Literal) -> tuple[int, str]:
        language = _language(value) or ""
        for place, wish in enumerate(wanted):
            if language == wish or (wish and language.split("-")[0] == wish.split("-")[0]):
                return place, str(value)
        return len(wanted), str(value)

    return min(values, key=rank, default=None)


def _from_identifier(node: URIRef) -> str:
    last = re.split(r"[/#:]", str(node).rstrip("/#"))[-1]
    return " ".join(_CAMEL.sub(" ", last).split()) or str(node)


_IS_ADDRESS = re.compile(r"^[a-z][a-z0-9+.\-]*:[^\s<>\"{}|\\^`]+$", re.IGNORECASE)


def write_rdf(content: FileMap, owl: bool, *, xml: bool) -> bytes:
    graph = Graph(bind_namespaces="core")
    for prefix, space in (
        ("skos", SKOS), ("rdfs", RDFS), ("dcterms", DCTERMS), ("thes", THES), ("owl", OWL), ("obo", OBO),
    ):  # fmt: skip
        graph.bind(prefix, space)
    nodes = []
    for number, term in enumerate(content.terms):
        known = term.identifier
        node = URIRef(known if known and _IS_ADDRESS.match(known) else f"{OWN}{number}")
        nodes.append(node)
        if known and str(node) != known:
            graph.add((node, DCTERMS.identifier, Literal(known)))
        graph.add((node, RDF.type, OWL.Class if owl else SKOS.Concept))
        main = RDFS.label if owl else SKOS.prefLabel
        # OWL has no main name, so the first one is told apart from the others here.
        graph.add((node, SKOS.prefLabel, Literal(term.label, lang=term.language)))
        if owl:
            graph.add((node, RDFS.label, Literal(term.label, lang=term.language)))
        roles = {
            NameRole.SYNONYM: SKOS.altLabel,
            NameRole.LABEL: main,
            NameRole.HIDDEN: SKOS.hiddenLabel,
        }
        for name in term.names:
            graph.add((node, roles[name.role], Literal(name.text, lang=name.language)))
        if term.definition:
            graph.add((node, SKOS.definition, Literal(term.definition, lang=term.language)))
    for link in content.links:
        source, target = nodes[link.source], nodes[link.target]
        for predicate in _predicates(link.kind, owl):
            graph.add((source, predicate, target))
        if owl and link.kind is LinkKind.PART_OF:
            rule = BNode(f"part{link.source}x{link.target}")
            graph.add((source, RDFS.subClassOf, rule))
            graph.add((rule, RDF.type, OWL.Restriction))
            graph.add((rule, OWL.onProperty, OBO.BFO_0000050))
            graph.add((rule, OWL.someValuesFrom, target))
    if owl and any(link.kind is LinkKind.PART_OF for link in content.links):
        graph.add((OBO.BFO_0000050, RDF.type, OWL.ObjectProperty))
        graph.add((OBO.BFO_0000050, RDFS.label, Literal("part of", lang="en")))
    if xml:
        # Each term on its own, and not inside of the one that names it.
        return graph.serialize(format="pretty-xml", encoding="utf-8", max_depth=1)
    return graph.serialize(format="turtle", encoding="utf-8")


def _predicates(kind: LinkKind, owl: bool) -> list[URIRef]:
    if kind is LinkKind.RELATED:
        return [SKOS.related]
    if kind is LinkKind.BROADER:
        return [SKOS.broader]
    if owl:
        return [RDFS.subClassOf] if kind is LinkKind.IS_A else []
    exact = THES.broaderGeneric if kind is LinkKind.IS_A else THES.broaderPartitive
    return [exact, SKOS.broader]
