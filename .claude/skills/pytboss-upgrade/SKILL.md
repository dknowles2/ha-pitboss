---
name: pytboss-upgrade
description: Performs a pytboss dependency upgrade in ha-pitboss — whether opening a new bump PR or finishing a Dependabot PR. Use when bumping pytboss to a new release, auditing upstream protocol and grill-definition changes, syncing both version pins and Bluetooth matchers, verifying the integration against the new release, and writing a thorough PR description so user-facing changes appear in release notes.
---

# Upgrade `pytboss` in ha-pitboss

`ha-pitboss` is a thin Home Assistant shell over
[pytboss](https://github.com/dknowles2/pytboss). Nearly every protocol fix,
transport improvement, and newly supported grill arrives through a `pytboss`
release. A bare "Bump pytboss from X to Y" PR hides real user-facing changes
from reviewers and from release notes — treat every `pytboss` upgrade as a
user-visible change that needs auditing, verification, and a thorough PR
description.

Keep the `pytboss` bump in its own PR, separate from new integration features
that depend on it, and merge in order.

## 1. Establish the version range

Check the currently pinned version in **both** files:

```sh
grep pytboss requirements.txt custom_components/pitboss/manifest.json
```

If finishing a Dependabot PR, check out its branch first (`gh pr checkout <N>`).
Dependabot only updates `requirements.txt` and leaves `manifest.json` behind,
so the two pins will disagree until you fix it.

Confirm the target `<new>` version is published on PyPI / GitHub
(`dknowles2/pytboss`) before proceeding.

## 2. Bump both pins and install the release locally

Update the `pytboss==<new>` pin in **both** files in the same commit:

- `requirements.txt` — what CI installs.
- `custom_components/pitboss/manifest.json` (`requirements` array) — what Home
  Assistant installs for users.

Verify they match:

```sh
grep pytboss requirements.txt custom_components/pitboss/manifest.json
```

Install the updated requirements into the local environment so every check and
diff below runs against the actual new release:

```sh
uv pip install -r requirements.txt
```

## 3. Audit all upstream `pytboss` changes

Inspect every commit and release note between `<old>` and `<new>` in
`dknowles2/pytboss`:

```sh
gh release view <new> -R dknowles2/pytboss
gh api repos/dknowles2/pytboss/compare/<old>...<new> --jq '.commits[] | "\(.sha[0:7]) \(.commit.message | split("\n")[0])"'
```

(If a local checkout exists at `../pytboss`, `git -C ../pytboss log --oneline <old>..<new>` and `git -C ../pytboss diff <old>..<new>` work as well.)

Read the actual diffs for commits that touch protocol parsing, state fields,
commands, transports, control boards, or grill definitions. Do not rely solely
on commit titles or Dependabot's summary.

### Audit grill definition and control board changes

Use two complementary checks — neither alone catches everything:

1. **Table diff via the doc generator** (catches added/removed/renamed models
   and changes to min/max temperature, probe count, lights, primer motor, and
   recipe mode):

   ```sh
   uv run python -m scripts.generate_grill_docs
   git diff docs/SUPPORTED_GRILLS.md
   ```

   Record every added, removed, or modified grill row from this diff for the PR
   description, then **revert `docs/SUPPORTED_GRILLS.md` immediately**:

   ```sh
   git checkout -- docs/SUPPORTED_GRILLS.md
   ```

   **Never commit `docs/SUPPORTED_GRILLS.md` in a version-bump PR.**
   `.github/workflows/update-grill-docs.yml` regenerates and commits it
   automatically on push to `main` whenever `requirements.txt` changes.

2. **Control-board and dual-board diff** (`generate_grill_docs.py` calls
   `grills.get_grills()` with no board filter, which yields one entry per model
   name and hides dual-board additions or board-level changes):

   Check `pytboss`'s grill/board definition files in the upstream compare diff
   (`gh api repos/dknowles2/pytboss/compare/<old>...<new> --jq '.files[].filename'`)
   for:
   - New or removed control boards (e.g., `PBL2`, `LBL`, etc.)
   - Existing models gaining or changing a second control board
   - Changes to board parsing routines, frame offsets, unit conversions,
     `emits()`, `StateDict` keys, or available commands

## 4. Apply any required integration updates

A `pytboss` upgrade is usually pin-only, plus small cleanups directly caused by
the new release:

- **Bluetooth discovery matchers (`manifest.json`)**: If `pytboss` added or
  removed a supported control board, update the `bluetooth` list in
  `custom_components/pitboss/manifest.json` (kept sorted by `local_name`).
  `tests/test_manifest.py` enforces exact parity with `_supported_boards()`.
- **Contract and real-state tests**: Check whether `tests/test_pytboss_contract.py`
  or `tests/test_real_state.py` surface new/renamed `StateDict` keys (for
  example, if a board starts emitting `p3Target`/`p4Target`) or changed parsing
  behavior.
- **Stale comments or workarounds**: Search the repo for comments referencing
  upstream `pytboss` issues, PRs, or unreleased fixes that `<new>` now ships,
  and update or remove them if they are no longer true.
- **User-facing docs (`README.md`)**: If the `pytboss` change alters facts
  stated in `README.md`, update `README.md` in the same PR.

Do **not** bundle new integration features (new entities, services, or config
flow options) into the bump PR; land those in a follow-up PR once the bump is
merged.

## 5. Run all checks

Run the same three checks CI runs:

```sh
uv run pytest
uv run ruff check .
uv run mypy .
```

Run `mypy .` (whole tree), not just `mypy custom_components/pitboss`.

Pay special attention to:
- `tests/test_manifest.py` — Bluetooth matchers track the `pytboss` catalogue.
- `tests/test_pytboss_contract.py` — `StateDict` keys and binary sensor keys
  still align with `pytboss`.
- `tests/test_real_state.py` — real `pytboss`-parsed state drives entities
  cleanly.

If every test fails on `bluetooth_adapters`, check
`mock_bluetooth_adapter_history` in `tests/conftest.py` (see `AGENTS.md`). If
local tests still cannot run due to the environment, state that explicitly in
the PR rather than implying they passed.

Before committing or pushing, confirm:
- `git diff --stat` does **not** include `docs/SUPPORTED_GRILLS.md`.
- `grep pytboss requirements.txt custom_components/pitboss/manifest.json`
  shows the exact same `<new>` version in both files.

## 6. Write or update the PR description (for release notes)

Because `pytboss` powers the integration, the PR description is the primary
record of what users are getting in the next `ha-pitboss` release. Write it in
terms of **user-visible impact on Home Assistant**, not just raw library
commits.

When finishing a Dependabot PR, update its description with
`gh pr edit <N> --body ...` so the human-written summary is at the top (you can
keep or drop Dependabot's collapsible links below it). When opening a new PR,
use the same structure.

Include all of the following sections:

1. **Summary & upstream compare link**:
   State `pytboss <old>` → `<new>` (and note that both `requirements.txt` and
   `custom_components/pitboss/manifest.json` are updated) with a link to
   `https://github.com/dknowles2/pytboss/compare/<old>...<new>`.
2. **Grill definition & control board changes**:
   Explicitly list every change affecting supported grills (or state "No grill
   definition changes in this release" if none):
   - Added models (with control board and notable capabilities: probes, light,
     primer motor, recipe mode, temp range)
   - Removed or renamed models
   - Modified models (e.g., corrected temp range, probe count, light/primer/
     recipe flags, dual-board support)
   - Added/removed control boards and corresponding `manifest.json` Bluetooth
     discovery matchers
3. **Protocol, parsing, and transport changes**:
   Explain every upstream fix or behavior change that affects `ha-pitboss`
   users in plain Home Assistant terms (e.g., sensor readings, unavailable vs
   bogus temperatures, unit conversion, reconnect/transport reliability,
   commands). Mention any new library APIs that unblock follow-up `ha-pitboss`
   PRs.
4. **Integration changes in this PR** (if any beyond the two pins):
   Note `manifest.json` Bluetooth matcher updates, contract test updates, or
   stale comments cleaned up.
5. **Verification**:
   State the checks run (`pytest`, `ruff`, `mypy`) and confirm
   `docs/SUPPORTED_GRILLS.md` was left untouched for the workflow to regenerate
   on merge.

### Release Drafter labels

Check `.github/release-drafter.yml` when labeling the PR:
- `breaking` → ⚠️ Breaking changes
- `enhancement` → 🚀 New features (e.g. newly supported grills or user-facing
  capabilities)
- `bug` → 🐞 Bug fixes (e.g. protocol or temperature parsing fixes)
- `dependencies` → 🧩 Dependency updates

Dependabot only applies `dependencies`. If the `pytboss` release brings
meaningful user-facing fixes or new grill support, note or apply the
appropriate label (`bug`, `enhancement`, `breaking`) so the PR surfaces under
the right release-notes category rather than being buried under routine
dependency bumps.
