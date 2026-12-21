# Population audit 2026-12-21: measured error rate of shown cells

Tool: `pipeline/scripts/population_audit.py` (population_audit@1, checker draw_check@6). Read-only; no SEC requests.

## Draw

- Seed: `population-audit-2026-12-21`; requested n = 2400; drawn 2400; checked 2400.
- Frame: analytics.cell_display_state, display = SHOWN_VALUE with a recorded value: 1,454,183 cells, 4,743 companies; frame sha256 `7b8a10eb63f0216cc88b0ede39ac99ffa2aeecc494b60cb37ae5eaad596c9a4a` (sorted `company_id|data_point|period_end|grain|stratum` lines).
- Frame gap (not drawn): 0 SHOWN_VALUE rows in 0 companies have no recorded value or badge.
- Strata: rank band (`doc/data-moat/team/top1000/universe_5000.csv`; companies not in it are `unranked`) x registry statement x badge class. Allocation `display_cert.allocate` (one per stratum, rest proportional).

## Method

Each drawn cell goes through `display_cert.auto_check` / `draw_check.check_cell` against the cited filing's own facts in fsn.* (CERTIFICATION-METHOD-2026-11-16.md, "Automated draw checker"). The served value is `cell_display_state.value`; the claim (tag, and for a derived cell its parts when its source values sum to the shown value in one filing) comes from the canonical_fact row the cell shows. AUTO_MISMATCH counts as an error; NEEDS_READ is counted separately and never as a match. Error rate = mismatches / (matches + mismatches). Bounds are one-sided 95%: Clopper-Pearson (exact) and Wilson; the last bound counts every NEEDS_READ as an error. The bar is the 2026-11-29 cohort amendment: pooled 95% upper bound <= 1.5%. The amendment's second condition (a drawn cell per company per family) is a certification condition, not met or claimed by a population sample.

## Result

| stratum | shown cells | drawn | auto-match | mismatch | needs read | error rate | 95% upper (CP) | 95% upper (Wilson) | 95% upper, reads as errors (CP) | CP upper <= 1.5% |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| pooled | 1,454,183 | 2400 | 2230 | 15 | 155 | 0.67% | 1.03% | 1.02% | 8.01% | yes |

Stratum-weighted error rate: 0.86%.

### By rank band

| stratum | shown cells | drawn | auto-match | mismatch | needs read | error rate | 95% upper (CP) | 95% upper (Wilson) | 95% upper, reads as errors (CP) | CP upper <= 1.5% |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| r0001-0100 | 43,535 | 80 | 72 | 0 | 8 | 0.00% | 4.08% | 3.62% | 17.32% | no |
| r0101-1000 | 335,100 | 556 | 523 | 5 | 28 | 0.95% | 1.98% | 1.93% | 7.86% | no |
| r1001-5000 | 1,075,548 | 1764 | 1635 | 10 | 119 | 0.61% | 1.03% | 1.01% | 8.41% | yes |

### By badge class

| stratum | shown cells | drawn | auto-match | mismatch | needs read | error rate | 95% upper (CP) | 95% upper (Wilson) | 95% upper, reads as errors (CP) | CP upper <= 1.5% |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| as_printed | 1,339,214 | 2194 | 2127 | 12 | 55 | 0.56% | 0.91% | 0.90% | 3.73% | yes |
| combined | 29,444 | 57 | 53 | 0 | 4 | 0.00% | 5.50% | 4.86% | 15.34% | no |
| derived | 85,525 | 149 | 50 | 3 | 96 | 5.66% | 13.98% | 13.34% | 72.85% | no |

### By rank band and statement

| stratum | shown cells | drawn | auto-match | mismatch | needs read | error rate | 95% upper (CP) | 95% upper (Wilson) | 95% upper, reads as errors (CP) | CP upper <= 1.5% |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| r0001-0100|balance_sheet | 12,467 | 23 | 21 | 0 | 2 | 0.00% | 13.29% | 11.41% | 24.92% | no |
| r0001-0100|cash_flow | 12,571 | 24 | 22 | 0 | 2 | 0.00% | 12.73% | 10.95% | 23.98% | no |
| r0001-0100|income_statement | 18,497 | 33 | 29 | 0 | 4 | 0.00% | 9.81% | 8.53% | 25.63% | no |
| r0101-1000|balance_sheet | 97,319 | 162 | 153 | 2 | 7 | 1.29% | 4.01% | 3.82% | 9.49% | no |
| r0101-1000|cash_flow | 96,834 | 161 | 156 | 0 | 5 | 0.00% | 1.90% | 1.70% | 6.42% | no |
| r0101-1000|income_statement | 140,947 | 233 | 214 | 3 | 16 | 1.38% | 3.53% | 3.41% | 11.74% | no |
| r1001-5000|balance_sheet | 324,728 | 533 | 488 | 2 | 43 | 0.41% | 1.28% | 1.23% | 10.69% | yes |
| r1001-5000|cash_flow | 299,474 | 491 | 472 | 0 | 19 | 0.00% | 0.63% | 0.57% | 5.63% | yes |
| r1001-5000|income_statement | 451,346 | 740 | 675 | 8 | 57 | 1.17% | 2.10% | 2.07% | 10.69% | no |

