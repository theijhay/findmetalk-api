"""Unit tests for profanity and impersonation text moderation (FR-PROF-1, spec 7.2, spec 7.8)."""

from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from pydantic import BaseModel

from api.core.errors import install_error_handlers
from api.core.middleware import RequestContextMiddleware
from api.utils.settings import settings
from api.v1.schemas.safety.text import TextKind, TextVerdict
from api.v1.services.safety.text_moderation import (
    WordListTextModerator,
    check_text,
    ensure_clean_text,
)


async def test_clean_names_statuses_and_circle_titles_pass() -> None:
    """FR-PROF-1, spec 7.2, spec 7.8: normal human names and labels are accepted."""
    assert (await check_text("Ada", TextKind.DISPLAY_NAME)) == TextVerdict(ok=True, code=None)
    assert (await check_text("Classic Listener", TextKind.DISPLAY_NAME)) == TextVerdict(ok=True, code=None)
    assert (await check_text("Can't sleep, happy to talk", TextKind.STATUS)) == TextVerdict(
        ok=True, code=None
    )
    assert (await check_text("Late Night Study", TextKind.CIRCLE_TITLE)) == TextVerdict(ok=True, code=None)


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("what the fuck", TextKind.STATUS),
        ("B1tch", TextKind.DISPLAY_NAME),
        ("f.u.c.k", TextKind.DISPLAY_NAME),
        ("a\u200bsshole", TextKind.CIRCLE_TITLE),
    ],
)
async def test_profanity_and_obfuscations_are_rejected(text: str, kind: TextKind) -> None:
    """FR-PROF-1, spec 7.2, spec 7.8: profanity returns text.profanity across all text kinds."""
    verdict = await check_text(text, kind)
    assert verdict == TextVerdict(ok=False, code="text.profanity")


async def test_impersonation_uses_configured_app_name_and_reserved_terms(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-PROF-1: reserved staff terms and APP_NAME impersonation return text.impersonation."""
    monkeypatch.setattr(settings, "APP_NAME", "RenamedApp")

    for bad_name in ("RenamedApp", "Renamed App Team", "M0derator", "Official Admin", "Support"):
        verdict = await check_text(bad_name, TextKind.DISPLAY_NAME)
        assert verdict == TextVerdict(ok=False, code="text.impersonation"), bad_name

    assert (await check_text("RenamedApp Official", TextKind.CIRCLE_TITLE)) == TextVerdict(
        ok=False, code="text.impersonation"
    )
    assert (await check_text("RenamedApp support here", TextKind.STATUS)) == TextVerdict(
        ok=False, code="text.impersonation"
    )
    assert (await check_text("Just chilling tonight", TextKind.STATUS)) == TextVerdict(ok=True, code=None)


async def test_custom_wordlist_file_and_swappable_moderator(tmp_path: Path) -> None:
    """FR-PROF-1: word list is configurable and TextModerator is swappable."""
    wordlist = tmp_path / "words.txt"
    wordlist.write_text("# test list\nbadword\n", encoding="utf-8")
    moderator = WordListTextModerator(wordlist_path=wordlist)

    assert (await check_text("badword", TextKind.DISPLAY_NAME, moderator=moderator)) == TextVerdict(
        ok=False, code="text.profanity"
    )
    assert (await check_text("friendly", TextKind.DISPLAY_NAME, moderator=moderator)) == TextVerdict(
        ok=True, code=None
    )


async def test_ensure_clean_text_returns_field_level_422_error() -> None:
    """FR-PROF-1: rejected text maps to 422 validation_failed with a field-level message key."""
    app = FastAPI()
    app.add_middleware(RequestContextMiddleware)
    install_error_handlers(app)

    class Payload(BaseModel):
        display_name: str

    @app.post("/check")
    async def check_endpoint(body: Payload) -> dict[str, str]:
        await ensure_clean_text(body.display_name, kind=TextKind.DISPLAY_NAME, field="display_name")
        return {"display_name": body.display_name}

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        profane = await client.post("/check", json={"display_name": "shithead"})
        assert profane.status_code == 422
        assert profane.json()["error"]["code"] == "validation_failed"
        assert profane.json()["error"]["fields"] == [{"field": "display_name", "code": "text.profanity"}]

        impersonator = await client.post("/check", json={"display_name": "Official Staff"})
        assert impersonator.status_code == 422
        assert impersonator.json()["error"]["fields"] == [
            {"field": "display_name", "code": "text.impersonation"}
        ]

        clean = await client.post("/check", json={"display_name": "Ada"})
        assert clean.status_code == 200
