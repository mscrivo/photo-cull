#!/usr/bin/env bash
# Installs or updates photo-cull on Linux or macOS for the current user. No administrator rights needed. Paste into a terminal:
#   curl -fsSL https://raw.githubusercontent.com/mscrivo/photo-cull/main/install.sh | bash
# To skip the question: ... | bash -s -- --yes
# To install from a .tar.gz you already have: ./install.sh --from photo-cull.tar.gz
set -euo pipefail

repo=https://github.com/mscrivo/photo-cull
uv_version=0.14.0 # Renovate updates this, and the tools in main

die() {
    echo "photo-cull: $*" >&2
    exit 1
}

download() { # URL FILE [SHA256]
    curl -fL --retry 3 --progress-bar -o "$2" "$1" || die "could not download $1"
    [ -z "${3:-}" ] || echo "$3  $2" | "${sha256[@]}" -c --status || die "$1 is not the file that was expected. Nothing was installed from it."
}

# Everything is in functions and the last line starts it, so a download that breaks off halfway runs nothing
main() {
    local yes='' from=''
    while [ $# -gt 0 ]; do
        case $1 in
            --yes) yes=1 ;;
            --from) from=$(readlink -f "${2:?--from needs a file}") && shift ;;
            *) die "unknown option $1" ;;
        esac
        shift
    done

    sha256=(sha256sum) # not local: download uses it
    local mac='' needs='curl tar gzip xz sha256sum' oldest='glibc 2.34' menu='your app menu'
    case $(uname -s) in
        Linux) ;;
        Darwin)
            mac=1 oldest='macOS 14' menu='the Applications folder in your home folder'
            sha256=(shasum -a 256) needs='curl tar shasum' # its tar reads .xz by itself
            ;;
        *) die 'this installer is for Linux and macOS. The README has the one for Windows.' ;;
    esac
    # The version and SHA-256 of each tool. Renovate updates them, and finds them by this layout (see renovate.json).
    local czkawka ffmpeg czkawka_file ffmpeg_file
    case ${mac:+mac-}$(uname -m) in
        mac-arm64)
            czkawka='12.0.2 3362df5776b209b6365482768bc960e5a853f1b554787954c4a4c64e90bc2c75'
            ffmpeg='v8.1.3-2 d898cc819e7c4e9219d6410ddbdaada0838f14bec6ff89e283639915394cb43f'
            czkawka_file=mac_czkawka_cli_arm64
            ffmpeg_file=portable_macarm64-gpl.tar.xz
            ;;
        mac-*) die 'this needs a Mac with Apple silicon (M1 or later). There is no ready-made Czkawka for Intel Macs.' ;;
        x86_64)
            czkawka='12.0.2 61e7e8ac3f42338957ddc0739df653b9df6ff2958cab3b4cce14663b39c40843'
            ffmpeg='v8.1.3-2 1df84d04c4322902dba81c290508cdf3d89524d210b9fe03154bea6c4e3bfbb6'
            czkawka_file=linux_czkawka_cli_x86_64
            ffmpeg_file=portable_linux64-gpl.tar.xz
            ;;
        aarch64 | arm64)
            czkawka='12.0.2 3a65408ca30036cf1cd993112bde6288e13c870842d12131dee8b4e435325c38'
            ffmpeg='v8.1.3-2 6522585818059cc886363fb1dee86ac9b8579fec3b914337fb92974ef9eb9884'
            czkawka_file=linux_czkawka_cli_arm64
            ffmpeg_file=portable_linuxarm64-gpl.tar.xz
            ;;
        *) die "there are no ready-made tools for this kind of processor ($(uname -m))." ;;
    esac
    local czkawka_version=${czkawka% *} czkawka_sha=${czkawka#* } ffmpeg_version=${ffmpeg% *} ffmpeg_sha=${ffmpeg#* }
    local need
    for need in $needs; do
        command -v "$need" >/dev/null || die "this needs $need. Install it with your package manager, then try again."
    done

    local data=${XDG_DATA_HOME:-$HOME/.local/share}
    local app=$data/photo-cull bin=$HOME/.local/bin
    local tools=$app/tools command=$bin/photo-cull
    if [ -e "$command" ] && [ "$(readlink -f "$command")" != "$(readlink -f "$app")/photo-cull.sh" ]; then
        die "$command already exists and is something else. Move it away, then try again."
    fi

    # a tool is fetched again only when the version above changes
    local get_uv='' get_czkawka='' get_ffmpeg=''
    [ -x "$tools/uv" ] || uv --version >/dev/null 2>&1 || get_uv=1
    [ "$(cat "$tools/czkawka.sha256" 2>/dev/null)" = "$czkawka_sha" ] || get_czkawka=1
    [ "$(cat "$tools/ffmpeg.sha256" 2>/dev/null)" = "$ffmpeg_sha" ] || get_ffmpeg=1
    if [ -n "$get_uv$get_czkawka$get_ffmpeg" ]; then
        echo "photo-cull needs these free tools, kept in $tools:"
        [ -z "$get_uv" ] || echo '   uv, which sets up Python privately (https://docs.astral.sh/uv/)'
        [ -z "$get_czkawka" ] || echo '   Czkawka, about 30 MB (https://github.com/qarmin/czkawka)'
        [ -z "$get_ffmpeg" ] || echo '   FFmpeg, about 60 MB (https://ffmpeg.org, built by https://github.com/jellyfin/jellyfin-ffmpeg)'
        echo 'Continuing also accepts their licence terms.'
        if [ -z "$yes" ]; then
            local answer=''
            # not from standard input: with curl | bash, that is this script
            { read -rp 'Install them? [y/N] ' answer </dev/tty; } 2>/dev/tty || die 'could not ask. Add --yes to agree.'
            case $answer in [yY] | [yY][eE][sS]) ;; *) die 'nothing was installed.' ;; esac
        fi
    fi

    mkdir -p "$data" "$bin"
    tmp=$(mktemp -d "$data/.photo-cull-XXXXXX") # not local: the trap runs after this function has ended
    trap 'rm -rf "$tmp"' EXIT

    if [ -z "$from" ]; then
        local latest
        latest=$(curl -fsSLo /dev/null -w '%{url_effective}' "$repo/releases/latest") || die "could not reach $repo"
        from=$tmp/photo-cull.tar.gz
        echo "Downloading photo-cull ${latest##*/}"
        download "$repo/archive/refs/tags/${latest##*/}.tar.gz" "$from"
    fi
    mkdir "$tmp/files" "$tmp/tools"
    tar -xzf "$from" -C "$tmp/files"
    local new
    new=$(find "$tmp/files" -name photo-cull.sh)
    [ -n "$new" ] || die 'the download does not contain photo-cull.'
    new=$(dirname "$new")

    # each tool has to run here before it replaces anything
    if [ -n "$get_uv" ]; then
        echo 'Downloading uv'
        download "https://astral.sh/uv/$uv_version/install.sh" "$tmp/uv.sh"
        UV_UNMANAGED_INSTALL=$tmp/tools sh "$tmp/uv.sh" --quiet </dev/null || die 'could not install uv.'
        "$tmp/tools/uv" --version >/dev/null || die 'uv does not run on this system.'
    fi
    if [ -n "$get_czkawka" ]; then
        echo 'Downloading Czkawka'
        download "https://github.com/qarmin/czkawka/releases/download/$czkawka_version/$czkawka_file" "$tmp/tools/czkawka_cli" "$czkawka_sha"
        chmod +x "$tmp/tools/czkawka_cli"
        "$tmp/tools/czkawka_cli" --version >/dev/null || die "Czkawka does not run on this system. It needs $oldest or newer."
        echo "$czkawka_sha" >"$tmp/tools/czkawka.sha256"
    fi
    if [ -n "$get_ffmpeg" ]; then
        echo 'Downloading FFmpeg'
        download "https://github.com/jellyfin/jellyfin-ffmpeg/releases/download/$ffmpeg_version/jellyfin-ffmpeg_${ffmpeg_version#v}_$ffmpeg_file" \
            "$tmp/ffmpeg.tar.xz" "$ffmpeg_sha"
        mkdir "$tmp/ffmpeg"
        tar -xJf "$tmp/ffmpeg.tar.xz" -C "$tmp/ffmpeg"
        find "$tmp/ffmpeg" -type f \( -name ffmpeg -o -name ffprobe \) -exec mv {} "$tmp/tools/" \;
        for need in ffmpeg ffprobe; do
            "$tmp/tools/$need" -version >/dev/null || die 'FFmpeg does not run on this system.'
        done
        echo "$ffmpeg_sha" >"$tmp/tools/ffmpeg.sha256"
    fi

    mkdir -p "$tools"
    find "$tmp/tools" -mindepth 1 -maxdepth 1 -exec mv -f {} "$tools/" \;
    # clear out the old version, but keep the Python environment so an update is quick
    find "$app" -mindepth 1 -maxdepth 1 ! -name .venv ! -name tools -exec rm -rf {} +
    cp -R "$new/." "$app/"
    chmod +x "$app/photo-cull.sh"
    ln -sfn "$app/photo-cull.sh" "$command"

    echo 'Setting up Python'
    local version
    version=$("$command" --version) || die 'photo-cull was installed, but does not start. See above.'
    # Macs and many Linux desktops can't show a Windows icon
    local icon=$app/photo-cull.png
    [ -z "$mac" ] || icon=$app/photo-cull.icns
    PATH="$tools:$PATH" uv run --quiet --locked --project "$app" python -c \
        'import sys; from PIL import Image; Image.open(sys.argv[1]).save(sys.argv[2])' "$app/photo-cull.ico" "$icon"
    if [ -n "$mac" ]; then mac_app; else linux_menu; fi

    echo
    echo "photo-cull $version is installed. Start it from $menu, or with: photo-cull"
    case :$PATH: in
        *:"$bin":*) ;;
        *) echo "That command needs $bin in your PATH. Until then, use: $command" ;;
    esac
}

