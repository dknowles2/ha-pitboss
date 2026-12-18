# Reviewing changes to ha-pitboss

This integration is a thin Home Assistant shell over
[pytboss](https://github.com/dknowles2/pytboss), which does all the protocol
work and is pinned in `requirements.txt`. That repo has its own `REVIEW.md`
describing the same boundary from the other side.

See [CONTRIBUTING.md](CONTRIBUTING.md) for the fork-and-PR mechanics. This
document is about *where* a change belongs.

## What lives here

Home Assistant's half of the problem, and only that:

- The config and options flows (`config_flow.py`)
- The update coordinator and its polling (`coordinator.py`)
- Entity platforms — `climate`, `sensor`, `binary_sensor`, `switch`, `light`,
  `number` — and their naming, units, device classes, and registry entries
- Translations

## What does not

Frames, offsets, commands, control boards, and which models exist. If a change
would still be correct with no Home Assistant in the picture, it belongs
upstream in pytboss.

## Deciding which repo a bug belongs to

| Symptom | Repo |
| --- | --- |
| An entity is missing, misnamed, or in the wrong unit | here |
| Setup UX, options flow, reauth, discovery text | here |
| Polling frequency, availability, coordinator behaviour | here |
| A grill can be discovered but not added | pytboss — definitions |
| Temperatures wrong, doubled, or shifted by a constant | pytboss — board parsing |
| A model is missing from the picker | pytboss — definitions |
| A command does nothing | pytboss |

The grill's own behaviour is never this repo's to fix.

## The mistake to watch for

**Never work around a protocol problem by remapping a control board here.**

This integration has made that mistake twice, and both are instructive because
each one *appeared* to work:

- It carried `if control_board == "PBL2": control_board = "PBL3"` in
  `config_flow.py`, because pytboss had no `PBL2` definitions. The grill became
  selectable — and then reported nonsense in celsius, because `PBL3` applies a
  fahrenheit-to-celsius conversion that `PBL2` has commented out. Setpoints
  were converted twice: 225°F shown as 107. #315 removes it.
- #258 proposed aliasing the BLE prefix `LBL` to the board `PBL` to make those
  grills addable. `LBL` frames are three bytes shorter than `PBL` frames, so
  every field after the missing one would have been read at the wrong offset.
  Superseded by definitions work upstream.

The tell is the same in both: a one-line change in the config flow that makes
a model selectable without anything having learned to parse it. The board a
grill advertises is a fact about the hardware. If it isn't supported, the fix
is upstream.

`control_board` comes from the device ID prefix:

```python
control_board = self._device_id.split("-")[0]
```

Pass it through rather than translating it. `pytboss.PitBoss` accepts
`control_board=` for exactly this reason — several models ship on two board
generations that do not parse identically, and omitting it takes the vendor's
most recent board, which is not always the one in front of you. Note that
manually entered device IDs may carry no prefix at all, so that path needs
deciding rather than assuming.

## Generated files

`docs/SUPPORTED_GRILLS.md` is produced by `scripts/generate_grill_docs.py` from
whatever pytboss version is installed. Don't hand-edit it, and don't include it
in a version-bump PR — `.github/workflows/update-grill-docs.yml` regenerates
and commits it whenever the `pytboss==` pin in `requirements.txt` changes, and
can also be run on demand via `workflow_dispatch`.

That workflow pushes straight to `main`, which the `Main` ruleset would
otherwise refuse — the failure looks like `GH013: Repository rule violations`.
The bypass is granted to deploy keys rather than to the GitHub Actions app, so
no workflow's `GITHUB_TOKEN` can reach `main`; the job clones with a
write-enabled deploy key whose private half is an environment secret on the
`docs` environment, restricted to `main`. Adding another write-enabled deploy
key to this repo would silently inherit that bypass, since the rulesets API
scopes it to deploy keys as a class rather than to one key.

`manifest.json`'s version is kept in step by `sync-manifest-version.yml`.

## Release versions

Releases are CalVer, `YYYY.M.PATCH`, with the month not zero padded
(`2026.8.1`). Release Drafter only understands SemVer: left alone it takes the
last published release, treats the three components as major/minor/patch, and
increments the patch — right within a month, and wrong from the first day of
the next one, because nothing in the action advances the year or month.

`release-drafter.yml` therefore resolves the version itself, in
`scripts/calver_version.py`, and passes it to the action's `version` input,
which overrides the calculation. The period comes from today's date; the patch
continues the last *published* release only when that release is in the same
month, which is what keeps a draft's version stable as it accumulates changes
instead of climbing on every push to `main`.

Nothing fails when this drifts. The draft is created, CI is green, and the
stale month only surfaces when the release is published — the draft opened in
August 2026 was still proposing `2026.8.2` in late November, three months after
the month it names ended. If an open draft shows a month that has passed, the
next push to `main` renames it; it does not need fixing by hand.

The same workflow then has Claude rewrite the draft's description for grill
owners, from the descriptions of the PRs in it, with Release Drafter's own list
kept in a collapsed changelog underneath. It starts over on every run, so edits
made to the draft by hand are lost at the next one: make them right before
publishing. It needs the `CLAUDE_CODE_OAUTH_TOKEN` Actions secret; without it,
or if Claude fails, the draft keeps the plain list.

## Testing

CI runs, and a PR should pass:

```sh
uv run pytest
uv run ruff check .
uv run mypy .
```

Run `mypy .` rather than `mypy custom_components/pitboss` — CI checks the whole
tree, and errors in `tests/` are easy to miss otherwise.

The suite may not run locally. `homeassistant.setup` needs the `bluetooth`
component, which fails to start in some environments; the symptom is *every*
test in a file failing on `bluetooth_adapters`, including ones untouched by the
change. That is environmental, and CI is then the real check — but say so in
the PR rather than implying the tests were run.

When a test asserts against pytboss data, confirm the assertion isn't vacuous
by resolving the same values directly:

```sh
python -c "from pytboss import grills; print(sorted(g.name for g in grills.get_grills('PBL2')))"
```

A test that only asserts "some models came back" passes whether or not the
behaviour it names still exists. That is precisely how the `PBL2` workaround
survived as long as it did.

## Version bumps

A pytboss release is what carries protocol fixes into this repo:

1. pytboss is released.
2. Bump the pin in **both** files, in its own PR, separate from any code that
   depends on it:

   - `requirements.txt` — what CI installs.
   - `custom_components/pitboss/manifest.json` — what Home Assistant installs
     at runtime, in the `requirements` array.

3. Merging that bump regenerates `docs/SUPPORTED_GRILLS.md` automatically.

**Both pins, every time.** They are the whole reason a version bump can go
wrong. Bumping only `requirements.txt` leaves CI testing one version while
users run another, and the gap is invisible until code uses something the
older release does not have — then every check passes and the integration
raises `AttributeError` at setup on real installs. That happened with 2026.8.2:
`requirements.txt` moved, `manifest.json` did not, and PR #333 was written
against a `Grill.has_mpc` that shipped users did not have.

Dependabot only opens the `requirements.txt` half, so its PRs need the
manifest edited in before merging. When reviewing any bump, diff the two
values against each other rather than reading either alone:

```sh
grep pytboss requirements.txt custom_components/pitboss/manifest.json
```

If a change here needs a pytboss version that isn't released yet, say so in the
PR and merge in order — stacked PRs that depend on an unreleased library will
fail CI in a way that looks like the change is broken.

The same ordering applies to a merged-but-unreleased pytboss change: a PR that
reads a new attribute is blocked on the release *and* on the bump landing
first, and neither CI nor GitHub can express that. Say it in the PR.
