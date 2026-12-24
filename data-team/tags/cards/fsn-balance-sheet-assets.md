# Card family: Balance-sheet asset tags, learned from FSN (written 2026-11-11 by the Tag Expert)
<!-- HAND-WRITTEN card: all prose outside the generated block at the end is written by hand and never rewritten. The block between the BEGIN/END GENERATED markers is rebuilt from library.csv by data-team/tags/library/build_library.py. -->

Founder order 2026-11-11: "FSN FOR LEARNING - which tag is what. SEC FOR MAPPING." This card teaches what each asset tag is, per company, for the seed of `analytics.company_tag_map`. Machine-readable twin: `data-team/tags/library/fsn-balance-sheet-assets.csv`. Extends `cash.md` (not contradicted, one refinement in sec. 3 and 18) and `utility-regulatory-and-crypto.md`.

## 0. Method, scope, limits

- Population: the 1,000 companies in `fsn.company_load` (`core.company` ids), filings with `fsn.filing.period >= 2015-01-01`, 10-K and 10-Q (incl. /A). Counts are DISTINCT COMPANIES with the tag on a balance-sheet face line (`fsn.line.stmt='BS'`, `inpth=false`) unless stated. Label counts use the lower-cased, whitespace-normalised `plabel`.
- Family split by `core.company.sic_code`: bank 6000-6199 (55 cos; includes crypto treasuries, see sec. 2), broker/asset manager 6200-6299 (37), insurer 6300-6411 (55, includes insurance brokers), REIT 6798 (53), utility 4900-4999 (57), other (740), no SIC (3).
- Calc parent: `fsn.calc_arc` of each company's LATEST 10-K (1,000 filings), counted only where the parent and child are both on that filing's BS face.
- `fsn.line_map` state: same latest-10-K set.
- Official meaning: FASB us-gaap 2025 documentation labels (`us-gaap-doc-2025.xml`, read 2026-11-11 from a copy already in the session scratchpad; downloaded from xbrl.fasb.org by an earlier run). Period type and balance: `fsn.tag.iord` / `crdr` (from FSN tag.txt), which agree with the taxonomy.
- Filings opened on sec.gov 2026-11-11 (R pages, plus 3 primary HTML documents), at most 1 request per second with the declared User-Agent: 30 R pages and 3 documents, listed in sec. 19.
- Evidence classes: FILING-CHECKED = the R page or document was opened this run (or in a card cited by name); DATA-INFERRED = FSN tables; ASSUMED = not checked.
- Commands: `psql` (one connection, `statement_timeout` 120s; `pg_stat_activity` showed 15 backends, of which 5 were Supavisor app backends, the rest Supabase platform backends) with per-tag `\copy` of `fsn.line` joined to `fsn.tag`; `fsn.filing`, `core.company`; latest-10-K BS lines joined to `fsn.line_map`; `fsn.calc_arc` for those filings; sibling-tag year counts. Scripts and extracts are in the session scratchpad (not committed).

## 1. Cross-cutting findings (read these first)

1. **The printed label in FSN (`plabel`) can be wrong while the tag is right.** In 8 filings where the label disagreed with the tag, the tag and value were correct in 7: the filer's XBRL label linkbase was shifted by one row or swapped. The human-readable document prints the correct label. FILING-CHECKED: STX 0001137789-26-000309 R2 vs `stx-20261002.htm` (Goodwill 1,221 labelled "Other intangible assets"; DTA 1,161 labelled "Other assets, net"; OtherAssetsNoncurrent 383 labelled "Total Assets"; the 10-Q prints Goodwill 1,221 / Deferred income taxes 1,161 / Other assets, net 383); POWL 0000080420-23-000051 R3 vs `powl-20230930.htm` (DTA 17,064 labelled "Other assets", OtherAssetsNoncurrent 13,129 labelled "Deferred income taxes"; the document prints Deferred income taxes 17,064 / Other assets 13,129); EXLS 0001297989-23-000009 R2 (Goodwill 405,579 labelled "Other intangible assets, net", intangibles 53,315 labelled "Goodwill"); DY 0000067215-19-000043 R2 (Goodwill 325,749 labelled "Operating lease right-of-use assets"); HLI 0001302215-23-000079 R2 (Assets 2,706,821 labelled "Other assets"); TRU 0001552033-17-000027 R2 (AssetsCurrent 513.7 labelled with the PP&E label); JBHT 0001437749-26-005294 R2 (CCE 17,284 labelled "Current assets:"). Two more broken-label forms: PINS 0001506293-22-000099 R2 labels AR "#REF!" (also AYI, CMC, DELL, GWRE in FSN, DATA-INFERRED); FICO 0001628280-24-045719 R4 labels the noncurrent DTA "Deferred Income Taxes and Other Assets, Current".
   **Rule:** a label-tag conflict is resolved by the tag, its value and its calc/position, never by the label alone. The doc-02 rule "a label may demote a line" must not fire on a label that names a DIFFERENT line of the same statement; flag it `label_conflict` for review instead.
2. **The one true wrong tag found:** JBHT 0001437749-20-021952 R3 and `jbht20200930_10q.htm`: the noncurrent line "Goodwill and intangible assets, net" 192,648 is tagged `PrepaidExpenseAndOtherAssetsCurrent`; the real prepaid line (288,224) is `PrepaidExpenseCurrent`. A tag-only map would serve 192,648 as prepaid. Company quirk.
3. **Inventory, accounts receivable, goodwill and PP&E have catalogue concepts (`inventory` 71, `accounts_receivable` 77, `goodwill` 116, `ppe_net` 56 / `ppe_net_resolved` 257) but NO `fsn.concept_rule` on the BS.** In the latest 10-Ks every such face line is `unmapped` (Goodwill 574 lines, PPE 503, InventoryNet 403, AR 429). Only total assets, current assets and cash have BS rules (`bs.anchors_assets_total@1`, `bs.current_assets_total@1`, `bs.cash_pure_line@1`).
4. **27% of latest-10-K BS lines have no `fsn.line_map` row at all** (14,067 of 50,954 lines, 27.6%; e.g. Assets: 730 mapped, 270 no row). The newest 10-K of roughly a quarter of the companies was loaded after the last line-map pass, or was never mapped. DATA-INFERRED; the Engineering owner should confirm.
5. **Unclassified balance sheets: 175 of 1,000 latest 10-Ks print `Assets` but no `AssetsCurrent`:** banks 48, insurers 41, REITs 44, brokers/asset managers 28, other 11 (homebuilders DHI, LEN, TOL, PHM, NVR; DE, CNH, GATX, UHAL, INVH, TRNO), no-SIC BDCs 3 (ARCC, BXSL, CBC). None of the 175 prints a "total current assets" line under any other tag. These companies use `OtherAssets` (not `OtherAssetsNoncurrent`) for "Other assets" (PNC, TRV, PLD, FITB, DHI FILING-CHECKED; 194 companies use `OtherAssets` on the BS, DATA-INFERRED).
6. **SIC 6199 is not "bank" here.** The 7 "banks" that print current assets are crypto treasuries and fintech: IREN, WULF, COIN, HUT, MSTR, BMNR, CRCL. Insurance brokers (MRSH, AON, AJG, WTW, BRO), HUM and ERIE (SIC 63xx/6411) print classified balance sheets. Tower/data-centre/timber REITs (AMT, CCI, SBAC, EQIX, IRM, LAMR, WY) are classified. Sector templates must follow the face, not SIC (as `SECTOR-TEMPLATES-2026-11-01.md` sec. 1 says).
7. **Era breaks found** (DATA-INFERRED counts, filing examples FILING-CHECKED): PP&E plus finance-lease ROU tag from 2020 (sec. 8); DTA element change 2016-2020 (sec. 13); ROU assets from 2019 (sec. 12); CCRC from 2018 (sec. 4, `cash.md`).

## 2. Presentation-only elements: StatementTable, StatementLineItems, *Abstract, *Axis, *Domain, *Member