# These two use the variables of main

linux_menu() {
    mkdir -p "$data/applications"
    cat >"$data/applications/photo-cull.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=photo-cull
Comment=Find, review and quarantine duplicate and poor-quality photos and videos
Exec=env PHOTO_CULL_MENU=1 "$app/photo-cull.sh"
Icon=$icon
Terminal=true
Categories=Graphics;Photography;
EOF
}

# A small app that opens photo-cull in a Terminal window, which shows its progress
mac_app() {
    local contents=$HOME/Applications/photo-cull.app/Contents
    mkdir -p "$contents/MacOS" "$contents/Resources"
    cp "$app/photo-cull.sh" "$app/photo-cull.command" # Terminal runs files with this extension
    cp "$icon" "$contents/Resources/photo-cull.icns"
    printf '#!/bin/sh\nexec open -a Terminal "%s"\n' "$app/photo-cull.command" >"$contents/MacOS/photo-cull"
    chmod +x "$contents/MacOS/photo-cull"
    # without the last key, a Mac takes a script for an Intel app and offers to install Rosetta
    cat >"$contents/Info.plist" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleName</key><string>photo-cull</string>
    <key>CFBundleIdentifier</key><string>io.github.mscrivo.photo-cull</string>
    <key>CFBundlePackageType</key><string>APPL</string>
    <key>CFBundleExecutable</key><string>photo-cull</string>
    <key>CFBundleIconFile</key><string>photo-cull</string>
    <key>LSArchitecturePriority</key><array><string>arm64</string></array>
</dict>
</plist>
EOF
}

main "$@"