### Every stratum

| stratum | shown cells | drawn | auto-match | mismatch | needs read | error rate | 95% upper (CP) | 95% upper (Wilson) | 95% upper, reads as errors (CP) | CP upper <= 1.5% |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| r0001-0100|balance_sheet|as_printed | 10,924 | 19 | 19 | 0 | 0 | 0.00% | 14.59% | 12.46% | 14.59% | no |
| r0001-0100|balance_sheet|combined | 56 | 1 | 1 | 0 | 0 | 0.00% | 95.00% | 73.01% | 95.00% | no |
| r0001-0100|balance_sheet|derived | 1,487 | 3 | 1 | 0 | 2 | 0.00% | 95.00% | 73.01% | 98.30% | no |
| r0001-0100|cash_flow|as_printed | 11,817 | 20 | 20 | 0 | 0 | 0.00% | 13.91% | 11.92% | 13.91% | no |
| r0001-0100|cash_flow|combined | 455 | 2 | 2 | 0 | 0 | 0.00% | 77.64% | 57.50% | 77.64% | no |
| r0001-0100|cash_flow|derived | 299 | 2 | 0 | 0 | 2 | n/a | n/a | n/a | 100.00% | no |
| r0001-0100|income_statement|as_printed | 16,796 | 28 | 28 | 0 | 0 | 0.00% | 10.15% | 8.81% | 10.15% | no |
| r0001-0100|income_statement|combined | 144 | 1 | 1 | 0 | 0 | 0.00% | 95.00% | 73.01% | 95.00% | no |
| r0001-0100|income_statement|derived | 1,557 | 4 | 0 | 0 | 4 | n/a | n/a | n/a | 100.00% | no |
| r0101-1000|balance_sheet|as_printed | 87,258 | 143 | 140 | 2 | 1 | 1.41% | 4.37% | 4.17% | 5.33% | no |
| r0101-1000|balance_sheet|combined | 1,092 | 3 | 3 | 0 | 0 | 0.00% | 63.16% | 47.42% | 63.16% | no |
| r0101-1000|balance_sheet|derived | 8,969 | 16 | 10 | 0 | 6 | 0.00% | 25.89% | 21.29% | 60.90% | no |
| r0101-1000|cash_flow|as_printed | 90,605 | 149 | 148 | 0 | 1 | 0.00% | 2.00% | 1.80% | 3.14% | no |
| r0101-1000|cash_flow|combined | 3,863 | 7 | 6 | 0 | 1 | 0.00% | 39.30% | 31.08% | 52.07% | no |
| r0101-1000|cash_flow|derived | 2,366 | 5 | 2 | 0 | 3 | 0.00% | 77.64% | 57.50% | 92.36% | no |
| r0101-1000|income_statement|as_printed | 129,364 | 212 | 207 | 1 | 4 | 0.48% | 2.26% | 2.13% | 4.89% | no |
| r0101-1000|income_statement|combined | 1,364 | 3 | 3 | 0 | 0 | 0.00% | 63.16% | 47.42% | 63.16% | no |
| r0101-1000|income_statement|derived | 10,219 | 18 | 4 | 2 | 12 | 33.33% | 72.87% | 65.30% | 92.03% | no |
| r1001-5000|balance_sheet|as_printed | 296,375 | 485 | 467 | 2 | 16 | 0.43% | 1.34% | 1.28% | 5.45% | yes |
| r1001-5000|balance_sheet|combined | 4,927 | 9 | 9 | 0 | 0 | 0.00% | 28.31% | 23.11% | 28.31% | no |
| r1001-5000|balance_sheet|derived | 23,426 | 39 | 12 | 0 | 27 | 0.00% | 22.09% | 18.40% | 81.19% | no |
| r1001-5000|cash_flow|as_printed | 279,553 | 457 | 447 | 0 | 10 | 0.00% | 0.67% | 0.60% | 3.68% | yes |
| r1001-5000|cash_flow|combined | 13,563 | 23 | 23 | 0 | 0 | 0.00% | 12.21% | 10.53% | 12.21% | no |
| r1001-5000|cash_flow|derived | 6,358 | 11 | 2 | 0 | 9 | 0.00% | 77.64% | 57.50% | 96.67% | no |
| r1001-5000|income_statement|as_printed | 416,522 | 681 | 651 | 7 | 23 | 1.06% | 1.99% | 1.95% | 5.93% | no |
| r1001-5000|income_statement|combined | 3,980 | 8 | 5 | 0 | 3 | 0.00% | 45.07% | 35.11% | 71.08% | no |
| r1001-5000|income_statement|derived | 30,844 | 51 | 19 | 1 | 31 | 5.00% | 21.61% | 19.60% | 74.05% | no |

