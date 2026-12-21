# photo-cull

Finds duplicate, near-duplicate and poor-quality photos and videos, then lets you review and quarantine them.
Everything runs locally: no photos leave the computer, and nothing is deleted automatically.

## Install

### Windows 10 or 11

Open **PowerShell** from the Start menu, paste this line and press Enter:

```powershell
irm https://raw.githubusercontent.com/mscrivo/photo-cull/main/install.ps1 | iex
```

This downloads the [latest release](https://github.com/mscrivo/photo-cull/releases/latest) and adds **photo-cull** to your
desktop and Start menu. Run the same line again to update. To uninstall, delete the two shortcuts and
`%LOCALAPPDATA%\Programs\photo-cull`.

### Linux and macOS

Paste this line into a terminal (on a Mac, the **Terminal** app) and press Enter:

```shell
curl -fsSL https://raw.githubusercontent.com/mscrivo/photo-cull/main/install.sh | bash
```

This downloads the latest release and the free tools it needs, after asking, and adds **photo-cull** as a command and to
your app menu, or on a Mac to the **Applications** folder in your home folder. It needs no administrator rights. Run the
same line again to update.

- Linux: works on 64-bit PCs and ARM with glibc 2.34 or newer, such as Ubuntu 22.04, Debian 12 or Fedora 35
- macOS: needs a Mac with Apple silicon (M1 or later) and macOS 14 or newer. When it asks whether Terminal may use your
  folders, choose **Allow**. Photos kept in the Apple Photos app can't be scanned, only photos in ordinary folders

To uninstall on Linux:

```shell
rm -r ~/.local/share/photo-cull ~/.local/share/applications/photo-cull.desktop ~/.local/bin/photo-cull
```

On macOS:

```shell
rm -r ~/.local/share/photo-cull ~/Applications/photo-cull.app ~/.local/bin/photo-cull
```

## What it looks like

![Comparing three similar shots side by side](docs/compare.jpg)

It won't suggest removing a blurry photo if it's the only one you have of that moment:

![A blurry photo next to the sharper shot that stays, and another kept because there is no better one](docs/poor.jpg)

Skim what you removed and put anything back:

![The quarantine page](docs/quarantine.jpg)

## Run

Start **photo-cull** and choose your photo folder, or on Linux and macOS run `photo-cull FOLDER`. It uses these free tools, which
Windows installs with winget the first time you start it: [uv](https://docs.astral.sh/uv/) (which sets up Python
privately), [FFmpeg](https://ffmpeg.org/) and [Czkawka](https://github.com/qarmin/czkawka).

| Step | Script | Changes files? |
| --- | --- | --- |
| 1. Scan and write a report | `src/cull.py` | No |
| 2. Review in the browser | `src/review.py` | Moves ticked files to quarantine, with undo |

Nothing is ever deleted. Output goes to `photo-cull-report` and `photo-cull-quarantine` in your `Documents` folder.
If your photos sync to Dropbox, OneDrive or similar, moving a file to quarantine removes it there too. Empty the quarantine folder yourself once you're sure.

In the review page, **Compare** shows a group full screen: arrow keys change group, 1-9 keep/remove, click to zoom all
photos at the same spot. Removing every photo in a group asks for confirmation.
Poor-quality photos start ticked only if a sharper shot of the same scene is staying; it is shown beside them.
The **Quarantine** tab shows everything removed so far, to skim and put back.

Reads JPG, PNG, GIF, HEIC, MP4 and MOV. A Live Photo's picture and video are kept, removed and put back together.

Scores are cached, so later scans only process new or moved files. Cutoffs are at the top of `src/cull.py`.

### Running it again

Run photo-cull again whenever you've added photos. It remembers what you kept, even if you have since moved or renamed the
files or emptied the quarantine, and only asks about:

- Groups with a photo you haven't decided on yet. The ones you kept before are shown too, but don't start ticked
- Similar photos you kept from different groups, because you haven't compared them with each other
- New copies of a file, if there are now more than you chose to keep
- Photos you have edited since, which count as new

**Undo last page** also forgets what you chose on that page. To start over and be asked about everything again, close
photo-cull and delete `photo-cull.db` in `photo-cull-report`.

## Optional: sort loose files into year folders

On Windows, copy the photo-cull shortcut, open the copy's **Properties** and add `--sort-by-year` to the end of
**Target**. On Linux and macOS, run `photo-cull --sort-by-year`. Started that way, photo-cull first offers to move photos and
videos lying loose in your folder into `2023`, `2024` and so on. It shows how many and asks before moving. Files from
the current year stay where they are. There is no undo for this step.

To only sort, without a scan:

```shell
uv run src/organize.py FOLDER [--include-current-year]
```

## Optional: also remove them from Google Photos

For anyone whose Google Photos holds the same original files as the scanned folder, wherever that folder lives.

```shell
uv run src/google_photos.py QUARANTINEDIR LIBRARYDIR
```

This copies a script to the clipboard (on Linux, with `wl-copy` or `xclip`) and also saves it in QUARANTINEDIR. Open
photos.google.com, press F12 (on a Mac, Option+Command+J in Chrome), paste it into the Console and use the panel:
**Check** only looks, **Trash 10** is a trial run, **Trash all** does the rest and **Put back** restores them.

- Matches byte-identical files only. Copies that Google or another service changed are reported as not found.
- Files whose identical copy is still in the library are left out, because Google stores identical files once.
- Deleting on the web can also delete the copy on phones that back up to the account.
- Google has no official way to do this. The script uses undocumented web requests, worked out by
  [Google Photos Toolkit](https://github.com/xob0t/Google-Photos-Toolkit) (MIT), and may stop working at any time.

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
```

The Python files in `src/` do the work; the review page is in `src/web/` (a [Jinja](https://jinja.palletsprojects.com) template, CSS and
JavaScript, with no build step: TypeScript only checks the types written in comments). pnpm installs only those checkers.
Two tests click through the review page and the Google Photos panel, in Microsoft Edge on Windows and Chromium elsewhere.

[ty](https://docs.astral.sh/ty/) checks the types in the Python files, so functions in `src/` need type annotations.

Running any of the checks once also switches on a pre-commit hook, which runs `mise run lint` before each commit.

## Releasing

Set `version` in `pyproject.toml`, run `uv lock`, commit, push and wait for the checks to pass. Write notes for users,
like those of [earlier releases](https://github.com/mscrivo/photo-cull/releases), in a file outside this folder, then:

```shell
gh release create v0.7.1 --title "photo-cull 0.7.1" --notes-file NOTES.md
```

## Licence

[MIT](LICENSE). FFmpeg, Czkawka and uv are installed separately under their own licences.

## Screenshot photos

All CC0 from Wikimedia Commons, some blurred or cropped for the demo:
[Sunflower field at sunset](https://commons.wikimedia.org/wiki/File:Sunflower_field_at_sunset.jpg),
[Sunflower field in late afternoon sun with cloudy sky in Munich, Germany](https://commons.wikimedia.org/wiki/File:Sunflower_field_in_late_afternoon_sun_with_cloudy_sky_in_Munich,_Germany.jpg),
[Big Sunflower waiting for a Visitor](https://commons.wikimedia.org/wiki/File:Big_Sunflower_waiting_for_a_Visitor.jpg),
[Boats-sailboats-harbor-harbour (23697998574)](https://commons.wikimedia.org/wiki/File:Boats-sailboats-harbor-harbour_(23697998574).jpg),
[Cobourg Harbour, July 2018 (8)](https://commons.wikimedia.org/wiki/File:Cobourg_Harbour,_July_2018_(8).jpg),
[Coffee steaming in a mug](https://commons.wikimedia.org/wiki/File:Coffee_steaming_in_a_mug.jpg).