- **Official:** `fsn.tag` marks `StatementTable`, `StatementLineItems`, every `*Abstract`, `*Axis` (datatype axis) and `*Domain`/`*Member` (datatype member) as abstract (15 taxonomy versions each). Abstract elements cannot carry a fact. Axes and members describe the dimension of a fact; they are never the fact.
- **FSN usage (latest 10-Ks, BS):** 5,549 `*Abstract` lines, 1,403 `*Member`, 771 `*Axis`, 767 `*Domain`, 639 StatementLineItems, 636 StatementTable. R pages show them as headings with no value (AAPL R5 `AssetsCurrentAbstract` "Current assets:"; PNC R5 `AssetsAbstract`; MSFT parenthetical R5 `StatementOfFinancialPositionAbstract`; PLD R2 `srt:ConsolidatedEntitiesAxis` "Prologis, L.P. [Member]" as a column-block heading). FILING-CHECKED.
- **Our line_map is inconsistent:** the same element kinds are `excluded` in some filings and `unmapped` in others (BS abstracts: 230 excluded, 3,838 unmapped, 1,481 no row); `excluded` is used only with `{"why": "parenthetical"}`. A face abstract is `unmapped` with no reason.
- **Exceptions to the abstract flag:** 14 custom `*Member` lines are flagged non-abstract (ETR 0000065984-26-000174 R6/R7, the Entergy subsidiaries as registrant columns; BBY 0000764478-26-000009 R3 `DeferredRevenueMember`, `GiftCardMember`), and EVRG 0001711269-26-000017 R4 carries `LegalEntityAxis`/`EntityDomain` with abstract = false. So the rule must key on the name suffix and the datatype, not only on `abstract`.
- **Decision (one rule for all):** `excluded`, reason `presentation_element` ("heading, table, axis, domain or member: carries no value"), for any tag that is `StatementTable`, `StatementLineItems`, ends in `Abstract`, `Axis`, `Domain` or `Member`, or has datatype axis/member, standard or custom, every era. Its value is never sought in companyfacts. A Member that names a co-registrant (ETR, PLD L.P., EVRG) is a dimension for the Engineering registrant filter, not a line. This matches the Mac library (`presentation_element`, 3,179 rows) and the cloud decision for `SupplementalCashFlowElementsAbstract`. Evidence: FILING-CHECKED (R pages above).

## 3. Assets (us-gaap:Assets)

- **Official:** "Amount of asset recognized for present right to economic benefit." Instant, debit.
- **Usage:** 1,000 of 1,000 companies on the BS face, all families. Labels (BS face, cos): "total assets" 996, "assets" 33, "assets, total" 18, "total" 10, footnoted variants ("total assets (1)" BKR, KIM; "(a)" GE, EXC; "(note 2)" IMO), "total consolidated assets" CDE. prole totalLabel in 41,437 of 41,682 lines.
- **Odd labels:** HLI "other assets" (label shift, the value is total assets, sec. 1). Non-face uses (DATA-INFERRED): AFG "assets of managed investment entities", SEIC "assets of consolidated variable interest entities", segment notes ("segment assets" CAT, "identifiable assets" GATX, TFC): these are dimensioned or note facts, not the consolidated total. There are 1,589 more Assets lines than filings (43,260 lines, 41,671 filings): VIE parentheticals, parent-only, segment.
- **Calc:** root of the asset side; in 8 latest 10-Ks it is also a child of `AssetsNet` in a note tree (ACGL, TROW, OHI, FNF, ...) and of `LiabilitiesAndStockholdersEquity` with weight -1 at PFGC and IBKR (filer-built identity trees). DATA-INFERRED.
- **Decision:** map -> `total_assets_resolved` (existing rule `bs.anchors_assets_total@1`). Sign as filed (positive). Only the undimensioned consolidated fact on the BS face; for multi-registrant filings (ETR, PLD/L.P., SO subsidiaries) the parent registrant's column only.
- **Evidence:** FILING-CHECKED AAPL 0000320193-25-000079 R5 (359,241M), PNC 0000713676-26-000020 R5 (573,572M), TRV 0000086312-26-000065 R5, PLD 0001193125-26-051453 R2 (two registrant blocks, same 98,724,256K), SO, MA, XOM, FITB, DHI, MRSH, STX.

## 4. AssetsCurrent

