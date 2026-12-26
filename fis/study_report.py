"""Standalone HTML companion to the study CSVs."""

from collections import Counter
from html import escape
from math import ceil

from .segments import MIN_ISSUERS, PLANS, ROLES, ordered


def points(value):
    return "—" if value is None else f"{value * 100:+.2f}"


def comparison(rows):
    peak = max((abs(row.issuer_mean_excess) for row in rows if row.paired), default=0)
    limit = max(1, ceil(peak * 100))
    cells = []
    for row in rows:
        if row.delay == 0:
            cells.append(f'<tr><th>{row.hold} sessions</th><td>{row.paired} / {row.issuers}</td>')
        value = row.issuer_mean_excess
        if value is None:
            cells.append('<td>—</td>')
        else:
            length = float(value * 100 / limit) * 49
            fill = "#69d9c1" if length >= 0 else "#ffaf64"
            cells.append(f"""<td><b>{points(value)}</b>
            <svg viewBox="0 0 100 8" aria-hidden="true">
            <path d="M0 4 H100" stroke="#29333c" stroke-width="1"/>
            <rect x="{50+min(0,length):.3f}" y="2" width="{abs(length):.3f}" height="4" fill="{fill}"/>
            <path d="M50 0 V8" stroke="#becbd6" stroke-width=".65"/></svg></td>""")
        if row.delay == 5:
            cells.append('</tr>')
    return "".join(cells), limit


SPLIT_HOLDS = (5, 20, 60)


def split_section(splits, segments, coverage):
    """Tables of issuer-weighted excess return by insider role and by Rule 10b5-1 plan, first-close entry."""
    if not splits:
        return ""
    accessions = [row["accession"] for row in coverage if row["status"] == "candidate"]
    roles = Counter(segments[key].role if key in segments else ROLES[-1] for key in accessions)
    plans = Counter(segments[key].plan if key in segments else PLANS[-1] for key in accessions)
    mix = lambda counter, names: ", ".join(f"{escape(name)} {counter[name]}" for name in names)
    tables = []
    for dimension in ("Insider role", "Rule 10b5-1 plan"):
        header = "".join(f"<th>{hold} sessions</th>" for hold in SPLIT_HOLDS)
        body = []
        for group in ordered(splits, dimension):
            cells = []
            for hold in SPLIT_HOLDS:
                row = next((r for r in splits if r.dimension == dimension and r.group == group
                            and r.hold == hold and r.delay == 0), None)
                if row is None or row.issuer_mean_excess is None:
                    cells.append("<td>—</td>")
                    continue
                error = f" ± {row.issuer_se * 100:.2f}" if row.issuer_se is not None else ""
                mark = "" if row.readable else " †"
                cells.append(f'<td class="{"" if row.readable else "thin"}"><b>{points(row.issuer_mean_excess)}</b>{error}'
                             f"<small>{row.filings} filings · {row.issuers} issuers{mark}</small></td>")
            body.append(f"<tr><th>{escape(group)}</th>{''.join(cells)}</tr>")
        tables.append(f"<h3>{dimension}</h3><section><table class=\"split\"><thead><tr><th>Group</th>{header}</tr></thead>"
                      f"<tbody>{''.join(body)}</tbody></table></section>")
    return f"""<h2>Split by insider role and Rule 10b5-1 plan</h2>
<p>Average excess return versus SPY in percentage points, with one standard error across issuers, entering at the first
close after the daily index date. The filings are the same ones as above and every filing sits in one group per table.
A filing with several reporting owners takes the highest role among them.</p>
{''.join(tables)}
<small>† Fewer than {MIN_ISSUERS} issuers, too few to read. The filing mix is: {mix(roles, ROLES)}. Rule 10b5-1: {mix(plans, PLANS)}.
Each table and horizon is a separate comparison, so some differences will look meaningful by chance. Treat any pattern as a
question for another quarter, not a finding. The full set, including the role and plan combinations and the other entry delays,
is in the split CSV.</small>"""


