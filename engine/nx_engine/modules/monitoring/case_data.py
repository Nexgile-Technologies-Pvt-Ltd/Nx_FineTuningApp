"""Which test cases rest on a passage that changed, and what changed in it (MON-7).

The question to answer is not "which document changed" but "which case would now mark a right answer
as wrong". So each case is compared with its own passages, sentence by sentence (``wording``), and
one that still fits is not mentioned.

Two texts exist for each passage: the one from the document, and the one from ``curation``, where
personal data was taken out. The first one is only compared. Only the second one is ever shown,
stored, or put into a test case.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import cached_property

from nx_engine.contracts.curation import MAX_PAGE_SIZE, Chunk, ChunkFilter, CurationError
from nx_engine.contracts.evaluation import CasePassage, SourcedCase
from nx_engine.contracts.monitoring import (
    CaseDraft,
    DocumentEffect,
    PassagePair,
    SuggestionKind,
    SuggestionRank,
)
from nx_engine.contracts.sources import (
    MAX_LIMIT,
    Document,
    DocumentFilter,
    DocumentState,
    SourcesError,
)
from nx_engine.modules.monitoring.refresh_data import DataParts, detail_of, effect_on
from nx_engine.modules.monitoring.wording import (
    Change,
    Difference,
    Effect,
    Wording,
    closest,
    flat,
    has_facts,
    is_more_than_wording,
    judge,
    put_in,
    sentences,
)

MOST_NEW_RULES = 20
"""For one look at a model line, those with a number first (proposed)."""
_VERSIONS_BACK = 10
"""Of a document, for a passage that somebody typed without saying where it is from (proposed)."""
_SHORTEST_RULE = 5
"""Words. Shorter pieces are headings and cells of a table."""
_RANKS = {
    Effect.WORDING: SuggestionRank.WORDING,
    Effect.CHECK: SuggestionRank.CHECK,
    Effect.ANSWER: SuggestionRank.ANSWER,
    Effect.GONE: SuggestionRank.ANSWER,
}
_ORDER = (SuggestionRank.WORDING, SuggestionRank.CHECK, SuggestionRank.ANSWER)


@dataclass(frozen=True, slots=True, kw_only=True)
class Found:
    """One suggestion as the documents and the test set give it, before anybody has decided."""

    test_set_id: str
    test_set_name: str
    case_key: str | None
    kind: SuggestionKind
    rank: SuggestionRank
    why: tuple[str, ...]
    passages: tuple[PassagePair, ...]
    rests_on: tuple[CasePassage, ...]
    """What the case rests on once the suggestion is taken."""
    question: str | None = None
    reference: str | None = None
    slice: str | None = None
    is_critical: bool = False
    fingerprint: str = ""


@dataclass(frozen=True, slots=True, kw_only=True)
class Comparison:
    found: tuple[tuple[Found, CaseDraft | None], ...]
    blind: tuple[str, ...]
    """The IDs of the blind cases that rest on a passage that changed. They never leave the
    engine, and only their number is shown."""
    not_compared: tuple[str, ...]
    """The names of the documents whose new text nobody can compare yet."""


class CaseData:
    def __init__(self, parts: DataParts) -> None:
        self._parts = parts

    def mark(self, line_id: str, project_id: str, without: Collection[str]) -> str:
        """The same as long as no document and no test set has changed."""
        test_sets = self._parts.evaluation.list_test_sets(line_id)
        if not test_sets:
            return ""
        documents = sorted(
            f"{it.id}:{it.version}:{it.state.value}" for it in self._changed(project_id, without)
        )
        said = [sorted(f"{it.id}:{it.version}" for it in test_sets), documents, sorted(without)]
        return hashlib.sha256(json.dumps(said).encode()).hexdigest()

    def compare(self, line_id: str, project_id: str, without: Collection[str]) -> Comparison:
        """Reads the cases and the documents, and changes nothing."""
        if not self._parts.evaluation.list_test_sets(line_id):
            return Comparison(found=(), blind=(), not_compared=())
        changed = {it.id: it for it in self._changed(project_id, without)}
        cases = self._parts.evaluation.cases_from(line_id, tuple(changed)) if changed else ()
        look = _Look(self._parts, project_id, changed, without)
        blind = tuple(it.id for it in cases if it.is_blind and look.is_blind_case_affected(it))
        opened = [it for it in cases if not it.is_blind]
        names = {
            id: self._parts.evaluation.get_test_set(id).name
            for id in {it.test_set_id for it in opened}
        }
        found = [one for it in opened if (one := look.at(it, names[it.test_set_id])) is not None]
        found = [look.moved(it) for it in found]
        new = list(look.new_rules(opened, names, found))
        return Comparison(
            found=tuple((_marked(it), look.draft(it)) for it in found)
            + tuple((_marked(it), None) for it in new),
            blind=blind,
            not_compared=tuple(sorted(look.not_compared, key=str.casefold)),
        )

    def _changed(self, project_id: str, without: Collection[str]) -> Iterator[Document]:
        """Each document that is not as it was when it came in. No case can be affected by
        another one."""
        cursor = None
        wanted = DocumentFilter(project_id=project_id, states=())
        while True:
            page = self._parts.sources.list_documents(wanted, cursor=cursor, limit=MAX_LIMIT)
            for it in page.items:
                if it.version > 1 or it.state is not DocumentState.READY or it.id in without:
                    yield it
            cursor = page.next_cursor
            if cursor is None:
                return


@dataclass(slots=True)
class _New:
    """The newest version of a document, as it was cut."""

    document: Document
    raw: str
    chunks: Sequence[Chunk]
    words: Wording = field(init=False)
    _of_chunk: dict[str, Wording] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.words = Wording(self.raw)

    def chunk_with(self, wanted: Sequence[str]) -> Chunk:
        """The passage that has most of these sentences."""
        return max(self.chunks, key=lambda it: sum(self._has(it, one) for one in wanted))

    def shown(self, chunk: Chunk, raw: Iterable[str]) -> tuple[str, ...]:
        """These sentences as they may be shown."""
        found = []
        for it in raw:
            if self._wording(chunk).says(it):
                found.append(it)
            elif self._has(chunk, it) and (safe := closest(it, self._wording(chunk).sentences)):
                found.append(safe)
        return tuple(dict.fromkeys(found))

    def _has(self, chunk: Chunk, sentence: str) -> bool:
        if self._wording(chunk).says(sentence):
            return True
        if not chunk.redactions:
            return False
        place = chunk.position
        return Wording(self.raw[place.start : place.end]).says(sentence)

    def _wording(self, chunk: Chunk) -> Wording:
        return self._of_chunk.setdefault(chunk.id, Wording(chunk.text))


class _Look:
    """One look at all cases of a model line. Each document is read once."""

    def __init__(
        self,
        parts: DataParts,
        project_id: str,
        changed: Mapping[str, Document],
        without: Collection[str],
    ) -> None:
        self._parts = parts
        self._project_id = project_id
        self._changed = changed
        self._without = without
        self._new: dict[str, _New | None] = {}
        self._differences: dict[tuple[str, str], Difference] = {}
        self._words: dict[tuple[str, str], Wording | None] = {}
        self.not_compared: set[str] = set()

    # One case

    def at(self, case: SourcedCase, test_set_name: str) -> Found | None:
        question, reference = case.question or "", case.reference or ""
        rests_on: list[CasePassage] = []
        pairs: list[PassagePair] = []
        why: list[str] = []
        effects: list[Effect] = []
        for it in case.passages:
            effect = self._effect(it)
            if effect is None:
                rests_on.append(it)
                continue
            document = self._changed[it.document_id]
            if effect is DocumentEffect.GONE:
                effects.append(Effect.GONE)
                why.append(f"“{document.name}” is not used any more. {self._gone(document)}")
                pairs.append(_pair(document, it.text, None, None, detail=self._gone(document)))
                continue
            new = self._newest(document)
            if new is None:
                rests_on.append(it)
                continue
            if not (it.text or "").strip():
                effects.append(Effect.CHECK)
                why.append(f"“{document.name}” changed, and the old passage was not kept.")
                pairs.append(_pair(document, None, None, None))
                continue
            changes = self._changes(it, new)
            judged = judge(question, reference, it.text or "", changes)
            if judged.effect is Effect.NONE:
                rests_on.append(it)
                continue
            effects.append(judged.effect)
            why += judged.why
            if judged.effect is Effect.GONE:
                pairs.append(_pair(document, it.text, None, None, judged.changes))
                continue
            said = [one for change in changes for one in change.new]
            chunk = new.chunk_with(said or sentences(it.text or ""))
            pairs.append(_pair(document, it.text, chunk, new, judged.changes))
            rests_on.append(_rests_on(chunk))
        if not effects:
            return None
        is_over = all(it is Effect.GONE for it in effects) and not rests_on
        rank = max((_RANKS[it] for it in effects), key=_ORDER.index)
        if rests_on and all(it is Effect.GONE for it in effects):
            why.append("The case has other passages that are still the same.")
        return Found(
            test_set_id=case.test_set_id,
            test_set_name=test_set_name,
            case_key=case.key,
            kind=SuggestionKind.REMOVE if is_over else SuggestionKind.CHANGE,
            rank=rank,
            why=tuple(dict.fromkeys(why))
            or ("Only the words changed, as far as the app can see.",),
            passages=tuple(pairs),
            rests_on=tuple({(it.document_id, it.text): it for it in rests_on}.values()),
            question=case.question,
            reference=case.reference,
            slice=case.slice,
            is_critical=case.critical,
        )

    def is_blind_case_affected(self, case: SourcedCase) -> bool:
        """Nobody may read its question, so this looks only at its passages."""
        for it in case.passages:
            effect = self._effect(it)
            if effect is None:
                continue
            if effect is DocumentEffect.GONE:
                return True
            new = self._newest(self._changed[it.document_id])
            if new is None:
                continue
            text = self._text_of(it)
            if text is None or is_more_than_wording(self._changes(replace(it, text=text), new)):
                return True
        return False

    def moved(self, found: Found) -> Found:
        """A rule that stands in another document now is not gone."""
        if found.kind is not SuggestionKind.REMOVE:
            return found
        pairs, rests_on = [], []
        for it in found.passages:
            wanted = it.old_sentences or tuple(sentences(it.old_text or ""))
            chunk = self._other_place(it.document_id, wanted)
            if chunk is None:
                return found
            said = f"It stands in “{chunk.document_name}” now."
            pairs.append(
                replace(it, new_text=chunk.text, page=chunk.position.first_page, detail=said)
            )
            rests_on.append(_rests_on(chunk))
        return replace(
            found,
            kind=SuggestionKind.CHANGE,
            rank=SuggestionRank.WORDING,
            why=tuple(dict.fromkeys(it.detail for it in pairs)),
            passages=tuple(pairs),
            rests_on=tuple(rests_on),
        )

    def draft(self, found: Found) -> CaseDraft | None:
        """What the app can write without a model: the same words with the new numbers."""
        question, reference = found.question or "", found.reference or ""
        if found.kind is not SuggestionKind.CHANGE or not question:
            return None
        if found.rank is SuggestionRank.WORDING:
            detail = (
                "The question and the answer stay the same. Only the passage behind them is new."
            )
            return CaseDraft(
                question=question, reference=reference, suggested_by=None, detail=detail
            )
        swaps: dict[str, str] = {}
        for it in found.passages:
            changes = [Change(it.old_sentences, it.new_sentences)]
            swaps |= judge(question, reference, it.old_text or "", changes).swaps
        texts = put_in(question, swaps), put_in(reference, swaps)
        if texts == (question, reference):
            return None
        return CaseDraft(
            question=texts[0],
            reference=texts[1],
            suggested_by=None,
            detail="The app put in the new numbers, and changed nothing else.",
        )

    # New rules

    def new_rules(
        self, cases: Sequence[SourcedCase], names: Mapping[str, str], found: Sequence[Found]
    ) -> Iterator[Found]:
        """Sentences that a changed document did not have before, in the passages they stand in.
        One that a case asks for already is not new, also not when it changed since."""
        covered = [Wording(it.text or "") for case in cases for it in case.passages if it.text]
        changed = [one for it in found for pair in it.passages for one in pair.new_sentences]
        covered.append(Wording("\n\n".join(changed)))
        places: dict[str, tuple[str, list[Chunk], dict[str, list[str]]]] = {}
        for id, (test_set_id, version) in self._first_cited(cases).items():
            document = self._changed[id]
            new = self._newest(document) if self._is_changed(document, version) else None
            before = None if new is None else self._raw(id, version)
            if new is None or before is None:
                continue
            for it in self._difference(new, version, before).added:
                if len(it.split()) < _SHORTEST_RULE or any(one.says(it) for one in covered):
                    continue
                chunk = new.chunk_with([it])
                shown = new.shown(chunk, [it])
                if self._is_covered(id, it, covered):
                    continue
                if shown and not any(one.says(shown[0]) for one in covered):
                    _, chunks, said = places.setdefault(id, (test_set_id, [], {}))
                    if chunk.id not in said:
                        chunks.append(chunk)
                    said.setdefault(chunk.id, []).extend(shown)
        rules = [
            Found(
                test_set_id=test_set_id,
                test_set_name=names[test_set_id],
                case_key=None,
                kind=SuggestionKind.ADD,
                rank=SuggestionRank.CHECK,
                why=(f"“{chunk.document_name}” has a new rule, and no case asks for it.",),
                passages=(
                    PassagePair(
                        document_id=id,
                        document_name=chunk.document_name,
                        old_text=None,
                        new_text=chunk.text,
                        page=chunk.position.first_page,
                        new_sentences=tuple(dict.fromkeys(said[chunk.id])),
                    ),
                ),
                rests_on=(_rests_on(chunk),),
            )
            for id, (test_set_id, chunks, said) in places.items()
            for chunk in chunks
        ]
        rules.sort(key=lambda it: not has_facts(it.passages[0].new_sentences))
        yield from rules[:MOST_NEW_RULES]

    def _is_covered(self, document_id: str, sentence: str, covered: Sequence[Wording]) -> bool:
        """An earlier form of it stands behind a case."""
        earlier = [
            old
            for (id, _), difference in self._differences.items()
            if id == document_id
            for old in difference.before(sentence)
        ]
        return any(one.says(it) for it in earlier for one in covered)

    def _first_cited(self, cases: Sequence[SourcedCase]) -> dict[str, tuple[str, str]]:
        """The oldest version of each document that a case rests on, and the test set of it."""
        found: dict[str, tuple[str, str]] = {}
        for case in cases:
            for it in case.passages:
                if it.document_id not in self._changed:
                    continue
                version = it.document_version or self._version_with(it) or ""
                if not version.isdigit():
                    continue
                known = found.get(it.document_id)
                if known is None or int(version) < int(known[1]):
                    found[it.document_id] = case.test_set_id, version
        return found

    def _version_with(self, passage: CasePassage) -> str | None:
        """Somebody typed this case, so it does not say which version it is from. The oldest one
        that has the passage, so that a rule that came later is not missed."""
        wanted = sentences(passage.text or "")
        newest = self._changed[passage.document_id].version
        for version in range(max(newest - _VERSIONS_BACK, 1), newest + 1):
            words = self._words_of(passage.document_id, str(version))
            if wanted and words is not None and all(words.says(it) for it in wanted):
                return str(version)
        return None

    # Documents

    def _effect(self, passage: CasePassage) -> DocumentEffect | None:
        document = self._changed.get(passage.document_id)
        if document is None:
            return None
        if document.id in self._without:
            return DocumentEffect.GONE
        effect = effect_on(document, passage.document_version or "")
        if effect is DocumentEffect.NOT_READABLE:
            self.not_compared.add(document.name)
            return None
        return effect

    def _is_changed(self, document: Document, version: str) -> bool:
        is_there = document.id not in self._without
        return is_there and effect_on(document, version) is DocumentEffect.CHANGED

    def _gone(self, document: Document) -> str:
        left_out = None if document.id in self._without else document
        return detail_of(left_out, DocumentEffect.GONE, "")

    def _newest(self, document: Document) -> _New | None:
        """None while the new text was not cut. Before that nobody knows what may be shown."""
        if document.id not in self._new:
            raw = self._raw(document.id, str(document.version))
            chunks = [] if raw is None else list(self._chunks(document))
            self._new[document.id] = _New(document, raw, chunks) if raw and chunks else None
        new = self._new[document.id]
        if new is None:
            self.not_compared.add(document.name)
        return new

    def _raw(self, document_id: str, version: str) -> str | None:
        try:
            return self._parts.sources.get_text(document_id, version=int(version)).text
        except (SourcesError, ValueError):
            return None

    def _words_of(self, document_id: str, version: str) -> Wording | None:
        key = document_id, version
        if key not in self._words:
            raw = self._raw(document_id, version)
            self._words[key] = None if raw is None else Wording(raw)
        return self._words[key]

    def _chunks(self, document: Document | None) -> Iterator[Chunk]:
        """Of the newest version of a document. None: of all documents."""
        cursor = None
        while True:
            wanted = ChunkFilter(
                project_id=self._project_id,
                document_ids=() if document is None else (document.id,),
                cursor=cursor,
                limit=MAX_PAGE_SIZE,
            )
            try:
                page = self._parts.curation.list_chunks(wanted)
            except CurationError:  # nothing was cut in this project
                return
            for it in page.items:
                if document is None or it.document_version == str(document.version):
                    yield it
            cursor = page.next_cursor
            if cursor is None:
                return

    def _changes(self, passage: CasePassage, new: _New) -> list[Change]:
        """What changed in a passage, as it may be shown."""
        version = passage.document_version or ""
        before = self._raw(passage.document_id, version)
        text = passage.text or ""
        difference = (
            Difference(Wording(text), new.words)
            if before is None
            else self._difference(new, version, before)
        )
        found = []
        for it in difference.of(text):
            chunk = new.chunk_with(it.new) if it.new else None
            found.append(replace(it, new=new.shown(chunk, it.new)) if chunk else it)
        return found

    def _difference(self, new: _New, version: str, before: str) -> Difference:
        key = new.document.id, version
        if key not in self._differences:
            self._differences[key] = Difference(Wording(before), new.words)
        return self._differences[key]

    def _text_of(self, passage: CasePassage) -> str | None:
        """Of a blind case. It is compared here, and shown nowhere."""
        if passage.chunk_id is None:
            return None
        try:
            return self._parts.curation.get_chunk(passage.chunk_id).text
        except CurationError:
            return None

    def _other_place(self, document_id: str, wanted: Sequence[str]) -> Chunk | None:
        """The passage of another document that says all of this."""
        for chunk, words in self._all_chunks:
            is_current = chunk.document_id != document_id and self._is_used(chunk)
            if is_current and all(words.says(it) for it in wanted):
                return chunk
        return None

    @cached_property
    def _all_chunks(self) -> list[tuple[Chunk, Wording]]:
        return [(it, Wording(it.text)) for it in self._chunks(None)]

    def _is_used(self, chunk: Chunk) -> bool:
        document = self._changed.get(chunk.document_id)
        if document is None:
            return True
        is_there = document.state is DocumentState.READY and document.id not in self._without
        return is_there and chunk.document_version == str(document.version)


# Small pieces


def _pair(
    document: Document,
    old_text: str | None,
    chunk: Chunk | None,
    new: _New | None,
    changes: Sequence[Change] = (),
    *,
    detail: str = "",
) -> PassagePair:
    return PassagePair(
        document_id=document.id,
        document_name=document.name,
        old_text=old_text,
        new_text=None if chunk is None else chunk.text,
        page=None if chunk is None else chunk.position.first_page,
        old_sentences=tuple(it for change in changes for it in change.old),
        new_sentences=tuple(dict.fromkeys(it for change in changes for it in change.new)),
        detail=detail,
    )


def _rests_on(chunk: Chunk) -> CasePassage:
    return CasePassage(
        document_id=chunk.document_id,
        document_version=chunk.document_version,
        chunk_id=chunk.id,
        text=chunk.text,
        document_name=chunk.document_name,
        page=chunk.position.first_page,
    )


def _marked(found: Found) -> Found:
    """The same change of the same case has the same fingerprint, however the passages are cut."""
    said = [
        found.test_set_id,
        found.case_key,
        sorted(
            [
                it.document_id,
                sorted(flat(one) for one in it.old_sentences),
                sorted(flat(one) for one in it.new_sentences),
                it.new_text is None,
            ]
            for it in found.passages
        ),
    ]
    whole = hashlib.sha256(json.dumps(said, ensure_ascii=False).encode()).hexdigest()
    return replace(found, fingerprint=whole)
