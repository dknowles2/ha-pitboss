"""Tools that CI runs. They are not part of the released integration.

This file makes `scripts/` a package. `tests/test_calver_version.py` imports
`scripts.calver_version`. Without this file, `mypy .` finds the same file with
two module names and stops with an error.
"""
