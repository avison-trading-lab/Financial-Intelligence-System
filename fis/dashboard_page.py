"""Render the localhost FIS dashboard."""

from dataclasses import replace
from html import escape
from urllib.parse import urlencode, urlsplit

from .charts import LAG_LABELS
from .research import INTERVALS, STATUSES
from .review import PLAN_LABELS, holdings_note


def safe(value):
    return escape(str(value), quote=True) if value is not None else ""


def dashboard_url(filters, page):
    return "/?" + urlencode({
        "ticker": filters.ticker, "status": filters.status, "min": filters.minimum_value, "page": page,
    })


def options(values, selected):
    return "".join(
        f'<option value="{safe(key)}"{" selected" if key == selected else ""}>{safe(label)}</option>'
        for key, label in values.items()
    )


def timestamp(value):
    return f"{safe(value[:16].replace('T', ' '))} UTC" if value else "—"


def filing_link(url):
    parsed = urlsplit(url)
    if parsed.scheme == "https" and parsed.netloc == "www.sec.gov" and parsed.path.startswith("/Archives/edgar/data/"):
        return f'<a href="{safe(url)}" target="_blank" rel="noopener noreferrer">SEC filing ↗</a>'
    return "Source unavailable"


def candidate_row(row, value, token, action):
    ticker = safe(row['ticker']) or "—"
    timing = "First seen" if row['first_seen_at'] else "Imported"
    notes = f'<small>Footnotes {safe(row["footnote_ids"])}</small>' if row['footnote_ids'] else ""
    publication = f'<small>Published {timestamp(row["published_at"])}</small>' if row['published_at'] else ""
    amount = f'{value:,.2f}' if value is not None else '—'
    position = holdings_note(row['shares'], row['shares_owned_following'], row['direct_or_indirect'], row['nature_of_ownership'])
    holdings = f'<small>{safe(position)}</small>' if position else ""
    plan = f'<small>Rule 10b5-1 plan: {PLAN_LABELS[row["aff_10b5_1"]]}</small>' if row['aff_10b5_1'] is not None else ""
    shares = safe(row['shares']) or '—'
    price = safe(row['price_per_share']) or '—'
    return f"""<tr>
      <td><strong>{ticker}</strong><small>{safe(row['issuer_name'])}</small></td>
      <td data-label="Reporting owners">{safe(row['owners']) or '—'}<small>{safe(row['security_title'])}</small></td>
      <td class="numeric" data-label="Reported value"><strong>{amount}</strong><small>{shares} shares × {price}</small>{holdings}</td>
      <td data-label="Transaction date">{safe(row['transaction_date']) or '—'}<small>{timing} {timestamp(row['first_seen_at'] or row['ingested_at'])}</small>{publication}</td>
      <td data-label="Filing">{filing_link(row['source_url'])}<small>Form {safe(row['form_type'])}</small>{plan}{notes}</td>
      <td><form class="row-review" method="post" action="{action}">
        <input type="hidden" name="token" value="{token}">
        <input type="hidden" name="accession" value="{safe(row['accession'])}">
        <input type="hidden" name="row" value="{row['row_number']}">
        <select name="review" aria-label="Review status for {ticker}">{options(STATUSES, row['review_status'])}</select>
        <button type="submit" class="secondary">Save</button>
      </form></td>
    </tr>"""


def history_rows(history):
    labels = {"running": "Running", "complete": "Complete", "partial": "With failures", "failed": "Failed"}
    items = []
    for row in history:
        if row['status'] == 'running':
            details = "Collection started"
        elif row['status'] == 'failed':
            details = safe(row['error'])
        else:
            details = f"{row['observed']} observed · {row['imported']} imported · {row['failures']} failed"
        items.append(f"""<li><div><strong>{labels[row['status']]}</strong><small>{details}</small></div>
                         <time>{timestamp(row['started_at'])}</time></li>""")
    return f"<ul class=history>{''.join(items)}</ul>" if items else '<p class="muted">Collection runs will appear here.</p>'


