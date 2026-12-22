# Contributing to photo-cull

This page is for people who work on the code. To install and use photo-cull, read the [README](README.md).

## Develop

Install [mise](https://mise.jdx.dev). On Linux and macOS, also run `./install.sh` once: the tests use the Czkawka and FFmpeg it
installs. Then, in this folder:

```shell
mise trust
mise install     # the exact tool versions, only for this folder
mise run lint    # the quick checks: Ruff, ty, ShellCheck, Biome, TypeScript, markdownlint and the lock file
mise run check   # everything CI runs: the quick checks and the tests
mise run fix     # format, and fix what can be fixed automatically
mise run test -k browser   # only some of the tests
mise run coverage   # the tests, and which Python lines they don't reach
```

The Python files in `src/` do the work; the review page is in `src/web/` (a [Jinja](https://jinja.palletsprojects.com) template, CSS and
JavaScript, with no build step: TypeScript only checks the types written in comments). pnpm installs only those checkers.

CI also puts the coverage in the summary of each run. After a push to `main`, it saves the number for the badge in the README
to the `badges` branch. The JavaScript is not measured, and there is no minimum to reach.

Some tests click through the review page and the Google Photos panel, in Microsoft Edge on Windows and Chromium elsewhere.

`src/cull.py` scans and writes the report, and changes no files. `src/review.py` serves the review page and moves the ticked
files to the quarantine. The cutoffs for blur, darkness and similarity are at the top of `src/cull.py`. To sort files into
year folders without a scan, run `src/organize.py` on its own:

```shell
uv run src/organize.py FOLDER [--include-current-year]
```

[ty](https://docs.astral.sh/ty/) checks the types in the Python files, so functions in `src/` need type annotations.

Running any of the checks once also switches on a pre-commit hook, which runs `mise run lint` before each commit.

## Releasing

Set `version` in `pyproject.toml`, run `uv lock`, commit, push and wait for the checks to pass. Write notes for users,
like those of [earlier releases](https://github.com/mscrivo/photo-cull/releases), in a file outside this folder, then:

```shell
gh release create v0.7.1 --title "photo-cull 0.7.1" --notes-file NOTES.md
```
