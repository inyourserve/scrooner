"""Audit row 18 (throughput): a company run parses only the resolver files that hold the company, never the whole
directory (~1 GB, minutes per process, about six processes per company), and gets exactly the same claims. Pure."""

from __future__ import annotations

import inspect

import pytest

from scrooner_pipeline.mapper import derived_cells as dcl
from scrooner_pipeline.mapper import hide_audit as ha
from scrooner_pipeline.mapper import resolver_files as rf
from scrooner_pipeline.mapper import structural_direct as sd
from scrooner_pipeline.mapper import structural_loader as sl
from scrooner_pipeline.mapper import top100_coverage as t100

HEAD = "cik,ticker,data_point,period_end,grain,decision,nodes,value,accession,column,calc_check,flags,quote,locator,quote_period,resolver_version\n"
ACC = "0000000001-17-000001"
AAA, BBB, CCC = "0000000011", "0000000022", "0000000033"


def _row(cik, ticker, dp="total_assets", decision="mapped", flags="", pe="2016-12-31"):
    return f"{cik},{ticker},{dp},{pe},I,{decision},Assets=100 [R2.htm:1] | why: x,100,{ACC},own,ok,{flags},,,,v1\n"


@pytest.fixture
def resolver(tmp_path):
    d = tmp_path / "resolver"
    d.mkdir()
    (d / "AAA.csv").write_text(HEAD + _row(AAA, "AAA"))
    (d / "BBB.csv").write_text(
        HEAD
        + _row(BBB, "BBB")
        + _row(BBB, "BBB", dp="total_debt", decision="not_in_template")
    )
    # a second file holding AAA's cik (another ticker) and an unpadded cik: both must still be found
    (d / "CCC.csv").write_text(
        HEAD + _row("33", "CCC") + _row(AAA, "CCC", pe="2015-12-31")
    )
    for c in (sd._claims_by_cik, dcl._gp_claims, rf._cik_index):
        c.cache_clear()
    return d


def _opened(monkeypatch) -> list[str]:
    seen: list[str] = []
    real = sl.csv.DictReader

    def spy(fh, *a, **k):
        seen.append(getattr(fh, "name", "").rsplit("/", 1)[-1])
        return real(fh, *a, **k)

    monkeypatch.setattr(sl.csv, "DictReader", spy)
    return seen


def test_one_company_parses_only_its_files_and_gets_the_same_claims(
    resolver, monkeypatch
):
    full = sd._claims_by_cik(str(resolver))
    opened = _opened(monkeypatch)
    assert sd.claims_for(resolver, BBB) == full[BBB]
    assert [n for n in opened if n != "roles.csv"] == ["BBB.csv"]
    assert sd.claims_for(resolver, AAA) == full[AAA] and len(full[AAA]) == 2
    assert sd.claims_for(resolver, CCC) == full[CCC]
    assert sd.claims_for(resolver, "0000000099") == ()


def test_a_single_file_is_read_whole(resolver):
    one = resolver / "CCC.csv"
    assert rf.files_for(one, [AAA]) is None
    assert len(sd.claims_for(one, AAA)) == 1


def test_gp_claims_of_one_company_open_only_its_files(resolver, monkeypatch):
    seen: list[str] = []
    real = dcl.gp_claim
    monkeypatch.setattr(
        dcl, "gp_claim", lambda row: seen.append(row["ticker"]) or real(row)
    )
    dcl._gp_claims(str(resolver), BBB)
    assert set(seen) == {"BBB"}


class _Cur:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, *a):
        return self

    def fetchall(self):
        return [(BBB, 2), (AAA, 1)]


class _Conn:
    def cursor(self):
        return _Cur()


def test_the_loader_reads_only_the_requested_companies(resolver, monkeypatch):
    class Stop(Exception):
        pass

    got: list = []

    def fake(path, files=None, no_line=None):
        got.append(files)
        raise Stop

    monkeypatch.setattr(sl, "read_claims", fake)
    monkeypatch.setattr(
        sl.dl,
        "companies_by_ticker",
        lambda conn: {"BBB": {(2, BBB)}, "AAA": {(1, AAA)}},
    )
    for ids in ({2}, None):
        with pytest.raises(Stop):
            sl.load(_Conn(), resolver, company_ids=ids)
    assert got == [[resolver / "BBB.csv"], None]


LOADERS = (
    "load_not_in_template",
    "load_only_combined",
    "load_absent_in_own",
    "load_stated_zero",
    "load_filing_read_hides",
    "load_resolver_steps",
)


@pytest.mark.parametrize("name", LOADERS)
def test_coverage_loaders_read_only_the_exported_tickers(name, resolver, monkeypatch):
    asked: list = []
    real = rf.iter_rows
    monkeypatch.setattr(
        rf,
        "iter_rows",
        lambda d, tickers=None: asked.append(tickers) or real(d, tickers),
    )
    getattr(t100, name)(resolver.parent, tickers={"BBB"})
    assert asked == [{"BBB"}]
    # build_rows hands every loader the exported companies' tickers
    assert f"{name}(tickers=tickers)" in inspect.getsource(t100.build_rows)


def test_ticker_scoped_results_equal_the_full_read_for_that_ticker(resolver):
    full = t100.load_not_in_template(resolver.parent)
    assert full == {("BBB", "total_debt")}
    assert t100.load_not_in_template(resolver.parent, tickers={"BBB"}) == full
    assert t100.load_not_in_template(resolver.parent, tickers={"AAA"}) == set()


def test_the_hide_vocabulary_is_built_from_the_exported_tickers(resolver, tmp_path):
    full = ha.build_vocab(library_dir=tmp_path, resolver_dir=resolver.parent)
    one = ha.build_vocab(
        library_dir=tmp_path, resolver_dir=resolver.parent, tickers={"AAA"}
    )
    assert one.company_tags == {
        k: v for k, v in full.company_tags.items() if k[0] == "AAA"
    }
    assert (
        "tickers=tickers"
        in inspect.getsource(t100.build_rows).split("ha.build_vocab(")[1][:80]
    )
