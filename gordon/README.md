# Gordon — research engine v1 (29 December 2026)

This is an isolated research path alongside the existing Trading Suite (not a replacement for its operational engine). No API calls to an LLM, broker connectivity, orders, capital access or actual account information. GitHub Actions performs EOD research on validated Milan-listed ETFs. It runs after the upstream download; if evidence is stale or incomplete, no real-time inference is made. The workflow publishes only generic research aggregates and a hypothetical shadow ledger. Full per-experiment CSVs remain Actions artifacts.

## Evidence contract
- Source: `antoniosanso/etf-datalake`, read-only; quality report, index, row count, ticker, dates, numeric checks and SHA-256 per input.
- Require the latest common reference session from the universe; exclude individual laggards and short histories with reasons. The calendar-day freshness check is conservative, not an exchange-calendar guarantee.
- Historical source has **unadjusted prices** (no dividends, split validation or total-return series verified). High/low repairs are explicitly tracked and unused by these rules. Cross-provider validation and adjusted total-return data are required before promotion.
- Seven predeclared deterministic rules, fixed retrospective 2022–23, 2024–25 and 2026 windows, same-instrument buy-and-hold, EUR 10k hypothetical independent sleeves, baseline/stress execution costs, no leverage. Technical signals at close, fills at next observed open; forced liquidation at backtest window close for comparability. No tax/cash yield; no fixed stop/target, not executable risk-sized trading.
- Current constituent universe induces survivorship bias. Historical windows are not true prospective evidence, and no selected rule is approved for real execution.
- Initial local pilot: nine real ETFs from the 28 December 2026 snapshot; 322 retrospective scenarios (seven rule variants, two cost assumptions, eligible windows). See `pilot_2026-12-29.json`. This pilot does not represent a validated multi-asset portfolio.
- Paper/shadow v1 observes a frozen MA 50/200 rule on SWDA.MI, AGGH.MI and SEME.MI, each with a separate fictitious EUR 10k sleeve. Earliest fill on or after 30 December 2026, following an earlier persisted signal. No backfill if a run was missed; same-session reruns are idempotent. No real orders; source revisions cannot rewrite prior simulated fills. A missed session blocks the sleeve for review.

## Gordon handoff
Read `gordon/latest_summary.json`, `gordon/latest_audit.json` and the successful workflow run (check timestamp/session and provenance). If no current output exists read the dated pilot only as preliminary evidence. Do not treat old output as current; compare input session and results with prior report. Report material changes and explicitly acknowledge if there is no new data.
Gordon proposes structured candidate rules for `gordon/gordon_requests.json` using only the bounded schema implemented by `validate_rules`; no automatic code changes or publication outside approved permissions. New rules must be registered before prospective testing; do not overwrite the frozen paper rule. The config is the inbound interface, summary is the outbound interface. The first version uses an approval-controlled feedback loop, not an autonomous external-write grant.

## Next gates
1. Inspect magnitude and raw source of OHLC repairs; reconcile against a second source; acquire adjusted, dividend/corporate-action and currency data with appropriate access rights.
2. Expand beyond ETFs to diverse equity/bond/FX/futures research only after instrument-specific calendars, fees, currency conversion and investability checks. No assumption all instruments can be traded through Fineco.
3. Validate frozen holdouts, rolling windows, multiple-testing corrections, cross-sectional portfolio construction, realistic allocation and costs and a true prospective shadow ledger. Do not trade until independent validation and explicit authorization.
