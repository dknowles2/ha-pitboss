"""Tests for integration translation coverage and consistency."""

from __future__ import annotations

import ast
import json
import string
from dataclasses import dataclass
from pathlib import Path

import pytest

from custom_components.pitboss import PLATFORMS
from custom_components.pitboss.const import DOMAIN
from custom_components.pitboss.services import BLOCKING_ERRORS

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


def _call_name(node: ast.Call) -> str:
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return ""


def _extract_string_values(node: ast.expr) -> set[str] | None:
    """Extract all literal string values, or None if any branch is dynamic."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return {node.value}
    if isinstance(node, ast.IfExp):
        body = _extract_string_values(node.body)
        orelse = _extract_string_values(node.orelse)
        if body is None or orelse is None:
            return None
        return body | orelse
    return None


def _extract_dict_keys(node: ast.expr) -> set[str] | None:
    """Extract literal string keys from a dict expression, or None if dynamic."""
    if not isinstance(node, ast.Dict):
        return None
    keys: set[str] = set()
    for key in node.keys:
        if not isinstance(key, ast.Constant) or not isinstance(key.value, str):
            return None
        keys.add(key.value)
    return keys


def _is_domain_expr(node: ast.expr) -> bool:
    if isinstance(node, ast.Name) and node.id == "DOMAIN":
        return True
    return isinstance(node, ast.Constant) and node.value == DOMAIN


def _is_blocking_errors_items(node: ast.expr) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "BLOCKING_ERRORS"
        and node.func.attr == "items"
    )


def _merge_scopes(
    scopes: list[dict[str, set[str] | None]],
) -> dict[str, set[str] | None]:
    """Merge variable bindings from multiple control-flow branches."""
    if not scopes:
        return {}
    merged: dict[str, set[str] | None] = {}
    all_names = {name for scope in scopes for name in scope}
    for name in all_names:
        if not all(name in scope for scope in scopes):
            merged[name] = None
            continue
        combined: set[str] = set()
        for scope in scopes:
            val = scope[name]
            if val is None:
                merged[name] = None
                break
            combined |= val
        else:
            merged[name] = combined
    return merged


class _ExceptionVisitor(ast.NodeVisitor):
    """Scope-aware visitor checking every HomeAssistantError subclass call."""

    def __init__(self, path: Path, en_exceptions: dict[str, dict[str, str]]) -> None:
        self.path = path
        self.en_exceptions = en_exceptions
        self.used_keys: set[str] = set()
        # Stack of local variable bindings per lexical scope.
        # Value is a set of possible literal keys, or None if dynamic/unresolvable.
        self._scopes: list[dict[str, set[str] | None]] = [{}]

    def _current_scope(self) -> dict[str, set[str] | None]:
        return self._scopes[-1]

    def _invalidate_target(self, target: ast.expr) -> None:
        scope = self._current_scope()
        for child in ast.walk(target):
            if isinstance(child, ast.Name):
                scope[child.id] = None

    def _visit_stmts(self, stmts: list[ast.stmt]) -> None:
        for stmt in stmts:
            self.visit(stmt)

    def _visit_function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        for dec in node.decorator_list:
            self.visit(dec)
        for default in node.args.defaults:
            self.visit(default)
        for kw_default in node.args.kw_defaults:
            if kw_default is not None:
                self.visit(kw_default)
        # Bind parameters as dynamic so they shadow module-level names.
        param_scope: dict[str, set[str] | None] = {
            arg.arg: None
            for arg in (
                *node.args.posonlyargs,
                *node.args.args,
                *node.args.kwonlyargs,
            )
        }
        if node.args.vararg is not None:
            param_scope[node.args.vararg.arg] = None
        if node.args.kwarg is not None:
            param_scope[node.args.kwarg.arg] = None
        self._scopes.append(param_scope)
        try:
            self._visit_stmts(node.body)
        finally:
            self._scopes.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_function(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_function(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        for dec in node.decorator_list:
            self.visit(dec)
        for base in node.bases:
            self.visit(base)
        for kw in node.keywords:
            self.visit(kw.value)
        self._scopes.append({})
        try:
            self._visit_stmts(node.body)
        finally:
            self._scopes.pop()

    def visit_Assign(self, node: ast.Assign) -> None:
        self.visit(node.value)
        values = _extract_string_values(node.value)
        scope = self._current_scope()
        for target in node.targets:
            if isinstance(target, ast.Name):
                scope[target.id] = values
            else:
                self._invalidate_target(target)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if node.value is None:
            return
        self.visit(node.value)
        if isinstance(node.target, ast.Name):
            self._current_scope()[node.target.id] = _extract_string_values(node.value)
        else:
            self._invalidate_target(node.target)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        self.visit(node.value)
        self._invalidate_target(node.target)

    def visit_NamedExpr(self, node: ast.NamedExpr) -> None:
        self.visit(node.value)
        self._current_scope()[node.target.id] = _extract_string_values(node.value)

    def visit_If(self, node: ast.If) -> None:
        self.visit(node.test)
        before = dict(self._current_scope())

        self._scopes[-1] = dict(before)
        self._visit_stmts(node.body)
        after_body = self._scopes[-1]

        self._scopes[-1] = dict(before)
        self._visit_stmts(node.orelse)
        after_else = self._scopes[-1]

        self._scopes[-1] = _merge_scopes([after_body, after_else])

    def _visit_for_loop(self, node: ast.For | ast.AsyncFor) -> None:
        self.visit(node.iter)
        before = dict(self._current_scope())

        body_scope = dict(before)
        self._scopes[-1] = body_scope
        if (
            isinstance(node, ast.For)
            and _is_blocking_errors_items(node.iter)
            and "BLOCKING_ERRORS" not in before
            and isinstance(node.target, ast.Tuple)
            and len(node.target.elts) == 2
            and isinstance(node.target.elts[1], ast.Name)
        ):
            self._invalidate_target(node.target.elts[0])
            body_scope[node.target.elts[1].id] = set(BLOCKING_ERRORS.values())
        else:
            self._invalidate_target(node.target)
        self._visit_stmts(node.body)
        after_body = self._scopes[-1]

        self._scopes[-1] = dict(before)
        self._visit_stmts(node.orelse)
        after_else = self._scopes[-1]

        self._scopes[-1] = _merge_scopes([before, after_body, after_else])

    def visit_For(self, node: ast.For) -> None:
        self._visit_for_loop(node)

    def visit_AsyncFor(self, node: ast.AsyncFor) -> None:
        self._visit_for_loop(node)

    def visit_While(self, node: ast.While) -> None:
        self.visit(node.test)
        before = dict(self._current_scope())

        self._scopes[-1] = dict(before)
        self._visit_stmts(node.body)
        after_body = self._scopes[-1]

        self._scopes[-1] = dict(before)
        self._visit_stmts(node.orelse)
        after_else = self._scopes[-1]

        self._scopes[-1] = _merge_scopes([before, after_body, after_else])

    def _visit_with(self, node: ast.With | ast.AsyncWith) -> None:
        for item in node.items:
            self.visit(item.context_expr)
            if item.optional_vars is not None:
                self._invalidate_target(item.optional_vars)
        self._visit_stmts(node.body)

    def visit_With(self, node: ast.With) -> None:
        self._visit_with(node)

    def visit_AsyncWith(self, node: ast.AsyncWith) -> None:
        self._visit_with(node)

    def _visit_try(self, node: ast.Try | ast.TryStar) -> None:
        before = dict(self._current_scope())

        self._scopes[-1] = dict(before)
        self._visit_stmts(node.body)
        after_body = self._scopes[-1]

        handler_entry = _merge_scopes([before, after_body])
        branch_ends: list[dict[str, set[str] | None]] = []

        if node.orelse:
            self._scopes[-1] = dict(after_body)
            self._visit_stmts(node.orelse)
            branch_ends.append(self._scopes[-1])
        else:
            branch_ends.append(after_body)

        for handler in node.handlers:
            self._scopes[-1] = dict(handler_entry)
            if handler.name is not None:
                self._scopes[-1][handler.name] = None
            self._visit_stmts(handler.body)
            branch_ends.append(self._scopes[-1])

        self._scopes[-1] = _merge_scopes(branch_ends)
        if node.finalbody:
            self._visit_stmts(node.finalbody)

    def visit_Try(self, node: ast.Try) -> None:
        self._visit_try(node)

    def visit_TryStar(self, node: ast.TryStar) -> None:
        self._visit_try(node)

    def visit_Match(self, node: ast.Match) -> None:
        self.visit(node.subject)
        before = dict(self._current_scope())
        branch_ends: list[dict[str, set[str] | None]] = [before]
        for case in node.cases:
            self._scopes[-1] = dict(before)
            if case.guard is not None:
                self.visit(case.guard)
            self._visit_stmts(case.body)
            branch_ends.append(self._scopes[-1])
        self._scopes[-1] = _merge_scopes(branch_ends)

    def visit_Call(self, node: ast.Call) -> None:
        self.generic_visit(node)
        func_name = _call_name(node)
        if func_name not in HA_ERROR_CLASSES:
            return
        loc = f"{self.path.name}:{node.lineno}"
        assert not node.args, f"{loc} passes positional message to {func_name}"
        assert all(kw.arg is not None for kw in node.keywords), (
            f"{loc} passes **kwargs to {func_name}"
        )
        kw_map = {kw.arg: kw.value for kw in node.keywords}
        assert "translation_domain" in kw_map, (
            f"{loc} {func_name} missing translation_domain"
        )
        assert _is_domain_expr(kw_map["translation_domain"]), (
            f"{loc} {func_name} translation_domain is not DOMAIN"
        )
        assert "translation_key" in kw_map, f"{loc} {func_name} missing translation_key"

        key_node = kw_map["translation_key"]
        keys = _extract_string_values(key_node)
        if keys is None and isinstance(key_node, ast.Name):
            keys = self._current_scope().get(key_node.id)
        assert keys, f"{loc} could not resolve translation_key"

        if "translation_placeholders" in kw_map:
            passed_placeholders = _extract_dict_keys(kw_map["translation_placeholders"])
            assert passed_placeholders is not None, (
                f"{loc} dynamic translation_placeholders"
            )
        else:
            passed_placeholders = set()

        for key in keys:
            assert key in self.en_exceptions, f"{loc} unknown exception key {key!r}"
            self.used_keys.add(key)
            expected = _placeholders(self.en_exceptions[key]["message"])
            assert passed_placeholders == expected, (
                f"{loc} {key!r} placeholders {passed_placeholders} != {expected}"
            )


def _assign_target_and_value(
    stmt: ast.stmt,
) -> tuple[list[ast.expr], ast.expr] | None:
    if isinstance(stmt, ast.Assign):
        return stmt.targets, stmt.value
    if isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
        return [stmt.target], stmt.value
    return None


@dataclass(frozen=True)
class _EntityPathState:
    key: tuple[str, int] | None = None
    placeholders: tuple[frozenset[str], int] | None = None


def _eval_entity_stmts(
    path: Path,
    stmts: list[ast.stmt],
    states: list[_EntityPathState],
) -> list[_EntityPathState]:
    """Symbolically track (translation_key, placeholders) along execution paths."""
    current = list(states)
    for stmt in stmts:
        if parsed := _assign_target_and_value(stmt):
            targets, value = parsed
            for target in targets:
                if (
                    isinstance(target, ast.Attribute)
                    and target.attr == "_attr_translation_key"
                ):
                    keys = _extract_string_values(value)
                    assert keys and len(keys) == 1, (
                        f"{path.name}:{stmt.lineno} dynamic _attr_translation_key"
                    )
                    key = next(iter(keys))
                    current = [
                        _EntityPathState(
                            key=(key, stmt.lineno), placeholders=s.placeholders
                        )
                        for s in current
                    ]
                elif (
                    isinstance(target, ast.Attribute)
                    and target.attr == "_attr_translation_placeholders"
                ):
                    ph = _extract_dict_keys(value)
                    assert ph is not None, (
                        f"{path.name}:{stmt.lineno} dynamic placeholders"
                    )
                    current = [
                        _EntityPathState(
                            key=s.key,
                            placeholders=(frozenset(ph), stmt.lineno),
                        )
                        for s in current
                    ]
        elif isinstance(stmt, ast.If):
            then_states = _eval_entity_stmts(path, stmt.body, current)
            else_states = _eval_entity_stmts(path, stmt.orelse, current)
            current = then_states + else_states
        elif isinstance(stmt, (ast.Try, ast.TryStar)):
            body_states = _eval_entity_stmts(path, stmt.body, current)
            out: list[_EntityPathState] = (
                _eval_entity_stmts(path, stmt.orelse, body_states)
                if stmt.orelse
                else list(body_states)
            )
            handler_entry = list(dict.fromkeys(current + body_states))
            for handler in stmt.handlers:
                out.extend(_eval_entity_stmts(path, handler.body, handler_entry))
            current = (
                _eval_entity_stmts(path, stmt.finalbody, out) if stmt.finalbody else out
            )
        elif isinstance(stmt, ast.Match):
            out = []
            for case in stmt.cases:
                out.extend(_eval_entity_stmts(path, case.body, current))
            current = out or current
        elif isinstance(stmt, (ast.For, ast.AsyncFor, ast.While)):
            body_states = _eval_entity_stmts(path, stmt.body, current)
            else_states = _eval_entity_stmts(path, stmt.orelse, current)
            current = current + body_states + else_states
        elif isinstance(stmt, (ast.With, ast.AsyncWith)):
            current = _eval_entity_stmts(path, stmt.body, current)
        current = list(dict.fromkeys(current))
    return current


def _collect_entity_sites(path: Path) -> list[tuple[str, set[str], int]]:
    """Collect every (translation_key, placeholders, lineno) site in a platform file."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    sites: list[tuple[str, set[str], int]] = []

    def _visit_class(node: ast.ClassDef) -> None:
        class_state = _EntityPathState()
        for item in node.body:
            if parsed := _assign_target_and_value(item):
                targets, value = parsed
                for target in targets:
                    if (
                        isinstance(target, ast.Name)
                        and target.id == "_attr_translation_key"
                    ):
                        keys = _extract_string_values(value)
                        assert keys and len(keys) == 1, (
                            f"{path.name}:{item.lineno} dynamic _attr_translation_key"
                        )
                        class_state = _EntityPathState(
                            key=(next(iter(keys)), item.lineno),
                            placeholders=class_state.placeholders,
                        )
                    elif (
                        isinstance(target, ast.Name)
                        and target.id == "_attr_translation_placeholders"
                    ):
                        ph = _extract_dict_keys(value)
                        assert ph is not None, (
                            f"{path.name}:{item.lineno} dynamic placeholders"
                        )
                        class_state = _EntityPathState(
                            key=class_state.key,
                            placeholders=(frozenset(ph), item.lineno),
                        )

        end_states: list[_EntityPathState] = []
        has_methods = False
        for item in node.body:
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                has_methods = True
                end_states.extend(_eval_entity_stmts(path, item.body, [class_state]))
            elif isinstance(item, ast.ClassDef):
                _visit_class(item)

        final_states = end_states if has_methods else [class_state]
        for state in dict.fromkeys(final_states):
            if state.key is not None:
                key, lineno = state.key
                ph_set = set(state.placeholders[0]) if state.placeholders else set()
                sites.append((key, ph_set, lineno))
            elif state.placeholders is not None:
                _, lineno = state.placeholders
                pytest.fail(
                    f"{path.name}:{lineno} _attr_translation_placeholders without key"
                )

    for stmt in tree.body:
        if isinstance(stmt, ast.ClassDef):
            _visit_class(stmt)
        elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for state in _eval_entity_stmts(path, stmt.body, [_EntityPathState()]):
                if state.key is not None:
                    key, lineno = state.key
                    ph_set = set(state.placeholders[0]) if state.placeholders else set()
                    sites.append((key, ph_set, lineno))
                elif state.placeholders is not None:
                    _, lineno = state.placeholders
                    pytest.fail(
                        f"{path.name}:{lineno} _attr_translation_placeholders without key"
                    )

    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _call_name(node).endswith(
            "EntityDescription"
        ):
            assert all(kw.arg is not None for kw in node.keywords), (
                f"{path.name}:{node.lineno} passes **kwargs to EntityDescription"
            )
            kw_map = {kw.arg: kw.value for kw in node.keywords}
            if "translation_key" in kw_map:
                keys = _extract_string_values(kw_map["translation_key"])
                assert keys and len(keys) == 1, (
                    f"{path.name}:{node.lineno} dynamic EntityDescription key"
                )
                key = next(iter(keys))
                if "translation_placeholders" in kw_map:
                    ph = _extract_dict_keys(kw_map["translation_placeholders"])
                    assert ph is not None, (
                        f"{path.name}:{node.lineno} dynamic placeholders"
                    )
                else:
                    ph = set()
                sites.append((key, ph, node.lineno))

    return sites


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
    entity_modules = {f"{platform.value}.py" for platform in PLATFORMS} | {"entity.py"}
    for path in sorted(INTEGRATION_DIR.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.stmt) and (
                parsed := _assign_target_and_value(node)
            ):
                targets, _ = parsed
                for target in targets:
                    if (
                        isinstance(target, ast.Attribute)
                        and target.attr == "_attr_name"
                    ) or (isinstance(target, ast.Name) and target.id == "_attr_name"):
                        pytest.fail(f"{path.name}:{node.lineno} sets _attr_name")
            elif isinstance(node, ast.ClassDef) and path.name in entity_modules:
                for item in node.body:
                    if isinstance(
                        item, (ast.FunctionDef, ast.AsyncFunctionDef)
                    ) and item.name in {"name", "_attr_name"}:
                        pytest.fail(
                            f"{path.name}:{item.lineno} defines "
                            f"{node.name}.{item.name}()"
                        )
            elif isinstance(node, ast.Call):
                func_name = _call_name(node)
                if func_name.endswith("EntityDescription"):
                    assert all(kw.arg is not None for kw in node.keywords), (
                        f"{path.name}:{node.lineno} passes **kwargs to {func_name}"
                    )
                    for kw in node.keywords:
                        if kw.arg == "name":
                            pytest.fail(
                                f"{path.name}:{node.lineno} sets {func_name}(name=...)"
                            )


