"""The kinds of service that a connection can use, with their public addresses."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from nx_engine.modules.llm.services import AnthropicService, GoogleService, OpenAiService
from nx_engine.modules.llm.wire import Service


class ConnectionKind(StrEnum):
    """The first four are also the names of the providers in the catalogue."""

    ANTHROPIC = "anthropic"
    OPENAI = "openai"
    GOOGLE = "google"
    XAI = "xai"
    COMPATIBLE = "compatible"
    """Any other service or server that speaks like OpenAI's Chat Completions."""


@dataclass(frozen=True, slots=True, kw_only=True)
class KindInfo:
    title: str
    service: Service
    base_url: str | None
    """None when the user has to enter it."""

    path: str | None
    """The way of buying, as in the price book."""

    source_url: str
    read_on: date


_READ_ON = date(2026, 12, 25)

KINDS: dict[ConnectionKind, KindInfo] = {
    ConnectionKind.ANTHROPIC: KindInfo(
        title="Anthropic",
        service=AnthropicService(),
        base_url="https://api.anthropic.com",
        path="direct:anthropic",
        source_url="https://platform.claude.com/docs/en/api/messages/create",
        read_on=_READ_ON,
    ),
    ConnectionKind.OPENAI: KindInfo(
        title="OpenAI",
        service=OpenAiService(limit_name="max_completion_tokens", says_store=True),
        base_url="https://api.openai.com/v1",
        path="direct:openai",
        source_url="https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create/",
        read_on=_READ_ON,
    ),
    ConnectionKind.GOOGLE: KindInfo(
        title="Google Gemini",
        service=GoogleService(),
        base_url="https://generativelanguage.googleapis.com/v1beta",
        path="direct:google",
        source_url="https://ai.google.dev/api/generate-content",
        read_on=_READ_ON,
    ),
    ConnectionKind.XAI: KindInfo(
        title="xAI",
        service=OpenAiService(limit_name="max_completion_tokens", limit_covers_reasoning=False),
        base_url="https://api.x.ai/v1",
        path="direct:xai",
        source_url="https://docs.x.ai/developers/rest-api-reference/inference/chat-completions",
        read_on=_READ_ON,
    ),
    ConnectionKind.COMPATIBLE: KindInfo(
        title="Another service that speaks like OpenAI",
        service=OpenAiService(),
        base_url=None,
        path=None,
        source_url="https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create/",
        read_on=_READ_ON,
    ),
}