def report(eligible, coverage, summaries, last, splits=None, segments=None):
    chart, limit = comparison(summaries)
    counts = Counter(row["status"] for row in coverage)
    issuers = len({row["issuer_cik"] for row in coverage})
    scored = [row for row in summaries if row.paired]
    below = sum(row.issuer_mean_excess < 0 for row in scored)
    checks = "".join(
        f"<tr><th>{row.hold}</th><td>{row.paired}</td><td>{row.distinct_entries}</td>"
        f"<td>{row.beat_spy:.1%}</td><td>{row.distinct_beat_spy:.1%}</td>"
        f"<td>{points(row.distinct_mean_excess)}</td></tr>"
        for row in scored if row.delay == 0
    )
    details = []
    for row in summaries:
        beat = f"{row.beat_spy:.1%}" if row.paired else "—"
        details.append(f"""<tr><th>{row.hold}</th><td>+{row.delay}</td><td>{row.available}</td>
        <td>{row.paired}</td><td>{points(row.mean_stock)}</td><td>{points(row.mean_spy)}</td>
        <td>{points(row.mean_excess)}</td><td>{points(row.median_excess)}</td><td>{beat}</td></tr>""")
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>FIS · Form 4 timing study</title>
<style>
*{{box-sizing:border-box}}body{{background:#0b1015;color:#e9eef3;margin:0;font:16px/1.5 'Segoe UI',sans-serif}}
main{{max-width:1080px;margin:auto;padding:32px 4%}}header,nav{{display:flex;flex-wrap:wrap;gap:20px}}
header{{justify-content:space-between;border-bottom:1px solid #36424b;padding-bottom:16px}}
header,b,a{{color:#ffbf73}}header,table,nav{{font:14px/1.45 Consolas,monospace}}
h1{{font-size:clamp(25px,4vw,38px);margin:25px 0 6px;line-height:1.2}}h2{{font-size:20px;margin:28px 0 8px}}
p,li{{color:#c2cdd6;max-width:90ch}}section{{overflow:auto;border:1px solid #303b45;background:#111920}}
table{{border-collapse:collapse;width:100%;white-space:nowrap;text-align:right}}
td,th{{padding:9px;border-bottom:1px solid #27323c}}th:first-child{{text-align:left}}
thead th{{color:#abbcc9;font-weight:normal;background:#19242e}}tbody tr:hover{{background:#1a2630}}
.chart td:nth-child(n+3){{width:21%;text-align:center}}.chart th:nth-child(n+3){{text-align:center}}
.split td{{text-align:center}}.split .thin{{opacity:.55}}h3{{font-size:16px;margin:20px 0 6px}}
svg{{display:block;width:100%;min-width:92px;max-height:16px}}.chart b{{color:#fff;font-size:16px}}
small{{display:block;color:#a0b3c1;margin-top:8px}}nav{{margin-top:24px}}li{{margin:7px 0}}
@media print{{body{{print-color-adjust:exact}}main{{padding:0}}table{{font-size:11px}}td,th{{padding:5px}}}}
</style></head><body><main>
<header><strong>FIS &nbsp; / &nbsp; Q3 2026</strong><span>SEC DAILY INDEX PROXY &nbsp; · &nbsp; PRICES THROUGH {last}</span></header>
<h1>Do reported purchases beat SPY?</h1>
<p><b>The equal-issuer average trailed SPY in {below} of {len(scored)} completed scenarios.</b>
This is a single-quarter timing study using a sample of {issuers} issuers.</p>
<p>Each row compares the same filings at three entry times. The first entry uses the first SPY close after
the SEC daily index’s UTC modification date. The other two wait one or five more trading sessions.
The filing’s exact publication time remains unknown.</p>
<h2>Average excess return by issuer</h2>
<section><table class="chart"><thead><tr><th>Hold</th><th>Filings / issuers</th><th>First close</th>
<th>+1 session</th><th>+5 sessions</th></tr></thead><tbody>{chart}</tbody></table></section>
<small>Percentage points versus SPY. Each bar runs from zero on a shared scale of −{limit} to +{limit}.
Each issuer has equal weight. Longer holds can only include filings with a completed exit.</small>
<h2>Results by filing</h2>
<section><table><thead><tr><th>Hold</th><th>Delay</th><th>Available</th><th>Paired</th><th>Stock %</th>
<th>SPY %</th><th>Excess pp</th><th>Median pp</th><th>Beat SPY</th></tr></thead>
<tbody>{''.join(details)}</tbody></table></section>
<small>Available counts complete windows before pairing. Statistics use paired filings only. Stock and SPY are mean returns.
Median is the median excess return. Beat SPY counts strictly positive excess returns.</small>
<h2>How much do repeated filings matter?</h2>
<section><table><thead><tr><th>Hold</th><th>Filings</th><th>Entries</th><th>Wins / filing</th>
<th>Wins / entry</th><th>Excess pp / entry</th></tr></thead><tbody>{checks}</tbody></table></section>
<small>First eligible close only. Each issuer and entry date counts once in the entry columns.
This removes duplicate trades caused by multiple filings on the same signal date.</small>
{split_section(splits, segments or {}, coverage)}
<h2>Coverage and limitations</h2><ul>
<li>The screen found {len(eligible):,} filings across {len({v[0] for v in eligible.values()}):,} issuers.
A fixed sample of {issuers} issuers supplied {len(coverage)} filings. Of these, {counts['security review']} require security review,
{counts['no prices']} lack prices and {counts['no index match']} lack an index match. {counts['candidate']} remain before checking dates.</li>
<li>The screen requires every qualifying purchase row in a filing to be labelled Common Stock. It includes funds
and potentially private purchases. The December SEC ticker list introduces selection and survivorship bias.
Currency and issuer checks cannot guarantee identical securities.</li>
<li>These are overlapping gross event returns. Repeat purchases can cluster on the same day.
The comparison excludes costs and portfolio constraints and cannot establish predictive value.</li>
<li>Sources include the <a href="https://www.sec.gov/data-research/sec-markets-data/insider-transactions-data-sets">SEC quarterly archive</a>,
<a href="https://www.sec.gov/Archives/edgar/daily-index/2026/QTR3/">daily indexes</a>,
<a href="https://www.sec.gov/files/company_tickers_exchange.json">SEC directory</a> and
Yahoo Finance adjusted closes. Historical prices can be revised.</li></ul>
<nav><a href="summary.csv">Summary CSV</a><a href="windows.csv">Event windows CSV</a>
<a href="coverage.csv">Coverage CSV</a>{'<a href="split.csv">Split CSV</a>' if splits else ''}</nav></main></body></html>"""
