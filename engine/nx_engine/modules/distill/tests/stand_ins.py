"""Stand-ins that a distillation needs, for the tests and for the screens. ALL MODELS, PRICES AND
DOCUMENTS HERE ARE MADE UP."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from nx_engine.contracts.curation import Chunk
from nx_engine.contracts.pricing import PurchasePath, TokenPrice, TokenRates
from nx_engine.fakes.catalogue import LOCKED_TEACHER_ID, FakeCatalogue
from nx_engine.fakes.curation import make_chunk
from nx_engine.fakes.projects import CLAIMS_PROJECT_ID

#: A hosted teacher. In these tests it has a made-up approval and a made-up price.
HOSTED_ID = LOCKED_TEACHER_ID
_READ_ON = date(2026, 12, 1)


def made_up_price(
    model_id: str = HOSTED_ID, *, path: str = "direct:sample-provider", currency: str = "USD"
) -> TokenPrice:
    """1.00 for a million tokens in, 10.00 for a million tokens out."""
    return TokenPrice(
        id="01900000-0000-7000-8000-0000000006d1",
        path=PurchasePath.parse(path),
        currency=currency,
        starts_on=_READ_ON,
        read_on=_READ_ON,
        source_url="https://example.com/made-up-prices",
        source_note="Made-up sample price",
        model=model_id,
        rates=(TokenRates(1_000_000, 10_000_000),),
    )


def sample_passages(count: int = 6) -> list[Chunk]:
    return [
        make_chunk(
            f"Sample passage {number}: a claim of kind {number} is checked in {number + 2} days.",
            project_id=CLAIMS_PROJECT_ID,
            document_id=f"sample-document-{number % 2}",
            document_name=f"Sample guide {number % 2}.pdf",
            ordinal=number,
            category_id="sample-motor" if number % 2 else None,
            category_name="Sample: Motor" if number % 2 else None,
            heading_path=("Sample rules", f"Kind {number}"),
        )
        for number in range(count)
    ]


def catalogue_with_files(folder: Path) -> FakeCatalogue:
    """The made-up models, as if all of them had been downloaded."""
    catalogue = FakeCatalogue()
    for model in catalogue.models.values():
        place = folder / model.id
        place.mkdir(parents=True, exist_ok=True)
        (place / "model.safetensors").write_bytes(b"sample")
        catalogue.put_local_files(model.id, place)
    return catalogue
