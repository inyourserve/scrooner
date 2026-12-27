#!/usr/bin/env bash
# Commit one standard-extract artifact to data/extract-<date> (never main). Used by pipeline-standard-extract.yml and
# pipeline-standard-extract-commit.yml. Run from the repo root of a main checkout.
#   commit_extract.sh ARTIFACT_DIR EXTRACT_RUN_ID
set -euo pipefail
dl=$1 run=$2
[ "$GITHUB_REF" = "refs/heads/main" ] || { echo "::error::main only"; exit 1; }
d=$(date -u +%F)
branch="data/extract-$d"
if git ls-remote --exit-code --heads origin "$branch" >/dev/null 2>&1; then branch="$branch-$run"; fi
case "$branch" in main|master) echo "::error::refusing main"; exit 1;; esac
dest="data-team/tags/line_map/extracts/$d-$run"
mkdir -p "$dest"
for f in filings notefacts memberfacts compfacts zlines clines lentity; do
  cp "$dl/$f.json" "$dest/$f.json"
done
cp "$dl/ciks-source.txt" "$dest/" 2>/dev/null || true
cp "$dl/manifest.json" "$dest/manifest.json"
code=$(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['code_sha'])" "$dest/manifest.json")
# files over GitHub's limit become ordered parts; readers run `extract_chunks.py join <dir>` first
python3 scripts/ci/extract_chunks.py split "$dest"
big=$(find "$dest" -type f -size +95M | head -1)
[ -z "$big" ] || { echo "::error::$big is over 95 MB (GitHub's 100 MB limit); use the artifact"; exit 1; }
git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
git checkout -q -b "$branch"
git add "$dest"
git commit -q -m "Standard extract $d (run $run, code $code)"
git push -q origin "$branch"
echo "pushed $branch: $dest"
echo "branch $branch, path $dest (if split: python3 scripts/ci/extract_chunks.py join $dest)" >> "$GITHUB_STEP_SUMMARY"
