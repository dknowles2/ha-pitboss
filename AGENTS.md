# Agent instructions for ha-pitboss

`ha-pitboss` is a HACS custom component for Home Assistant that talks to
PitBoss/Dansons grills. It is a small layer on top of
[pytboss](https://github.com/dknowles2/pytboss), which does all the protocol
work.

- [REVIEW.md](REVIEW.md) tells you which repo a change belongs in, and lists
  mistakes that were made in this repo. Read it before you change anything
  about control boards, grill models, or temperatures.
- [CONTRIBUTING.md](CONTRIBUTING.md) tells you how to fork the repo and open a
  PR.

## Bumping the pytboss version

**The version is pinned in two files. Always change both in the same PR.**

```sh
grep pytboss requirements.txt custom_components/pitboss/manifest.json
```

- `requirements.txt` sets the version that CI installs.
- `custom_components/pitboss/manifest.json`, in the `requirements` array, sets
  the version that Home Assistant installs for users.

If you change only one file, no check fails. CI installs the new release and
passes, but users still get the old one. The problem appears only when the code
uses something that the old release does not have. Setup then fails on users'
systems with an `AttributeError`. This happened with 2026.8.2.
`requirements.txt` was changed, but `manifest.json` was not. A PR then used
`Grill.has_mpc`, which users did not have.

Dependabot changes only `requirements.txt`. On its PRs,
`.github/workflows/sync-manifest-version.yml` then commits the same version to
`manifest.json`. Make sure that this commit is there before you merge. The
workflow does not run on other PRs, so change both files yourself there.

Before you use a pytboss attribute, make sure that it exists in the version
that the **manifest** pins. Do not check only the version that CI installs:

```sh
git -C ../pytboss show <pinned-version>:pytboss/grills.py | grep <attribute>
```

Put a version bump in its own PR, separate from code that needs the new
version. Merge the PRs in order. A PR that uses a new attribute must wait for
the pytboss release *and* for the version bump. CI and GitHub cannot show this
dependency, so write it in the PR.

## Bumping Home Assistant

**Always change `homeassistant` and `pytest-homeassistant` together.**

`pytest-homeassistant` is published from `home-assistant/core`. It requires the
exact `homeassistant` release that it was made from. If you change only one of
them, the installation fails:

```sh
grep -E '^(homeassistant|pytest-homeassistant)' requirements.txt
```

The `homeassistant` group in `.github/dependabot.yml` keeps the two in one PR.
If a Dependabot PR contains only one of them, you cannot merge it. The matching
release of the other package was not available yet. Wait for that release, and
do not try to merge the PR.

A Home Assistant bump can cause two problems that the version pins do not show:

- **A release can deprecate or rename entity properties.** `mypy` finds these,
  because Home Assistant marks the old name as `Final` on the base class. The
  error is `Cannot override final attribute`. For example, 2026.11 renamed
  `temperature_unit`, `current_temperature` and `target_temperature` on the
  climate entity to `native_*`.
- **The minimum version in `hacs.json` can become wrong.** If you use a property
  that a release added, the integration needs that release or a newer one. CI
  does not find this, because it tests only one version. In the same PR, change
  `hacs.json`, the Installation note in the README, and the version in
  `tests/test_python_floor.py`.

## Update the docs in the PR that changes the behaviour

Users read `README.md` to decide whether this integration does what they want.
The README is part of the change. A PR that adds an entity but does not change
the README is not complete. No check fails when the README is wrong, so a
reviewer can miss it.

Update the README in the same PR when a change:

- **adds, removes or renames an entity**, or changes when an entity is created.
  The platform table and the entity list both name entities;
- **adds a platform**. Compare the table with `PLATFORMS` in `__init__.py`;
- **adds or changes an action**. See the Actions section;
- **changes what a user sees or must do**: setup and reconfigure steps, repair
  flows, a new option, or a visible change in polling;
- **changes a fact in the README**: connection protocols, what is local and what
  is not, or the safety rules for remote start.

Check these two lists. Do not assume that they are correct:

```sh
# Every platform the integration actually sets up.
grep -A 12 'PLATFORMS: list\[Platform\]' custom_components/pitboss/__init__.py
# Every entity name a user will see.
grep -rn '_attr_name' custom_components/pitboss/
```

The README was once a full release out of date. It said that only probes 1 and 2
had targets. It listed six platforms when there were eight. It described the
`wss` protocol as "local WiFi", although it connects to
`socket.dansonscorp.com` on the internet. Each statement was correct when it
was written, and no test failed when it became wrong.

`CONTRIBUTING.md` and `REVIEW.md` change much less often. Change them only when
the workflow changes, or when work moves between this repo and pytboss.

`docs/SUPPORTED_GRILLS.md` is generated. See below.

## Things to know

- **Do not edit generated files by hand**:
  - `scripts/generate_grill_docs.py` makes `docs/SUPPORTED_GRILLS.md` from the
    installed pytboss version. `.github/workflows/update-grill-docs.yml` runs
    the script and commits the result when the `pytboss==` pin in
    `requirements.txt` changes. Do not include this file in your own changes.
  - `release.yml` sets the `version` in `manifest.json` when a release is
    published. In the repo, it is always `0000.0.0`. The `requirements` array is
    not generated. See above.
- **Never change one control board name to another here.** `control_board` comes
  from the prefix of the device ID, and describes the real hardware. This
  mistake was made twice in this repo. Both times, the data from the grill was
  read from the wrong positions. If a user cannot add a model, correct the
  problem in pytboss. REVIEW.md describes both cases.
- **The tests run on all systems, including macOS.** `homeassistant.setup` loads
  the `bluetooth` component. That component reads the BlueZ advertisement
  history through `dbus_fast`, which exists only on Linux.
  `mock_bluetooth_adapter_history` in `tests/conftest.py` replaces that read. If
  *every* test in a file fails on `bluetooth_adapters`, including tests that you
  did not change, the fixture no longer replaces everything that Home Assistant
  reads. Extend the fixture. Do not assume that the problem is your system.

## Before committing

Run the same checks as CI, and make sure that all three pass:

```sh
uv run pytest
uv run ruff check .
uv run mypy .
```

Run `mypy .`, not `mypy custom_components/pitboss`. CI checks all files, and the
shorter command does not find errors in `tests/`.