def activity_chart(activity):
    if not activity:
        return '<p class="chart-empty">No reported transaction dates in these results.</p>'
    maximum = max(count for _, count in activity)
    columns = "".join(
        f'<li><span>{count if count else ""}</span><div class="vertical-meter">'
        f'<meter min="0" max="{maximum}" value="{count}" aria-label="{day.isoformat()} purchase rows" '
        f'aria-valuetext="{count}" title="{day.isoformat()} · {count} purchase rows"></meter></div></li>'
        for day, count in activity
    )
    start, end = activity[0][0], activity[-1][0]
    return (
        f'<ol class="activity-bars">{columns}</ol><div class="chart-axis">'
        f'<time datetime="{start}">{start:%b %d}</time><time datetime="{end}">{end:%b %d}</time></div>'
    )


def horizontal_bars(entries, maximum):
    return '<ul class="horizontal-bars">' + "".join(
        f'<li>{label}<meter min="0" max="{maximum}" value="{count}" '
        f'aria-label="{safe(description)}" aria-valuetext="{count}"></meter><span>{count}</span></li>'
        for label, description, count in entries
    ) + '</ul>'


def issuer_chart(issuers, filters):
    if not issuers:
        return '<p class="chart-empty">No matching issuers.</p>'
    entries = []
    for ticker, issuer, count in issuers:
        label = f'<span title="{safe(issuer)}">{safe(ticker or issuer)}</span>'
        if ticker:
            url = safe(dashboard_url(replace(filters, ticker=ticker), 1))
            label = f'<a title="{safe(issuer)}" href="{url}#purchase-charts">{safe(ticker)}</a>'
        entries.append((label, f"{ticker or issuer} distinct filings", count))
    return horizontal_bars(entries, max(count for _, _, count in issuers))


def lag_chart(counts):
    if not any(counts):
        return '<p class="chart-empty">No matching rows have a transaction date and valid FIS observation.</p>'
    entries = [(f"<span>{label}</span>", f"{label}: purchase rows", count) for label, count in zip(LAG_LABELS, counts, strict=True)]
    return horizontal_bars(entries, max(counts))


def render_charts(charts, filters):
    return f"""<section id="purchase-charts" class="charts" aria-labelledby="charts-title">
      <div class="charts-heading"><h2 id="charts-title">Purchase charts</h2><span>All rows matching your shortlist filters</span></div>
      <div class="chart-grid">
        <figure class="panel chart activity-chart">
          <figcaption><h3>Purchase activity</h3><p>Daily purchase rows in the 14 days ending on the latest trade date.</p></figcaption>
          {activity_chart(charts.activity)}
        </figure>
        <figure class="panel chart">
          <figcaption><h3>Filings by issuer</h3><p>Top five issuers by distinct filings. Select a ticker to filter.</p></figcaption>
          {issuer_chart(charts.issuers, filters)}
        </figure>
        <figure class="panel chart lag-chart">
          <figcaption><h3>Trade to first seen</h3><p>Calendar days from the reported trade to FIS observation.</p></figcaption>
          {lag_chart(charts.lag_counts)}
        </figure>
      </div>
    </section>"""


def render_dashboard(data, filters, token, contact_ready, busy, interval, message):
    counts, history, rows, total, page, last_page, charts = data
    query = safe(dashboard_url(filters, page))
    query_suffix = query[1:]
    status = options({**STATUSES, 'all': 'All statuses'}, filters.status)
    notice = f'<p class="notice" role="status">{safe(message)}</p>' if message else ''
    action = "/review" + query_suffix
    body = "".join(candidate_row(row, value, token, action) for row, value in rows)
    if not body:
        body = '<tr><td colspan="6" class="empty">No purchase candidates match these filters.</td></tr>'
    paging = ""
    if page > 1:
        paging += f'<a href="{safe(dashboard_url(filters, page - 1))}">Previous</a>'
    if page < last_page:
        paging += f'<a href="{safe(dashboard_url(filters, page + 1))}">Next</a>'
    collect_disabled = ' disabled' if busy or not contact_ready else ''
    collect_label = 'Collecting…' if busy else 'Collect filings'
    contact_status = 'SEC contact configured' if contact_ready else 'Set a contact email to collect filings.'
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
  <title>FIS | Form 4 desk</title><link rel="stylesheet" href="/dashboard.css">
