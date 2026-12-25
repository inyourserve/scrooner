# Card family: Net income, EPS and share counts (written 2026-10-19 by the Tag Expert)
<!-- HAND-WRITTEN card: all prose outside the generated block at the end is written by hand and never rewritten. The block between the BEGIN/END GENERATED markers is rebuilt from library.csv by data-team/tags/library/build_library.py. -->

Tags: `us-gaap:NetIncomeLoss`, `ProfitLoss`, `NetIncomeLossAttributableToNoncontrollingInterest`, `NetIncomeLossAvailableToCommonStockholdersBasic`, `IncomeLossFromContinuingOperations`, `IncomeLossAttributableToParent`, `EarningsPerShareBasic`, `EarningsPerShareDiluted`, `EarningsPerShareBasicAndDiluted`, `IncomeLossFromContinuingOperationsPerBasicShare` / `PerDilutedShare`, `WeightedAverageNumberOfSharesOutstandingBasic`, `WeightedAverageNumberOfDilutedSharesOutstanding`, `WeightedAverageNumberOfShareOutstandingBasicAndDiluted`, `CommonStockSharesOutstanding`, and the cover tags `dei:EntityCommonStockSharesOutstanding`, `dei:EntityPublicFloat`.
Method and limits: as in `revenue.md` (Frames = all SEC filers; DB reads skipped, connections 14-18 > 12). dei definitions come from the definition block inside the BRK 10-K R1 (the dei documentation URL returned 404).

## 1. Official meaning (us-gaap 2025 taxonomy, read 2026-10-19)
| Tag | Period / balance | Definition (shortened) | Status |
|---|---|---|---|
| NetIncomeLoss | duration / credit | "Portion of profit or loss for the period, net of income taxes, which is **attributable to the parent**." | current |
| ProfitLoss | duration / credit | "Consolidated profit or loss, net of income taxes, **including the portion attributable to the noncontrolling interest**." | current |
| NetIncomeLossAttributableToNoncontrollingInterest | duration / debit | Net income attributable to noncontrolling interest | current |
| NetIncomeLossAvailableToCommonStockholdersBasic | duration / credit | After tax, NCI, **preferred dividends** and participating securities: income available to common | current |
| IncomeLossFromContinuingOperations | duration / credit | After-tax income from continuing operations attributable to the parent | current |
| IncomeLossAttributableToParent | duration / credit | "**Before tax**, attributable to parent. Includes continuing, discontinued, equity method" | current |
| EarningsPerShareBasic / Diluted | duration / none | Net income (loss) per share of common stock / assuming dilutive issuance | current |
| EarningsPerShareBasicAndDiluted | duration | EPS where basic = diluted | present in 2017, 2019, 2020, 2021 and 2024 taxonomy files; **absent from the 2025 file**; the 2018 file check was inconclusive |
| WeightedAverageNumberOfSharesOutstandingBasic | duration | Basic weighted-average shares | current |
| WeightedAverageNumberOfDilutedSharesOutstanding | duration | Diluted weighted-average shares | current |
| WeightedAverageNumberOfShareOutstandingBasicAndDiluted | duration | Weighted-average shares where basic = diluted (note the singular "Share" in the name) | present in the 2019, 2021 and 2024 taxonomy files; **absent from the 2025 file** |
| CommonStockSharesOutstanding | instant | Shares of common stock outstanding (balance-sheet date) | current |
| dei:EntityCommonStockSharesOutstanding | instant | "number of shares ... outstanding of each of registrant's classes ... as stated on cover ... Where multiple classes exist define each class by adding class of stock items ... onto the Instrument [Domain]" | current |
| dei:EntityPublicFloat | instant / credit | "Aggregate market value of the voting and non-voting common equity held by non-affiliates ... as of the last business day of the registrant's most recently completed second fiscal quarter." | current |

## 2. Who reports it (Frames, DATA-INFERRED; bank-like in brackets)
| Tag | CY2013 | CY2023 |
|---|---|---|
| NetIncomeLoss | 7,396 (588) | 6,386 (421) |
| ProfitLoss | 3,106 (127) | 3,565 (176) |
| NetIncomeLossAttributableToNoncontrollingInterest | 1,917 (78) | 1,728 (50) |
| EarningsPerShareBasic | 4,573 (562) | 5,821 (413) |
| EarningsPerShareDiluted | 4,279 (543) | 5,718 (405) |
| EarningsPerShareBasicAndDiluted | **3,156 (85)** | **8 (0)** |
| WeightedAverageNumberOfSharesOutstandingBasic | 4,952 (557) | 5,928 (411) |
| WeightedAverageNumberOfDilutedSharesOutstanding | 4,603 (535) | 5,839 (396) |
| WeightedAverageNumberOfShareOutstandingBasicAndDiluted | 2,806 (71) | 7 (0) |
| CommonStockSharesOutstanding | 5,991 (469) | 4,972 (348) |
| dei:EntityCommonStockSharesOutstanding (CY2023Q4I frame) | n/a | 2,717 (107) |
| dei:EntityPublicFloat (CY2023Q2I frame) | n/a | 4,565 (389) |
Findings:
- **Combined EPS/share tags nearly disappeared:** `EarningsPerShareBasicAndDiluted` 3,156 filers (2013) -> 8 (2023); `WeightedAverageNumberOfShareOutstandingBasicAndDiluted` 2,806 -> 7. In 2013 only 703 of the 3,156 also filed `EarningsPerShareBasic`. The 2025 taxonomy dropped both combined tags (they are in the 2024 file). This is the known `basic_eps` vs `EarningsPerShareBasicAndDiluted` gap (CLAUDE.md, 2026-10-10): for pre-2020 small filers it is the only EPS tag.
- CY2023: 3,330 filers carry both `NetIncomeLoss` and `ProfitLoss`; **235 carry only `ProfitLoss`** (no parent-attributable fact); 1,704 of the 1,728 NCI filers also file `ProfitLoss`.
- 205 filers carry EPS basic without diluted and 102 diluted without basic (CY2023).
- The dei frames count (2,717 shares; 4,565 float) is lower than the filer population because multi-class filers and single-class filers differ in dimension use and the frame returns undimensioned or one fact per filer; do not read it as coverage.
- `EntityPublicFloat` exists only for the annual cover (second-quarter date); scaling bug history: eBay $31 quintillion (doc 37).

