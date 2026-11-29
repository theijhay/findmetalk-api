"""Profanity and impersonation checks for user-entered text (FR-PROF-1, spec 7.2, spec 7.8)."""

import re
import unicodedata
from pathlib import Path
from typing import Protocol

from api.core.errors import raise_validation_error
from api.utils.settings import settings
from api.v1.schemas.safety.text import TextKind, TextVerdict

_REPO_ROOT = Path(__file__).resolve().parents[4]
_DEFAULT_WORDLIST_PATH = _REPO_ROOT / "api" / "data" / "profanity_words.txt"

_LEET_MAP = str.maketrans(
    {
        "0": "o",
        "1": "i",
        "3": "e",
        "4": "a",
        "5": "s",
        "7": "t",
        "@": "a",
        "$": "s",
    }
)
_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060\ufeff]")
_TOKEN_RE = re.compile(r"[a-z0-9]+")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")

_RESERVED_IMPERSONATION_TOKENS = frozenset(
    {
        "admin",
        "administrator",
        "moderator",
        "mod",
        "staff",
        "support",
        "official",
        "system",
        "helpdesk",
        "owner",
        "olystique",
    }
)

_STATUS_IMPERSONATION_PHRASES = (
    "official staff",
    "official support",
    "official moderator",
    "official admin",
    "i am admin",
    "i am staff",
    "i am a moderator",
)

_wordlist_cache_key: tuple[Path, int, int] | None = None
_wordlist_cache: frozenset[str] = frozenset()


def _normalize_text(value: str) -> str:
    cleaned = _ZERO_WIDTH_RE.sub("", unicodedata.normalize("NFKC", value))
    decomposed = unicodedata.normalize("NFKD", cleaned)
    ascii_folded = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return ascii_folded.casefold().translate(_LEET_MAP)


def _tokens(normalized: str) -> list[str]:
    return _TOKEN_RE.findall(normalized)


def _collapsed(normalized: str) -> str:
    return _NON_ALNUM_RE.sub("", normalized)


def load_profanity_words(path: Path = _DEFAULT_WORDLIST_PATH) -> frozenset[str]:
    global _wordlist_cache_key, _wordlist_cache
    stat = path.stat()
    key = (path, stat.st_mtime_ns, stat.st_size)
    if _wordlist_cache_key == key:
        return _wordlist_cache
    words: set[str] = set()
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        word = raw_line.split("#", 1)[0].strip().casefold()
        if word:
            words.add(word)
    _wordlist_cache = frozenset(words)
    _wordlist_cache_key = key
    return _wordlist_cache


class TextModerator(Protocol):
    async def check(self, text: str, kind: TextKind) -> TextVerdict: ...


class WordListTextModerator:
    """Word-list profanity and reserved-term impersonation checker."""

    def __init__(self, wordlist_path: Path = _DEFAULT_WORDLIST_PATH) -> None:
        self._wordlist_path = wordlist_path

    async def check(self, text: str, kind: TextKind) -> TextVerdict:
        normalized = _normalize_text(text)
        tokens = _tokens(normalized)
        collapsed = _collapsed(normalized)

        words = load_profanity_words(self._wordlist_path)
        if any(token in words for token in tokens):
            return TextVerdict(ok=False, code="text.profanity")
        # Catch single-word separator obfuscations like "f.u.c.k" where every
        # separated fragment is one character.
        if tokens and all(len(token) == 1 for token in tokens) and collapsed in words:
            return TextVerdict(ok=False, code="text.profanity")

        if self._is_impersonation(normalized, tokens, collapsed, kind):
            return TextVerdict(ok=False, code="text.impersonation")

        return TextVerdict(ok=True, code=None)

    def _is_impersonation(self, normalized: str, tokens: list[str], collapsed: str, kind: TextKind) -> bool:
        app_collapsed = _collapsed(_normalize_text(settings.APP_NAME))
        if kind in (TextKind.DISPLAY_NAME, TextKind.CIRCLE_TITLE):
            if app_collapsed and app_collapsed in collapsed:
                return True
            if any(token in _RESERVED_IMPERSONATION_TOKENS for token in tokens):
                return True
            return False

        # Status lines may mention topics neutrally, so only block explicit
        # brand-plus-staff or official-role claims.
        joined = " ".join(tokens)
        if any(phrase in joined for phrase in _STATUS_IMPERSONATION_PHRASES):
            return True
        if app_collapsed and app_collapsed in collapsed:
            if any(token in _RESERVED_IMPERSONATION_TOKENS for token in tokens):
                return True
        return False


_default_moderator: TextModerator = WordListTextModerator()


def get_text_moderator() -> TextModerator:
    return _default_moderator


async def check_text(text: str, kind: TextKind, *, moderator: TextModerator | None = None) -> TextVerdict:
    checker = moderator or get_text_moderator()
    return await checker.check(text, kind)


async def ensure_clean_text(
    text: str, *, kind: TextKind, field: str, moderator: TextModerator | None = None
) -> None:
    verdict = await check_text(text, kind, moderator=moderator)
    if not verdict.ok and verdict.code is not None:
        raise_validation_error([(field, verdict.code)])
