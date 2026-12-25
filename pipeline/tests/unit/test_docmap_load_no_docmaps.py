"""docmap-load runs global_candidates (a sequential scan of company_tag_map) only when there is a docmap to extend: every
company of the flow paid it and timed out (2026-12-25)."""

from scrooner_pipeline.mapper import docmap_loader


def test_docmap_load_without_docmaps_never_scans_the_tag_map(monkeypatch):
    class Cursor:
        description: tuple = ()

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, *a):
            return self

        def fetchall(self):
            return []

    class Conn:
        def cursor(self):
            return Cursor()

    monkeypatch.setattr(
        docmap_loader,
        "global_candidates",
        lambda conn: (_ for _ in ()).throw(AssertionError("scanned company_tag_map")),
    )
    assert docmap_loader.load(Conn(), [], extend_eras=True)["files"] == 0