## 3. How filers use it (filings opened)
| Filing | Statement and rows | Finding |
|---|---|---|
| AAPL 0000320193-25-000079 R3 (me) | "Net income" 112,010M `NetIncomeLoss`; EPS 7.49 / 7.46 `EarningsPerShareBasic/Diluted`; shares 14,948,500K / 15,004,697K `WeightedAverageNumberOfSharesOutstandingBasic` / `...DilutedSharesOutstanding` | clean layout |
| GE 0000040545-26-000008 R3 (me) | "Net income (loss)" 8,698M = **`ProfitLoss`**; "Less ... noncontrolling interests" (6)M `NetIncomeLossAttributableToNoncontrollingInterest`; "attributable to the Company" 8,704M = `NetIncomeLoss`; "attributable to common shareholders" `NetIncomeLossAvailableToCommonStockholdersBasic` (same 8,704M in 2025, 9,188M in 2023 after 295M preferred dividends); continuing-ops EPS tagged `IncomeLossFromContinuingOperationsPerBasicShare` 8.11 and net EPS `EarningsPerShareBasic` 8.20 | the row labelled "Net income" is `ProfitLoss` (incl. NCI), the parent figure is a different row |
| ANDE 0000821026-26-000010 R3 (me) | "Net income (loss)" 119,301K `ProfitLoss`; "attributable to The Andersons" 95,713K `NetIncomeLoss`; face EPS 2.81 / 2.79 tagged **`IncomeLossFromContinuingOperationsPerBasicShare` / `...PerDilutedShare`** | the FY2025 10-K has **no `EarningsPerShareBasic` fact**, while ANDE's FY2024 10-K (0000821026-25-000050) and its 10-Qs do (3.35 for FY2024): same company switched EPS tag between consecutive 10-Ks (companyconcept, me) |
| DHI 0000882184-25-000081 R4 (me) | "Net income" 3,620.9M `ProfitLoss`; "attributable to D.R. Horton" 3,585.2M `NetIncomeLoss`; EPS 11.62 / 11.57; shares 308.5M / 309.9M | standard NCI split |
| HTZ 0001657853-26-000008 R7 (me) | "Net income (loss)" `NetIncomeLoss` (no NCI); pretax `IncomeLossAttributableToParent` | mis-tagged pretax (carried) |
| BRK 0001193125-26-083899 R4 and R1 (me) | "Net earnings" 67,260M `ProfitLoss`; "attributable to Berkshire shareholders" 66,968M `NetIncomeLoss`; EPS on **two classes**: `EarningsPerShareBasic` with `StatementClassOfStockAxis` = Equivalent Class A (46,563) and Equivalent Class B (31.04), average equivalent shares 1,438,223 (A-equivalent) and 2,157,335,13x (B-equivalent). Cover: `EntityCommonStockSharesOutstanding` Class A 511,820 and Class B 1,389,605,139; `EntityPublicFloat` $902.7 billion | EPS and share facts exist only as dimensioned class facts; "Class B share = 1/1,500 Class A" (R4 footnote); an undimensioned EPS lookup finds nothing |
| GOOGL 0001652044-26-000018 R1 (me) | `EntityCommonStockSharesOutstanding`: Class A 5,822,000,000, Class C 5,438,000,000, third class 837,000,000; `EntityPublicFloat` rendered "$ 1.9" under the header "$ in Trillions" | three share facts at one date, one per class; total shares = the sum, not any single fact. The float is stored in dollars; the R-file scales it |
| PNC [32] | net income shown 6,997M is `ProfitLoss`, including 61M NCI; ROE divides by parent equity | the attribution policy is open |
| JPM / SFNC / BANR / DCOM / EWBC [32] | stored net income came from DEF 14A pay-versus-performance facts (57,000M vs 57,048M; BANR x1000) | proxy-statement `NetIncomeLoss` is rounded or scaled; never use |

## 4. Siblings and confusables
- `NetIncomeLoss` (parent) vs `ProfitLoss` (consolidated incl. NCI) vs `NetIncomeLossAvailableToCommonStockholdersBasic` (after preferred dividends and participating securities; can carry a different sign convention: QWTR, BEEM stored values were opposite-signed [28]) vs `IncomeLossFromContinuingOperations` (parent, continuing) vs `IncomeLossAttributableToParent` (**pre-tax**, used by HTZ and others as a pretax row).
- Per-share: `EarningsPerShareBasic` (net) vs `IncomeLossFromContinuingOperationsPerBasicShare` (continuing) vs `...DiscontinuedOperations...PerBasicShare`; the face "Basic EPS" can carry the continuing-ops tag (ANDE, DUK).
- Shares: weighted-average (period, duration) vs `CommonStockSharesOutstanding` (balance sheet instant) vs `dei:EntityCommonStockSharesOutstanding` (cover date, after year end, per class).
- `EntityPublicFloat` is not market capitalisation (non-affiliates only, second-quarter date).

## 5. Known misuses and company quirks
- RELAYED (shards S019/S015/S018, FILING-CHECKED by them): LITE (0001628280-26-057358 R3) and INTU tag "Loss/Income before income taxes" with `IncomeLossAttributableToParent`; ITW tags "Income Before Taxes" with `IncomeLossIncludingPortionAttributableToNoncontrollingInterest`. Never map either as net income; accept as pretax only where it equals net income + income tax for the same context.
- Carried: AEMD `NetIncomeLoss` in a DEF 14A rounded to $10K [28]; BANR DEF 14A fact x1000 [32]; BURU/GURE/NCRA/SVMB EPS re-based after reverse splits the split table lacks (ledger 22).
- NEW (me): ANDE EPS tag switch across consecutive 10-Ks (above).
- NEW (me): BRK and GOOGL carry their EPS/shares/cover shares only as class-dimensioned facts; any "one value per company" rule fails or picks one class.
- NEW (me): the row named "Net income" is `ProfitLoss` at GE, DHI, ANDE, BRK, PNC; stored `net_income` must say which one it is.
- RELAYED (Verifier file 35, FILING-CHECKED by them, not re-opened by me): NVDA 10-Qs carry the period-end `CommonStockSharesOutstanding` only in the equity statement under the equity-component column dimension (24,147M at 2026-07-26, 0001045810-26-000075 R5), so companyfacts has no undimensioned value and the page shows the 10-K count.
- NEW (me, 2026-10-21, FILING-CHECKED): Baker Hughes 0001701605-26-000007 R3 reports EPS only "per Class A common share" (2.62) with no undimensioned EPS fact; Airbnb 0001559720-26-000004 R5 tags its only EPS (4.10, no discontinued ops) with `IncomeLossFromContinuingOperationsPerBasicShare`; 1st Source 0000034782-26-000011 R5 has `ProfitLoss` "Net income" 158,259K and the parent figure on `NetIncomeLossAvailableToCommonStockholdersBasic` 158,277K, no `NetIncomeLoss` on the face; ANF 0001018840-26-000012 cash flow R7 starts with `ProfitLoss` 514,995K while the income statement R3 bottom line is `NetIncomeLoss` 506,921K.
- NEW population (me, FY2025 10-K face, 4,601 filers, DATA-INFERRED): NetIncomeLoss only 3,053; both ProfitLoss and NetIncomeLoss 1,114 (different 750); ProfitLoss only 294; CF starts with ProfitLoss while IS shows parent 724; ProfitLoss - NCI = NetIncomeLoss passes 891 of 907. BS shares outstanding only per class 682; issued only 430; EPS only per class 227; continuing-ops EPS tag only 71. Detail: R2 report sec. 6, 12.
- NEW (me): EPS and share counts for BRK Class A (46,563 per share) and Class B (31.04) differ by 1,500; the pair must not be averaged or compared across companies without the class.

