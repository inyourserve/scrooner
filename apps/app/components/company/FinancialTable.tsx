"use client";

import { useState } from "react";
import { EmptyState } from "@/components/scrooner/EmptyState";
import type { Statement, StatementCell } from "@/lib/company/db";
import { fmtDate } from "@/lib/company/format";

// Scaling/precision here must match lib/company/format.ts's fmtNum() --
// same page, same kind of number, and they used to disagree (2 decimals
// for "T" but only 1 for "B"/"M" here, while fmtNum uses 2 throughout,
// producing visibly different precision between this table and the
// Investor Snapshot panel above it). Kept as a separate function rather
// than switching to fmtNum directly because financial statements need the
// parens-for-negative convention fmtNum doesn't have.
function amount(value: string | null) {
  if (value === null) return "—";
  const number = Number(value);
  if (!Number.isFinite(number)) return "—";
  const absolute = Math.abs(number);
  const scaled = absolute >= 1e12 ? `${(absolute / 1e12).toFixed(2)}T` : absolute >= 1e9 ? `${(absolute / 1e9).toFixed(2)}B` : absolute >= 1e6 ? `${(absolute / 1e6).toFixed(2)}M` : absolute.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  return number < 0 ? `(${scaled})` : scaled;
}

// Historical note (removed 2026-09-08): this table used to split into an
// "Investor view" (regex-filtered) vs. "All lines" toggle. Found live,
// via a direct user report ("why not showing PAT, EBITDA etc in table?"),
// that the regex was silently hiding 6 of the statement's 25 real lines
// by default -- Operating Expenses, Interest Expense, Income Before Tax,
// Income Tax Expense, Property/Plant & Equipment, Share Buybacks -- none
// of them optional for a serious equity researcher (you can't verify
// Operating Income = Gross Profit - Operating Expenses, or Net Income =
// Income Before Tax - Income Tax Expense, if the intermediate lines are
// hidden -- directly undermines this project's own traceability
// principle, doc 05). And "All lines" never actually showed anything
// beyond that SAME small, already-curated set (analytics.statement_line
// only ever has 6-11 rows per statement, curated upstream by Mapper/doc
// 17) -- both toggle states read the identical `statement.lines` array,
// so the split was pure UI friction hiding real signal for zero benefit.
// Removed: the full statement (already a deliberately small, curated
// walk-down, not a raw XBRL tag dump) always renders in full.
const BADGE_LABELS: Record<string, string> = { restated: "Restated", combined: "Combined line", derived: "Calculated", perimeter: "Definition differs" };

// The stored step name keeps the formula (provenance); the reader is told what it means for the figure.
const BADGE_TEXT: Record<string, string> = { "derived:pretax−OI+IE−II (interest income split per note)": "perimeter:excludes interest income" };

// A cell's badge: as_printed is the default and shows no marker; every other badge shows a
// small marker with its text (badge vocabulary: cell_display_state_badge_kind_check).
function badgeOf(badge: string | null): { short: string; title: string } | null {
  if (!badge || badge === "as_printed" || badge.startsWith("as_printed:")) return null;
  const [kind, ...rest] = (BADGE_TEXT[badge] ?? badge).split(":");
  const label = BADGE_LABELS[kind] ?? kind;
  const detail = rest.join(":").trim();
  return { short: label.charAt(0), title: detail ? `${label}: ${detail}` : label };
}

export function StatementCellView({ value, cell }: { value: string | null; cell?: StatementCell }) {
  if (!cell) return <>{amount(value)}</>;
  if (cell.display === "SHOWN_VALUE") {
    const badge = badgeOf(cell.badge);
    return <>{amount(value)}{badge && <sup className="cell-badge" title={badge.title} aria-label={badge.title}>{badge.short}</sup>}</>;
  }
  if (cell.display === "OPEN" || cell.display === "UNVERIFIED") {
    const reason = cell.reason?.trim() || "Not yet verified against the filing";
    return <span className="cell-unverified" title={reason} aria-label={`Not yet verified: ${reason}`}>Not verified</span>;
  }
  return <span className="cell-hidden" aria-label="Not reported for this period" />;
}

export function FinancialTable({ title, companyName, statement, periods = 10 }: { title: string; companyName: string; statement: Statement; periods?: number }) {
  const [periodCount, setPeriodCount] = useState(periods);
  const start = Math.max(0, statement.periods.length - periodCount);
  const visiblePeriods = statement.periods.slice(start);
  const visibleLines = statement.lines;
  if (!visiblePeriods.length || !statement.lines.length) return <EmptyState description={statement.unverified_reason ?? `No comparable ${title.toLowerCase()} periods are available.`} />;
  // Each line's distinct reasons for its not-verified cells in view, listed under the table so
  // the reason is visible without hover (touch screens); the list shows the reason's lead
  // clause (before " | "), the cell's title keeps the full evidence text.
  const unverifiedReasons = statement.lines.flatMap((line) => {
    const reasons = [...new Set((line.cells ?? []).slice(start).filter((cell) => cell.display === "OPEN" || cell.display === "UNVERIFIED").map((cell) => cell.reason?.split(" | ")[0].trim() || "Not yet verified against the filing"))];
    return reasons.length ? [{ label: line.label, reasons }] : [];
  });
  const hasUnverified = unverifiedReasons.length > 0;
  return <div className="financial-statement"><div className="financial-statement__controls"><span className="financial-statement__control-label">History</span><div className="segmented-control" role="group" aria-label={`${title} history`}>{[periods, Math.min(statement.periods.length, periods + 5)].filter((value, index, list) => list.indexOf(value) === index).map((value) => <button type="button" aria-pressed={periodCount === value} onClick={() => setPeriodCount(value)} key={value}>{value} periods</button>)}{statement.periods.length > periods + 5 && <button type="button" aria-pressed={periodCount === statement.periods.length} onClick={() => setPeriodCount(statement.periods.length)}>Max</button>}</div><p className="table-reading-cue">Oldest <span aria-hidden="true">→</span> latest</p></div><div className="statement-scroll ds-data-table-shell" tabIndex={0} role="region" aria-label={`${title}; previous periods lead to latest`}><table className="financial-table ds-data-table" data-presentation="financial"><caption className="sr-only">{title} for {companyName}, previous periods to latest.</caption><thead><tr><th scope="col" data-sticky="true">Metric</th>{visiblePeriods.map((period, index) => <th scope="col" data-numeric="true" className={index === visiblePeriods.length - 1 ? "hl" : undefined} key={`${period.fiscal_period}-${period.period_end}`}><span>{period.fiscal_period} {period.fiscal_year}</span><small>{index === visiblePeriods.length - 1 ? "Latest · " : ""}{fmtDate(period.period_end)}</small></th>)}</tr></thead><tbody>{visibleLines.map((line) => <tr key={line.label}><th scope="row" data-sticky="true">{line.label}</th>{line.values.slice(start).map((entry, index) => <td data-numeric="true" className={index === visiblePeriods.length - 1 ? "hl" : undefined} key={index}><StatementCellView value={entry} cell={line.cells?.[start + index]} /></td>)}</tr>)}</tbody></table></div>{hasUnverified && <div className="statement-verify-note"><p>“Not verified” marks a figure we have not yet proven against the SEC filing. Only verified figures are shown as numbers.</p><ul>{unverifiedReasons.map((item) => <li key={item.label}><strong>{item.label}:</strong> {item.reasons.join("; ")}</li>)}</ul></div>}</div>;
}
