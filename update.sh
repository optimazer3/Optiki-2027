#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
if [[ $EUID -ne 0 ]]; then echo 'Run as root.' >&2; exit 1; fi
if [[ -n $(git status --porcelain --untracked-files=no) ]]; then
  echo 'Tracked files have local changes. Update aborted.' >&2; exit 1
fi
git pull --ff-only
python3 deploy.py