## 6. Mapping verdict
- `NetIncomeLoss`: **safe as parent net income** from the 10-K/10-Q statements of operations (AAPL, GE, ANDE, DHI, BRK FILING-CHECKED); never from DEF 14A or other proxy forms; fall back to `ProfitLoss` only with the NCI split visible (235 CY2023 filers have only `ProfitLoss`). `ProfitLoss` is consolidated, not parent.
- `NetIncomeLossAttributableToNoncontrollingInterest`: safe as the NCI deduction; sign: debit element, GE shows (6) for a negative NCI.
- `NetIncomeLossAvailableToCommonStockholdersBasic`: not a substitute for `NetIncomeLoss` (preferred dividends, sign issues).
- `IncomeLossAttributableToParent`: **never** as net income (pre-tax by definition; HTZ uses it for pretax).
- `EarningsPerShareBasic/Diluted`: safe where a statement-level undimensioned fact exists for the filing's own period (AAPL, GE, DHI). Per-class filers (BRK) and ANDE-type tag switches need a company-scoped exception; `EarningsPerShareBasicAndDiluted` is safe only for pre-2021 periods and 8 CY2023 filers.
- Weighted shares: `...SharesOutstandingBasic` and `...DilutedSharesOutstanding` safe as filed (AAPL, ANDE, DHI, HTZ); the combined basic-and-diluted share tag is era-limited (2,806 -> 7).
- `CommonStockSharesOutstanding` (balance-sheet date) vs `dei:EntityCommonStockSharesOutstanding` (cover): different dates; for multi-class filers sum the class facts, and only after confirming every class is present.
- `dei:EntityPublicFloat`: safe only as "public float" with unit/scale validated (dei can be mis-scaled; ledger 22, doc 37); never as market cap.
- Evidence: FILING-CHECKED for the named filings and the companyconcept series; populations DATA-INFERRED. Verified by: Tag Expert (me), Verifier [28][32].

## 7. FSN-era identification and inbox relays (Tag Expert, 2026-11-09)
Playbooks: [`../playbooks/net_income.md`](../playbooks/net_income.md), [`../playbooks/shares_outstanding.md`](../playbooks/shares_outstanding.md), [`../playbooks/income_statement_and_cfo_others.md`](../playbooks/income_statement_and_cfo_others.md).

**NEW, measured (fsn.*, latest 10-K, 632 companies, DATA-INFERRED):** `net_income_resolved` mapped at 569 (all `NetIncomeLoss`). **30 of the 63 gaps print the parent bottom line on `NetIncomeLossAvailableToCommonStockholdersBasic` with no preferred or participating line**, and `ProfitLoss − NCI = NIACSB` holds (CAT 0000018230-26-000008 R3 l24-26: 8,882 − (−2) = 8,884M; ES 0001628280-26-008461 R5 l17-19). 11 more print NIACSB after a preferred line (not NI to parent). 18 print `ProfitLoss` only. **Shares: the mapper excludes parentheticals and never reads EQ**, while `CommonStockSharesOutstanding` sits in the BS parenthetical at 407 companies and on EQ at 254 (mapped at 18). The release-prep session counts 781 filings at 104 companies mapped across all filings.

Relayed lessons processed (FILING-CHECKED by the named role unless marked; not re-opened by me):
- **Proxy (DEF 14A) NetIncomeLoss**: MA's 10-K face "Net Income" is `ProfitLoss`; its only `NetIncomeLoss` facts FY2021-25 are DEF 14A pay-versus-performance facts (0001141391-26-000021), which the old first_match took. 229 rounded and 23 unscaled proxy findings (CHE 268,550 vs 268,550,000; ANET 2,087 vs 2,087,321,000), 101 flagged authoritative (Data Triage, DATA-INFERRED). **The FSN write reads only 10-K/10-Q face lines, so proxy facts cannot enter it**; MA instead becomes a `ProfitLoss`-only gap (class C in the playbook).
- Mixed bases in one series: when `NetIncomeLoss` copies conflicted, the old first_match fell through to NIACSB (JPM Q4 2025 12,691M, a derived to-common fact) (Period Engineer). In the FSN store a filing either maps NI or not, so a NIACSB rule must apply per filing with the identity check, never as a per-period fallback.
- Midstream partnerships print EPS per LP unit under `NetIncomeLossPerOutstandingLimitedPartnershipUnit…`, not `EarningsPerShareBasic/Diluted` (5 of 14 midstream filers; EPD 0001061219-26-000006 R5) (Sector Analyst). The EPS rules need these, unit-labelled.
- **EPS is never derived**: a Q4 (or Q2/Q3) EPS is valid only if filed. FY − 9M is wrong (MSFT Q4 FY26 4.80 vs 4.81; AAPL Q4 FY25 1.84 vs 1.85) and mixes split bases (KLAC post-split FY minus pre-split quarters = −22.61) (Period Engineer, 8-K Ex. 99.1 checked). HSIC's 10-K quarterly tables carry continuing-ops EPS (0.79) under `EarningsPerShareBasic/Diluted` while the 10-Q has the total 0.77 (0001000228-20-000018): a later 10-K copy must not override the 10-Q total. CP files EPS in CAD (`iso4217_CAD_per_shares`): a USD slot must never take it. FSDS num.txt holds per-share values to 4 decimals (par 0.00001 reads 0.0000): take per-share values from the instance or the API (Data Engineer).
- **Share-count scale errors**: RPAY (all periods) and TBLA (Q2 2026) tag full-unit share counts with scale 3, so they are stored ×1000 (RPAY 83,285,379,000); proven by the printed EPS (Standardization Lead).
- **Share-count sources**: the equity-statement common-stock column is the ISSUED count at PKOH (18,575,430 on `CommonStockSharesOutstanding` vs 14,490,010 at the cover date), CSW, DK and ALOT (Period Engineer). **So the EQ fallback in the shares playbook needs an issued-vs-outstanding check against treasury shares.** Issued − treasury at the BS date is within 0.91% of the cover count at 18 of 39 cover-only companies; RRC files treasury as a NEGATIVE `CommonStockSharesIssued` under an equity-component member.
- `dei:EntityCommonStockSharesOutstanding`: on the filing's own split basis, so it witnesses splits (NVDA 2.46B pre-split vs 24.53B) (Period Engineer). It can be ONE class (SEV cover counts Class B only), dated after the filing (AVLN), redeemable public shares at SPACs (GUAC), and for ADS issuers it counts ORDINARY shares, not ADSs (AKTX, DBVT, GPCR, SLN). Never the period-end cell.
- `TemporaryEquitySharesOutstanding` at SPACs holds the public shares (GUAC 31,510,000 vs founder shares 7,877,500 on `CommonStockSharesOutstanding`); filers also duplicate preferred counts there (STKS). Undimensioned `SharesIssued` is not a share balance (SEV 4,301,846; NSP). Class members can be non-economic (RPAY Class V 100) or not outstanding (HOVR "to be issued").
- Multi-registrant filings: the undimensioned context belongs to the primary registrant; co-registrants are `LegalEntityAxis` members. Companyfacts may serve primary facts under a co-registrant's CIK (ETR) (Data Verifier). The FSN `coreg` column carries this; the store filters `coreg = ''`.