- **Official:** "Amount of asset recognized for present right to economic benefit, classified as current." Instant, debit.
- **Usage:** 828 companies (other 729, utility 57, insurer 14, broker 10, REIT 10, "bank" 8). Labels: "total current assets" 818 cos, "current assets" 10, "assets, current" 9, "assets, current, total" 5; PCAR "total truck, parts and other current assets" (46 lines, PACCAR's truck segment block), SLB "current assets total"; HLT and DOW embed VIE amounts in the label.
- **Calc parent:** `Assets` in 865 of 865 latest-10-K arcs (weight +1).
- **Exceptions:** 175 unclassified balance sheets (sec. 1.5): there is no current-assets value and none may be derived (doc 02: instants are never derived). TRU label shift.
- **Decision:** map -> `current_assets_resolved` (`bs.current_assets_total@1`). For a company whose face has no current subtotal, the cell is a reasoned blank / out of the company template (`unclassified_balance_sheet`), as in draft PR #6. Never sum components.
- **Evidence:** FILING-CHECKED AAPL R5 (147,957M), SO 0000092122-26-000006 R8, MA 0001141391-26-000013 R5, XOM 0000034088-26-000045 R5, MRSH 0000062709-26-000022 R5; absence FILING-CHECKED at PNC, TRV, PLD, FITB 0000035527-26-000202 R2, DHI 0000882184-25-000081 R2.

## 5. CashAndCashEquivalentsAtCarryingValue (CCE)

- **Official:** "Amount of cash and cash equivalent. Cash includes ... currency on hand, demand deposit ...; cash equivalent includes short-term, highly liquid investment ..." Instant, debit.
- **Usage:** 961 companies in any statement; 935 on the BS face (banks only 20 of 55, insurers 41, REITs 52, utilities 57); 875 also use it on the cash flow (the beginning/ending balance where there is no restricted cash or before 2018). 528 distinct BS labels: "cash and cash equivalents" 885 cos, "cash and equivalents" 33, "cash" 28, "cash and cash equivalents, at carrying value" 26, "total cash and cash equivalents" 7, "cash and temporary cash investments" (ED, KR, NFG, VLO), "cash and invested cash" (LNC), "cash and cash investments" (MAS).
- **Confusable labels (perimeter):** "cash, cash equivalents and restricted cash" on CCE at AGCO, CSGP; THG "includes restricted cash of $106.1"; ESS, RHP "cash and cash equivalents - unrestricted"; DD/DOW VIE-restricted amounts in the label. Z (Zillow) 0001617640-24-000070 uses CCE on an "amortized cost" row (a note, DATA-INFERRED).
- **Calc parent:** `AssetsCurrent` 741, `Assets` 152 (unclassified), `CashCashEquivalentsAndShortTermInvestments` 7, CCRC 3.
- **Decision:** map -> `cash_and_equivalents_resolved` (`bs.cash_pure_line@1`, priority 10), as `cash.md`. Require USD (IVDA quirk). Where the label says restricted cash is included (AGCO, CSGP, THG), serve it as printed with a perimeter label (same ruling as CB, sec. 6).
- **Evidence:** FILING-CHECKED AAPL R5 (35,934M), PLD R2, SO R8, MA R5 (10,566M with restricted 561M on its own line), XOM R5, STX, DHI R2, MRSH R5, AMZN FY2019/FY2020 R6; plus the 7 filers in `cash.md`.

## 6. CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents (CCRC)

- **Official:** "Amount of cash and cash equivalent, and cash and cash equivalent restricted to withdrawal or usage; attributable to continuing operation." Instant, debit. Element in FSN from the 2017 taxonomy.
- **Usage:** 951 companies, almost all on the cash flow (950 cos, 53,393 lines). On the BS face: 132 companies (other 96, utility 9, REIT 9, insurer 8, bank 8, broker 2), rising from 5 (2017) to 91 (2024). BS labels: "cash and cash equivalents" 88 cos, "cash, cash equivalents, restricted cash and restricted cash equivalents" 19, "cash, cash equivalents and restricted cash" 18, "total cash, cash equivalents, and restricted cash" 4, **"cash and due from banks" FITB and HWC**, "cash and invested cash" LNC, "cash and restricted cash" ELS, WWD/MKSI/REG "including restricted cash of $x".
- **Calc parent (BS):** `AssetsCurrent` 57, `Assets` 21.
- **Two BS forms:** (a) the face cash line itself (GILD, DHR per the cloud notes; CMI in `cash.md`; FITB); (b) a printed subtotal of CCE + restricted cash lines (DHI R2: 2,985.4 + 47.9 = 3,033.3, FILING-CHECKED).
- **Decision (applies the ruling "cash incl. restricted is the source only when no plain cash line is printed; CB served as printed with a label"):** on the BS, map -> `cash_and_equivalents_resolved` ONLY when no CCE / `Cash` line is printed on the same face; when the label or the face shows restricted cash inside (CB, ELS, WWD, MKSI), serve as printed with the perimeter label "incl. restricted cash". When CCE is printed (DHI form b), the CCRC line is `excluded` (subtotal that includes restricted cash). On the cash flow it is the ending-cash concept (no CF concept exists for it in the catalogue today; out of this card).
- **Exception:** banks whose face cash line is "cash and due from banks" tagged CCRC (FITB, HWC): see sec. 18 item 4.
- **Era:** 2018+ (ASU 2016-18); before that the same printed line is CCE.
- **Evidence:** FILING-CHECKED FITB 0000035527-26-000202 R2 (4,374M "Cash and due from banks", no CCE line), DHI 0000882184-25-000081 R2; CF usage FILING-CHECKED in `cash.md` (AAPL, AMZN, HTZ, AX).

## 7. Goodwill

- **Official:** "Amount, after accumulated impairment loss, of asset representing future economic benefit arising from other asset acquired in business combination ... not individually identified and separately recognized." Instant, debit.
- **Usage:** 843 companies (other 658, bank 51, insurer 37, utility 46, broker 30, REIT 21). Labels: "goodwill" 837 cos, "goodwill, net" 22, "goodwill (note n)" many, ARW "cost in excess of net assets of companies acquired".
- **Combined lines under the Goodwill tag (FILING-CHECKED / DATA-INFERRED):** SAIA 0001564590-16-026210 R2 "Goodwill and Identifiable Intangibles, net" 25,815 (FILING-CHECKED); ALGN "goodwill and intangible assets, net", ZION "goodwill and intangibles", MRVL "goodwill and acquired intangible assets, net" (DATA-INFERRED, 2017-2018 filings). Label shifts at STX, EXLS, DY (tag right, sec. 1).
- **Calc parent:** `Assets` 703, `AssetsNoncurrent` 38, `OtherAssetsNoncurrent` 13 (goodwill nested inside "other assets" at some filers), custom other-assets totals 15.
- **Siblings:** `IntangibleAssetsNetIncludingGoodwill` (81 cos; POWL 0000080420-23-000051 R3 "Goodwill and intangible assets, net" 1,003, FILING-CHECKED) = combined. XOM has no goodwill line: it sits in "Other assets, including intangibles - net" (`OtherAssetsNoncurrent`, R5, FILING-CHECKED).
- **Decision:** map -> `goodwill`; **combined** where the printed label names intangibles too (SAIA, ALGN, ZION, MRVL; IntangibleAssetsNetIncludingGoodwill everywhere). Not presented at XOM (inside other assets): reasoned blank, never zero.
- **Evidence:** FILING-CHECKED PNC R5 (10,959M), TRV R5 (4,066M), SO R8 (5,161M), MA R5, FITB R2, DHI R2, MRSH R5, AMZN R6; odd SAIA, POWL, XOM, STX, EXLS, DY.

## 8. PropertyPlantAndEquipmentNet

- **Official:** "Amount after accumulated depreciation, depletion and amortization of physical assets used in the normal conduct of business ... land, buildings, machinery and equipment, office equipment, furniture and fixtures." Instant, debit.
- **Usage:** 893 companies on the BS (other 718, utility 51, bank 49, insurer 31, broker 30, REIT 14). 4,388 distinct labels (most embed accumulated-depreciation amounts): "property and equipment, net" 325 cos, "property, plant and equipment, net" 300, "property, plant, and equipment, net" 53, "net property, plant and equipment" 29, banks "premises and equipment, net" 22 / "premises and equipment" 10, "fixed assets, net" 20 (MRSH). Perimeter labels: "property, equipment and leasehold improvements, net" (FDS, IT, JEF, MSCI, STX), **"property, equipment and right-of-use assets, net" (MA, TOST)**, ADSK "computer equipment, software, furniture, and leasehold improvements", MKTX includes capitalized software, APH "land and depreciable assets", GATX "operating assets and facilities, net", FLR "($37,917 ... related to VIEs)".
- **Calc parent:** `Assets` 659, `AssetsNoncurrent` 37.
- **Era break (2020+), the most important one in this group:** `PropertyPlantAndEquipmentAndFinanceLeaseRightOfUseAssetAfterAccumulatedDepreciationAndAmortization` ("Amount, after accumulated depreciation and amortization, of property, plant, and equipment and finance lease right-of-use asset", 2025 taxonomy) went from 94 companies (2020) to 188 (2025) on the BS; PPENet fell from 784 (2019) to 702 (2026). **108 companies switched** (PPENet last period before the new tag's first), e.g. AMZN 2020-12-31, AAL, AMT, BALL, BWA, CHWY, CI, CLH; 101 use both in different filings; 17 use only the new tag. AMZN (FILING-CHECKED, FY2019 10-K 0001018724-20-000004 R6 vs FY2020 10-K 0001018724-21-000004 R6): the same printed row "Property and equipment, net" and the same 2019 value 72,705M are tagged PPENet in the FY2019 10-K and the new tag in the FY2020 10-K. The perimeter did not change, only the tag. EXLS 2023 R2 "Property and equipment, net" also uses the new tag.
- **Utilities:** SO R8 has no PPENet; the face total is `PublicUtilitiesPropertyPlantAndEquipmentNet` "Total property, plant, and equipment" 114,369M (17 companies use that tag on the BS, DATA-INFERRED). **REITs:** PLD has no PP&E line; real estate is `RealEstateInvestmentPropertyNet` (36-39 companies), which is not PP&E.
- **Decision:** map -> `ppe_net_resolved`. Also map the PP&E-plus-finance-ROU tag -> `ppe_net_resolved` with perimeter flag `incl_finance_lease_rou` from its first period per company (recommendation; definition call for the Standardization Lead because it touches the asset-side twin of the founder's "total debt includes finance leases"). `PublicUtilitiesPropertyPlantAndEquipmentNet` is the utility face total (separate row in this CSV). REIT real estate: not PP&E, reasoned blank in the REIT template.
- **Evidence:** FILING-CHECKED AAPL R5 (49,834M), XOM R5, STX R2, SAIA R2, FITB R2 ("Bank premises and equipment" 3,343M), DHI R2, MRSH R5, AMZN x2, MA R5, SO R8, PLD R2, EXLS R2.

## 9. AccountsReceivableNetCurrent

- **Official:** "Amount, after allowance for credit loss, of right to consideration from customer for product sold and service rendered in normal course of business, classified as current." Instant, debit.
- **Usage:** 639 companies (other 559, utility 52, REIT 10, bank 6, insurer 6, broker 6). 10,098 distinct labels, because most embed the allowance amount. "accounts receivable, net" 262 cos, "accounts receivable" 78, "receivables, net" 20, "trade accounts receivable, net" 19, "trade receivables, net" 16; utilities print "customer" (DTE, EXC, IDA, PPL, TLN) under a "Receivables" heading; MTDR "oil and natural gas revenues".
- **Perimeter labels (wider than trade AR):** AMZN "Accounts receivable, net and other" (R6, FILING-CHECKED); DBX, RBA, WDAY "trade and other receivables, net"; GM, TTMI "accounts and notes receivable, net"; CAT "receivables - trade and other"; WTRG "accounts receivable and unbilled revenues"; RSG "less allowance ... and other".
- **Calc parent:** `AssetsCurrent` 602; child of `ReceivablesNetCurrent` or `OtherAssetsCurrent` at 2 filers.
- **Siblings:** `ReceivablesNetCurrent` (168 cos; XOM "Notes and accounts receivable - net" 44,562M; MRSH "Net receivables" 7,670 = "Gross receivables" 7,832 (which includes advanced premiums and other receivables) - allowance 162; CAG "Receivables, less allowance"), `AccountsReceivableNet` (45 cos, unclassified: HLI R2), `AccountsNotesAndLoansReceivableNetCurrent` (BSX "Trade accounts receivable, net" R4), `AccountsAndOtherReceivablesNetCurrent` (34). SO prints only GROSS customer receivables (`AccountsReceivableGrossCurrent` 2,251M) plus a separate allowance line (84M): there is no net AR value on the face.
- **Decision:** map -> `accounts_receivable` where the label is trade/customer AR; **combined** (shown as the company's own line, not filled into `accounts_receivable`) where the label adds other, notes or unbilled receivables (AMZN, DBX, RBA, WDAY, GM, TTMI, CAT, WTRG). SO-type gross-plus-allowance: no net value is printed and instants are never derived, so the cell is the company's own lines or a reasoned blank.
- **Evidence:** FILING-CHECKED AAPL R5 (39,777M), MA R5, STX R2, POWL R3, SAIA R2, FICO R4, AMZN R6, PINS (#REF! label); siblings XOM, MRSH, BSX, CAG, HLI, SO.

## 10. IntangibleAssetsNetExcludingGoodwill

- **Official:** "Sum of the carrying amounts of all intangible assets, excluding goodwill, ... net of accumulated amortization and impairment charges." Instant, debit.
- **Usage:** 630 companies (other 509, bank 34, broker 26, utility 26, insurer 22, REIT 13). Labels: "intangible assets, net" 306 cos, "other intangible assets, net" 105, "intangible assets" 51, "other intangible assets" 39, "intangible assets, net (excluding goodwill)" 35 (the standard label leaking through), "intangibles, net" 30. Single classes under the total tag: ADSK "developed technologies, net", AMG "acquired client relationships", NCLH/OLLI "trade names", ECHO "regulatory authorizations" (DATA-INFERRED: the company's only intangible line). STE and SUI print "(including goodwill)" in some filings (DATA-INFERRED, not opened).
- **Calc parent:** `Assets` 485, `AssetsNoncurrent` 24, `OtherAssetsNoncurrent` 7.
- **Siblings used instead:** `FiniteLivedIntangibleAssetsNet` (215 cos; FICO R4 "Intangible assets, net"), `OtherIntangibleAssetsNet` (48; MRSH, HLI), `IntangibleAssetsNetIncludingGoodwill` (81, combined with goodwill).
- **Decision:** **excluded** for serving: there is no intangibles concept in `analytics.canonical_concept` and no sector-template data point (`SECTOR-TEMPLATES-2026-11-01.md` lists goodwill only). Reason `component_of_total_assets`. If a concept is added later, the three siblings are its alternates and the STE/SUI labels need a check.
- **Evidence:** FILING-CHECKED TRV R5 (336M), SO R8, MA R5, FITB R2, LDOS R2, EXLS (label swap); siblings FICO, MRSH, HLI, POWL.

## 11. InventoryNet

- **Official:** "Amount after valuation and LIFO reserves of inventory expected to be sold, or consumed within one year or operating cycle, if longer." Instant, debit.
- **Usage:** 572 companies (other 532, utility 32, REIT 4, insurer 2, bank 1, broker 1). Labels: "inventories" 378 cos, "inventories, net" 124, "inventory" 79, "inventory, net" 33, "total inventories" 21, "merchandise inventories" 10; utilities "materials and supplies" (3), PCG "gas stored underground and fuel oil", OKE "natural gas and NGLs in storage".
- **Calc parent:** `AssetsCurrent` 537.
- **Exceptions:** MRK 2015-2017 "inventories (excludes inventories of $x classified in other assets)" (current portion only; DATA-INFERRED); RRC "inventory and other", SKYD "programming and other inventory" (combined); LDOS 0001336920-18-000052 R2: no inventory line, inventory sits in "Inventory, prepaid expenses and other current assets" (`PrepaidExpenseAndOtherAssetsCurrent`, FILING-CHECKED). **Components without a total:** SO R8 (materials and supplies, fossil fuel, natural gas: three tags, no InventoryNet), XOM R5 (`EnergyRelatedInventory` 22,979 + `InventoryPartsAndComponentsNetOfReserves` 3,323 under an "Inventories" heading, no total), DHI R2 (`InventoryRealEstate` "Total inventory" 25,287.3M: homebuilder land and homes).
- **Decision:** map -> `inventory`; combined where the label adds other items (RRC, SKYD, LDOS's prepaid line); for component-only faces (SO, XOM) a sum of the printed inventory lines under the inventory heading is a `combination` of printed lines in the same column (doc 02 allows sums of printed lines, not derived instants; the Standardization Lead to confirm); DHI-type real-estate inventory is a different concept (homebuilder template).
- **Evidence:** FILING-CHECKED AAPL R5 (5,718M), STX R2, POWL R3, DY R2, JBHT 2026 R2, AMZN R6; components SO, XOM, DHI; combined LDOS.

## 12. OperatingLeaseRightOfUseAsset

- **Official:** "Amount of lessee's right to use underlying asset under operating lease." Instant, debit.
- **Usage:** 592 companies (other 487, REIT 30, utility 27, broker 22, bank 14, insurer 11). Labels: "operating lease right-of-use assets" 314 cos, "operating lease assets" 83, "... , net" 64, "right-of-use assets" 36, AMZN "operating leases", LUV/PPG "operating" (under a heading).
- **Calc parent:** `Assets` 477, `AssetsNoncurrent` 30, `OtherAssetsNoncurrent` 9 (ROU nested in other assets).
- **Era:** ASC 842: 1 company in 2017, 5 in 2018, 458 in 2019. AMZN FY2019 R6 shows the 2018 comparative as 0 (no restatement on adoption): FILING-CHECKED. Before 2019 the value does not exist (not a blank defect).
- **Decision:** **excluded** for serving (no catalogue concept, no template data point). Reason `component_of_total_assets`. Note for debt/lease work: a label "right-of-use assets" without "operating" may include finance-lease ROU (ASSUMED, not checked).
- **Evidence:** FILING-CHECKED SO R8, EXLS R2, POWL R3, DY R2 (first-year 0), HLI R2, FICO R4, MRSH R5, AMZN R6.

## 13. DeferredIncomeTaxAssetsNet

- **Official:** "Amount, after allocation of valuation allowances and deferred tax liability, of deferred tax asset attributable to deductible differences and carryforwards, with jurisdictional netting." Instant, debit.
- **Usage:** 489 companies (other 400, insurer 33, broker 21, utility 15, bank 13, REIT 6). Labels: "deferred income taxes" 161 cos, "deferred tax assets" 149, "deferred income tax assets, net" 71, "deferred tax assets, net" 49, "deferred taxes" 13 (TRV), "future income tax benefits" 3. DHI includes the valuation allowance amount in the label.
- **Calc parent:** `Assets` 386, `AssetsNoncurrent` 16.
- **Era break (ASU 2015-17, all deferred taxes noncurrent):** DeferredIncomeTaxAssetsNet on the BS: 12 companies (2015) -> 55 -> 110 -> 155 -> 223 -> 354 (2020) -> 411 (2025). The older `DeferredTaxAssetsNetCurrent` fell from 305 (2015) to 3 (2019); `DeferredTaxAssetsNetNoncurrent` from 193 (2015) to 31 (2020). Neither old element is in the 2025 taxonomy (both removed). 200 of the 217 noncurrent users moved to DeferredIncomeTaxAssetsNet (DATA-INFERRED).
- **Odd:** POWL label swap (sec. 1); FICO "...Current" label on a noncurrent position; ENTG "deferred tax assets and other noncurrent tax assets", GKOS "deferred tax asset and receivable", FICO 2024 (combined labels, DATA-INFERRED except FICO).
- **Decision:** **excluded** for serving (no concept, no template data point). If a concept is added: the period-scoped set DeferredTaxAssetsNetNoncurrent (to 2020) -> DeferredIncomeTaxAssetsNet.
- **Evidence:** FILING-CHECKED TRV R5 (887M "Deferred taxes", unclassified), MA R5, EXLS R2, HLI R2, DHI R2, MRSH R5, STX, POWL, FICO.

## 14. OtherAssetsCurrent

- **Official:** "Amount of current assets classified as other." Instant, debit.
- **Usage:** 431 companies (other 356, utility 47, insurer 12, broker 8, REIT 5, bank 3). Labels: "other current assets" 363 cos, "other" 32, "other assets, current" 15, **"prepaid expenses and other current assets" 14 (ACM, ATI, CAG, CVLT, IFF, MOH, ...)**, "prepaid expenses and other" 6 (BDX, BMY, CAH, CCL, CDE, ROST), "prepaid and other current assets" 5, utilities "prepayments and other". Odd: ITT "total current assets", OXY "assets held for sale", ALLE "current tax receivable", FTI "receivable from parent" (DATA-INFERRED).
- **Calc parent:** `AssetsCurrent` 379.
- **Key confusable:** OtherAssetsCurrent and PrepaidExpenseAndOtherAssetsCurrent are used interchangeably for the same printed line: CAG 0001564590-22-013862 R4 tags "Prepaid expenses and other current assets" 129.5M with OtherAssetsCurrent; BSX 0000885725-26-000053 R4 tags "Other current assets" 760M with PrepaidExpenseAndOtherAssetsCurrent (FILING-CHECKED).
- **Decision:** **excluded** for serving (no concept, no template data point). Reason `component_of_current_assets`. Never sum it with PrepaidExpenseAndOtherAssetsCurrent across companies as if they were distinct concepts.
- **Evidence:** FILING-CHECKED AAPL R5 (14,585M), SO R8, XOM R5, STX R2, POWL R3, TRU R2, DY R2, MRSH R5, EXLS R2, CAG R4.

## 15. PrepaidExpenseAndOtherAssetsCurrent

- **Official:** "Amount of asset related to consideration paid in advance for costs that provide economic benefits in future periods, and amount of other assets that are expected to be realized or consumed within one year or the normal operating cycle, if longer." Instant, debit.
- **Usage:** 469 companies (other 432, utility 20, bank 6, REIT 5, insurer 4, broker 2). Labels: "prepaid expenses and other current assets" 323 cos, "prepaid expenses and other" 54, "prepaid and other current assets" 41, "prepaid expenses and other assets" 21, "other current assets" 13 (BSX, BF-A, CQP, CRDO, CRL, DLTR, ...), DUK "other (including amounts related to VIEs)".
- **Calc parent:** `AssetsCurrent` 422.
- **Exceptions:** LDOS (and SAIC) include inventory in this line (FILING-CHECKED LDOS); JNJ and KVUE "prepaid expenses and other receivables" (DATA-INFERRED); SMCI 2019-2020 includes related-party receivables; **JBHT 2020 uses it for noncurrent "Goodwill and intangible assets, net" (wrong tag, FILING-CHECKED)**.
- **Decision:** **excluded** for serving (no concept). Its presence is the signal that LDOS/SAIC inventory is combined (sec. 11).
- **Evidence:** FILING-CHECKED MA R5 (3,743M), SAIA R2, LDOS R2, FICO R4, PINS R2, JBHT 2020 R3 + document, JBHT 2026 R2, BSX R4.

## 16. AllowanceForDoubtfulAccountsReceivableCurrent

- **Official:** "Amount of allowance for credit loss on accounts receivable, classified as current." Instant, **credit** (contra asset).
- **Usage:** 415 companies, **mostly parenthetical**: BS parenthetical lines at 406 companies (12,320 lines) against BS face lines at 52 (534 lines; other 38, utility 12). The face form is a contra line under gross receivables, `negating` true in 384 lines (prole negatedLabel / negatedTerseLabel). Face labels: "allowance for doubtful accounts" 16 cos, "accounts receivable, allowance for credit loss, current" 13, "less: allowance for credit losses" 5, SO "accumulated provision for uncollectible accounts", HAL "allowance for bad debts". BS-face counts jump in 2020 (12 -> 44; CECL adoption) and fall back to 11-13.
- **Calc parent (face):** `AccountsReceivableNetCurrent` 6, `AssetsCurrent` 3, other receivable totals 3, always weight -1.
- **Decision:** **excluded** (`contra_parenthetical`): not a template data point and never added to anything by us. Sign rule if ever used: stored positive, weight -1 under the receivable total; the R page prints it in parentheses (MRSH "(162)"). Its face presence without a net AR line (SO) is the signal that AR net is not printed.
- **Evidence:** FILING-CHECKED SO R8 ((84)M face), MRSH R5 ((162)M face, then "Net receivables" 7,670M), MSFT 0001193125-26-323660 R5 (parenthetical 1,040M).

## 17. OtherAssetsNoncurrent

- **Official:** "Amount of noncurrent assets classified as other." Instant, debit.
- **Usage:** 795 companies (other 703, utility 55, insurer 14, broker 9, REIT 9, bank 5). Labels: "other assets" 436 cos, "other non-current assets" 132, "other long-term assets" 99, "other noncurrent assets" 82, "other assets, net" 42, "other" 41, "deferred charges and other assets" 11, "total other assets" 11, "miscellaneous" (ATR, J, MCD), "sundry" (LLY, SRE), IBM "investments and sundry assets".
- **Perimeter labels:** XOM/IMO "other assets, including intangibles - net" (FILING-CHECKED XOM R5: 20,908M, no separate goodwill or intangibles line); BALL, DXCM "intangibles and other assets"; ABT, URBN, MHK "deferred income taxes and other assets"; RMD "prepaid taxes and other non-current assets". Label shifts: STX ("Total Assets"), POWL ("Deferred income taxes").
- **Calc parent:** `Assets` 697, `AssetsNoncurrent` 46, utility "deferred charges" totals.
- **Unclassified balance sheets use `OtherAssets` instead** (sec. 1.5).
- **Decision:** **excluded** for serving (no concept). Reason `component_of_total_assets`. Its XOM-type label is the evidence that goodwill and intangibles are "not presented separately".
- **Evidence:** FILING-CHECKED AAPL R5 (83,727M), SO R8 ("Other deferred charges and assets" 1,436M), MA R5, XOM R5, STX (label shift + document), POWL (label swap + document), AMZN R6, MRSH R5.

## 18. Disagreements with the library

Libraries read: Mac Ritwik `origin/work/tag-library/ranks-1-50` @ aea0cf4 (`data-team/47-fsn-store/company_tag_map/ranks_1_50.csv`, 16,840 rows, 50 companies); cloud Ritwik `origin/work/ritwik-cloud/tag-decisions-2026-11-11` @ 83bc4988 (`card-notes-51-100`, `companies-51-100-exceptions`, `std-tags-rank-360-744`). Agreements are not listed except where they settle a point.

1. **PP&E plus finance-lease ROU tag is `excluded` in the Mac library at 13 of the top 50 (GOOG, AMZN, META, TSLA, MU, MA, INTC, CVX, LRCX, PM, HD, WFC, LIN; reason "detail_of_printed_total").** For AMZN and META the library maps PPENet -> `ppe_net_resolved` only to 2020-09-30, so `ppe_net` has no source from 2020-12-31 on. Filing evidence: AMZN prints the same row "Property and equipment, net" with the same 2019 value (72,705M) under PPENet (0001018724-20-000004 R6) and under the new tag (0001018724-21-000004 R6). The line is the company's PP&E line, not a detail of a total. Recommendation: map it -> `ppe_net_resolved` with perimeter flag `incl_finance_lease_rou` (definition call to the Standardization Lead). In any case "excluded" leaves a blank on a printed line, against doc 02 (2026-11-01 ruling item 3: never a blank). FILING-CHECKED.
2. **Inconsistency inside the Mac library at MA:** PPENet -> `ppe_net_resolved` 2015-2026 with evidence label "Property, equipment and right-of-use assets, net", while the new tag on the same printed line is excluded 2020-2025. MA FY2025 R5 shows only the new tag on the face (2,303M). One printed line, two decisions. FILING-CHECKED.
3. **`ReceivablesNetCurrent` -> `accounts_receivable` at XOM ("Notes and accounts receivable - net", 44,562M) and GE ("Current receivables"), and AMZN `AccountsReceivableNetCurrent` "Accounts receivable, net and other" -> `accounts_receivable` (Mac library).** Doc 02 (2026-11-01 item 2): "A combined line is never mapped as a single concept." These lines add notes or other receivables. Recommendation: `combined`, shown under the company's own label. FILING-CHECKED XOM R5, AMZN R6; GE not opened (DATA-INFERRED). MU, WMT, COST, RTX "Receivables, net": label alone does not tell; check the receivables note before mapping (ASSUMED both ways).
4. **`CashAndDueFromBanks`: the cloud list (rank 414) maps it -> `cash_and_equivalents` for banks; the Mac library excludes it (`bank_cash_perimeter`) at JPM, BAC, MS, WFC; `cash.md` says never bank cash.** Filing evidence splits by bank, so neither blanket rule holds: PNC (0000713676-26-000020 R5) prints "Cash and due from banks" 6,777M and "Interest-earning deposits with banks" 32,936M with no total, so cash and due is a component; EWBC (`cash.md`) prints both cash and due 656M and CCE 4,188M. FITB (0000035527-26-000202 R2) tags its face "Cash and due from banks" with CCRC and its cash flow ends at "Cash and Due from Banks at End of Period" (FSN CF lines 49-50, DATA-INFERRED), so at FITB cash and due IS its cash-flow cash. Recommendation: for banks, cash = the face line whose value equals the cash-flow ending cash; otherwise a bank-template "cash and due from banks" row under its own label. This refines `cash.md` sec. 6.
5. **Cloud rule 9 (CCRC on the BS with no restricted-cash line = face cash) applied to banks:** it would map FITB's and HWC's "Cash and due from banks" as cash. Same perimeter issue as item 4; follow the item-4 rule for banks. Non-bank use of rule 9 (GILD, DHR) agrees with the ruling and with CMI in `cash.md`.
6. **Mac library CCRC -> `cash_and_equivalents_resolved` at INTC, PG, BAC, GE, WFC (2018-2022), GEV, CRWD:** consistent with the ruling (no plain cash line) per the library's own reason. Not re-opened this run. For BAC and WFC the face also prints "Cash and due from banks" (excluded there), so these are bank cases under item 4 (DATA-INFERRED from the library rows).
7. **Goodwill -> `goodwill` with no combined exception (Mac library, all 45).** No top-50 company shows the SAIA form, so no wrong cell in the top 50 (DATA-INFERRED). The library rule needs the label check for SAIA, ALGN, ZION, MRVL before ranks beyond 50. Cloud rank 404 `IntangibleAssetsNetIncludingGoodwill` = combined: agrees (POWL FILING-CHECKED).
8. **Label-based checks:** the Mac library stores `evidence_plabel` from FSN. Sec. 1 shows the label can name a different line (STX, POWL, EXLS, DY, HLI, TRU, JBHT, PINS). None is in the top 50, so no wrong top-50 cell; any label demotion in the library code (doc 02 allows "a label may demote a line") must skip labels that name another line of the same statement. ASSUMED that the library code demotes by label (code not read).
9. **Agreements that settle points:** presentation elements excluded (sec. 2); allowance excluded as contra/parenthetical (sec. 16); intangibles, ROU, DTA, other current/noncurrent assets and prepaid excluded as details of printed totals (sec. 10-17; reason wording differs, decision same).

## 19. Filings opened this run (sec.gov, 2026-11-11)

R pages: AAPL 0000320193-25-000079 R5; PNC 0000713676-26-000020 R5; TRV 0000086312-26-000065 R5; PLD 0001193125-26-051453 R2; SO 0000092122-26-000006 R8; MA 0001141391-26-000013 R5; XOM 0000034088-26-000045 R5; STX 0001137789-26-000309 R2; EXLS 0001297989-23-000009 R2; POWL 0000080420-23-000051 R3; SAIA 0001564590-16-026210 R2; LDOS 0001336920-18-000052 R2; TRU 0001552033-17-000027 R2; HLI 0001302215-23-000079 R2; DY 0000067215-19-000043 R2; JBHT 0001437749-20-021952 R3; JBHT 0001437749-26-005294 R2; FITB 0000035527-26-000202 R2; DHI 0000882184-25-000081 R2; FICO 0001628280-24-045719 R4; MRSH 0000062709-26-000022 R5; MSFT 0001193125-26-323660 R5; AMZN 0001018724-20-000004 R6; AMZN 0001018724-21-000004 R6; CAG 0001564590-22-013862 R4; BSX 0000885725-26-000053 R4; PINS 0001506293-22-000099 R2. Documents: `stx-20261002.htm`, `powl-20230930.htm`, `jbht20200930_10q.htm` (with their `index.json`).

## 20. Not tested

Insurer and bank use of AR/inventory beyond counts; STE/SUI "(including goodwill)" labels; MRK inventory split; the "#REF!" filers other than PINS; GE/MU/WMT/COST/RTX receivable perimeters; quarterly vs annual differences; whether companyfacts carries the same facts as FSN for the label-shift filers (it should, the facts are the same instance; ASSUMED); the 270 latest 10-Ks with no line_map rows (cause not investigated).

<!-- BEGIN GENERATED: tag library rows (build_library.py from library.csv, resolver-all110-.95). Do not edit by hand: the next build rewrites this block. -->
## From the tag library (generated)

Resolver resolver-all110-.95. 33 elements named in this card have library knowledge; the 30 most served are below. Every element: `data-team/tags/library/library.csv` or `browser.html`.

### `CashAndCashEquivalentsAtCarryingValue`
- **Meaning:** Cash and Cash Equivalent (us-gaap, instant, debit). Amount of cash and cash equivalent. Cash includes, but is not limited to, currency on hand, demand deposit with financial institution, and account with general characteristic of demand deposit. Cash equivalent includes, but is not limited t...
- **Data point definition:** cash_and_equivalents: Cash and cash equivalents at period end as printed.; total_assets: Total assets as printed.
- **Data point:** cash_and_equivalents; total_assets; role cash_and_equivalents:primary#1
- **Rules:** B05; B06; B07; B08; family resolve_all.NARROW[cash_and_equivalents]
- **Evidence:** 4223 companies, 37163 served, 22866 proven, 202 certified cells; last verified 2026-11-15
- **Known problems:** pattern P05 comparative_only_year_hidden: 2 open hit(s) at 2 companies, e.g. DELL cash_and_equivalents 2015-01-30 (export) (pattern_hits.csv); pattern P07 line_double_count: 94 open hit(s) at 12 companies, e.g. AIXN cash_and_equivalents 2015-05-31 (resolver) (pattern_hits.csv)
- **Pattern hits:** P07 (94); P05 (2)
- **Deprecation:** replaces FreshStartAdjustmentIncreaseDecreaseCashAndCashEquivalents@2021; PostconfirmationCashAndCashEquivalents@2021; PreconfirmationCashAndCashEquivalents@2021

### `AssetsCurrent`
- **Meaning:** Assets, Current (us-gaap, instant, debit). Amount of asset recognized for present right to economic benefit, classified as current.
- **Data point definition:** current_assets: Total current assets as printed on a classified balance sheet. [not applicable: bank,insurer,bdc]; total_assets: Total assets as printed.
- **Data point:** current_assets; total_assets
- **Rules:** X39; C09; B01; B04; resolver functions resolve; regions; resolve_family
- **Evidence:** 3918 companies, 36028 served, 32318 proven, 228 certified cells; last verified 2026-11-15
- **Known problems:** pattern P07 line_double_count: 90 open hit(s) at 17 companies, e.g. ABTC current_assets 2018-06-30 (resolver) (pattern_hits.csv)
- **Pattern hits:** P07 (90)
- **Deprecation:** replaces EquityMethodInvestmentSummarizedFinancialInformationCurrentAssets@2020; FreshStartAdjustmentIncreaseDecreaseCurrentAssets@2021; PostconfirmationCurrentAssets@2021; PreconfirmationCurrentAssets@2021 (+3 more)

### `PropertyPlantAndEquipmentNet`
- **Meaning:** Property, Plant, and Equipment, after Accumulated Depreciation, Depletion, and Amortization (us-gaap, instant, debit). Amount, after accumulated depreciation, depletion, and amortization, of property, plant, and equipment. Includes, but is not limited to, land and land improvement; building; machinery and equipment; furniture and fixture; and work of art, h...
- **Data point definition:** ppe_net: Property, plant and equipment net of accumulated depreciation at period end (incl. finance-lease ROU only where the filer prints them together).
- **Data point:** ppe_net; role ppe_net:primary#1
- **Rules:** B22
- **Evidence:** 3971 companies, 35364 served, 32159 proven, 183 certified cells; last verified 2026-11-15
- **Known problems:** none recorded
- **Pattern hits:** none
- **Deprecation:** replaces FlightEquipmentOwnedNet@2016; FreshStartAdjustmentIncreaseDecreasePropertyAndEquipmentNet@2021; PostconfirmationPropertyAndEquipmentNet@2021; PreconfirmationPropertyAndEquipmentNet@2021

### `Goodwill`
- **Meaning:** Goodwill (us-gaap, instant, debit). Amount, after accumulated impairment loss, of asset representing future economic benefit arising from other asset acquired in business combination or from joint venture formation or both, that is not individually identified and separately r...
- **Data point definition:** goodwill: Goodwill at period end as printed.
- **Data point:** goodwill; role goodwill:primary#1
- **Rules:** X78; B20
- **Evidence:** 2948 companies, 26117 served, 4387 proven, 212 certified cells; last verified 2026-11-15
- **Known problems:** none recorded
- **Pattern hits:** none
- **Deprecation:** replaces BusinessCombinationGoodwillRecognizedSegmentAllocation@2013; FreshStartAdjustmentIncreaseDecreaseGoodwill@2021; FreshStartAdjustmentIncreaseDecreaseReorganizationValueInExcessOfAmountsAllocableToIdentifiableAssets@2021; PostconfirmationGoodwill@2021 (+2 more)

### `AccountsReceivableNetCurrent`
- **Meaning:** Accounts Receivable, after Allowance for Credit Loss, Current (us-gaap, instant, debit). Amount, after allowance for credit loss, of right to consideration from customer for product sold and service rendered in normal course of business, classified as current.
- **Data point definition:** accounts_receivable: Trade accounts receivable, net of allowance, at period end. [not applicable: bank]
- **Data point:** accounts_receivable; role accounts_receivable:primary#1
- **Rules:** B09; B10; B11; B12; B13; B30
- **Evidence:** 2810 companies, 23975 served, 3022 proven, 166 certified cells; last verified 2026-11-15
- **Known problems:** none recorded
- **Pattern hits:** none
- **Deprecation:** replaces AccountsReceivableRelatedPartiesCurrent@2023

### `InventoryNet`
- **Meaning:** Inventory, Net (us-gaap, instant, debit). Amount after valuation and LIFO reserves of inventory expected to be sold, or consumed within one year or operating cycle, if longer.
- **Data point definition:** inventory: Inventories at period end as printed. [not applicable: bank,lender,broker_am,insurer,equity_reit,bdc]
- **Data point:** inventory; role inventory:primary#1
- **Rules:** B15; B14; resolver functions inventory_header_sum
- **Evidence:** 2332 companies, 20654 served, 3308 proven, 170 certified cells; last verified 2026-11-15
- **Known problems:** none recorded
- **Pattern hits:** none
- **Deprecation:** replaces FreshStartAdjustmentIncreaseDecreaseInventories@2021; PostconfirmationInventories@2021; PreconfirmationInventories@2021

### `IntangibleAssetsNetExcludingGoodwill`
- **Meaning:** Intangible Asset, Excluding Goodwill, after Accumulated Amortization (us-gaap, instant, debit). Amount, after accumulated amortization, of finite- and indefinite-lived intangible assets and capitalized cost for software to be sold, leased, or marketed. Excludes goodwill.
- **Data point:** intangible_assets; role intangible_assets:primary#1
- **Rules:** B21
- **Evidence:** 2391 companies, 18135 served, 0 proven, 0 certified cells; last verified -
- **Known problems:** none recorded
- **Pattern hits:** none

### `FiniteLivedIntangibleAssetsNet`
- **Meaning:** Intangible Asset, Finite-Lived, after Accumulated Amortization (us-gaap, instant, debit). Amount, after accumulated amortization, of finite-lived intangible asset. Excludes goodwill and capitalized cost for software to be sold, leased, or marketed.
- **Data point:** intangible_assets; role intangible_assets:primary#2
- **Rules:** B21
- **Evidence:** 1435 companies, 9015 served, 0 proven, 0 certified cells; last verified -
- **Known problems:** none recorded
- **Pattern hits:** none
- **Deprecation:** replaces FiniteLivedIntangibleAssetsFutureAmortizationExpense@2012; FreshStartAdjustmentIncreaseDecreaseAmortizableIntangibleAssets@2021; PostconfirmationAmortizableIntangibleAssets@2021; PreconfirmationAmortizableIntangibleAssetsNet@2021

### `ReceivablesNetCurrent`
- **Meaning:** Receivables, Net, Current (us-gaap, instant, debit). The total amount due to the entity within one year of the balance sheet date (or one operating cycle, if longer) from outside sources, including trade accounts receivable, notes and loans receivable, as well as any other types of receivable...
- **Data point definition:** accounts_receivable: Trade accounts receivable, net of allowance, at period end. [not applicable: bank]
- **Data point:** accounts_receivable; role accounts_receivable:primary#2
- **Rules:** B09; B10; B11; B12; B13; B30
- **Evidence:** 436 companies, 3151 served, 498 proven, 23 certified cells; last verified 2026-11-15
- **Known problems:** none recorded
- **Pattern hits:** none
- **Deprecation:** replaces FreshStartAdjustmentIncreaseDecreaseReceivablesNet@2021; PostconfirmationReceivablesNet@2021; PreconfirmationReceivablesNet@2021

### `PropertyPlantAndEquipmentAndFinanceLeaseRightOfUseAssetAfterAccumulatedDepreciationAndAmortization`
- **Meaning:** Property, Plant, and Equipment and Finance Lease Right-of-Use Asset, after Accumulated Depreciation and Amortization (us-gaap, instant, debit). Amount, after accumulated depreciation and amortization, of property, plant, and equipment and finance lease right-of-use asset.
- **Data point definition:** ppe_net: Property, plant and equipment net of accumulated depreciation at period end (incl. finance-lease ROU only where the filer prints them together).
- **Data point:** ppe_net; role ppe_net:primary#2
- **Rules:** B22
- **Evidence:** 551 companies, 2412 served, 478 proven, 25 certified cells; last verified 2026-11-15
- **Known problems:** none recorded
- **Pattern hits:** none

### `AccountsReceivableNet`
- **Meaning:** Accounts Receivable, after Allowance for Credit Loss (us-gaap, instant, debit). Amount, after allowance for credit loss, of right to consideration from customer for product sold and service rendered in normal course of business.
- **Data point definition:** accounts_receivable: Trade accounts receivable, net of allowance, at period end. [not applicable: bank]
- **Data point:** accounts_receivable; role accounts_receivable:primary#4
- **Rules:** X100; B09; B10; B11; B12; B13; B30
- **Evidence:** 330 companies, 1981 served, 141 proven, 0 certified cells; last verified 2026-11-15
- **Known problems:** none recorded
- **Pattern hits:** none
- **Deprecation:** replaces AccountsReceivableRelatedParties@2023

### `CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents`
- **Meaning:** Cash, Cash Equivalent, Restricted Cash, and Restricted Cash Equivalent, Continuing Operation (us-gaap, instant, debit). Amount of cash and cash equivalent, and cash and cash equivalent restricted to withdrawal or usage; attributable to continuing operation. Cash includes, but is not limited to, currency on hand, demand deposit with financial institution, and...
- **Data point definition:** cash_and_equivalents: Cash and cash equivalents at period end as printed.; total_assets: Total assets as printed.
- **Data point:** cash_and_equivalents; total_assets; role cash_and_equivalents:primary#6
- **Rules:** B05; B06; B07; B08
- **Evidence:** 694 companies, 1870 served, 666 proven, 10 certified cells; last verified 2026-11-15
- **Known problems:** pattern P05 comparative_only_year_hidden: 4 open hit(s) at 4 companies, e.g. CRWD cash_and_equivalents 2018-01-31 (export) (pattern_hits.csv); pattern P07 line_double_count: 10 open hit(s) at 2 companies, e.g. BOTY cash_and_equivalents 2022-12-31 (resolver) (pattern_hits.csv)
- **Pattern hits:** P07 (10); P05 (4)

### `RealEstateInvestmentPropertyNet`
- **Meaning:** Real Estate Investment Property, Net (us-gaap, instant, debit). Amount of real estate investment property, net of accumulated depreciation, which may include the following: (1) land available-for-sale; (2) land available-for-development; (3) investments in building and building improvements; (4) tenant ...
- **Data point definition:** ppe_net: Property, plant and equipment net of accumulated depreciation at period end (incl. finance-lease ROU only where the filer prints them together).
- **Data point:** ppe_net; role ppe_net:primary#4
- **Rules:** B22
- **Evidence:** 169 companies, 1641 served, 47 proven, 0 certified cells; last verified 2026-11-15
- **Known problems:** none recorded
- **Pattern hits:** none

### `AccountsAndOtherReceivablesNetCurrent`
- **Meaning:** Accounts and Other Receivables, Net, Current (us-gaap, instant, debit). Amount, after allowance, receivable from customers, clients, or other third-parties, and receivables classified as other due within one year or the normal operating cycle, if longer.
- **Data point definition:** accounts_receivable: Trade accounts receivable, net of allowance, at period end. [not applicable: bank]
- **Data point:** accounts_receivable; role accounts_receivable:primary#5
- **Rules:** B09; B10; B11; B12; B13; B30
- **Evidence:** 200 companies, 978 served, 95 proven, 1 certified cells; last verified 2026-11-15
- **Known problems:** none recorded
- **Pattern hits:** none

### `CashAndDueFromBanks`
- **Meaning:** Cash and Due from Banks (us-gaap, instant, debit). For banks and other depository institutions: Includes cash on hand (currency and coin), cash items in process of collection, noninterest bearing deposits due from other financial institutions (including corporate credit unions), and noninte...
- **Data point definition:** cash_and_equivalents: Cash and cash equivalents at period end as printed.
- **Data point:** cash_and_equivalents; role cash_and_equivalents:primary#4
- **Rules:** B05; B06; B07; B08
- **Evidence:** 102 companies, 818 served, 91 proven, 0 certified cells; last verified 2026-11-15
- **Known problems:** none recorded
- **Pattern hits:** none

### `AccountsNotesAndLoansReceivableNetCurrent`
- **Meaning:** Accounts and Financing Receivable, after Allowance for Credit Loss, Current (us-gaap, instant, debit). Amount, after allowance for credit loss, of accounts and financing receivables, classified as current. Includes, but is not limited to, notes and loan receivable.
- **Data point definition:** accounts_receivable: Trade accounts receivable, net of allowance, at period end. [not applicable: bank]
- **Data point:** accounts_receivable; role accounts_receivable:primary#3
- **Rules:** B09; B10; B11; B12; B13; B30
- **Evidence:** 86 companies, 639 served, 159 proven, 0 certified cells; last verified 2026-11-15
- **Known problems:** none recorded
- **Pattern hits:** none

### `LiabilitiesAndStockholdersEquity`
- **Meaning:** Liabilities and Equity (us-gaap, instant, credit). Amount of liabilities and equity items, including the portion of equity attributable to noncontrolling interests, if any.
- **Data point definition:** total_liabilities: Total liabilities as printed.
- **Data point:** total_liabilities
- **Rules:** C02; resolver functions resolve
- **Evidence:** 129 companies, 400 served, 0 proven, 0 certified cells; last verified 2026-11-02
- **Known problems:** none recorded
- **Pattern hits:** none
- **Deprecation:** replaces EquityMethodInvestmentSummarizedFinancialInformationLiabilitiesAndEquity@2020; FreshStartAdjustmentIncreaseDecreaseLiabilitiesAndStockholdersEquity@2021; PostconfirmationLiabilitiesAndStockholdersEquity@2021; PreconfirmationLiabilitiesAndStockholdersEquity@2021

### `AccountsReceivableGrossCurrent`
- **Meaning:** Accounts Receivable, before Allowance for Credit Loss, Current (us-gaap, instant, debit). Amount, before allowance for credit loss, of right to consideration from customer for product sold and service rendered in normal course of business, classified as current.
- **Data point definition:** accounts_receivable: Trade accounts receivable, net of allowance, at period end. [not applicable: bank]
- **Data point:** accounts_receivable; role accounts_receivable:primary#7
- **Rules:** B09; B10; B11; B12; B13; B30
- **Evidence:** 45 companies, 215 served, 0 proven, 0 certified cells; last verified -
- **Known problems:** none recorded
- **Pattern hits:** none

### `CashCashEquivalentsAndShortTermInvestments`
- **Meaning:** Cash, Cash Equivalents, and Short-Term Investments (us-gaap, instant, debit). Cash includes currency on hand as well as demand deposits with banks or financial institutions. It also includes other kinds of accounts that have the general characteristics of demand deposits in that the customer may deposit additional fu...
- **Data point definition:** cash_and_equivalents: Cash and cash equivalents at period end as printed.
- **Data point:** cash_and_equivalents; role cash_and_equivalents:combined#1
- **Rules:** B05; B06; B07; B08
- **Evidence:** 20 companies, 92 served, 0 proven, 0 certified cells; last verified 2026-11-02
- **Known problems:** none recorded
- **Pattern hits:** none

### `AssetsNet`
- **Meaning:** Net Assets (us-gaap, instant, debit). Amount of net assets (liabilities).
- **Data point definition:** stockholders_equity: Equity attributable to the parent at period end.; total_assets: Total assets as printed.
- **Data point:** total_assets; stockholders_equity
- **Rules:** none
- **Evidence:** 21 companies, 59 served, 0 proven, 0 certified cells; last verified -
- **Known problems:** none recorded
- **Pattern hits:** none
- **Deprecation:** replaces CumulativeEffectOfNewAccountingPrincipleInPeriodOfAdoption@2020; NetAssetsAdjustedBalance@2020; NewAccountingPronouncementOrChangeInAccountingPrincipleCumulativeEffectOfChangeOnEquityOrNetAssets1@2020; VariableInterestEntityConsolidatedCarryingAmountAssetsAndLiabilitiesNet@2020 (+1 more)

### `InventoryRealEstate`
- **Meaning:** Inventory, Real Estate (us-gaap, instant, debit). Amount of real estate project held for sale, held for development, and under development with intent to sell upon completion of project.
- **Data point definition:** inventory: Inventories at period end as printed. [not applicable: bank,lender,broker_am,insurer,equity_reit,bdc]
- **Data point:** inventory
- **Rules:** none
- **Evidence:** 7 companies, 48 served, 0 proven, 0 certified cells; last verified -
- **Known problems:** none recorded
- **Pattern hits:** none

### `PrepaidExpenseAndOtherAssetsCurrent`
- **Meaning:** Prepaid Expense and Other Assets, Current (us-gaap, instant, debit). Amount of asset related to consideration paid in advance for costs that provide economic benefits in future periods, and amount of other assets that are expected to be realized or consumed within one year or the normal operating cycle, if l...
- **Data point definition:** accounts_receivable: Trade accounts receivable, net of allowance, at period end. [not applicable: bank]
- **Data point:** accounts_receivable
- **Rules:** none
- **Evidence:** 17 companies, 45 served, 0 proven, 0 certified cells; last verified -
- **Known problems:** none recorded
- **Pattern hits:** none
- **Deprecation:** replaces FreshStartAdjustmentIncreaseDecreasePrepaidAndOtherCurrentAssets@2021; PostconfirmationPrepaidAndOtherCurrentAssets@2021; PreconfirmationPrepaidAndOtherCurrentAssets@2021

### `Inventories`
- **Meaning:** (no taxonomy label) (unknown)
- **Data point definition:** inventory: Inventories at period end as printed. [not applicable: bank,lender,broker_am,insurer,equity_reit,bdc]
- **Data point:** inventory
- **Rules:** X50; X137; B15; resolver functions apply_face_label_overrides; apply_absent_in_own_filing; inventory_header_sum
- **Evidence:** 16 companies, 40 served, 0 proven, 0 certified cells; last verified -
- **Known problems:** none recorded
- **Pattern hits:** none

### `EnergyRelatedInventory`
- **Meaning:** Energy Related Inventory (us-gaap, instant, debit). Carrying amount as of the balance sheet date of merchandise, goods, commodities, or supplies relating to a source of usable power held for future sale or future use in manufacturing or production process.
- **Data point definition:** inventory: Inventories at period end as printed. [not applicable: bank,lender,broker_am,insurer,equity_reit,bdc]
- **Data point:** inventory
- **Rules:** none
- **Evidence:** 3 companies, 23 served, 0 proven, 0 certified cells; last verified -
- **Known problems:** none recorded
- **Pattern hits:** none

### `OtherAssets`
- **Meaning:** Other Assets (us-gaap, instant, debit). Amount of assets classified as other.
- **Data point definition:** accounts_receivable: Trade accounts receivable, net of allowance, at period end. [not applicable: bank]
- **Data point:** accounts_receivable
- **Rules:** X100
- **Evidence:** 3 companies, 23 served, 0 proven, 0 certified cells; last verified -
- **Known problems:** none recorded
- **Pattern hits:** none
- **Deprecation:** replaces FreshStartAdjustmentIncreaseDecreaseOtherAssets@2021; PledgedAssetsNotSeparatelyReportedOtherFinancialInstruments@2022; PostconfirmationOtherAssets@2021; PreconfirmationOtherAssets@2021

### `PrepaidExpenseCurrent`
- **Meaning:** Prepaid Expense, Current (us-gaap, instant, debit). Amount of asset related to consideration paid in advance for costs that provide economic benefits within a future period of one year or the normal operating cycle, if longer.
- **Data point definition:** accounts_receivable: Trade accounts receivable, net of allowance, at period end. [not applicable: bank]; inventory: Inventories at period end as printed. [not applicable: bank,lender,broker_am,insurer,equity_reit,bdc] (+1 more)
- **Data point:** accounts_receivable; total_assets; inventory
- **Rules:** X50; resolver functions apply_face_label_overrides; apply_absent_in_own_filing
- **Evidence:** 6 companies, 17 served, 11 proven, 0 certified cells; last verified 2026-11-15
- **Known problems:** none recorded
- **Pattern hits:** none

### `AssetsNoncurrent`
- **Meaning:** Assets, Noncurrent (us-gaap, instant, debit). Sum of the carrying amounts as of the balance sheet date of all assets that are expected to be realized in cash, sold or consumed after one year or beyond the normal operating cycle, if longer.
- **Data point definition:** total_assets: Total assets as printed.
- **Data point:** total_assets
- **Rules:** none
- **Evidence:** 7 companies, 13 served, 0 proven, 0 certified cells; last verified -
- **Known problems:** none recorded
- **Pattern hits:** none
- **Deprecation:** replaces EquityMethodInvestmentSummarizedFinancialInformationNoncurrentAssets@2020; VariableInterestEntityConsolidatedAssetsNoncurrent@2020; VariableInterestEntityConsolidatedAssetsNoncurrentNotPledged@2020; VariableInterestEntityConsolidatedAssetsNoncurrentPledged@2020

### `InventoryPartsAndComponentsNetOfReserves`
- **Meaning:** Inventory, Parts and Components, Net of Reserves (us-gaap, instant, debit). Carrying amount, net of valuation reserves and adjustments, as of the balance sheet date for elements of machinery or equipment held for the purpose of replacing similar parts in the course of repair or maintenance.
- **Data point definition:** inventory: Inventories at period end as printed. [not applicable: bank,lender,broker_am,insurer,equity_reit,bdc]
- **Data point:** inventory
- **Rules:** none
- **Evidence:** 1 companies, 12 served, 0 proven, 0 certified cells; last verified -
- **Known problems:** none recorded
- **Pattern hits:** none

### `Receivables`
- **Meaning:** (no taxonomy label) (us-gaap?)
- **Data point definition:** accounts_receivable: Trade accounts receivable, net of allowance, at period end. [not applicable: bank]
- **Data point:** accounts_receivable
- **Rules:** X100; X137
- **Evidence:** 1 companies, 7 served, 0 proven, 0 certified cells; last verified -
- **Known problems:** none recorded
- **Pattern hits:** none

### `Inventory`
- **Meaning:** (no taxonomy label) (us-gaap?)
- **Data point definition:** cf_inventory_change: Cash-flow change in inventories, raw XBRL sign.; inventory: Inventories at period end as printed. [not applicable: bank,lender,broker_am,insurer,equity_reit,bdc]
- **Data point:** inventory; cf_inventory_change
- **Rules:** none
- **Evidence:** 2 companies, 6 served, 0 proven, 0 certified cells; last verified -
- **Known problems:** none recorded
- **Pattern hits:** none
<!-- END GENERATED: tag library rows -->
