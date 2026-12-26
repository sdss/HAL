# AGENTS.md

## Mission

`hal` is the high-level observing actor for SDSS-V (it replaces SOP). It coordinates the other actors to run the observing procedures: slewing to a field, folding and reconfiguring the robots with `jaeger`, acquiring and guiding with `cherno`, taking calibrations, exposing with the BOSS and APOGEE spectrographs, and running all of the above automatically with the auto-pilot. It runs at both APO and LCO as a [CLU](https://github.com/sdss/clu) legacy actor that exposes commands and SDSS-style keywords over TCP/IP and talks to other actors through Tron.

`hal` is an `asyncio` application. It commands the telescope, the lamps, and the spectrographs during science operations, so correctness and safety matter more than convenience.

Keep changes small, correct, and consistent with the existing architecture. Prefer the least invasive fix that preserves the behaviour of the actor and the CLI.

## Project structure

- `src/hal/__init__.py` — Logger, version, and the global configuration (`config`).
- `src/hal/__main__.py` — The `hal` command line interface (`click`), used to start and stop the actor.
- `src/hal/actor/actor.py` — The `HALActor` class and `ActorHelpers`, which holds the helpers, macros, scripts, and bypasses.
- `src/hal/actor/commands/` — Actor commands, one module per command. New modules must be imported in `src/hal/actor/commands/__init__.py`, which also defines the `stages` decorator and `fail_if_running_macro`.
- `src/hal/helpers/` — One helper per actor or piece of hardware (`apogee.py`, `boss.py`, `cherno.py`, `ffs.py`, `jaeger.py`, `lamps.py`, `tcc.py`), usually a subclass of `HALHelper`. Also `overhead.py`, which records the duration of the stages in `opsdb`, and `scripts.py`, which runs the `.inp` scripts.
- `src/hal/macros/` — The macros. `macro.py` defines the base class `Macro` (stages, concurrency, cancellation, and cleanup); the other modules are the procedures (`goto_field.py`, `expose.py`, `auto_pilot.py`, `apogee_dome_flat.py`). `Macro` subclasses in this directory are found and instantiated automatically. `test_macro.py` is a macro for testing the actor, not a `pytest` file.
- `src/hal/etc/hal.yml` — Configuration file, for both observatories.
- `src/hal/etc/schema.json` — JSON schema of the actor keywords.
- `src/hal/etc/scripts/` — Scripts for each observatory (`apo/`, `lco/`).
- `tests/` — `pytest` tests. `tests/conftest.py` defines the fixtures and mocks the commands sent to other actors and the overheads table. Use the `apo`, `lco`, and `observatory` (both) fixtures (see `tests/simulation.py`) to test against a simulated observatory in which commands update the actor models and time is mocked. Known bugs are marked as strict `xfail` with a reason that starts with `BUG:`; remove the marker when fixing the bug.
- `docs/sphinx/` — Sphinx documentation.
- `pyproject.toml` — Package configuration, dependencies, and `ruff`, `ty`, and `pytest` settings. Dependencies are managed with `uv` (`uv.lock`).

## Working rules

- Preserve backwards compatibility of the configuration file, the actor commands and keywords, and the names of the macros and their stages unless a task explicitly requires a breaking change. Observers, scripts, and other tools depend on them.
- New or modified keywords must be added to `src/hal/etc/schema.json`.
- Never change the logic that moves the telescope, switches lamps, opens or closes shutters and the FFS, or checks that it is safe to do so (for example the position of the APOGEE gang connector or whether the robots are folded) without calling it out explicitly. The same applies to the order of the stages and to which ones run concurrently.
- Cleanup stages always run, also when a macro fails or is cancelled, and must leave the system in a safe state.
- Keep the code compatible with both observatories (APO and LCO). Some helpers are `None` or different at one of them (for example `ffs`, `tcc`, and `lamps`). Site-specific values belong in the configuration file, not in the code.
- Send commands to other actors from a helper with `HALHelper._send_command`, which handles the bypasses and raises `HALError` if the command fails.
- Do not block the event loop. Run blocking or CPU-heavy work in an executor.
- Avoid unrelated refactors or broad cleanup in the same patch.
- Add or update tests for any bug fix or feature change that affects runtime behaviour. Tests must not require Tron, a database, or any hardware.
- New and changed code should aim for full test coverage. This is not a blocking requirement, but uncovered lines in a change should be the exception, and the overall coverage should not decrease.
- Keep tests fast and independent of each other. Mock long waits.
- Annotate the parameters of the tests, fixtures, and helper functions in `tests/`, including the fixtures that they use, so that `ty` can check them. This is less critical than annotating the code in `src/`: do not complicate a test to satisfy the type checker, use `Any` or `# ty: ignore[<rule>]` with a comment instead. `tests/simulation.py` has the types of the simulated observatories and `MockedActor`, the type to use for the `actor` fixture.
- Match the surrounding style and naming conventions of the file being edited.
- New Python files start with the same header as the existing files, followed by `from __future__ import annotations`.
- `hal` requires Python 3.12 or newer, and is tested up to Python 3.15.
- Add dependencies with `uv add` (or `uv add --dev`) and keep `uv.lock` in sync. Do not upgrade unrelated packages in the lockfile.
- In actor commands and macros, report to the user through the command (`command.info()`, `command.warning()`, `command.fail()`, etc.) and the actor keywords. Use `hal.log` for messages from the library.
- Prefer to update the Sphinx documentation for usage and library changes. Use the `README.md` file for installation instructions and high-level descriptions.

### Git and GitHub workflow

- Do not commit or push anything without explicit permission.
- Unless explicitly asked, commit the changes directly to main, but do not commit and push in one action, since the user may change their mind and want to open a PR with the just committed changes.
- Try to follow the 72/80 rule for commit messages. It's OK to go a bit over 72 (but ideally no more than 80 characters) if necessary for clarity.
- Keep PR titles reasonably short (ideally no more than 60 characters but more if needed for clarity).
- Use the `gh` CLI for all GitHub interactions.
- When asked to work on an issue, assign it to the user, and create a branch prefixed with the type and issue number (for example `fix/42-short-description` or `feat/42-short-description`).
- Reference the issue number in commit messages, and include `Closes #42` (or `Fixes #42`) in the PR description so that GitHub links and closes the issue on merge.

### Maintaining the CHANGELOG.md file

- The second level header is the release version, in the format `## <version> - <release-date>` (for example `## 1.4.2 - October 5, 2026`). Possible subsections, in this order, are:
  - `### 💥 Breaking changes` for breaking changes.
  - `### 🚀 New` for new features.
  - `### ✨ Improved` for improvements on existing features.
  - `### 🔧 Fixed` for bug fixes.
  - `### ⚙️ Engineering` for behind-the-scenes changes that do not affect the user (packaging, linting, build system, etc.)
- Changes to the currently untagged version go under `## Next release`.
- Use `*` for the list items, as in the rest of the file.
- When opening a PR for a change, the change must be preceded by a link to the PR in the format `* [#<PR-number>](https://github.com/sdss/hal/pull/<PR-number>): <text describing the change>`. Use full links, not bare `#<PR-number>` references. If a change comes from several PRs, link all of them, separated by commas.
- If a PR has multiple changes in the same subsection, list the PR once followed by a nested list with one sub-item per change.
- Keep the entries short, with items with PR numbers on top and ordered by PR.
- Always keep the Markdown files properly formatted and linted. Do not hard-wrap lines.

### Tagging

- When asked to tag, always confirm with the user if you do not receive a tag version or a semantic part to update (for example `Tag a new minor version`). The tag name should NOT be prefixed by a `v`. Update the version in `pyproject.toml` (and `uv.lock`), and update `CHANGELOG.md` by converting the `Next release` section to the released format. Commit as `Release <version>`.
- After tagging and pushing, bump the version to the next alpha release using PEP 440 format (e.g., from `1.4.2` bump to `1.4.3a1`) with a commit message `Bump version to <version>`. Do not add the `Next release` header in the `CHANGELOG` until the first change.
- Pushing a tag triggers the release workflow, which creates the GitHub release from `CHANGELOG.md` and publishes the package to PyPI.

## Validation commands

Run the smallest relevant validation for the scope of the change. Typical commands:

- `uv run pytest tests/` (add `-n 4` to run the full suite in parallel)
- `uv run ruff check src/ tests/`
- `uv run ruff format --check src/ tests/`
- `uv run ty check`

The tests need the `sdss5` branch of [actorkeys](https://github.com/sdss/actorkeys). Clone it and add its `python` directory to `$PYTHONPATH`. Without it most tests fail with `KeysDictionaryError`.

If a `ty` diagnostic cannot be fixed, silence it on that line with `# ty: ignore[<rule>]` and a comment explaining why.

## Before finishing

- Verify the relevant checks pass before claiming completion.
- Summarise the verification commands and outcomes in the final response.
- Keep commit messages and PR summaries focused on the behaviour that changed.

## Communication expectations

- Be explicit about assumptions when something is ambiguous.
- Call out risk or edge cases when a fix changes observable behaviour, especially anything that affects the telescope or the instruments.
- If a task is blocked by missing context, ask for the required information instead of guessing.