## 8. Folded in from the FSN-expert handover (2026-11-10)
- **10-Ks before about 2021 print Q4 three-month values, EPS included** (MSFT dossier, docs/fsn-expert data-team/fsn/companies/MSFT.md). A printed Q4 beats a derived one; for EPS the derived one is never allowed (§7).

## 9. Engineering relay 2026-11-11 (FILING-CHECKED by Engineering)
- MDT FY2017 prints "Net income" 4,024 (`ProfitLoss`, incl. NCI), then NCI 4, then "attributable to Medtronic" 4,028 (`NetIncomeLoss`); Q2 FY2024 911 / 909 (0001613103-19-000028 R2, 0001613103-24-000165 R2). The two tags are different lines in one statement, never copies of each other. The NCI share can be negative (NI to parent > ProfitLoss, as at CAT).
- `NetIncomeLoss` is also the CF start line (a different role per statement); this is why `stmt` is part of the company_tag_map key.

## 10. Relays 2026-11-11 (cash-flow lane I1-I4, P2-P3; FSN expert part 2 items 8-9)
- **EPS under continuing-ops tags only — DECISION**: when a filing prints no `EarningsPerShareBasic/Diluted` and **no discontinued-operations per-share line**, `IncomeLossFromContinuingOperationsPerBasic/DilutedShare` IS total EPS (OSK 10-Q 0001193125-26-320490 R2 l20-21 and its 10-Ks from FY2019; COP FY2018 10-K 0001193125-19-043841 R2 l27 diluted 5.32 under the cont-ops tag beside `EarningsPerShareBasic` 5.36; ADI FY2017 10-K 0000006281-17-000144; also DHR, TMO, GE, AXP, DELL, SPGI, VRTX). With a discontinued per-share line, never. Never derive EPS (Charter Q4 2015 −1.09 and News Corp Q4 FY2015 −0.65 exist only where the 10-K quarterly note prints them).
- **NI shapes**: MA 10-Q 0001141391-26-000083 R2: the only bottom line "Net Income" is `ProfitLoss` with the NCI fact off the face; ELS 0001628280-26-050244 R4 and PNC 0000713676-26-000038 R2: ProfitLoss → OP-unit NCI → the parent's preferred dividends → NIACSB, so parent NI is NOT printed (derive ProfitLoss − NCI only when both printed); Exelon combined 0001109357-23-000067 R2: NetIncomeLoss only on subsidiary member columns, the parent's NI is NIACSB 343M; PNC 10-Q 0000713676-22-000047 R2: bottom line `IncomeLossFromContinuingOperationsIncludingPortionAttributableToNoncontrollingInterest` with NCI `IncomeLossFromContinuingOperationsAttributableToNoncontrollingEntity`. The continuing-incl-NCI tag is "NET INCOME" at ACN (46 filings), WFC, DELL, RTX, LIN (40 names). **Misuse**: Chubb FY2015 10-K 0000896159-16-000027 R4 L23 "Income before income tax" 3,296M is on this AFTER-tax tag (ACE 0000896159-15-000006 likewise): a ProfitLoss-family rule would show pretax as NI for Chubb 2014-2015.
- Rhythm 10-Q 0001558370-19-003924: an EQ-statement 9M ProfitLoss column ending 2018-12-31 is an off-calendar YTD, not a face period.
- FSN `ddate` rounds to the NEAREST month end (PepsiCo 2015-06-13 → 2015-05-31; up to 16 days); Kroger's 12-week Q2 ending 2015-08-15 → 2015-07-31; PEP, COST, DPZ, AZO, YUM, ACI, CAVA: 1,782 cohort gap keys. Match by ddate ± datp.

## 11. Ranks 1-50 relay (Ritwik relay 2026-11-11, work/tag-library/ranks-1-50 aea0cf4 data-team/47-fsn-store/company_tag_map/ranks_1_50.csv (evidence_adsh + label per row); DATA-INFERRED, not yet filing-checked by the Verifier)
- CAT prints its bottom line "Profit" on `NetIncomeLossAvailableToCommonStockholdersBasic`, and CAT has no preferred stock: available-to-common = net income only when no preferred-dividend line and no NetIncomeLoss is printed (exception to misuse row 5, fsn-line-to-concept.md §M).
- AVGO: `ProfitLoss` = net income after its NCI ended in 2020 (fits the rule: no NetIncomeLoss, no NCI line).
- `EarningsPerShareBasicAndDiluted` serves both basic and diluted EPS (loss years: PANW, TSLA, CRWD).
- One line, different tags by form: CSCO, ABBV, LIN tag CFO as `NetCashProvidedByUsedInOperatingActivitiesContinuingOperations` in some 10-Qs/10-Ks: map per filing (company_tag_map is per filing era, not per company).

> See also (FILING-CHECKED, Dhairya 2026-11-11): cards/fsn-cash-flow.md, fsn-balance-sheet-assets.md, fsn-balance-sheet-liabilities-equity.md, fsn-income-statement.md; conflicts settled in decisions/TAG-EXPERT-RECONCILE-FSN-CARDS-2026-11-11.md.

