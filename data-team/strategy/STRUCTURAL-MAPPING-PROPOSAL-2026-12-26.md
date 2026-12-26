# Structural mapping proposal: one column selector and one statement frame in place of patched rules (2026-12-26, v2)

Author: data chief. Planning only: no code, no data, no DB, no SEC.
v2 follows Dhairya's challenge (ADOPT WITH CHANGES). Code locations are verified on `origin/main` 2643b891f.
Evidence labels:
- Rule counts and run figures are DATA-INFERRED: read from the changelog, rulebook, code and `.runs/` notes.
- The grouping is my own classification (ASSUMED).
- Only cells taken from Verifier files are FILING-CHECKED.

## Founder summary (one page)

**What changes.** Today the resolver decides twice per cell:
- which filing's column a value comes from (vintage);
- what each printed line is (role: cost of revenue, opex, interest, other income).

Each decision is made in many separate places:
- Vintage is decided in **at least 6 places on the serving path** (10 counting every pass).
- Line roles are decided in **about 18 income-statement passes**.

They drift apart. Each fix in one place breaks a tie computed in another. On 2026-12-25 this cost 57 new rules in 5 days and several knock-on regressions:
- X225 exists only because X222-X224 broke X198's tie;
- X219 restored a superseded HPQ basis.

The proposal replaces this with two mechanisms, built together and shipped in one drain:
- **M1, column selector.** The ONE caller for vintage. Per decision 12 it picks the latest filing that prints the period, for a whole statement column at once. Every cell of that statement-year comes from that column, or is derived from it, or is shown combined with a badge. Never another filing's print.
- **M2, statement frame.** Built once per filing column from the filer's calc tree, line order and labels. It gives every printed line exactly one role and checks the printed identities: revenue − cost = gross profit; gross profit − opex = operating income; operating income + band = pretax. Every data point reads the frame.
- A **cross-statement entity guard** stops ratios such as ROA and ROE from mixing a recast spin-off income statement with a pre-spin balance sheet (HPQ FY2014).

**Why.** Mixed vintage is our largest known served-wrong class:
- 1,382 annual company-years still mix filings in the bridge (reconstruction, `.runs/2026-12-25-x215-mixed-causes-fix.md`);
- 15,225 Q4 cells mix vintages (`.runs/2026-12-25-q4-same-vintage.md`).

Patching one rule at a time cannot close this, because there is no single place where the vintage is chosen.

**Honest retired count.** Of 206 rule ids:
- 36 are actually deleted, because the question they answered disappears: M1 20, M2 14, the share-basis ledger 2.
- 26 of v1's claimed 62 were relabels: their knowledge stays, inside M1/M2 or the ledger, as lexicon entries or guards. That is not a reduction.
- The other ~144 stay: perimeter definitions, reasons, filing reads and plumbing.

The gain is not a shorter rulebook. It is that vintage and role are each decided once, so a fix can no longer break another rule's tie.

