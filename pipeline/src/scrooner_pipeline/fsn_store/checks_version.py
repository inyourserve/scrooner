"""The order of fsn.filing_check rows: which checkout's rows are newer. tests/unit/test_checker_version_pin.py fails
when the code or a register changes without its number going up, in the same commit.

CHECKER_VERSION: the checker's code (checks.CHECKER_SOURCES). A bump re-checks every filing.
REGISTER_VERSION: the two correction registers (filer_xbrl_errors.csv, fsn_dropped_facts.csv). A bump re-checks only the
filings whose own rows changed."""

CHECKER_VERSION = 1
REGISTER_VERSION = 1
