"""Resolver output is not in git since the 2026-12-25 storage cutover: a test that reads it asks for it here."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'pipeline', 'src'))
from scrooner_pipeline.common import handoff, repo_archive  # noqa: E402

HYDRATE = 'python3 pipeline/src/scrooner_pipeline/common/handoff.py hydrate resolver'


def _need_resolver(*names, root=handoff.ROOT):
    """Fetch the named resolver files (all of them when none is named) if the checkout lacks them; never overwrites a
    local file. When that fails with no Storage credentials the test is skipped with the reason; in CI it fails, so a
    CI run can never skip it."""
    directory = root / handoff.SETS['resolver']
    try:
        if names:
            for name in names:
                handoff.ensure(directory / name)
        else:
            handoff.files(directory)
    except RuntimeError as e:
        if os.environ.get('CI') or repo_archive._creds():
            raise
        pytest.skip(f'resolver output is not in this checkout and there are no Storage credentials: run `{HYDRATE}` '
                    f'with SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY set ({e})')


@pytest.fixture
def need_resolver():
    return _need_resolver
