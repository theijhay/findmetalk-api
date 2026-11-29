"""Unit tests for disposable email domain matching and configuration (FR-AUTH-6, SAFE-7)."""

from pathlib import Path

import pytest

from api.utils.settings import Settings, settings
from api.v1.services.auth.disposable_email import is_disposable_email, load_disposable_domains

_REQUIRED = {"DB_URL": "postgresql://u:p@h/d", "REDIS_URL": "redis://h:6379/0"}


def test_default_disposable_domain_list_matches_exact_and_subdomains() -> None:
    """FR-AUTH-6, SAFE-7: bundled list matches exact domains, case variants and subdomains."""
    domains = load_disposable_domains()
    assert "mailinator.com" in domains
    assert is_disposable_email("person@mailinator.com")
    assert is_disposable_email("Person@MAILINATOR.COM")
    assert is_disposable_email("person@sub.mailinator.com")
    assert not is_disposable_email("person@example.com")
    assert not is_disposable_email("person@notmailinator.com")


def test_disposable_domain_file_reloads_when_updated_without_code_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FR-AUTH-6, SAFE-7: updating the domain list file takes effect immediately."""
    domains_file = tmp_path / "domains.txt"
    domains_file.write_text("# comment line\n\ntemp.example\n", encoding="utf-8")
    monkeypatch.setattr(settings, "DISPOSABLE_EMAIL_DOMAINS_PATH", str(domains_file))

    assert is_disposable_email("a@temp.example")
    assert not is_disposable_email("a@burn.example")

    domains_file.write_text("# updated\ntemp.example\nburn.example # inline comment\n", encoding="utf-8")
    assert is_disposable_email("a@burn.example")
    assert is_disposable_email("a@box.burn.example")


def test_disposable_email_mode_setting_rejects_unknown_values() -> None:
    """FR-AUTH-6: DISPOSABLE_EMAIL_MODE accepts only block or flag."""
    assert Settings.model_validate(_REQUIRED).DISPOSABLE_EMAIL_MODE == "block"
    assert (
        Settings.model_validate({**_REQUIRED, "DISPOSABLE_EMAIL_MODE": "flag"}).DISPOSABLE_EMAIL_MODE
        == "flag"
    )
    with pytest.raises(ValueError):
        Settings.model_validate({**_REQUIRED, "DISPOSABLE_EMAIL_MODE": "ignore"})
