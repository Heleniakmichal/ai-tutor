#!/usr/bin/env bash
# Regenerate the hash-pinned requirements.txt from requirements.in (needs network + uv). Review the diff before use:
# a changed version or a new package is a supply-chain decision, see docs/security.md.
set -euo pipefail
cd "$(dirname "$0")/.."
command -v uv >/dev/null 2>&1 || { echo "uv is required: https://docs.astral.sh/uv/" >&2; exit 1; }
tmp="$(mktemp)"
trap 'rm -f "$tmp"' EXIT
uv pip compile requirements.in --generate-hashes --python-version "${PYTHON_VERSION:-3.10}" --no-header -o "$tmp"
{
  sed -n '1,4p' requirements.txt
  cat "$tmp"
} > requirements.txt.new
mv requirements.txt.new requirements.txt
echo "requirements.txt regenerated ($(grep -c -- '--hash=' requirements.txt) hashes)"

# optional features (supertonic, opentelemetry): same versions as above for every shared package
uv pip compile requirements-optional.in --constraints requirements.in --generate-hashes \
  --python-version "${PYTHON_VERSION:-3.10}" --no-header -o "$tmp"
{
  echo "# Hash-pinned optional features. GENERATED from requirements-optional.in by scripts/compile-requirements.sh; do not edit."
  echo "# Install AFTER requirements.txt: uv pip install --require-hashes -r requirements-optional.txt"
  cat "$tmp"
} > requirements-optional.txt
echo "requirements-optional.txt regenerated ($(grep -c -- '--hash=' requirements-optional.txt) hashes)"