def test_all_ha_exceptions_use_translation_keys() -> None:
    """Every HomeAssistantError subclass uses DOMAIN, valid key, and placeholders."""
    en_exceptions = _load_translations(TRANSLATIONS_DIR / "en.json").get(
        "exceptions", {}
    )
    used_keys: set[str] = set()

    for path in sorted(INTEGRATION_DIR.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        visitor = _ExceptionVisitor(path, en_exceptions)
        visitor.visit(tree)
        used_keys |= visitor.used_keys

    unused = sorted(set(en_exceptions) - used_keys)
    assert not unused, f"en.json has unused exception keys: {unused}"


def test_all_entity_translation_keys_defined() -> None:
    """Every entity translation_key and placeholder in PLATFORMS matches en.json."""
    en_entity = _load_translations(TRANSLATIONS_DIR / "en.json").get("entity", {})
    platform_names = {platform.value for platform in PLATFORMS}
    assert set(en_entity) == platform_names, (
        f"en.json entity platforms {sorted(en_entity)} != {sorted(platform_names)}"
    )

    for platform_name in sorted(platform_names):
        platform_keys = en_entity[platform_name]
        path = INTEGRATION_DIR / f"{platform_name}.py"
        assert path.exists(), f"Missing platform file for {platform_name}"
        sites = _collect_entity_sites(path)
        found_keys = {key for key, _, _ in sites}

        unknown = sorted(found_keys - set(platform_keys))
        unused = sorted(set(platform_keys) - found_keys)
        assert not unknown, (
            f"{platform_name}.py uses undefined translation keys: {unknown}"
        )
        assert not unused, f"en.json has unused entity.{platform_name} keys: {unused}"
        for key, actual, lineno in sites:
            expected = _placeholders(platform_keys[key]["name"])
            assert actual == expected, (
                f"{platform_name}.py:{lineno} entity {key!r} placeholders "
                f"{actual} != {expected}"
            )


def test_blocking_errors_keys_defined() -> None:
    """Every BLOCKING_ERRORS translation key exists in en.json."""
    en_exceptions = _load_translations(TRANSLATIONS_DIR / "en.json").get(
        "exceptions", {}
    )
    for field, key in BLOCKING_ERRORS.items():
        assert key in en_exceptions, f"BLOCKING_ERRORS[{field!r}]={key!r} missing"
