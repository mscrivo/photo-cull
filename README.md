# photo-cull

[![Latest release](https://img.shields.io/github/v/release/mscrivo/photo-cull?label=release)](https://github.com/mscrivo/photo-cull/releases/latest)
[![Test coverage](https://img.shields.io/endpoint?url=https%3A%2F%2Fraw.githubusercontent.com%2Fmscrivo%2Fphoto-cull%2Fbadges%2Fcoverage.json)](https://github.com/mscrivo/photo-cull/actions/workflows/check.yml?query=branch%3Amain)

Took nine shots of the same sunset? photo-cull rounds up the duplicates, the almost-duplicates and the blurry mess in your
photo folder, videos included. Then it lines them up in your web browser, and you pick the keepers.

Your photos never leave your computer, and photo-cull never deletes anything. The rejects go to quarantine, and you can
bring any of them back. To permanently delete the photos, you delete them from the quarantine folder.

## What it looks like

Similar shots go head to head, and photo-cull suggests the better shot:

![Comparing three similar shots side by side](docs/compare.jpg)

A blurry photo is safe if it's the only one you have of that moment, because photo-cull won't suggest removing it:

![A blurry photo next to the sharper shot that stays, and another kept because there is no better one](docs/poor.jpg)

Changed your mind? Everything you removed is here, ready to go back:

![The quarantine page](docs/quarantine.jpg)

## Install

One line installers are available for each platform

### Windows 10 or 11

1. Open **PowerShell** from the Start menu.
2. Paste this line and press Enter:

   ```powershell
   irm https://raw.githubusercontent.com/mscrivo/photo-cull/main/install.ps1 | iex
   ```

3. Start **photo-cull** from your desktop or the Start menu.
4. The first time, photo-cull lists the free tools it still needs. Press any key to install them, or close the window to
   cancel.

### Mac

You need a Mac with Apple silicon (M1 or later) and macOS 14 or newer.

1. Open the **Terminal** app.
2. Paste this line and press Enter:

   ```shell
   curl -fsSL https://raw.githubusercontent.com/mscrivo/photo-cull/main/install.sh | bash
   ```

3. When the installer lists the free tools it needs and asks whether to install them, type `y` and press Enter.
4. Start **photo-cull** from the **Applications** folder inside your home folder.
5. If your Mac asks whether Terminal may use your folders, choose **Allow**.

photo-cull can only scan photos in ordinary folders. It can't scan photos that you keep in the Apple Photos app.

### Linux

photo-cull works on 64-bit PCs and ARM with glibc 2.34 or newer, such as Ubuntu 22.04, Debian 12 or Fedora 35.

1. Open a terminal.
2. Paste this line and press Enter:

   ```shell
   curl -fsSL https://raw.githubusercontent.com/mscrivo/photo-cull/main/install.sh | bash
   ```

3. When the installer lists the free tools it needs and asks whether to install them, type `y` and press Enter.
4. Start **photo-cull** from your app menu.

### About the installer

The line downloads the [latest release](https://github.com/mscrivo/photo-cull/releases/latest) of photo-cull. On a Mac or
Linux, it doesn't need administrator rights. To update photo-cull later, paste the same line again.

The free tools are [uv](https://docs.astral.sh/uv/), which sets up a private copy of Python, [FFmpeg](https://ffmpeg.org/) and
[Czkawka](https://github.com/qarmin/czkawka). On Windows, they are installed with winget.

## Usage

1. Start photo-cull and choose the folder with your photos.
2. Let it scan. The first scan can take a while, so go make a coffee. It changes nothing, and later scans only process new
   or moved files.
3. Your web browser then opens the review page. Keep the photo-cull window open until you're done.
4. Look at each group of photos. The ones that photo-cull suggests removing are already ticked. Click a picture to switch
   it between keep and remove.
5. Click the button at the bottom of the page to send the ticked photos to quarantine and see the next page. Until you
   do, you can look at the other tabs and come back: your ticks stay as you left them while photo-cull is open.

On a Mac or Linux, you can also type `photo-cull FOLDER` in a terminal, with the path of your photo folder in place of
`FOLDER`.

If your photos sync to Dropbox, OneDrive or similar, a photo that you move to quarantine disappears from there too.

### Spot the difference

Click **Compare** to see a group full screen. Click a photo to zoom in on the same spot in all of them, which is
handy for finding the one where nobody blinked. The left and right arrow keys go to another group, and the number keys
1 to 9 switch a photo between keep and remove.

If you remove every photo in a group, photo-cull asks you to confirm first. A photo of poor quality starts ticked only if
a sharper shot of the same scene is staying, and that sharper shot is shown beside it. A video of poor quality never
starts ticked, because photo-cull doesn't look for a better one.

### Rescue a photo

Click **Undo last page** to reverse the last page you finished. To put back single photos, open the **Quarantine** tab,
which shows everything you removed so far.

### Free up the space

Photos in quarantine still take up space, and the **Quarantine** tab shows how much. Once you're sure that you won't miss
them, click **Open quarantine folder** on that tab and delete what is in it. photo-cull leaves that part to you.

The folder is called `photo-cull-quarantine` and is in your `Documents` folder:

- On Windows, OneDrive may have its own `Documents` folder, and the quarantine isn't in that one. To find it, paste
  `%USERPROFILE%\Documents` into the address bar of File Explorer and press Enter.
- On a Mac, iCloud may sync your `Documents` folder. If it does, the photos also take up space in iCloud until you empty
  the quarantine.

### Compatible File Types

photo-cull reads JPG, PNG, GIF, WebP, HEIC, MP4 and MOV files. The picture and video of a Live Photo stick together, whether
you keep them, remove them or put them back.

### Re-run anytime

Run photo-cull again whenever you've added photos. It remembers what you kept, even if you have since moved or renamed the
files or emptied the quarantine. It only asks you about:

- Groups with a photo you haven't decided on yet. The ones you kept before are shown too, but don't start ticked
- Similar photos you kept from different groups, because you haven't compared them with each other
- New copies of a file, if there are now more than you chose to keep
- Photos you have edited since, which count as new

**Undo last page** also forgets what you chose on that page. To start over and be asked about everything again, close
photo-cull and delete the file `photo-cull.db`. It is in the `photo-cull-report` folder, next to the
quarantine.

## Optional: sort loose files into year folders

photo-cull can move the photos and videos that lie loose in your folder into folders named `2023`, `2024` and so on. It
shows how many files it will move and asks before it moves them, but you can't undo the move afterwards. Files from the
current year stay where they are.

On Windows:

1. Make a copy of the photo-cull shortcut.
2. Right-click the copy and open **Properties**.
3. Add a space and `--sort-by-year` to the end of **Target**.
4. Start photo-cull from this copy whenever you want to sort first.

On a Mac or Linux, open a terminal and run this line:

```shell
photo-cull --sort-by-year
```

If the terminal can't find `photo-cull`, use `~/.local/bin/photo-cull` instead.

photo-cull scans the folder as usual after it sorts the files.

## Optional: also remove them from Google Photos

This part is for people whose Google Photos holds the same original files as the folder they scanned. It is more technical
than the rest, because you paste a script into your browser. Read these points first:

- Deleting on the web can also delete the copy on phones that back up to the account.
- Google has no official way to do this. The script uses undocumented web requests, worked out by
  [Google Photos Toolkit](https://github.com/xob0t/Google-Photos-Toolkit) (MIT), and may stop working at any time.
- The script only finds files that are exactly the same. Copies that Google or another service changed are reported as not
  found.
- If your folder still has an identical copy of a removed file, the script leaves that file out. Google stores identical
  files once, so removing it there also removes the copy you kept.

Do this before you empty the quarantine, because the script only covers files that are still in it.

1. Open PowerShell on Windows, or a terminal on a Mac or Linux.
2. Paste the lines for your computer, but replace `FOLDER` with the path of your photo folder. Then press Enter.

   On Windows:

   ```powershell
   cd "$env:LOCALAPPDATA\Programs\photo-cull"
   uv run src/google_photos.py "$HOME\Documents\photo-cull-quarantine" "FOLDER"
   ```

   On a Mac or Linux:

   ```shell
   cd ~/.local/share/photo-cull
   PATH="$PWD/tools:$PATH" uv run src/google_photos.py ~/Documents/photo-cull-quarantine "FOLDER"
   ```

   This copies the script to your clipboard. On Linux, copying needs `wl-copy` or `xclip`. The script is also saved
   as `google-photos.js` in the quarantine folder.

3. Open photos.google.com in your browser and press F12. On a Mac, press Option+Command+J in Chrome.
4. Paste the script into the **Console** and press Enter, and a small panel appears.
5. Click **Check**, which only looks and changes nothing.
6. Click **Trash 10** for a trial run with 10 files.
7. If the result is right, click **Trash all** to do the rest.

**Put back** restores the files that the panel moved to the trash.

## Uninstall

On Windows, delete the two photo-cull shortcuts, on your desktop and in the Start menu. Then paste
`%LOCALAPPDATA%\Programs` into the address bar of File Explorer, press Enter and delete the `photo-cull` folder.

On a Mac, paste this line into the Terminal app and press Enter:

```shell
rm -r ~/.local/share/photo-cull ~/Applications/photo-cull.app ~/.local/bin/photo-cull
```

On Linux, paste this line into a terminal and press Enter:

```shell
rm -r ~/.local/share/photo-cull ~/.local/share/applications/photo-cull.desktop ~/.local/bin/photo-cull
```

## Contribute

To work on the code, read [CONTRIBUTING.md](CONTRIBUTING.md).

## Licence

[MIT](LICENSE). FFmpeg, Czkawka and uv are installed separately under their own licences.

## Screenshot photos

All CC0 from Wikimedia Commons, some blurred or cropped for the demo:
[Sunflower field at sunset](https://commons.wikimedia.org/wiki/File:Sunflower_field_at_sunset.jpg),
[Sunflower field in late afternoon sun with cloudy sky in Munich, Germany](https://commons.wikimedia.org/wiki/File:Sunflower_field_in_late_afternoon_sun_with_cloudy_sky_in_Munich,_Germany.jpg),
[Big Sunflower waiting for a Visitor](https://commons.wikimedia.org/wiki/File:Big_Sunflower_waiting_for_a_Visitor.jpg),
[Boats-sailboats-harbor-harbour (23697998574)](<https://commons.wikimedia.org/wiki/File:Boats-sailboats-harbor-harbour_(23697998574).jpg>),
[Cobourg Harbour, July 2018 (8)](<https://commons.wikimedia.org/wiki/File:Cobourg_Harbour,_July_2018_(8).jpg>),
[Coffee steaming in a mug](https://commons.wikimedia.org/wiki/File:Coffee_steaming_in_a_mug.jpg).
