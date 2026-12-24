#!/usr/bin/env bash
# Install pre-commit-audit as the git pre-commit hook of a Flutter app.
# The Flutter app (pubspec.yaml) must be at the root of its git repository.
# Usage: ./install_hook.sh [path/to/flutter/app]   (default: current directory)
set -euo pipefail

src="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/pre_commit_audit.py"
target="$(cd "${1:-.}" && pwd)"

[ -f "$target/pubspec.yaml" ] || { echo "Not a Flutter project: $target" >&2; exit 1; }
top="$(git -C "$target" rev-parse --show-toplevel)" || { echo "Not a git repository: $target" >&2; exit 1; }
[ "$(cd "$top" && pwd -P)" = "$(cd "$target" && pwd -P)" ] || {
  echo "The Flutter app must be the repository root ($top). Run the script from CI, or use the pre-commit framework with args: [path/to/app]." >&2
  exit 1
}
! shared="$(git -C "$target" config core.hooksPath)" || { echo "Refusing: core.hooksPath is set ($shared), other repositories may use the same hooks." >&2; exit 1; }
hooks="$(git -C "$target" rev-parse --git-path hooks)"
case "$hooks" in /*) ;; *) hooks="$target/$hooks" ;; esac
mkdir -p "$hooks"
dest="$hooks/pre-commit"
if [ -L "$dest" ] && [ "$(readlink "$dest")" = "$src" ]; then
  echo "Already installed: $dest"
  exit 0
fi
if [ -L "$dest" ] && [[ "$(readlink "$dest")" == */pre_commit_audit.py ]]; then
  echo "Replacing the link to another clone: $(readlink "$dest")"
elif [ -e "$dest" ] || [ -L "$dest" ]; then
  [ ! -e "$dest.bak" ] && [ ! -L "$dest.bak" ] || {
    echo "Refusing: $dest and $dest.bak both exist. Move one of them first." >&2
    exit 1
  }
  mv "$dest" "$dest.bak"
  echo "Existing hook moved to $dest.bak (it no longer runs)"
fi

chmod +x "$src"
ln -sf "$src" "$dest"
echo "Installed: $dest -> $src"
