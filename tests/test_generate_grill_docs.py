"""Tests for scripts/generate_grill_docs.py."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from pytboss import grills

from scripts import generate_grill_docs
from scripts.generate_grill_docs import format_model, normalize_image_url


def _make_grill(name: str, image_url: object) -> grills.Grill:
    base = next(iter(grills.get_grills()))
    return replace(base, name=name, json={"image_url": image_url})


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://example.com/a.png", "https://example.com/a.png"),
        ("http://example.com/a.png", "http://example.com/a.png"),
        ("Https://example.com/a.png", "https://example.com/a.png"),
        ("hthttps://example.com/a.png", "https://example.com/a.png"),
        ("hthttp://example.com/a.png", "http://example.com/a.png"),
        ("  HTHTTPS://example.com/a.png  ", "https://example.com/a.png"),
        ("", None),
        ("   ", None),
        (None, None),
        ("ftp://example.com/a.png", None),
        ("javascript:alert(1)", None),
        ("not-a-url", None),
    ],
)
def test_normalize_image_url(raw: str | None, expected: str | None) -> None:
    """Normalize valid HTTP(S) URLs and reject invalid values."""
    assert normalize_image_url(raw) == expected


def test_normalize_image_url_rejects_non_string() -> None:
    """Return None when the vendor field is not a string."""
    assert normalize_image_url(123) is None  # type: ignore[arg-type]


def test_format_model_links_valid_url() -> None:
    """Format a Markdown link when the grill has a recoverable HTTP(S) URL."""
    grill = _make_grill("PB0820SPW", "hthttps://example.com/PB820SPW.png")
    assert format_model(grill) == "[PB0820SPW](https://example.com/PB820SPW.png)"


def test_format_model_omits_invalid_url() -> None:
    """Return the plain model name when the URL is missing or unsupported."""
    assert format_model(_make_grill("PB0820SPW", None)) == "PB0820SPW"
    assert format_model(_make_grill("PB0820SPW", "ftp://example.com/a.png")) == (
        "PB0820SPW"
    )
    assert format_model(_make_grill("PB0820SPW", 123)) == "PB0820SPW"


def test_all_supported_grills_normalize_to_http_urls() -> None:
    """Every supported grill in pytboss normalizes to a valid HTTP(S) URL."""
    for grill in grills.get_grills():
        url = normalize_image_url(grill.json.get("image_url"))
        assert url is not None and url.startswith(("http://", "https://")), (
            f"{grill.name} has unrecoverable image_url: {grill.json.get('image_url')!r}"
        )


def test_main_writes_normalized_docs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Generate SUPPORTED_GRILLS.md with normalized image links."""
    output = tmp_path / "SUPPORTED_GRILLS.md"
    synthetic = [
        _make_grill("ModelA", "hthttps://example.com/a.png"),
        _make_grill("ModelB", "Https://example.com/b.png"),
        _make_grill("ModelC", None),
    ]
    monkeypatch.setattr(generate_grill_docs, "OUTPUT", output)
    monkeypatch.setattr(generate_grill_docs.grills, "get_grills", lambda: synthetic)

    generate_grill_docs.main()

    content = output.read_text()
    assert "[ModelA](https://example.com/a.png)" in content
    assert "[ModelB](https://example.com/b.png)" in content
    assert "| ModelC |" in content
    assert "hthttps://" not in content
    assert "Https://" not in content
