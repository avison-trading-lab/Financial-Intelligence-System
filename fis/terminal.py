"""Read-only, server-rendered overview of local Form 4 activity."""
from contextlib import closing
from math import cos, sin, tau
from urllib.parse import urlencode

from .dashboard_page import filing_link, safe, timestamp
from .research import INTERVALS, STATUSES, collection_interval, connect, reported_value
from .review import PURCHASE_FILTER


def snapshot(database):
    with closing(connect(database)) as db:
        db.execute("BEGIN")
        totals = db.execute(f"""
            SELECT COUNT(*) AS transactions,
                   COUNT(*) FILTER (WHERE {PURCHASE_FILTER}) AS candidates,
                   COUNT(r.status) FILTER (WHERE {PURCHASE_FILTER}) AS reviewed,
                   COUNT(*) FILTER (WHERE ({PURCHASE_FILTER}) AND r.status='watch') AS watching,
                   COUNT(DISTINCT f.accession) FILTER (
                       WHERE ({PURCHASE_FILTER}) AND f.form_type='4') AS originals,
                   COUNT(DISTINCT f.accession) FILTER (
                       WHERE ({PURCHASE_FILTER}) AND f.form_type='4' AND f.published_at IS NOT NULL
                       AND TRIM(f.publication_evidence) != '') AS documented,
                   (SELECT COUNT(*) FROM filings) AS filings,
                   (SELECT MAX(ingested_at) FROM filings) AS latest,
                   (SELECT COUNT(*) FROM edgar_observations o WHERE NOT EXISTS
                    (SELECT 1 FROM filings f WHERE f.accession=o.accession)) AS queued
            FROM transactions t JOIN filings f USING (accession)
            LEFT JOIN purchase_reviews r USING (accession,row_number)
        """).fetchone()
        codes = db.execute("""
            SELECT transaction_code, COUNT(*) AS n FROM transactions
            GROUP BY transaction_code ORDER BY n DESC, transaction_code
        """).fetchall()
        rows = db.execute(f"""
            SELECT f.ticker, f.issuer_name, t.transaction_date, t.shares, t.price_per_share,
                   COALESCE(o.index_url,f.source_url) AS source_url,
                   f.published_at, f.publication_evidence, f.form_type, o.first_seen_at, f.ingested_at,
                   COALESCE(r.status,'pending') AS status
            FROM transactions t JOIN filings f USING (accession)
            LEFT JOIN edgar_observations o USING (accession)
            LEFT JOIN purchase_reviews r USING (accession,row_number)
            WHERE {PURCHASE_FILTER}
            ORDER BY r.status IS NOT NULL, COALESCE(o.first_seen_at,f.ingested_at) DESC,
                     f.accession,t.row_number LIMIT 8
        """).fetchall()
        last = db.execute("SELECT * FROM collection_runs ORDER BY id DESC LIMIT 1").fetchone()
    return totals, codes, rows, last


def funnel(counts):
    """Three labelled rings. Radii identify stages, labels give exact volumes."""
    parts = ['<svg viewBox="0 0 800 390" aria-hidden="true" class="well">']
    rings = []
    for i in range(31):
        t = i / 30
        radius = 54 + 302 * (1 - t) ** 2
        y = 134 + 210 * t ** 1.6
        rings.append((radius, y))
        kind = 'stage' if i in (0, 13, 30) else 'grid'
        parts.append(f'<ellipse class="{kind}" cx="400" cy="{y:.1f}" rx="{radius:.1f}" ry="{radius*.32:.1f}"/>')
    for i in range(64):
        angle = tau * i / 64
        points = ' '.join(f'{400+r*cos(angle):.1f},{y+r*.32*sin(angle):.1f}' for r, y in rings)
        parts.append(f'<polyline class="grid" points="{points}"/>')
    for index, count in zip((0, 13, 30), counts):
        r, y = rings[index]
        for i in range(min(count, 120)):
            angle = tau * i / min(count, 120) + .24
            x, cy = 400 + r*cos(angle), y + .32*r*sin(angle)
            parts.append(f'<circle class="halo" cx="{x:.1f}" cy="{cy:.1f}" r="7"/>'
                         f'<circle class="dot" cx="{x:.1f}" cy="{cy:.1f}" r="2.8"/>')
    for i, (x, y, width) in enumerate([(640, 46, 127), (534, 203, 180), (448, 354, 145)]):
        parts.append(f'<path class="stage" d="M{x} {y} h{width}"/>'
                     f'<text x="{x+width-4}" text-anchor="end" y="{y-8}">0{i+1} / {counts[i]:,}</text>')
    return ''.join(parts) + '</svg>'