## 12. Dhairya ruling (b) and Ritwik (cloud) notes 10, 22, 23 (2026-11-11)
- NI = ProfitLoss − NCI only on the same IS face, NCI printed as the deduction, no `NetIncomeLoss` printed (ruling (b)); PNC 6,997 − 61 = 6,936M (0000713676-26-000020 IS l34-35). Never for equity.
- "Attributable to common" (NIACSB) = net income only with no preferred stock: yes at CVS, BE, WELL, ETN, BKNG, PH, SCCO, CAT; NOT at OXY (preferred from 2019), BSX (2020-23 convertible preferred), PNC.
- UNH 10-Q 0000731766-26-000197 prints NetIncomeLoss (l25): the UNH company note's ProfitLoss mapping is wrong.
- MSI 2018-12: basic and diluted EPS tags swapped (map by label, flag). VRTX "Interest expense" on `InterestIncomeExpenseNet` −44.1M (0000875320-24-000062 l18): map with sign −1; company_tag_map needs a sign column.

## 13. Ruling (b) confirmed and allowed sums (Dhairya / Ritwik 2026-11-11)
- Dhairya confirmed: "no NI-attributable line" = no parent `NetIncomeLoss` line; an "attributable to common" line after preferred does not block NI = ProfitLoss − NCI (PNC 6,936M stands).
- Allowed face computations seen: AVGO NI 2019-08..2020-10 = ProfitLoss − NCI (both on the face); TMO pre-2018 cost of revenue = product + service cost lines (ruling (a)).
- `IncomeLossIncludingPortionAttributableToNoncontrollingInterest` as pretax: PG 2024+, DELL 2019-2021, MCK, PSX (calc +1 beside the tax line).

- Shares outstanding printed only per class (GOOGL A/B/C on the cover; per-class BS parentheticals): not_presented, never summed (Dhairya 2026-11-12).

- EPS printed per class only (Visa, SHOP): serve Class A EPS as printed (Dhairya ruling 2026-11-12); never average or derive across classes.

<!-- BEGIN GENERATED: tag library rows (build_library.py from library.csv, resolver-all110-.95). Do not edit by hand: the next build rewrites this block. -->
## From the tag library (generated)

Resolver resolver-all110-.95. 22 elements named in this card have library knowledge. Every element: `data-team/tags/library/library.csv` or `browser.html`.

### `CommonStockSharesOutstanding`
- **Meaning:** Common Stock, Shares, Outstanding (us-gaap, instant). Number of shares of common stock outstanding. Common stock represent the ownership interest in a corporation.
- **Data point definition:** shares_outstanding: Common shares outstanding at period end (all economic classes).
- **Data point:** shares_outstanding; role shares_outstanding:primary#1
- **Rules:** X67; X111; B23; B24; B29; resolver functions DERIVED_YIELDS_TO; comparative_fill; fill_printed_zero_and_comparative; shares
- **Evidence:** 4413 companies, 43163 served, 2408 proven, 125 certified cells; last verified 2026-11-15
- **Known problems:** pattern P03 share_scale: 102 open hit(s) at 85 companies, e.g. ACHV shares_outstanding 2015-12-31 (resolver) (pattern_hits.csv); pattern P04 round_share_count: 44 open hit(s) at 19 companies, e.g. ATXG shares_outstanding 2017-03-31 (resolver) (pattern_hits.csv); pattern P05 comparative_only_year_hidden: 1 open hit(s) at 1 companies, e.g. WFC shares_outstanding 2023-12-31 (export) (pattern_hits.csv); pattern P08 derived_without_parts: 164 open hit(s) at 23 companies, e.g. AAON shares_outstanding 2014-12-31 (resolver) (pattern_hits.csv)
- **Pattern hits:** P08 (164); P03 (102); P04 (44); P05 (1)

### `NetIncomeLoss`
- **Meaning:** Net Income (Loss) Attributable to Parent (us-gaap, duration, credit). The portion of profit or loss for the period, net of income taxes, which is attributable to the parent.
- **Data point definition:** gross_profit: Revenue minus cost of revenue for the period. [not applicable: bank,lender,broker_am,insurer,equity_reit,utility,bdc]; income_before_tax: Income from continuing operations before income taxes, as printed (incl. equity-method income where the filer places it above tax). (+4 more)
- **Data point:** net_income; revenue; other_income_expense_net; income_before_tax; gross_profit; role net_income:primary#1
- **Rules:** X77; X140; C29; resolver functions resolve
- **Evidence:** 4600 companies, 41775 served, 28185 proven, 187 certified cells; last verified 2026-11-15
- **Known problems:** pattern P07 line_double_count: 112 open hit(s) at 38 companies, e.g. AAPI net_income 2021-04-30 (resolver) (pattern_hits.csv)
- **Pattern hits:** P07 (112)
- **Deprecation:** replaces InvestmentCompanyNetAssetsFromOperationsIncreaseDecrease@2023; RestatementOfPriorYearIncomeNetOfTax@2020

