"""Tests for integration translation coverage and consistency."""

from __future__ import annotations

import ast
import json
import string
from pathlib import Path

import pytest

INTEGRATION_DIR = (
    Path(__file__).resolve().parent.parent / "custom_components" / "pitboss"
)
TRANSLATIONS_DIR = INTEGRATION_DIR / "translations"

HA_ERROR_CLASSES = {
    "HomeAssistantError",
    "ServiceValidationError",
    "ConfigEntryError",
    "ConfigEntryNotReady",
    "ConfigEntryAuthFailed",
    "UpdateFailed",
}


def _flatten(data: dict, prefix: str = "") -> dict[str, str]:
    result: dict[str, str] = {}
    for key, value in data.items():
        path = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            result.update(_flatten(value, path))
        else:
            assert isinstance(value, str), f"Expected string at {path}"
            result[path] = value
    return result


def _placeholders(template: str) -> set[str]:
    formatter = string.Formatter()
    return {
        field_name
        for _, field_name, _, _ in formatter.parse(template)
        if field_name is not None
    }


def _load_translations(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "locale_path",
    sorted(p for p in TRANSLATIONS_DIR.glob("*.json") if p.name != "en.json"),
    ids=lambda p: p.name,
)
def test_locale_matches_english_keys_and_placeholders(locale_path: Path) -> None:
    """Every locale file has the same keys and placeholders as en.json."""
    en_flat = _flatten(_load_translations(TRANSLATIONS_DIR / "en.json"))
    loc_flat = _flatten(_load_translations(locale_path))

    missing = sorted(set(en_flat) - set(loc_flat))
    extra = sorted(set(loc_flat) - set(en_flat))
    assert not missing, f"{locale_path.name} is missing keys: {missing}"
    assert not extra, f"{locale_path.name} has unknown keys: {extra}"

    for key, en_value in en_flat.items():
        assert _placeholders(loc_flat[key]) == _placeholders(en_value), (
            f"{locale_path.name} placeholder mismatch at {key}"
        )


def test_no_raw_entity_names() -> None:
    """Entities use translation_key instead of hard-coded English names."""
    for path in sorted(INTEGRATION_DIR.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if (
                        isinstance(target, ast.Attribute)
                        and target.attr == "_attr_name"
                    ):
                        pytest.fail(f"{path.name}:{node.lineno} sets _attr_name")
                    if isinstance(target, ast.Name) and target.id == "_attr_name":
                        pytest.fail(f"{path.name}:{node.lineno} sets _attr_name")
            if isinstance(node, ast.Call):
                func_name = (
                    node.func.id
                    if isinstance(node.func, ast.Name)
                    else node.func.attr
                    if isinstance(node.func, ast.Attribute)
                    else ""
                )
                if func_name.endswith("EntityDescription"):
                    for kw in node.keywords:
                        if kw.arg == "name":
                            pytest.fail(
                                f"{path.name}:{node.lineno} sets {func_name}(name=...)"
                            )


def test_all_ha_exceptions_use_translation_keys() -> None:
    """Every HomeAssistantError subclass uses translation_domain and translation_key."""
    en_exceptions = _load_translations(TRANSLATIONS_DIR / "en.json").get(
        "exceptions", {}
    )
    for path in sorted(INTEGRATION_DIR.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func_name = (
                node.func.id
                if isinstance(node.func, ast.Name)
                else node.func.attr
                if isinstance(node.func, ast.Attribute)
                else ""
            )
            if func_name not in HA_ERROR_CLASSES:
                continue
            assert not node.args, (
                f"{path.name}:{node.lineno} passes positional message to {func_name}"
            )
            kw_map = {kw.arg: kw.value for kw in node.keywords}
            assert "translation_domain" in kw_map, (
                f"{path.name}:{node.lineno} {func_name} missing translation_domain"
            )
            assert "translation_key" in kw_map, (
                f"{path.name}:{node.lineno} {func_name} missing translation_key"
            )
            key_node = kw_map["translation_key"]
            if isinstance(key_node, ast.Constant) and isinstance(key_node.value, str):
                assert key_node.value in en_exceptions, (
                    f"{path.name}:{node.lineno} unknown exception key {key_node.value!r}"
                )


def test_all_entity_translation_keys_defined() -> None:
    """Every entity translation_key in platform modules exists in en.json."""
    en_entity = _load_translations(TRANSLATIONS_DIR / "en.json").get("entity", {})
    for platform, platform_keys in en_entity.items():
        path = INTEGRATION_DIR / f"{platform}.py"
        assert path.exists(), f"Missing platform file for {platform}"
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        found_keys: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    is_key = (
                        isinstance(target, ast.Attribute)
                        and target.attr == "_attr_translation_key"
                    ) or (
                        isinstance(target, ast.Name)
                        and target.id == "_attr_translation_key"
                    )
                    if (
                        is_key
                        and isinstance(node.value, ast.Constant)
                        and isinstance(node.value.value, str)
                    ):
                        found_keys.add(node.value.value)
            if isinstance(node, ast.Call):
                func_name = (
                    node.func.id
                    if isinstance(node.func, ast.Name)
                    else node.func.attr
                    if isinstance(node.func, ast.Attribute)
                    else ""
                )
                if not func_name.endswith("EntityDescription"):
                    continue
                for kw in node.keywords:
                    if (
                        kw.arg == "translation_key"
                        and isinstance(kw.value, ast.Constant)
                        and isinstance(kw.value.value, str)
                    ):
                        found_keys.add(kw.value.value)
        unknown = sorted(found_keys - set(platform_keys))
        unused = sorted(set(platform_keys) - found_keys)
        assert not unknown, f"{platform}.py uses undefined translation keys: {unknown}"
        assert not unused, f"en.json has unused entity.{platform} keys: {unused}"


def test_blocking_errors_keys_defined() -> None:
    """Every BLOCKING_ERRORS translation key exists in en.json."""
    from custom_components.pitboss.services import BLOCKING_ERRORS

    en_exceptions = _load_translations(TRANSLATIONS_DIR / "en.json").get(
        "exceptions", {}
    )
    for field, key in BLOCKING_ERRORS.items():
        assert key in en_exceptions, f"BLOCKING_ERRORS[{field!r}]={key!r} missing"