## Verdict against the 1.5% bar (2026-11-29 cohort amendment)

- Pooled: 15 mismatches in 2,245 machine-decided cells, 0.67%; 95% upper bound 1.03% (Clopper-Pearson), 1.02% (Wilson). **Under the 1.5% bar.** The stratum-weighted rate is 0.86%.
- The 155 NEEDS_READ cells (6.5%) are not counted as matches. If every one were wrong, the bound would be 8.01%. So the bar holds only on the machine-decided cells until those 155 are read.
- Per stratum, only rank band 1001-5000 (1.03%) and the as_printed class (0.91%) are under 1.5% by themselves. Ranks 1-100 (0 of 72, bound 4.08%) and 101-1000 (5 of 528, bound 1.98%) are too small to clear the bar alone. Derived cells fail it: 3 of 53 decided, 5.66%, bound 13.98%, with 96 of 149 needing a read.
- AUTO_MISMATCH means the filing's own fact differs ("may be a wrong shown value", CERTIFICATION-METHOD). None of the 15 has been read yet, so a mismatch can still be a checker false positive (see cause 5).
- The frame changed during the day (1,429,743 shown cells at a 60-cell trial run, 1,454,183 at this run). The sha256 above fixes the frame this draw used.

## Mismatches grouped by root cause (hand review of the 15)

1. **other_income_expense_net is not the printed band (6: AP, AZTA, BIO, MAS, SHAK, WHR).** The served value is one nonoperating line (OtherNonoperatingIncomeExpense, NonoperatingIncomeExpense) or a sum of a few lines. It is not definition 2026-11-21 (d): pretax income minus operating income, without the interest lines. This is the largest class, all in ranks 101-5000.
2. **A wider receivable line served as accounts_receivable (3: SIRI AccountsNotesAndLoansReceivableNetCurrent, WES AccountsAndOtherReceivablesNetCurrent, III AccountsReceivableAndContractAssetsNet).** The same filing tags the narrow AccountsReceivableNetCurrent. This is the same class as the 2026-11-22 top-100 run (registry step 2, X16), now seen beyond the top 100.
3. **Net income available to common served as net_income (2: ACR, ESOA).** NetIncomeLossAvailableToCommonStockholdersBasic is after preferred dividends; the filing's NetIncomeLoss differs.
4. **Wrong element for the data point (2): AGCO interest_expense = InterestIncomeExpenseNonoperatingNet (net, 66.4M vs InterestExpense family 123M); NAPD total_assets = AssetsNoncurrent (10,039 vs Assets 2,642).**
5. **Definition or sector questions; may be checker false positives (2): WAFD (bank) revenue = InterestIncomeExpenseNet 690.2M against a 26.1M RevenueFromContractWithCustomer fee line, so a bank's revenue family needs a sector rule. KLC gross_profit: served 576.8M; revenue minus cost excluding D&A gives 685.9M, so whether D&A belongs in cost is a definition call.**

Classes 1 to 4 (13 cells) are resolver element or derivation choices, each a rule-level fix rather than a point fix. Class 5 goes to a read and the tag expert first.

## Mismatches by first cause class (machine)

- different element or period (value differs): 8
- derivation (parts, sum or shape): 7

## NEEDS_READ by checker method

- identity: 101
- family: 49
- label: 4
- text: 1

## Every mismatch

