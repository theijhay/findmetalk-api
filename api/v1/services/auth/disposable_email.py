"""Disposable email domain lookup loaded from an editable text file (FR-AUTH-6, SAFE-7)."""

from pathlib import Path

from api.utils.settings import settings

_REPO_ROOT = Path(__file__).resolve().parents[4]
_cache_key: tuple[Path, int, int] | None = None
_cached_domains: frozenset[str] = frozenset()


def _resolve_domains_path() -> Path:
    configured = Path(settings.DISPOSABLE_EMAIL_DOMAINS_PATH)
    return configured if configured.is_absolute() else (_REPO_ROOT / configured)


def load_disposable_domains() -> frozenset[str]:
    global _cache_key, _cached_domains
    path = _resolve_domains_path()
    stat = path.stat()
    key = (path, stat.st_mtime_ns, stat.st_size)
    if _cache_key == key:
        return _cached_domains
    domains: set[str] = set()
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.split("#", 1)[0].strip().lower().rstrip(".")
        if line:
            domains.add(line)
    _cached_domains = frozenset(domains)
    _cache_key = key
    return _cached_domains


def is_disposable_email(email: str) -> bool:
    _, separator, domain = email.strip().lower().partition("@")
    if not separator or not domain:
        return False
    domain = domain.rstrip(".")
    domains = load_disposable_domains()
    labels = domain.split(".")
    for index in range(len(labels) - 1):
        candidate = ".".join(labels[index:])
        if candidate in domains:
            return True
    return False
