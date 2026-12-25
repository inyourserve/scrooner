"""The need_resolver fixture (../conftest.py): no silent pass without the resolver output, no skip in CI."""
import json

import pytest


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    """A checkout holding a pointer and not the file, with no Storage credentials."""
    pointers = tmp_path / 'data-team/strategy/handoff/resolver'
    pointers.mkdir(parents=True)
    (pointers / 'ZZZ.csv.json').write_text(json.dumps({'sha256': '0' * 64, 'bytes': 1, 'rules_version': None}))
    for name in ('SUPABASE_URL', 'SUPABASE_SERVICE_ROLE_KEY', 'CI'):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


@pytest.mark.parametrize('names', [(), ('ZZZ.csv',)])
def test_without_credentials_the_test_is_skipped_naming_the_hydrate_command(need_resolver, checkout, names):
    with pytest.raises(pytest.skip.Exception, match='handoff.py hydrate resolver'):
        need_resolver(*names, root=checkout)


def test_in_ci_a_missing_file_is_a_failure(need_resolver, checkout, monkeypatch):
    monkeypatch.setenv('CI', 'true')
    with pytest.raises(RuntimeError, match='could not be read'):
        need_resolver(root=checkout)
