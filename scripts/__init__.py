"""Repo tooling run from CI, not part of the shipped integration.

This file exists so `scripts/` is a package: `tests/test_calver_version.py`
imports `scripts.calver_version`, and without it `mypy .` sees the same file
under two module names and refuses to check the tree.
"""