def purchase(row):
    value = reported_value(row['shares'], row['price_per_share'])
    amount = f'{value:,.2f}' if value is not None else '—'
    query = safe(urlencode({'ticker': row['ticker'] or '', 'status': 'all'}))
    observed = timestamp(row['first_seen_at'] or row['ingested_at'])
    timing = 'Feed' if row['first_seen_at'] else 'Import'
    published = '<span class="unknown">Unknown</span>'
    if row['published_at'] and (row['publication_evidence'] or '').strip():
        published = timestamp(row['published_at'])
    if row['form_type'] == '4/A':
        published += ' · Amendment'
    return f"""<tr><td><a href="/?{query}">{safe(row['ticker'] or 'View')}</a></td>
    <td>{safe(row['issuer_name'])}</td><td data-label="Trade date">{safe(row['transaction_date'])}</td>
    <td class="num" data-label="Shares × price">{amount}</td>
    <td data-label="FIS observation">{observed}<small>{timing}</small></td>
    <td data-label="Publication">{published}</td><td>{STATUSES[row['status']]}</td>
    <td>{filing_link(row['source_url'])}</td></tr>"""


def render_terminal(database, busy):
    data, codes, rows, last = snapshot(database)
    counts = data['transactions'], data['candidates'], data['reviewed']
    total, candidates, reviewed = counts
    pending = candidates - reviewed
    metrics = [('Filings', data['filings']), ('Transactions', total), ('Candidates', candidates),
               ('For review', pending), ('Watching', data['watching'])]
    strip = ''.join(f'<div>{name}<strong>{value:,}</strong></div>' for name, value in metrics)
    stages = [('Transactions', 'All imported rows'), ('Candidates', 'Non-derivative code P acquisitions'),
              ('Reviewed', 'Watch or dismissed')]
    legend = ''.join(f'<li><b>0{i} / {name}</b><strong>{n:,}</strong><small>{note}</small></li>'
                     for i, ((name, note), n) in enumerate(zip(stages, counts), 1))
    labels = {'P': 'Purchase', 'S': 'Sale', 'A': 'Award', 'F': 'Withholding', 'D': 'Disposition'}
    bars = ''.join(f'<div class="bar"><span>{safe(code or "—")} · {labels.get(code, "Other")}</span>'
                   f'<progress max="{total}" value="{n}"></progress>{n:,}</div>' for code, n in codes)
    tape = ''.join(map(purchase, rows))
    last_run = f"{safe(last['status'])} · {timestamp(last['started_at'])}" if last else 'No runs recorded'
    schedule = 'Collecting' if busy else INTERVALS[collection_interval(database)]
    rate = f'{100*candidates/total:.1f}%' if total else '—'
    readiness = ('No original purchase filings yet.' if not data['originals'] else
                 'Check price coverage before testing.' if data['documented'] else
                 'Backtest blocked until publication times are documented.')
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>FIS | Intelligence terminal</title><link rel="stylesheet" href="/terminal.css"></head>
<body><main>
<header><h1><span>FIS</span> / Intelligence terminal</h1>
<nav><a href="/">Form 4 desk</a><a href="/journal">Journal</a><a class="action" href="/terminal">↻ Refresh</a></nav></header>
<div class="strip">{strip}<div>Last import<strong>{timestamp(data['latest'])}</strong></div></div>
<section class="hero"><h2>Research queue <a href="/?status=all">Full shortlist →</a></h2>
<div class="scroll"><table><thead><tr><th>Ticker</th><th>Issuer</th><th>Trade date</th>
<th class="num">Shares × price</th><th>FIS observation</th><th>Publication</th><th>Status</th><th>Source</th></tr></thead>
<tbody>{tape or '<tr><td colspan="8">No qualifying purchases. Open the Form 4 desk to collect filings.</td></tr>'}</tbody></table></div>
<footer>Up to eight purchases · Unreviewed first, then newest observations · Code P includes private purchases.</footer></section>
<div class="lower"><section><h2>Publication evidence <small>Desk only</small></h2>
<div class="mix"><strong>{data['documented']:,} / {data['originals']:,}</strong> original purchase filings documented
<p>{readiness}</p>
<small>One event per filing. Multiple purchases count once. Amendments are excluded.</small></div></section>
<section><h2>Transaction mix <small>By code</small></h2>
<div class="mix"><strong>{rate}</strong> qualify for review
{bars or '<p>No transactions yet.</p>'}</div></section>
<section class="ops"><h2>Collection <a href="/#settings">Settings →</a></h2>
<dl><dt>Awaiting import</dt><dd>{data['queued']:,} filings</dd>
<dt>Automatic collection</dt><dd>{schedule}</dd>
<dt>Last run · start time</dt><dd>{last_run}</dd></dl></section></div>
<details><summary>Transaction funnel · All local transactions</summary>
<div class="plot">{funnel(counts)}<aside><ol>{legend}</ol>
<a class="action" href="/">Review purchases →</a></aside></div>
<footer>Ring sizes are fixed · Up to 120 dots per stage.</footer></details>
<footer>Local snapshot · Refresh to check for imports. Feed and import timestamps show when FIS saw a filing.</footer>
</main></body></html>"""