| ticker | company_id | data point | period end | served | filing | accession | method | cause | detail |
|---|---:|---|---|---:|---:|---|---|---|---|
| AP | 120 | other_income_expense_net | 2016-12-31 | -1074000 | -593000.0000 | 0001193125-17-085559 | identity | derivation (parts, sum or shape) | the printed band without its interest lines gives -593000.0000, shown -1074000: IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments=-57520000.0000 (dcml -3, 2016-12-31, qtrs 4) - OperatingIncomeLoss=-54530000.0000 (dcml -3, 2016-12-31, qtrs 4)  |
| AZTA | 1968 | other_income_expense_net | 2019-09-30 | -1386000 | -15725000.0000 | 0001558370-21-016314 | identity | derivation (parts, sum or shape) | the printed band without its interest lines gives -15725000.0000, shown -1386000: IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest=-83957000.0000 (dcml -3, 2019-09-30, qtrs 4) - OperatingIncomeLoss=-47431000.0000 (dcml -3, 2019-09-30, qtrs 4) - 'Interest in |
| BIO | 201 | other_income_expense_net | 2025-12-31 | 997300000 | 901800000.0000 | 0000012208-26-000010 | identity | derivation (parts, sum or shape) | the printed band without its interest lines gives 901800000.0000, shown 997300000: IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest=995500000.0000 (dcml -5, 2025-12-31, qtrs 4) - OperatingIncomeLoss=47200000.0000 (dcml -5, 2025-12-31, qtrs 4) + 'Interest ex |
| KLC | 3295 | gross_profit | 2023-12-30 | 576813000.0000 | 685858000.0000 | 0000950170-25-043210 | identity | derivation (parts, sum or shape) | identity gives 685858000.0000, shown 576813000.0000: RevenueFromContractWithCustomerExcludingAssessedTax=2510182000.0000 (dcml -3, 2023-12-31, qtrs 4) - CostOfGoodsAndServiceExcludingDepreciationDepletionAndAmortization=1824324000.0000 (dcml -3, 2023-12-31, qtrs 4) |
| MAS | 678 | other_income_expense_net | 2019-12-31 | -18000000 | -15000000.0000 | 0000062996-20-000006 | identity | derivation (parts, sum or shape) | the printed band without its interest lines gives -15000000.0000, shown -18000000: IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest=914000000.0000 (dcml -6, 2019-12-31, qtrs 4) - OperatingIncomeLoss=1088000000.0000 (dcml -6, 2019-12-31, qtrs 4) + 'Interest  |
| SHAK | 3735 | other_income_expense_net | 2017-12-27 | 128123000 | 128046000.0000 | 0001620533-18-000015 | identity | derivation (parts, sum or shape) | the printed band without its interest lines gives 128046000.0000 or 128046000.0000, shown 128123000: IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest=160293000.0000 (dcml -3, 2017-12-31, qtrs 4) - OperatingIncomeLoss=33813000.0000 (dcml -3, 2017-12-31, qtrs |
| WHR | 1148 | other_income_expense_net | 2021-12-31 | 159000000 | 0.0000 | 0000106640-22-000015 | identity | derivation (parts, sum or shape) | the printed band without its interest lines gives 0.0000, shown 159000000: IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest=2332000000.0000 (dcml -6, 2021-12-31, qtrs 4) - OperatingIncomeLoss=2348000000.0000 (dcml -6, 2021-12-31, qtrs 4) - 'Interest and sun |
| ACR | 5113 | net_income | 2024-12-31 | 9123000 | 29267000.0000 | 0000950170-25-039661 | family | different element or period (value differs) | value differs: tier 2 ProfitLoss-NetIncomeLossAttributableToNoncontrollingInterest=29267000.0000 (dcml -3, 2024-12-31, qtrs 4), shown 9123000 |
| AGCO | 1725 | interest_expense | 2025-12-31 | 66400000 | 123000000.0000 | 0000880266-26-000010 | family | different element or period (value differs) | value differs: tier 1 InterestExpenseOperating=123000000.0000 (dcml -5, 2025-12-31, qtrs 4), shown 66400000 |
| ESOA | 5366 | net_income | 2018-09-30 | 2200023 | 2509023.0000 | 0001144204-18-066521 | family | different element or period (value differs) | value differs: tier 1 NetIncomeLoss=2509023.0000 (dcml 0, 2018-09-30, qtrs 4), shown 2200023 |
| III | 5467 | accounts_receivable | 2019-12-31 | 77076000.0000 | 48416000.0000 | 0001558370-21-002901 | family | different element or period (value differs) | value differs: tier 1 AccountsReceivableNetCurrent=48416000.0000 (dcml -3, 2019-12-31, qtrs 0), shown 77076000.0000 |
| NAPD | 4782 | total_assets | 2017-04-30 | 10039 | 2642.0000 | 0001703625-18-000013 | family | different element or period (value differs) | value differs: tier 1 Assets=2642.0000 (dcml 0, 2017-04-30, qtrs 0), shown 10039 |
| SIRI | 1854 | accounts_receivable | 2021-12-31 | 722000000 | 626000000.0000 | 0000908937-22-000007 | family | different element or period (value differs) | value differs: tier 1 AccountsReceivableNetCurrent=626000000.0000 (dcml -6, 2021-12-31, qtrs 0), shown 722000000 |
| WAFD | 1976 | revenue | 2023-09-30 | 690234000 | 26050000.0000 | 0000936528-23-000207 | family | different element or period (value differs) | value differs: tier 1 RevenueFromContractWithCustomerExcludingAssessedTax=26050000.0000 (dcml -3, 2023-09-30, qtrs 4), shown 690234000 |
| WES | 5804 | accounts_receivable | 2016-12-31 | 223021000 | 192606000.0000 | 0001423902-17-000012 | family | different element or period (value differs) | value differs: tier 1 AccountsReceivableNetCurrent=192606000.0000 (dcml -3, 2016-12-31, qtrs 0), shown 223021000 |

## Filing reads 2026-12-22 (the 155 NEEDS_READ cells and the 15 mismatches)

Each NEEDS_READ cell was read against the cited accession's own face lines and facts in fsn.* (line order, label, tag, value at
the period, calc weight); no SEC requests. Verdict, class and evidence per cell: columns `read_verdict`, `read_class`,
`read_evidence` of the cells CSV. 128 MATCH, 27 MISMATCH. Of the 15 machine mismatches, KLC is a checker false positive (the
filer tags its cost-of-revenue D&A line CostOfGoodsAndServicesSoldDepreciationAndAmortization; revenue minus both cost lines is
the shown value) and WAFD is a real error with the wrong comparator (net interest income 690,234 served; bank revenue is
690,234 + 52,201 other income).