</head>
<body>
<header class="top"><div class="shell top-inner"><strong>FIS</strong><a class="journal-link" href="/terminal">Intelligence terminal</a><span class="top-tag">SEC EDGAR · Local research</span><a class="journal-link" href="/journal" target="_blank" rel="noopener">Trading journal ↗</a></div></header>
<main class="shell">
  <section class="intro"><div><h1>Form 4 desk</h1><p>Review reported insider purchases and trace each candidate back to its SEC filing.</p></div>
    <form class="collect" method="post" action="/collect{query_suffix}">
      <input type="hidden" name="token" value="{token}">
      <label><span>Batch size</span><select name="limit">{options({'all': 'All queued', **{str(n): str(n) for n in range(1, 11)}}, 'all')}</select></label>
      <button type="submit"{collect_disabled}>{collect_label}</button>
    </form>
  </section>
  {notice}
  <dl class="stats">
    <div><dt>Imported filings</dt><dd>{counts['imported']:,}</dd></div>
    <div><dt>Queued imports</dt><dd>{counts['queued']:,}</dd></div>
    <div><dt>Purchase rows for review</dt><dd>{counts['pending']:,}</dd></div>
  </dl>
  <section class="panel" aria-labelledby="shortlist-title">
    <div class="panel-head"><div><h2 id="shortlist-title">Purchase shortlist</h2><p>Form 4 code P covers open-market and private purchases. Check the filing and footnotes during review.</p></div><div class="shortlist-links"><strong class="result-count">{total:,} results</strong><a href="#purchase-charts">View charts</a></div></div>
    <form class="filters" method="get" action="/">
      <label><span>Ticker</span><input type="text" maxlength="32" name="ticker" placeholder="Any ticker" value="{safe(filters.ticker)}"></label>
      <label><span>Review status</span><select name="status">{status}</select></label>
      <label><span>Minimum reported value</span><input type="text" maxlength="32" inputmode="decimal" name="min" placeholder="Any value" value="{safe(filters.minimum_value)}"></label>
      <button type="submit" class="secondary">Apply filters</button><a class="reset" href="/">Reset</a>
    </form>
    <div class="table-wrap" tabindex="0" role="region" aria-label="Purchase shortlist">
      <table><thead><tr><th>Issuer</th><th>Reporting owners</th><th>Reported value</th><th>Transaction date</th><th>Filing</th><th>Review</th></tr></thead><tbody>{body}</tbody></table>
    </div>
    <div class="table-foot"><span>Reported value is shares × price per share.</span><nav aria-label="Shortlist pages"><span>Page {page} of {last_page}</span>{paging}</nav></div>
  </section>
  {render_charts(charts, filters)}
  <div class="operations">
    <section class="panel" aria-labelledby="history-title">
      <div class="panel-head"><h2 id="history-title">Collection history</h2><a href="{query}">Refresh</a></div>
      {history_rows(history)}
    </section>
    <section class="panel contact" id="settings" aria-labelledby="contact-title">
      <h2 id="contact-title">Collection settings</h2><p>{contact_status}</p>
      <details><summary>{'Update contact' if contact_ready else 'Set contact email'}</summary>
        <form method="post" action="/contact{query_suffix}">
          <input type="hidden" name="token" value="{token}">
          <label><span>Contact email</span><input type="email" name="email" required maxlength="254" autocomplete="email"></label>
          <button type="submit" class="secondary">Save contact</button>
        </form>
      </details>
      <form class="schedule" method="post" action="/schedule{query_suffix}">
        <input type="hidden" name="token" value="{token}">
        <label><span>Repeat while FIS is open</span><select name="interval">{options(INTERVALS, interval)}</select></label>
        <button type="submit" class="secondary">Save interval</button>
      </form>
    </section>
  </div>
</main>
</body></html>"""
