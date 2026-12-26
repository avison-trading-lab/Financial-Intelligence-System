"""Serve the FIS desk over IPv4 loopback."""

import logging
import secrets
import sqlite3
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from time import monotonic
from urllib.parse import parse_qs, urlencode, urlsplit

from .dashboard_page import dashboard_url, render_dashboard
from .terminal import render_terminal
from .edgar import edgar_fetch
from .research import (
    Filters, collection_contact, collection_interval, dashboard_data, initialize, run_collection,
    save_contact, save_interval, save_review,
)


CSS = Path(__file__).with_name("dashboard.css")
MESSAGES = {
    "saved": "Review status saved.",
    "contact": "SEC contact saved.",
    "starting": "Collection started. Refresh the history for results.",
    "schedule": "Collection interval saved.",
}


class DashboardServer(ThreadingHTTPServer):
    def __init__(self, database, port, fetch_factory=edgar_fetch):
        initialize(database)
        super().__init__(("127.0.0.1", port), DashboardHandler)
        self.database = database
        self.host = f"127.0.0.1:{self.server_port}"
        self.url = f"http://{self.host}"
        self.token = secrets.token_urlsafe(32)
        self.fetch_factory = fetch_factory
        self.collecting = threading.Lock()
        self.stopping = threading.Event()

    def start_collection(self, limit):
        if not self.collecting.acquire(blocking=False):
            raise ValueError("A dashboard collection is already in progress.")
        try:
            fetch = self.fetch_factory(collection_contact(self.database))
            threading.Thread(target=self.collect, args=(limit, fetch), daemon=False).start()  # limit None = whole queue
        except Exception:
            self.collecting.release()
            raise

    def run_schedule(self):
        minutes = None
        next_run = 0
        while not self.stopping.is_set():
            try:
                configured = collection_interval(self.database)
                if configured != minutes:
                    minutes = configured
                    next_run = monotonic() + minutes * 60
                if minutes and monotonic() >= next_run:
                    next_run = monotonic() + minutes * 60
                    if not self.collecting.locked() and collection_contact(self.database):
                        self.start_collection(None)
            except (OSError, ValueError, sqlite3.Error):
                logging.exception("Could not start scheduled EDGAR collection")
            self.stopping.wait(10)

    def collect(self, limit, fetch):
        try:
            run_collection(self.database, limit, fetch, self.stopping.is_set)
        except Exception:
            logging.exception("EDGAR collection failed")
        finally:
            self.collecting.release()


def parameters(query):
    return {key: values[-1] for key, values in parse_qs(query, keep_blank_values=True, max_num_fields=20).items()}


def selection(params):
    page = params.get("page", "1")
    if not page.isascii() or not page.isdigit() or len(page) > 8 or int(page) < 1:
        raise ValueError("Choose a valid page number.")
    filters = Filters(params.get("ticker", "").strip().upper(), params.get("status", "pending"), params.get("min", "").strip())
    return filters, int(page)


class DashboardHandler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def log_message(self, format, *args):
        pass

    def reply(self, status, body, content_type="text/plain; charset=utf-8", location=None, *, journal=False):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        policy = "default-src 'none'; style-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
        if journal:
            policy += "; script-src 'self'; img-src data:; connect-src 'none'"
        self.send_header("Content-Security-Policy", policy)
        if location:
            self.send_header("Location", location)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self):
        if self.headers.get("Host") != self.server.host:
            self.reply(403, b"Use the dashboard's localhost address.")
            return
        try:
            route = urlsplit(self.path)
            assets = {
                "/journal": ("journal.html", "text/html"),
                "/journal.css": ("journal.css", "text/css"),
                "/journal.js": ("journal.js", "text/javascript"),
            }
            if route.path in assets:
                filename, mime = assets[route.path]
                self.reply(200, CSS.with_name(filename).read_bytes(), mime + "; charset=utf-8", journal=True)
                return
            if route.path == "/terminal":
                html = render_terminal(self.server.database, self.server.collecting.locked())
                self.reply(200, html.encode(), "text/html; charset=utf-8")
                return
            if route.path in ("/dashboard.css", "/terminal.css"):
                self.reply(200, CSS.with_name(route.path[1:]).read_bytes(), "text/css; charset=utf-8")
                return
            if route.path != "/":
                self.reply(404, b"Page not found.")
                return
            params = parameters(route.query)
            filters, page = selection(params)
            data = dashboard_data(self.server.database, filters, page_size=20, page=page)
            html = render_dashboard(
                data, filters, self.server.token, bool(collection_contact(self.server.database)),
                self.server.collecting.locked(), collection_interval(self.server.database),
                MESSAGES.get(params.get("message")),
            )
        except ValueError as error:
            self.reply(400, str(error).encode())
            return
        except (OSError, sqlite3.Error):
            logging.exception("Could not load the FIS dashboard")
            self.reply(500, b"Could not load the dashboard. See the FIS console for details.")
            return
        self.reply(200, html.encode(), "text/html; charset=utf-8")

    def do_POST(self):
        origin = self.headers.get("Origin")
        if self.headers.get("Host") != self.server.host or (origin and origin != self.server.url):
            self.reply(403, b"Use the dashboard's localhost address.")
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 4096 or self.headers.get_content_type() != "application/x-www-form-urlencoded":
                raise ValueError("Invalid form submission.")
            form = parameters(self.rfile.read(size).decode())
            if not secrets.compare_digest(form.get("token", "").encode(), self.server.token.encode()):
                self.reply(403, b"Refresh the FIS dashboard before submitting this form.")
                return
            route = urlsplit(self.path)
            filters, page = selection(parameters(route.query))
            if route.path == "/review":
                save_review(self.server.database, form.get("accession", ""), int(form.get("row", "0")), form.get("review", ""))
                message = "saved"
            elif route.path == "/contact":
                save_contact(self.server.database, form.get("email", "").strip())
                message = "contact"
            elif route.path == "/collect":
                choice = form.get("limit", "")
                limit = None if choice == "all" else int(choice or "0")
                if limit is not None and not 1 <= limit <= 10:
                    raise ValueError("Choose all queued filings or a batch size from 1 to 10.")
                self.server.start_collection(limit)
                message = "starting"
            elif route.path == "/schedule":
                save_interval(self.server.database, int(form.get("interval", "-1")))
                message = "schedule"
            else:
                self.reply(404, b"Page not found.")
                return
        except (ValueError, OverflowError) as error:
            self.reply(400, str(error).encode())
            return
        except (OSError, sqlite3.Error):
            logging.exception("Could not save the FIS dashboard change")
            self.reply(500, b"Could not save the change. See the FIS console for details.")
            return
        destination = dashboard_url(filters, page) + "&" + urlencode({"message": message})
        self.reply(303, b"", location=destination)


def serve_dashboard(database, port, open_browser):
    with DashboardServer(database, port) as server:
        print(f"FIS dashboard: {server.url}/terminal\nPress Ctrl+C to stop.", flush=True)
        if open_browser:
            webbrowser.open(server.url + "/terminal")
        schedule = threading.Thread(target=server.run_schedule, daemon=True)
        schedule.start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.stopping.set()
            schedule.join()