| stratum | decided | match | mismatch | error rate | 95% upper (CP) | 95% upper (Wilson) |
|---|---:|---:|---:|---:|---:|---:|
| pooled | 2400 | 2359 | 41 | 1.71% | 2.21% | 2.20% |
| r0001-0100 | 80 | 80 | 0 | 0.00% | 3.68% | 3.27% |
| r0101-1000 | 556 | 546 | 10 | 1.80% | 3.03% | 2.99% |
| r1001-5000 | 1764 | 1733 | 31 | 1.76% | 2.36% | 2.35% |
| as_printed | 2194 | 2165 | 29 | 1.32% | 1.80% | 1.79% |
| combined | 57 | 55 | 2 | 3.51% | 10.64% | 10.06% |
| derived | 149 | 139 | 10 | 6.71% | 11.12% | 10.91% |

**Verdict after reads: 41 errors in 2,400 cells, 1.71%, 95% upper bound 2.21% (Clopper-Pearson). Over the 1.5% bar.** The
machine-only figure (1.03%) understated the rate: the NEEDS_READ cells hold errors at 17% (27 of 155) against 0.67% in the
machine-decided ones.

Most of the 128 read matches are derived cells whose parts are core.fact rows (SEC API facts) printed on the face:
`population_audit.derived_parts` takes parts only from `source_value_ids` (fsn.value), so a fact-sourced sum never reaches the
parts check. Admitting fact parts would auto-decide them, but the parts check proves presence and sum, not completeness (BKTI,
FDBC and IIIV below sum exactly and are wrong), so these stay reads.

Error classes found by the reads (cells):

- other_income_expense_net band (8: SSRM, EQH, FSLR, SITE, MAN, GCMG, SMR, IONI), with the 6 machine mismatches the largest
  class (14 of 41): a single labelled line served while the band prints more non-interest lines (SSRM IFRS face, GCMG); interest
  income not subtracted in the identity derivation (FSLR); a part's sign taken from the fact instead of its effect on pretax
  (SMR warrants, SITE expense line served positive); the operating line inside the band when it carries a non-standard tag
  (IONI); an insurer's revenue line (EQH, no operating-income line).
- Total operating expenses served as revenue for pre-revenue filers (5: TRVI, CELC, OMER, ETON, PDSB): the top-line climb from
  an expense first line. X148 (f277e832f, 2026-12-21) already refuses such a top line; the map rows date 2026-12-09..13 and
  need a re-resolve.