### `WeightedAverageNumberOfSharesOutstandingBasic`
- **Meaning:** Weighted Average Number of Shares Outstanding, Basic (us-gaap, duration). Number of [basic] shares or units, after adjustment for contingently issuable shares or units and other shares or units not deemed outstanding, determined by relating the portion of time within a reporting period that common shares or units...
- **Data point definition:** other_income_expense_net: All non-operating, non-interest income and expense between operating income and pretax income (ruling 2026-11-21 d).; weighted_basic_shares: Weighted average basic common shares as printed.
- **Data point:** weighted_basic_shares; other_income_expense_net; role weighted_basic_shares:primary#1
- **Rules:** none
- **Evidence:** 4512 companies, 36960 served, 4583 proven, 213 certified cells; last verified 2026-11-15
- **Known problems:** filer XBRL error 0000063908-24-000072: MCD FY2023 10-K consolidated statement of income ($ in millions, shares in millions): weighted-average basic shares 727.9;  the XBRL fact is 727.9 shares (scale ; filer XBRL error 0000063908-25-000012: MCD FY2024 10-K consolidated statement of income ($ in millions, shares in millions): weighted-average basic shares 718.3;  the XBRL fact is 718.3 shares (scale  (+6 more)
- **Pattern hits:** P03 (380); P08 (296); P04 (30); P07 (6)
- **Deprecation:** replaces WeightedAverageNumberOfShareOutstandingBasicAndDiluted@2022

### `WeightedAverageNumberOfDilutedSharesOutstanding`
- **Meaning:** Weighted Average Number of Shares Outstanding, Diluted (us-gaap, duration). The average number of shares or units issued and outstanding that are used in calculating diluted EPS or earnings per unit (EPU), determined based on the timing of issuance of shares or units in the period.
- **Data point definition:** other_income_expense_net: All non-operating, non-interest income and expense between operating income and pretax income (ruling 2026-11-21 d).; weighted_diluted_shares: Weighted average diluted common shares as printed.
- **Data point:** weighted_diluted_shares; other_income_expense_net; role weighted_diluted_shares:primary#1
- **Rules:** none
- **Evidence:** 4332 companies, 35000 served, 4539 proven, 213 certified cells; last verified 2026-11-15
- **Known problems:** filer XBRL error 0000063908-24-000072: MCD FY2023 10-K consolidated statement of income ($ in millions, shares in millions): weighted-average diluted shares 732.3;  the XBRL fact is 732.3 shares (scal; filer XBRL error 0000063908-25-000012: MCD FY2024 10-K consolidated statement of income ($ in millions, shares in millions): weighted-average diluted shares 721.9;  the XBRL fact is 721.9 shares (scal (+6 more)
- **Pattern hits:** P03 (380); P08 (347); P04 (41); P07 (4)
- **Deprecation:** replaces WeightedAverageNumberOfShareOutstandingBasicAndDiluted@2022

### `EarningsPerShareBasic`
- **Meaning:** Earnings Per Share, Basic (us-gaap, duration). The amount of net income (loss) for the period per each share of common stock or unit outstanding during the reporting period.
- **Data point definition:** basic_eps: Basic EPS per common share as printed (latest print = split-adjusted history, X92).; other_income_expense_net: All non-operating, non-interest income and expense between operating income and pretax income (ruling 2026-11-21 d). (+2 more)
- **Data point:** basic_eps; other_income_expense_net; revenue; role basic_eps:primary#1
- **Rules:** none
- **Evidence:** 4348 companies, 34922 served, 4644 proven, 213 certified cells; last verified 2026-11-15
- **Known problems:** pattern P07 line_double_count: 10 open hit(s) at 4 companies, e.g. ANF basic_eps 2023-01-31 (resolver) (pattern_hits.csv)
- **Pattern hits:** P07 (10)
- **Deprecation:** replaces CumulativeEffectOfChangeInAccountingPrincipleTabularPresentationByFinancialStatementLineItemAdjustmentAmount@2012; CumulativeEffectOfChangeInAccountingPrincipleTabularPresentationByFinancialStatementLineItemPreviouslyReportedAmount@2012; CumulativeEffectOfChangeInAccountingPrincipleTabularPresentationByFinancialStatementLineItemRestatedAmount@2012; EarningsPerShareBasicAndDiluted@2022 (+5 more)

### `EarningsPerShareDiluted`
- **Meaning:** Earnings Per Share, Diluted (us-gaap, duration). The amount of net income (loss) for the period available to each share of common stock or common unit outstanding during the reporting period and to each share or unit that would have been outstanding assuming the issuance of common shares ...
- **Data point definition:** diluted_eps: Diluted EPS per common share as printed (latest print, X92).; other_income_expense_net: All non-operating, non-interest income and expense between operating income and pretax income (ruling 2026-11-21 d).
- **Data point:** diluted_eps; other_income_expense_net; role diluted_eps:primary#1
- **Rules:** none
- **Evidence:** 4305 companies, 34229 served, 39141 proven, 213 certified cells; last verified 2026-11-15
- **Known problems:** pattern P07 line_double_count: 4 open hit(s) at 2 companies, e.g. ANF diluted_eps 2023-01-31 (resolver) (pattern_hits.csv)
- **Pattern hits:** P07 (4)
- **Deprecation:** replaces CumulativeEffectOfChangeInAccountingPrincipleTabularPresentationByFinancialStatementLineItemAdjustmentAmount@2012; CumulativeEffectOfChangeInAccountingPrincipleTabularPresentationByFinancialStatementLineItemPreviouslyReportedAmount@2012; CumulativeEffectOfChangeInAccountingPrincipleTabularPresentationByFinancialStatementLineItemRestatedAmount@2012; EarningsPerShareBasicAndDiluted@2022 (+5 more)

### `EarningsPerShareBasicAndDiluted`
- **Meaning:** Earnings Per Share, Basic and Diluted (Deprecated 2022) (us-gaap, duration). The amount of net income or loss for the period per each share in instances when basic and diluted earnings per share are the same amount and reported as a single line item on the face of the financial statements. Basic earnings per share i...
- **Data point definition:** basic_eps: Basic EPS per common share as printed (latest print = split-adjusted history, X92).; diluted_eps: Diluted EPS per common share as printed (latest print, X92).
- **Data point:** basic_eps; diluted_eps; role basic_eps:primary#2; diluted_eps:primary#2
- **Rules:** none
- **Evidence:** 1590 companies, 14539 served, 1243 proven, 8 certified cells; last verified 2026-11-15
- **Known problems:** none recorded
- **Pattern hits:** none
- **Deprecation:** replaced by EarningsPerShareBasic@2022; EarningsPerShareDiluted@2022

### `WeightedAverageNumberOfShareOutstandingBasicAndDiluted`
- **Meaning:** Weighted Average Number of Shares Outstanding, Basic and Diluted (Deprecated 2022) (us-gaap, duration). Average number of shares or units issued and outstanding that are used in calculating basic and diluted earnings per share (EPS).
- **Data point definition:** weighted_basic_shares: Weighted average basic common shares as printed.; weighted_diluted_shares: Weighted average diluted common shares as printed.
- **Data point:** weighted_basic_shares; weighted_diluted_shares; role weighted_basic_shares:primary#2; weighted_diluted_shares:primary#2
- **Rules:** none
- **Evidence:** 1538 companies, 13859 served, 170 proven, 6 certified cells; last verified 2026-11-15
- **Known problems:** pattern P03 share_scale: 650 open hit(s) at 130 companies, e.g. ABTC weighted_basic_shares 2018-06-30 (resolver) (pattern_hits.csv); pattern P04 round_share_count: 8 open hit(s) at 4 companies, e.g. ATXG weighted_basic_shares 2017-03-31 (resolver) (pattern_hits.csv); pattern P08 derived_without_parts: 84 open hit(s) at 20 companies, e.g. AHR weighted_basic_shares 2015-12-31 (resolver) (pattern_hits.csv)
- **Pattern hits:** P03 (650); P08 (84); P04 (8)
- **Deprecation:** replaced by WeightedAverageNumberOfDilutedSharesOutstanding@2022; WeightedAverageNumberOfSharesOutstandingBasic@2022; replaces WeightedAverageNumberOfSharesOutstandingBasicAndDiluted@2012

### `InterestIncomeExpenseNet`
- **Meaning:** Interest Income (Expense), Operating (us-gaap, duration, credit). Amount of interest income (expense) classified as operating.
- **Data point definition:** gross_profit: Revenue minus cost of revenue for the period. [not applicable: bank,lender,broker_am,insurer,equity_reit,utility,bdc]; income_before_tax: Income from continuing operations before income taxes, as printed (incl. equity-method income where the filer places it above tax). (+7 more)
- **Data point:** interest_expense; net_interest_income; interest_income; revenue; other_income_expense_net; gross_profit; operating_expenses; income_before_tax; polarity interest_expense:positive; net_interest_income:signed; role interest_expense:combined#2; net_interest_income:primary#1
- **Rules:** X90; X125; X158; I20; I21; I22; I23; I24
- **Evidence:** 974 companies, 9511 served, 686 proven, 0 certified cells; last verified 2026-11-15
- **Known problems:** pattern P07 line_double_count: 626 open hit(s) at 44 companies, e.g. ACNB net_interest_income 2014-12-31 (resolver) (pattern_hits.csv)
- **Pattern hits:** P07 (626)
- **Deprecation:** replaces InterestRevenueExpense@2012

### `NetCashProvidedByUsedInOperatingActivitiesContinuingOperations`
- **Meaning:** Cash Provided by (Used in) Operating Activity, Continuing Operation (us-gaap, duration). Amount of cash inflow (outflow) from operating activity attributable to continuing operation. Operating activity includes, but is not limited to, transaction, adjustment, and change in value not defined as investing or financing activity.
- **Data point definition:** cfo: Net cash provided by (used in) operating activities as printed.
- **Data point:** cfo; polarity cfo:signed; role cfo:primary#2
- **Rules:** none
- **Evidence:** 1577 companies, 5018 served, 2874 proven, 10 certified cells; last verified 2026-11-15
- **Known problems:** none recorded
- **Pattern hits:** none

### `CommonStockSharesIssued`
- **Meaning:** Common Stock, Shares, Issued (us-gaap, instant). Total number of common shares of an entity that have been sold or granted to shareholders (includes common shares that were issued, repurchased and remain in the treasury). These shares represent capital invested by the firm's shareholders ...
- **Data point definition:** shares_outstanding: Common shares outstanding at period end (all economic classes).
- **Data point:** shares_outstanding
- **Rules:** none
- **Evidence:** 436 companies, 3658 served, 0 proven, 0 certified cells; last verified -
- **Known problems:** pattern P03 share_scale: 5 open hit(s) at 3 companies, e.g. EXE shares_outstanding 2019-12-31 (resolver) (pattern_hits.csv); pattern P04 round_share_count: 22 open hit(s) at 3 companies, e.g. BMY shares_outstanding 2014-12-31 (resolver) (pattern_hits.csv)
- **Pattern hits:** P04 (22); P03 (5)

### `NetIncomeLossAvailableToCommonStockholdersBasic`
- **Meaning:** Net Income (Loss) Available to Common Stockholders, Basic (us-gaap, duration, credit). Amount, after deduction of tax, noncontrolling interests, dividends on preferred stock and participating securities; of income (loss) available to common shareholders.
- **Data point definition:** net_income: Net income attributable to the parent (common and preferred holders) as printed.; other_income_expense_net: All non-operating, non-interest income and expense between operating income and pretax income (ruling 2026-11-21 d). (+2 more)
- **Data point:** net_income; revenue; other_income_expense_net; role net_income:primary#2
- **Rules:** none
- **Evidence:** 520 companies, 2207 served, 383 proven, 19 certified cells; last verified 2026-11-15
- **Known problems:** pattern P07 line_double_count: 8 open hit(s) at 3 companies, e.g. ESI net_income 2015-12-31 (resolver) (pattern_hits.csv)
- **Pattern hits:** P07 (8)

### `ProfitLoss`
- **Meaning:** Net Income (Loss), Including Portion Attributable to Noncontrolling Interest (us-gaap, duration, credit). The consolidated profit or loss for the period, net of income taxes, including the portion attributable to the noncontrolling interest.
- **Data point definition:** income_before_tax: Income from continuing operations before income taxes, as printed (incl. equity-method income where the filer places it above tax).; net_income: Net income attributable to the parent (common and preferred holders) as printed. (+4 more)
- **Data point:** net_income; revenue; other_income_expense_net; income_before_tax; operating_income
- **Rules:** X77; X140; F03; F04; resolver functions run
- **Evidence:** 224 companies, 824 served, 1314 proven, 11 certified cells; last verified 2026-11-15
- **Known problems:** none recorded
- **Pattern hits:** none
- **Deprecation:** replaces CashFlowHedgeGainLossReclassifiedToEarningsNet@2013; CashFlowHedgeGainReclassifiedToEarnings@2013; CashFlowHedgeLossReclassifiedToEarnings@2013; CumulativeEffectOfChangeInAccountingPrincipleTabularPresentationByFinancialStatementLineItemAdjustmentAmount@2012 (+8 more)

### `IncomeLossFromContinuingOperationsPerBasicShare`
- **Meaning:** Income (Loss) from Continuing Operations, Per Basic Share (us-gaap, duration). The amount of net income (loss) from continuing operations per each share of common stock or unit outstanding during the reporting period.
- **Data point definition:** basic_eps: Basic EPS per common share as printed (latest print = split-adjusted history, X92).; other_income_expense_net: All non-operating, non-interest income and expense between operating income and pretax income (ruling 2026-11-21 d).
- **Data point:** basic_eps; other_income_expense_net; role basic_eps:primary#3
- **Rules:** none
- **Evidence:** 192 companies, 651 served, 23 proven, 0 certified cells; last verified 2026-11-15
- **Known problems:** pattern P07 line_double_count: 6 open hit(s) at 1 companies, e.g. REG basic_eps 2017-12-31 (resolver) (pattern_hits.csv)
- **Pattern hits:** P07 (6)
- **Deprecation:** replaces IncomeLossFromContinuingOperationsPerBasicAndDilutedShare@2022; NewAccountingPronouncementOrChangeInAccountingPrincipleEffectOfChangeOnBasicEarningsPerShare@2020

### `IncomeLossAttributableToParent`
- **Meaning:** Income (Loss) Attributable to Parent, before Tax (us-gaap, duration, credit). Amount, before tax, of income (loss) attributable to parent. Includes, but is not limited to, income (loss) from continuing operations, discontinued operations and equity method investments.
- **Data point definition:** income_before_tax: Income from continuing operations before income taxes, as printed (incl. equity-method income where the filer places it above tax).; other_income_expense_net: All non-operating, non-interest income and expense between operating income and pretax income (ruling 2026-11-21 d).
- **Data point:** income_before_tax; other_income_expense_net
- **Rules:** none
- **Evidence:** 88 companies, 360 served, 39 proven, 0 certified cells; last verified 2026-11-15
- **Known problems:** none recorded
- **Pattern hits:** none

### `IncomeLossIncludingPortionAttributableToNoncontrollingInterest`
- **Meaning:** Income (Loss), Including Portion Attributable to Noncontrolling Interest, before Tax (us-gaap, duration, credit). Amount, before tax, of income (loss) including portion attributable to noncontrolling interest. Includes, but is not limited to, income (loss) from continuing operations, discontinued operations and equity method investments.
- **Data point definition:** income_before_tax: Income from continuing operations before income taxes, as printed (incl. equity-method income where the filer places it above tax).; interest_expense: Total interest expense as printed on the income statement or stated in MD&A, incl. finance-lease and financing-obligation interest (matches the total_debt perimeter). (+1 more)
- **Data point:** income_before_tax; interest_expense; other_income_expense_net
- **Rules:** none
- **Evidence:** 66 companies, 286 served, 85 proven, 0 certified cells; last verified 2026-11-15
- **Known problems:** none recorded
- **Pattern hits:** none
- **Deprecation:** replaces RestatementOfPriorYearIncomeGross@2020

### `NetIncomeLossAttributableToNoncontrollingInterest`
- **Meaning:** Net Income (Loss) Attributable to Noncontrolling Interest (us-gaap, duration, debit). Amount of Net Income (Loss) attributable to noncontrolling interest.
- **Data point definition:** net_income: Net income attributable to the parent (common and preferred holders) as printed.; operating_expenses: Operating expenses excluding cost of revenue: SG&A, R&D, D&A and other operating lines between gross profit (or revenue) and operating income. (+3 more)
- **Data point:** net_income; operating_expenses; other_income_expense_net; revenue
- **Rules:** none
- **Evidence:** 54 companies, 207 served, 0 proven, 0 certified cells; last verified -
- **Known problems:** none recorded
- **Pattern hits:** none

### `IncomeLossFromContinuingOperations`
- **Meaning:** Income (Loss) from Continuing Operations, Net of Tax, Attributable to Parent (us-gaap, duration, credit). Amount after tax of income (loss) from continuing operations attributable to the parent.
- **Data point definition:** gross_profit: Revenue minus cost of revenue for the period. [not applicable: bank,lender,broker_am,insurer,equity_reit,utility,bdc]; income_before_tax: Income from continuing operations before income taxes, as printed (incl. equity-method income where the filer places it above tax). (+3 more)
- **Data point:** other_income_expense_net; income_before_tax; gross_profit; revenue
- **Rules:** none
- **Evidence:** 47 companies, 89 served, 0 proven, 0 certified cells; last verified -
- **Known problems:** pattern P07 line_double_count: 6 open hit(s) at 1 companies, e.g. TRXA other_income_expense_net 2014-06-30 (resolver) (pattern_hits.csv)
- **Pattern hits:** P07 (6)
- **Deprecation:** replaces NewAccountingPronouncementOrChangeInAccountingPrincipleEffectOfChangeOnIncomeFromContinuingOperations@2016

### `IncomeLossFromContinuingOperationsIncludingPortionAttributableToNoncontrollingInterest`
- **Meaning:** Income (Loss) from Continuing Operations, Net of Tax, Including Portion Attributable to Noncontrolling Interest (us-gaap, duration, credit). Amount after tax of income (loss) from continuing operations including portion attributable to the noncontrolling interest.
- **Data point definition:** income_before_tax: Income from continuing operations before income taxes, as printed (incl. equity-method income where the filer places it above tax).; other_income_expense_net: All non-operating, non-interest income and expense between operating income and pretax income (ruling 2026-11-21 d).
- **Data point:** income_before_tax; other_income_expense_net
- **Rules:** none
- **Evidence:** 11 companies, 28 served, 0 proven, 0 certified cells; last verified -
- **Known problems:** none recorded
- **Pattern hits:** none
- **Deprecation:** replaces EquityMethodInvestmentSummarizedFinancialInformationIncomeLossFromContinuingOperationsBeforeExtraordinaryItems@2020; NewAccountingPronouncementOrChangeInAccountingPrincipleEffectOfChangeOnIncomeFromContinuingOperations@2016; NewAccountingPronouncementOrChangeInAccountingPrincipleEffectOfChangeOnOperatingResults@2020

### `IncomeLossFromContinuingOperationsAttributableToNoncontrollingEntity`
- **Meaning:** Income (Loss) from Continuing Operations, Net of Tax, Attributable to Noncontrolling Interest (us-gaap, duration, debit). Amount after tax of income (loss) from continuing operations attributable to the noncontrolling interest.
- **Data point definition:** other_income_expense_net: All non-operating, non-interest income and expense between operating income and pretax income (ruling 2026-11-21 d).
- **Data point:** other_income_expense_net
- **Rules:** none
- **Evidence:** 1 companies, 2 served, 0 proven, 0 certified cells; last verified -
- **Known problems:** none recorded
- **Pattern hits:** none

### `EntityCommonStockSharesOutstanding`
- **Meaning:** (no taxonomy label) (unknown)
- **Data point definition:** shares_outstanding: Common shares outstanding at period end (all economic classes).
- **Data point:** shares_outstanding
- **Rules:** none
- **Evidence:** 1 companies, 1 served, 0 proven, 0 certified cells; last verified 2026-11-13
- **Known problems:** none recorded
- **Pattern hits:** none

### `TemporaryEquitySharesOutstanding`
- **Meaning:** Temporary Equity, Shares Outstanding (us-gaap, instant). The number of securities classified as temporary equity that have been issued and are held by the entity's shareholders. Securities outstanding equals securities issued minus securities held in treasury. Temporary equity is a security with ...
- **Data point definition:** shares_outstanding: Common shares outstanding at period end (all economic classes).
- **Data point:** shares_outstanding
- **Rules:** none
- **Evidence:** 1 companies, 1 served, 0 proven, 0 certified cells; last verified -
- **Known problems:** none recorded
- **Pattern hits:** none
<!-- END GENERATED: tag library rows -->
