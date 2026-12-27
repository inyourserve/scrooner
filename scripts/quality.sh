#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"

pipeline/.venv/bin/pytest pipeline/tests
(cd apps/backend && .venv/bin/pytest tests)
pipeline/.venv/bin/python -m compileall -q pipeline/src apps/backend
python3 scripts/check_migrations.py
python3 scripts/check_docs.py
python3 scripts/check_secrets.py
python3 scripts/check_design_system.py
(cd apps/app && npm run lint)
(cd apps/app && npm test)
(cd apps/app && npm run build)

lint_paths=(pipeline/src pipeline/scripts apps/backend scripts .github/scripts
  data-team/tags/line_map/tools data-team/tags/library data-team/tags/exam/tools)
python3 scripts/ci/check_dup_module_names.py "${lint_paths[@]}"

if command -v ruff >/dev/null 2>&1; then
  ruff check --select E9,F63,F7,F82,F811 --config 'lint.dummy-variable-rgx="^_$"' "${lint_paths[@]}"
else
  echo "ruff not installed locally; CI runs the required correctness lint"
fi