**Days** (estimate; the drain length is from Dhairya's challenge):
- now: the behind-rules drain at .114 restarts (Dhairya's lane);
- days 0-1: re-diff harness on served cells, plus a measure of how often the calc tree reaches from revenue to pretax;
- days 1-6: M1 and M2 built in shadow against 94 filing-checked goldens;
- days 7-10: one drain (about 4 days), then the served-cell re-diff and a Verifier sample.

About **10-11 working days**.

**One question for you (D2, combined).** When the latest filing that prints a year cannot give a value on its own line, we never show an older filing's figure instead.
- Already ruled (D3, Dhairya, adopted): 177 company-years where that filing merges interest and other lines, and 120 where the figure is only in a note or derived, are shown **combined with a badge** (the line as printed, labelled).
- **Your decision:** about **299 company-years** where operating expenses cannot be proven from the latest filing's column (the replay does not tie, the element is absent, or the own year is unserved). Choose one:
  - (a) show the latest column's own printed-line build with a badge;
  - (b) show it as not provable with a visible reason.

  Neither option shows the older figure.

---

## 1. Inventory: 206 rule ids by the question they answer

Sources:
- `data-team/tags/RULEBOOK.md`;
- `data-team/tags/line_map/CHANGELOG.md` (.95-.114);
- the `.next` rows on the five open branches;
- code comments (X147-X150).

Full membership is in §7.

| Group | Question | Rules | X151+ (12-21..25) |
|---|---|---|---|
| A | Which filing's column is authoritative; may a cell be filled from another filing? | 33 | 10 |
| B1 | IS operating-section line role (revenue, deduction, CoR, GP, opex, other operating, OI) | 22 | 10 |
| B2 | OI-to-pretax band role (interest expense, interest income, net, other, equity income, discontinued) | 17 | 8 |
| B3 | CF line role and perimeter (capex, D&A, SBC, dividends, buybacks, working capital) | 31 | 19 |
| B4 | BS line role and perimeter (parent equity, debt, AR, cash) | 19 | 6 |
| C | Subtotal ties (calc group, tolerance, incomplete groups, printed identity) | 5 | 0 |
| D | Basis (split, scale, share class) | 12 | 1 |
| E | Combined, absent and badge reasons | 24 | 1 |
| F | Text and filing reads | 11 | 0 |
| G | Filer errors and input plumbing | 26 | 0 |
| H | Sector templates | 6 | 2 |

**Rule ids are no longer unique.**
- X221 names two different unmerged rules: `cos_nature_inner` on `work/cor-no-gp-line` and `_clean_factor` on `work/data-engineer/split-rebase-serve`.
- X215 was reused on three branches before renumbering.
- X185, X190 and X195 name both capex rules and other branch rules.

## 2. Where vintage and role are decided today (each verified in code)

**Vintage, on the serving path.** At least 6 decision points; 10 places in all.

The resolver annual path, in `data-team/tags/line_map/tools/resolve_all.py`:

| Function | Line | What it decides |
|---|---|---|
| `apply_latest_print` | 280 | latest print per data point (X87/X92/X115/X140/X163/X164) |
| `apply_bridge_vintage` | 608 | X198/X199/X213, one bridge from one column, applied after the per-cell choice |
| `apply_absent_in_own_filing` | 1870 | absence judged in the own filing |
| `apply_lease_latest_print` | 2406 | lease parts, latest print |
| `apply_line_continuity` | 2434 | era by line continuity (X106/X107) |
| `apply_custom_successor` | 2517 | X144, a later filer element on the same printed line |

The pipeline:
- `certification/display_cert.py:1070` `restate_decisions`. This is the decision-12 test, read through `mapper/cell_rules.py` and called from `mapper/structural_direct.py:1420`.
- `mapper/company_tag_map.py:14`. Per (tag, period), the latest filing by filing date wins, over authoritative `core.fact` rows, in stage-3 tagmap-plan.
- `mapper/derived_quarters.py`. Q4 = FY − 9M from two cells chosen separately: the MKTX defect.
- `core.fact.is_authoritative`. A hard filter upstream of company_tag_map.
- `fsn_store/select.py:10`. "Winner = the print of the latest accepted filing". A failing column is blanked, never replaced by an older one. Quarters use the SAME_BASIS pair rule.

`fsn_store/select.py` is already the closest thing to M1, a column-level selector with the right refusal. M1 should be built from its rules, not from scratch.

**Line role.** `resolve_all.py:3730-3864` runs 58 passes in order. About 18 of them re-decide IS roles:
- complement_interest, other_income_split, ci_parent, cost_and_opex, expenses_by_nature;
- derive_gross_profit, label_beyond (twice), face_label_overrides, combined_interest_lines;
- net_ie_not_of_income, opex_costs_total_less_cor, opex_combined_total_less_cor;
- other_income_band, combined_band_and_dividends, cor_face_structure, opex_structure_guard;
- interest_incurred_hold, bridge_vintage.

These come on top of `rc.resolve` and `resolve_is.apply`. `company_tag_map` adds its own role through tag rows. `apply_bridge_vintage` re-runs `resolve_is.band` on another filing's column, so a second classifier judges the bridge tie. That is how X222-X224 broke X198 (EXR, DAR, HRL, PBF, EQT, ACM, THC) and forced X225.

## 3. The mechanisms

### M1: column selector, the single caller for vintage

`select_column(company, period_end, grain, statement) -> (accession, column, basis_id, reason)`.

**Choice.**
- Decision 12: the latest periodic filing that prints the period as a face column.
- The X164 amendment is applied as a column validity test: the latest column loses only when its sign error alone breaks its own printed totals.
- Otherwise a failing latest column is blanked, as in `select.py`. An older vintage never stands in.

**Atomic per statement column (D3, adopted).** Every IS, BS or CF cell of that statement-period is one of:
- read from the column;
- derived from the same column;
- shown combined with a badge.

This was filing-checked on 13 of 13 cells (`.runs/2026-12-25-mixed-vintage-verify.md`).

**Single caller.** Every place in §2 calls M1 and keeps no vintage logic of its own:
- the six resolve_all passes become readers of the chosen column;
- `cell_rules`, `structural_direct`, `company_tag_map` (latest by filing date per tag) and `derived_quarters` ask M1 for the accession;
- `select.py`'s rules become M1's core.

**Quarter path.** It follows the ruled order from `work/period/q4-same-vintage` (efda6e744):
1. the latest filing that prints both inputs;
2. else the original pair;
3. else the next-year comparatives, with the no-restatement guard;
4. else held blank (`mixed_vintage_inputs`).

**Deleted (20 rules):**
- X87, X92, X96, X140, X163;
- X198, X199, X210, X211;
- X215, X216, X217, X219;
- X09, X10, X13, X14, X15 for face data points;
- X77, X106.

**Kept as M1 inputs or guards (13 rules):**
- note-only data points: X11, X42, X64, X107;
- years before the first 10-K: X19, X20, X78, X120;
- input dedupe: X110, X44;
- X164, the column validity test;
- X97, the spin/recast badge: a revenue move above 10% is a basis change and keeps its badge;
- X115, the latest-print sign (DIS): a guard on the column's calc sign.

### Cross-statement entity guard (new, part of M1)

HPQ FY2014:
- The income statement now comes from the FY2016 10-K, HP Inc continuing operations. The Verifier filing-checked interest expense at 167, not 621 (`.runs/2026-12-25-mixed-vintage-verify.md`).
- The FY2014 balance sheet is printed only by filings from before the November 2015 separation (HP Co including HPE). I have not filing-checked this.

ROA, ROE and every other metric that joins two statements would mix two entities.

**Rule.** M1 gives each chosen column a `basis_id`: the filing cycle plus any recast or spin event it carries (from the X97 basis flag and discontinued-operations recasts). A metric reads its inputs only when they share a `basis_id`. Otherwise the metric cell is a visible reason, `entity_basis_mismatch`. It is never computed across entities.
- Detection method and population size are unmeasured (ASSUMED). Measure them in the day 0-1 harness step.
- Expected companies: separations such as HPQ, MSGK, RTX, DD, GE, J. Not counted.

### M2: statement frame

One frame per (filing, column, statement), built once:
1. Calc tree: rc `children`, X03/X149.
2. Presentation order.
3. Labels from ONE lexicon file. These are today's regexes in `resolve_is.py:17-33` and `resolve.py` (`COS_LABEL`, `EXCISE_LINE`, `NET_REVENUE_LB`).

Every face line gets one role from a closed set. The roles are solved against the printed identities. When the calc tree is missing or does not foot, the printed subtotals decide (X150, generalised). Every IS data point reads the frame. X198's tie becomes the frame's own identity, so there is no second classifier.

**Deleted (14 rules).** The frame makes the question disappear:
- X32 (statement role with no node);
- X82 (which cost child ties GP);
- X89, X90, X98, X117 (opex construction variants);
- X151 (opex structure guard);
- X162 (CoR by face structure);
- X225 (cross-classifier tie);
- X134 (other income = pretax − OI − interest);
- X79 (band fill guard);
- X203, X205, X206 (band signs and weights from the identity).

**Kept as lexicon or guard inside the frame.** The same knowledge in a new home. The first four bullets are 23 of the 26 relabels; M1's X97 and X115 and the ledger's X220 make up the other 3:
- B2 band rules: X59, X93, X101, X108, X146, X147, X169;
- B1 label rules: X80, X130, X148, X174, X204, X221, X222, X223;
- the C tie module: X03, X04, X28, X149, X150;
- filer scale guards: X62, X83, X128 (per-share and share-count scale, MCD);
- definition rules applied by the frame (never claimed as retired): X56, X57, X157, X209, X213, X218, X226, X227;
- sector frames: H, including X224.

**Counterexamples, required as goldens:**
- HUM investment income inside revenues: a top-line child by position, not the band. This is why X204/X218 needed HUM guards.
- REITs with no CoR, and OHI/DOC total expenses that include interest (X224; mind `reit-subtotals-show-only-printed-face-lines-ohi-doc-total-ex`, FILING-CHECKED).
- Hotel REITs: departmental costs but no GP line. Template ruling open (ASSUMED).
- Filer calc groups that omit face lines: CNA fx, TT financing twice, SUI/WTW/D temporary equity (X150). EVRG dash children (X149).
- Single-step statements with no OI line: 611 mixed years, of which banks and insurers 267, single-step 229, REIT 55.
- AMT TV Azteca net interest (X226, FILING-CHECKED).
- PNTG, ENSG, MUSA, GLPI, CEG, EXC, WES.
- LMT, FTNT, MO, PM.
- TKR.

### Share-basis ledger (group D)

`mapper/split_basis.py` on `work/data-engineer/split-rebase-serve` applies value and badge together at serve time. Today the badge comes from the resolver and the value from canonical_fact: 63 cells were badged without being multiplied (`.runs/2026-12-25-split-basis-x220.md`).
- **Deleted:** X142 (resolver rebase) and X114 (printed-scale storage).
- **Kept as guards:** X62, X83 and X128. They are listed under M2 above and counted once.

## 4. Freeze and the one pre-M1 enforcement

**D1 freeze (Dhairya, adopted).** No new rules in A, B1, B2 or D. The freeze also covers `company_tag_map` vintage and `derived_quarters`.

**Exception path.** A FILING-CHECKED wrong served cell gets:
- a fixture;
- the smallest guard;
- an id claimed on main first;
- a targeted resolver refresh of just those tickers.

**q4-same-vintage is the ONE approved pre-M1 enforcement** (`work/period/q4-same-vintage`, efda6e744).
- It adds no rule. It enforces one filing per value, in the ruled selector order of §3 M1, and it is shaped to become M1's quarter path.
- It goes through independent review with MKTX (FILING-CHECKED Q3 2016 10-Q R8) and the 72-company replay sample (`.runs/2026-12-25-q4-same-vintage-replay-sample.csv`).
- It first reaches served values through the restarted drain.
- Sizing: 15,225 mixed Q4 cells; about 6,200 served values move by more than 0.5%; about 2,300 become held blanks with a reason.

**Other branches:**
- `work/mixed-vintage`: does not merge. X219 has a Verifier FAIL at 3c6e7a334: 3 of 3 sampled revert cells OLD_CORRECT, 46 suspect, later fixes not re-verified. M1 deletes X215-X217/X219. Its cases are in `.runs/2026-12-26-mixed-vintage-fixtures.csv` (43 rows).
- `work/cor-no-gp-line`: does not merge. X225 exists only because of the two-classifier split. Its definitions (registry option 3, the X224 REIT template, the X226 ruling) carry into M2. Its cases are in `.runs/2026-12-26-cor-no-gp-fixtures.csv` (51 rows).
- `work/x-other-income-split` (X218, B2): a frozen group, so it ships only through the exception path, for its filing-checked wrong cells (13 changes at 6 companies).
- `work/data-engineer/split-rebase-serve`: this is the basis ledger mechanism, not a resolver patch. It ships after CI is green and its X221 is renumbered (id collision).

## 5. Proof gate and sequencing

**Gate: a re-diff of SERVED cells after the drain.** The 7 extracts are only a pre-check. Compare the SHOWN values in `analytics.cell_display_state` before and after the drain, cell by cell. The drain passes only if all of these hold:
- mixed-vintage served company-years and Q4 cells = 0, by construction;
- identity-broken years ≤ base;
- no change to a FILING-CHECKED correct value among the 94 goldens (43 + 51) plus the existing X198/X164 fixtures;
- a Verifier-drawn, filing-checked sample of changed served values, with at least one cell per deleted rule and per counterexample class, by an approver who is not the preparer;
- deleted rules are removed in the same version, with their RULEBOOK rows marked "retired by M1/M2, fixture <id>", and no parallel copy.

**Sequence:**
1. **Now.** The behind-rules drain at .114 restarts (Dhairya's lane). q4-same-vintage rides it after review.
2. **Days 0-1.**
   - Commit the re-diff harness. Today it is session scratch: `pop.py`/`pop2.py`, hand-built popdiff CSVs.
   - Served-cell before/after.
   - Measure how often the IS calc tree reaches revenue → OI → pretax. Unmeasured; it decides the size of the frame's printed-face fallback.
   - Size the cross-statement entity guard.
3. **Days 1-6.**
   - Build M1 (the single caller) and M2 together in shadow on saved extracts, offline. This needs no resolver slot until the end, which is how the X198/X215 passes were run.
   - Fixtures: the 94 goldens.
   - Pre-check: the 7-extract re-diff.
4. **Days 7-10.** M1 and M2 ship in ONE drain (about 4 days), then the served-cell re-diff and the Verifier sample.

Each re-diff's slot time is unmeasured. The day figures are estimates.

## 6. Interaction with the baseline audit

`.runs/2026-12-26-baseline-audit.md` was not present when v1 was written. Give each audited wrong or unproven cell class one group letter from §1.

Expected to be removed:
- **M1:** mixed bridge vintage, mixed Q2/Q3/Q4 inputs (2,037 / 1,628 / 15,225), decision-12 "shown is not the authoritative copy" DISAGREEs, and cross-entity ratios.
- **M2:** opex/CoR perimeter, other income vs interest, band sign, and GP − opex ≠ OI identity breaks (2,281 broken years in the reconstruction).
- **Ledger:** split badge without value, and up-and-down share series.

Not removed: text reads, filer XBRL errors, missing source data, sector template gaps, and display plumbing. If those dominate the audit, the audit re-ranks the work, not this document.

## 7. Group membership

- **A:** X09 X10 X11 X13 X14 X15 X19 X20 X42 X44 X64 X77 X78 X87 X92 X96 X97 X106 X107 X110 X115 X120 X140 X163 X164 X198 X199 X210 X211 X215 X216 X217 X219
- **B1:** X32 X56 X57 X80 X82 X89 X90 X98 X117 X123 X130 X148 X151 X162 X174 X204 X209 X221 X222 X223 X225 X227
- **B2:** X59 X79 X93 X94 X101 X108 X134 X146 X147 X157 X169 X203 X205 X206 X213 X218 X226
- **B3:** X41 X48 X49 X52 X66 X84 X86 X105 X116 X122 X127 X133 X153 X154 X155 X156 X172 X175 X185-X194 X200 X201 X207 X214
- **B4:** X50 X51 X60 X67 X72 X99 X100 X102 X103 X104 X112 X135 X136 X160 X161 X173 X202 X208 X212
- **C:** X03 X04 X28 X149 X150
- **D:** X37 X62 X69 X81 X83 X111 X114 X128 X138 X139 X142 X220
- **E:** X08 X16 X17 X18 X21 X22 X29 X36 X39 X40 X43 X47 X58 X61 X63 X68 X76 X113 X124 X125 X137 X141 X143 X191
- **F:** X65 X73 X88 X91 X109 X118 X119 X121 X126 X129 X132
- **G:** X01 X02 X05 X06 X07 X12 X23 X24 X25 X26 X27 X30 X31 X33 X34 X35 X38 X45 X46 X53 X71 X74 X75 X85 X144 X145
- **H:** X54 X55 X70 X95 X158 X224

**Notes on the counts:**
- X221 is counted once (cos_nature_inner).
- Unused ids: X131, X152, X159, X165-X168 (renamed), X170, X171, X176-X184, X195-X197.
- Retired 36 = M1 20 + M2 14 + ledger 2.
- Relabelled 26: B1 8 + B2 7 + C 5 + scale guards 3 (X62, X83, X128) + X97 + X115 + X220 (the ledger itself). M1 also keeps 11 note, pre-filing, dedupe and X164 rules as inputs.

**Untested scope:**
- No resolver run, no DB read and no SEC read.
- Not measured: the calc-reach share and the size of the entity guard.
- The HPQ FY2014 balance-sheet entity is DATA-INFERRED.
- Day figures are ASSUMED.

## Added 2026-12-26 (after the baseline audit): inputs for M1

- **Mixed-source period-ends: a scoped question for M1.** 14,653 of 52,694 company period-ends (28%) currently take their cells from more than one filing's column. Part of this is inherent: a condensed 10-Q comparative prints fewer lines than the 10-K. M1 must decide whether "one column" means one column per statement or one per line family, per period-end, before any one-column-per-period test is enforced. Source: the X87/decision-12 follow-up, branch work/de/x87-serve-yearend (dc646852b), `.runs/2026-12-26-x87-d12-followup.md`, DATA-INFERRED.
- **The selector's year-end rule (Dhairya ruling, 2026-12-26).** Decision 12 governs, and X87 is subordinate to it: the latest print wins, a 10-Q comparative or 10-K/A included. An amendment takes its original filing's place in the order. A later print that differs only within rounding does not replace a more precise earlier print (half a unit at the later fact's decimals; a footed sum of rounded lines gets 0.5 × (calc children + 1), capped at 1.5 units). A restatement or reclassification label always wins. M1 absorbs these as the selector's rules; they are being built first in common/authority.py.
- **Baseline audit (2026-12-26).** The checker's false-pass rate was 0 of 600 MATCH cells (one-sided 95% upper 0.50%). The projected rate after split-rebase and q4-same-vintage is 0.49% (EPS/DPS badge-matched) or 1.28% (EPS/DPS known-wrong). M1+M2 is not a launch gate; it stays the structural work after launch. Source: `.runs/2026-12-26-baseline-audit.md`.