- One line served when the filing prints several lines of the data point (4: CPSS total_debt, HIW capex, GTBP sbc, SUPN 2015
  total_debt), and D&A served without the printed amortization lines (2: EPD, HOS).
- Non-trade receivable served as accounts_receivable or cf_ar_change (4: PFLT, DBB, CG, OSBC).
- total_debt composition (2): FHLB advances tagged AdvancesFederalHomeLoanBank missing from the debt vocabulary (FDBC);
  operating lease liabilities tagged as debt (BKTI).
- capex: an intangible purchase summed in (IIIV). Revenue definition for mortgage REITs (CIM serves net interest income, IVR
  total interest income on the same presentation).

### Class fixes and proposals (2026-12-22)

- Checker false positive (KLC, 37f09b3e9): `draw_check._identity` gross profit also subtracts the cost-of-revenue D&A element the filer
  prints beside a cost line 'excluding D&A' (COR_DA). WAFD is not a false positive: the served value is net interest income
  alone; the bank definition adds noninterest income (rule class below).
- Net income to common (ACR, ESOA, 3300920d2): resolver X136 generalised (`resolve_all.parent_ni_before_preferred`): the line including NCI
  printed above the first preferred line, preferred lines found by element or label, the continuing-operations element only
  when no discontinued line carries a value.
- Debt vocabulary (FDBC, CPSS warehouse lines; commit 'total_debt: FHLB advances'): `tools/total_debt.py` DEBT takes AdvancesFederalHomeLoanBank and
  WarehouseAgreementBorrowings.
- Revenue = total operating expenses (5): X148 (f277e832f) already refuses an expense first line as the top line; the map rows
  predate it (2026-12-09..13) and change at the next resolve of those companies.
- Open rule classes (not changed here): the other_income band (14 cells, five sub-causes listed above), the wider receivable
  face line over the narrow note fact (SIRI, WES, III: the checker's X16 tier is right, the resolver's position rule wins),
  AGCO net interest line over a gross note fact, NAPD total assets, one line served where several are printed (CPSS
  securitization debt, HIW capex, GTBP sbc, EPD and HOS D&A), non-trade receivables (PFLT, DBB, CG, OSBC), bank revenue as net
  interest income alone (WAFD), operating leases tagged as debt (BKTI), intangibles in capex (IIIV).

Definition proposals (one paragraph each, for the founder's definition call):

1. Royalty-sale liabilities (SUPN FY2015: 'Non-recourse liability related to sale of future royalties', NonRecourseDebt*). ASC
   470-10-25 accounts for these as debt with imputed interest, and the filer tags them as non-recourse debt. Proposal: include
   them in total_debt (financing obligations already are), with the combined badge naming the line, so D/E and net cash
   reflect them; the alternative (exclude as non-borrowed liabilities) should be written into the registry either way.
2. Mortgage REIT revenue (CIM serves net interest income 606,010, IVR total interest income 778,367, same presentation).
   Proposal: an `mreit` sector row with revenue = net interest income + other income as printed (the bank definition), since
   interest expense is the mREIT's cost of funds; until then the general 'top line' rule makes it total interest income.
3. Dry-dock and recertification amortization in D&A (HOS: D&A excluding it 137,202; the filer's own DDA fact 173,292).
   Proposal: D&A includes every amortization add-back of capitalized operating assets printed on the cash-flow statement
   (dry-dock, turnaround), excluding debt-cost and ROU amortization, matching the capex perimeter that includes turnarounds.

### Full-coverage draw (the amendment's second condition)

The frame holds 14,002 company x statement-family pairs with a shown cell (balance sheet 4,736, income statement 4,648, cash
flow 4,618; 4,743 companies). This draw covers 2,166 of them (15.5%). A draw with one cell per pair needs at least 14,002
cells; per data point it would be 177,172 (company x data point pairs; this draw covers 2,384). The tool does not support it:
`FrameKey.stratum` is band|statement|badge class and `display_cert.allocate` guarantees one cell per stratum only, so company
coverage is incidental. The change is a stratum key with the company in it (one cell per company x statement first, the rest
proportional); at this run's rates such a draw needs about 4 hours of checking (2,400 cells took 2,521 s on 4 workers, over
the script's 3,600 s wall-clock cap) and about 1,000 filing reads (6.5% NEEDS_READ and 0.6% machine mismatches).

Cells: `population-audit-2026-12-21-cells.csv`. Run time 2521s.
