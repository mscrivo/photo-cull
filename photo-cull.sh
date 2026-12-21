#!/usr/bin/env bash
# Starts photo-cull on Linux and macOS: photo-cull.sh [FOLDER]. install.sh puts the tools it needs in tools/.
here=$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")
export PATH="$here/tools:$PATH"
# --project, not cd, so that a relative FOLDER still works
uv run --quiet --locked --project "$here" "$here/src/app.py" "$@"
code=$?
if [ -n "${PHOTO_CULL_MENU:-}" ]; then # started from the app menu, whose window closes when this ends
    echo
    read -rp 'Press Enter to close this window. '
fi
exit "$code"
