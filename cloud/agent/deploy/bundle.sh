#!/usr/bin/env bash
# On a PC: packs the committed agent and its pinned packages into one file for a gateway (Ubuntu 24.04, x86_64).
#   deploy/bundle.sh [folder for the file] [commit]
set -euo pipefail
out=$(cd "${1:-.}" && pwd)
cd "$(dirname "$0")/.."
commit=$(git rev-parse --short "${2:-HEAD}")
name=vivo-agent-$commit
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
# Git on Windows may turn the line ends into Windows ones, and Linux cannot run such a script.
git -c core.autocrlf=false -c core.eol=lf archive --prefix="$name/" "$commit" \
  edge_agent deploy config.example.toml requirements.txt | tar -x -C "$tmp"
if grep -rlI $'\r' "$tmp/$name"; then echo "error: Windows line ends in the files above" >&2; exit 1; fi
python -m pip install -q --disable-pip-version-check --no-compile --target "$tmp/$name/packages" \
  --platform manylinux2014_x86_64 --python-version 3.12 --only-binary=:all: -r requirements.txt
tar -czf "$out/$name.tar.gz" -C "$tmp" "$name"
cd "$out"
sha256sum "$name.tar.gz"
