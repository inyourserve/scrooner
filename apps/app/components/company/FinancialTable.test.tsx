import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import type { Statement } from "@/lib/company/db";
import { FinancialTable } from "./FinancialTable";

afterEach(cleanup);

const periods = [
  { fiscal_year: 2024, fiscal_period: "FY", period_end: "2024-12-31" },
  { fiscal_year: 2025, fiscal_period: "FY", period_end: "2025-12-31" },
];

describe("FinancialTable display state (launch rule: only verified values)", () => {
  it("shows a SHOWN_VALUE number with its badge and an OPEN cell as not verified with its reason, never a number", () => {
    const statement: Statement = {
      periods,
      lines: [
        {
          label: "Revenue",
          values: ["1000000000", "2000000000"],
          cells: [
            { display: "SHOWN_VALUE", badge: "as_printed", reason: null },
            { display: "SHOWN_VALUE", badge: "derived:revenue-cost_of_revenue", reason: null },
          ],
        },
        {
          label: "Operating Expenses",
          // a stray value on an OPEN cell must still never render
          values: ["123000000", null],
          cells: [
            { display: "OPEN", badge: null, reason: "combined line: only expense total printed" },
            { display: "UNVERIFIED", badge: null, reason: null },
          ],
        },
      ],
    };
    render(<FinancialTable title="Income statement" companyName="Test Co" statement={statement} periods={10} />);

    expect(screen.getByText("1.00B")).toBeTruthy();
    expect(screen.getByLabelText("Calculated: revenue-cost_of_revenue")).toBeTruthy();
    expect(screen.queryByText("123.00M")).toBeNull();
    expect(screen.getAllByText("Not verified")).toHaveLength(2);
    expect(screen.getByTitle("combined line: only expense total printed")).toBeTruthy();
    expect(screen.getByText(/not yet proven against the SEC filing/)).toBeTruthy();
    // the reason is visible under the table, not only on hover
    expect(screen.getByText(/combined line: only expense total printed; Not yet verified against the filing/)).toBeTruthy();
  });

  it("words the interest-split badge as what it excludes, not as its formula", () => {
    const statement: Statement = {
      periods: periods.slice(0, 1),
      lines: [{ label: "Other Income", values: ["-87000000"], cells: [{ display: "SHOWN_VALUE", badge: "derived:pretax−OI+IE−II (interest income split per note)", reason: null }] }],
    };
    render(<FinancialTable title="Income statement" companyName="Test Co" statement={statement} periods={10} />);
    expect(screen.getByLabelText("Definition differs: excludes interest income")).toBeTruthy();
    expect(screen.queryByTitle(/pretax/)).toBeNull();
  });

  it("shows the statement-level reason when no period is verified (quarterly)", () => {
    render(<FinancialTable title="Quarterly results" companyName="Test Co" statement={{ periods: [], lines: [], unverified_reason: "Quarterly figures are not yet verified against the filings." }} periods={8} />);
    expect(screen.getByText("Quarterly figures are not yet verified against the filings.")).toBeTruthy();
  });
});
