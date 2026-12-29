"""API-only automation client for the AsiaTech booking engine admin.

Reverse-engineered from the admin UI for Shri Radha Palace (role: User) and
verified live on 2026-12-29. See asiatech-api-inventory.md for endpoints and
asiatech-commands.md for the full command reference.

Safety properties:
- Credentials come ONLY from environment variables on the machine running
  this script (ASIATECH_USERNAME / ASIATECH_PASSWORD). Never hardcode them,
  never pass them as CLI arguments (visible in process lists).
- Read commands only fetch data. Write commands are dry-run by default and
  print the exact endpoint/payload; they send only with --confirm.
- Requests are pinned to asiatech.in hosts; off-host redirects are refused.
- Guest PII columns (name/guest/phone/email) are redacted by default;
  pass --show-pii only when you need them on your own machine.

Examples:
  export ASIATECH_USERNAME='...' ASIATECH_PASSWORD='...'
  python3 asiatech_client.py dashboard
  python3 asiatech_client.py earnings --date 15-12-2026
  python3 asiatech_client.py bookings --from 15-12-2026 --to 15-12-2026
  python3 asiatech_client.py availability --checkin 30-12-2026 --checkout 31-12-2026
  python3 asiatech_client.py inventory --date 30-12-2026
  python3 asiatech_client.py rates --room 39933 --plan EP --date 30-12-2026
  python3 asiatech_client.py analytics --from 01-12-2026 --to 29-12-2026
  python3 asiatech_client.py inventory-update --category 39933 --from 30-12-2026 --to 31-12-2026 --rooms-count 2
"""
from __future__ import annotations

import argparse
import http.cookiejar
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser

BASE = "https://www.asiatech.in/booking_engine/admin/"
ALLOWED_HOST = "www.asiatech.in"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)
PII_HEADERS = ("guest", "phone", "mobile", "email", "address")


def is_pii_header(header: str) -> bool:
    h = header.strip().lower()
    return h in ("name", "guest name") or any(k in h for k in PII_HEADERS)


# ---------------------------------------------------------------- HTML parsing
class PageParser(HTMLParser):
    """Collect forms (with inputs/selects), tables, and visible text lines."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.forms: list[dict] = []
        self.tables: list[list[list[str]]] = []
        self.text_lines: list[str] = []
        self.script_srcs: list[str] = []
        self.inline_scripts: list[str] = []
        self._script_buf: list[str] | None = None
        self._form: dict | None = None
        self._select: dict | None = None
        self._option: dict | None = None
        self._table: list[list[str]] | None = None
        self._row: list[str] | None = None
        self._cell: list[str] | None = None
        self._skip_depth = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("script", "style"):
            self._skip_depth += 1
            if tag == "script":
                if a.get("src"):
                    self.script_srcs.append(a["src"])
                self._script_buf = []
        elif tag == "form":
            self._form = {
                "action": a.get("action", ""),
                "method": (a.get("method") or "get").lower(),
                "inputs": [],
                "selects": [],
            }
        elif tag == "input" and self._form is not None:
            self._form["inputs"].append(
                {
                    "name": a.get("name", ""),
                    "id": a.get("id", ""),
                    "type": (a.get("type") or "text").lower(),
                    "value": a.get("value", ""),
                }
            )
        elif tag == "input":
            # Inputs outside forms (e.g. inventory calendar cells).
            self.forms.append(
                {"action": "", "method": "get", "inputs": [
                    {"name": a.get("name", ""), "id": a.get("id", ""),
                     "type": (a.get("type") or "text").lower(),
                     "value": a.get("value", "")}], "selects": [], "_loose": True}
            )
        elif tag == "select" and self._form is not None:
            self._select = {"name": a.get("name", ""), "id": a.get("id", ""), "options": []}
        elif tag == "option" and self._select is not None:
            self._option = {"value": a.get("value", ""), "selected": "selected" in a, "text": ""}
        elif tag == "table":
            self._table = []
        elif tag == "tr" and self._table is not None:
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._skip_depth:
            self._skip_depth -= 1
            if tag == "script" and self._script_buf is not None:
                text = "".join(self._script_buf).strip()
                if text:
                    self.inline_scripts.append(text)
                self._script_buf = None
        elif tag == "form" and self._form is not None:
            self.forms.append(self._form)
            self._form = None
        elif tag == "select" and self._select is not None and self._form is not None:
            self._form["selects"].append(self._select)
            self._select = None
        elif tag == "option" and self._option is not None and self._select is not None:
            self._option["text"] = self._option["text"].strip()
            if not self._option["value"]:
                self._option["value"] = self._option["text"]
            self._select["options"].append(self._option)
            self._option = None
        elif tag == "table" and self._table is not None:
            if self._table:
                self.tables.append(self._table)
            self._table = None
        elif tag == "tr" and self._row is not None and self._table is not None:
            if any(c.strip() for c in self._row):
                self._table.append([c.strip() for c in self._row])
            self._row = None
        elif tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._row.append(" ".join("".join(self._cell).split()))
            self._cell = None

    def handle_data(self, data):
        if self._script_buf is not None:
            self._script_buf.append(data)
        if self._skip_depth:
            return
        if self._cell is not None:
            self._cell.append(data)
        if self._option is not None:
            self._option["text"] += data
        text = " ".join(data.split())
        if text:
            self.text_lines.append(text)


def parse_page(html: str) -> PageParser:
    p = PageParser()
    p.feed(html)
    return p


def form_fields(form: dict) -> dict[str, str]:
    """Default field values for a parsed form (hidden fields preserved)."""
    fields: dict[str, str] = {}
    for inp in form["inputs"]:
        if inp["name"] and inp["type"] not in ("submit", "button", "image", "file"):
            fields[inp["name"]] = inp["value"]
    for sel in form["selects"]:
        if not sel["name"] or not sel["options"]:
            continue
        chosen = next((o for o in sel["options"] if o["selected"]), sel["options"][0])
        fields[sel["name"]] = chosen["value"]
    return fields


# ---------------------------------------------------------------- HTTP session
# ------------------------------------------------- booking intake format
# Set format accepted by Shri (2026-12-30). Fixed, never in the format:
# Walk-in source, EP, GST-inclusive, Bank Transfer, empty special requests.
BOOKING_FORMAT_FIELDS = [
    "Guest Name", "Guest Email", "Guest Number", "Created By",
    "Check-in", "Check-out", "Room Type", "Number of Rooms",
    "Adults Per Room", "Price Per Room/Per Night", "Received Amount",
]


def parse_booking_format(text):
    """Parse the set booking format. Raises ValueError listing any
    missing/empty fields by their exact labels (ask only for those)."""
    values = {}
    for line in str(text).splitlines():
        if ":" not in line:
            continue
        label, _, value = line.partition(":")
        label = label.strip()
        # "Price Per Room/Per Night: 2000" -> label has no colon inside,
        # partition on first colon is correct for every field.
        for field in BOOKING_FORMAT_FIELDS:
            if label.lower() == field.lower():
                values[field] = value.strip()
    missing = [f for f in BOOKING_FORMAT_FIELDS if not values.get(f)]
    if missing:
        raise ValueError("Missing fields: " + ", ".join(f"{f}:" for f in missing))
    return values


def _format_date(value):
    from datetime import datetime
    value = value.strip()
    for fmt in ("%d-%m-%Y", "%d/%m/%Y", "%Y-%m-%d", "%d %b %Y", "%d %B %Y"):
        try:
            return datetime.strptime(value, fmt).strftime("%d-%m-%Y")
        except ValueError:
            continue
    raise ValueError(f"Unrecognised date: {value!r} (use DD-MM-YYYY)")


def _format_number(value):
    return float(str(value).replace("₹", "").replace(",", "").strip())


class AsiaTechClient:
    def __init__(self, username: str, password: str, role: str = "User"):
        self.username = username
        self.password = password
        self.role = role
        self.cookies = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.cookies)
        )
        self.last_url = BASE

    def _request(self, url: str, data: dict | None = None, referer: str | None = None) -> tuple[str, str]:
        host = urllib.parse.urlparse(url).hostname
        if host != ALLOWED_HOST:
            raise RuntimeError(f"Refusing off-host request to {host!r}")
        body = urllib.parse.urlencode(data).encode() if data is not None else None
        req = urllib.request.Request(url, data=body)
        req.add_header("User-Agent", USER_AGENT)
        req.add_header("Referer", referer or self.last_url)
        req.add_header("X-Requested-With", "XMLHttpRequest")
        if body is not None:
            req.add_header("Content-Type", "application/x-www-form-urlencoded")
        try:
            with self.opener.open(req, timeout=30) as resp:
                final_url = resp.geturl()
                if urllib.parse.urlparse(final_url).hostname != ALLOWED_HOST:
                    raise RuntimeError(f"Redirected off-host to {final_url!r}; refusing")
                html = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"HTTP {e.code} for {url}") from e
        self.last_url = final_url
        return final_url, html

    def login(self) -> str:
        """API-only login, contract captured from the login page inline JS
        (2026-12-29, direct HTTP, no browser):

        Role select #sel_master_login values: 0=Admin, 1=Master, 2=User.
        - User/Master: POST ajaxrequest/masterrequest.php
          {admin_email, admin_password, login_type}; response "1" -> index,
          "2" -> master-dashboard, anything else is an error message.
        - Admin: POST ajaxrequest/loginphp.php
          {form_token, login_email, login_password, login_type=0};
          response "1" -> welcome_home, "2" -> index.
        Session is carried by cookies set on the AJAX response.
        Returns dashboard HTML.
        """
        login_url = urllib.parse.urljoin(BASE, "login")
        _, html = self._request(login_url)
        page = parse_page(html)
        form_token = ""
        for form in page.forms:
            for inp in form["inputs"]:
                if inp.get("id") == "form_token":
                    form_token = inp["value"]
        role_code = {"admin": "0", "master": "1", "user": "2"}.get(
            self.role.lower(), "2")
        if role_code == "0":
            endpoint = urllib.parse.urljoin(BASE, "ajaxrequest/loginphp.php")
            data = {"form_token": form_token, "login_email": self.username,
                    "login_password": self.password, "login_type": "0"}
            ok_responses = {"1", "2"}
        else:
            endpoint = urllib.parse.urljoin(BASE, "ajaxrequest/masterrequest.php")
            data = {"admin_email": self.username,
                    "admin_password": self.password, "login_type": role_code}
            ok_responses = {"1", "2"}
        _, response = self._request(endpoint, data=data, referer=login_url)
        if response.strip() not in ok_responses:
            # Server returns a human error string; surface it without credentials.
            raise RuntimeError(f"Login rejected by AsiaTech: {response.strip()[:200]!r}")
        _, dashboard = self._request(urllib.parse.urljoin(BASE, "index"),
                                     referer=login_url)
        if "login" in urllib.parse.urlparse(self.last_url).path:
            raise RuntimeError("Login AJAX succeeded but dashboard redirected to login")
        return dashboard

    def get(self, path: str) -> tuple[str, PageParser]:
        url = urllib.parse.urljoin(BASE, path)
        final_url, html = self._request(url)
        if "login" in urllib.parse.urlparse(final_url).path:
            raise RuntimeError(f"Session expired or not authorised for {path} (redirected to login)")
        return html, parse_page(html)

    def submit_report(self, path: str, date_from: str, date_to: str) -> PageParser:
        """Submit a report page's date filter form (read-only search)."""
        url = urllib.parse.urljoin(BASE, path)
        _, html = self._request(url)
        page = parse_page(html)
        date_re = re.compile(r"^\d{2}-\d{2}-\d{4}$")
        form = next(
            (f for f in page.forms
             if sum(1 for i in f["inputs"] if date_re.match(i["value"] or "")) >= 2),
            None,
        )
        if form is None:
            return page  # Page renders results on load (e.g. occupancy).
        fields = form_fields(form)
        date_inputs = [i for i in form["inputs"] if date_re.match(i["value"] or "")]
        fields[date_inputs[0]["name"]] = date_from
        fields[date_inputs[1]["name"]] = date_to
        action = urllib.parse.urljoin(url, form["action"] or path)
        if form["method"] == "get":
            _, html = self._request(action + "?" + urllib.parse.urlencode(fields), referer=url)
        else:
            _, html = self._request(action, data=fields, referer=url)
        return parse_page(html)



    def account_regid(self) -> str:
        """Property id (regid) from the showbooking hidden fields."""
        _, page = self.get("showbooking")
        for form in page.forms:
            for inp in form["inputs"]:
                if inp["name"] == "regid" and inp["value"]:
                    return inp["value"]
        raise RuntimeError("regid hidden field not found on showbooking")

    def _post_json(self, path: str, payload: dict, referer_path: str) -> dict:
        url = urllib.parse.urljoin(BASE, path)
        req = urllib.request.Request(url, data=json.dumps(payload).encode())
        req.add_header("User-Agent", USER_AGENT)
        req.add_header("Referer", urllib.parse.urljoin(BASE, referer_path))
        req.add_header("Content-Type", "application/json")
        with self.opener.open(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))

    def earnings(self, date_ddmmyyyy: str) -> dict:
        """Earnings for one date, verified live 2026-12-29.

        Revenue: POST ajaxrequest/reneue_report_new.php
          {all_kind, renenu=reneue|All, regid, querydate, lastdate, r_type}
          r_type 0=Booking Date, 1=Check IN Date; dates DD-MM-YYYY.
          Response is chart JS: labels:[...], data:[...] (All scales
          revenue to lakhs and adds booking-count / room-night series).
        Payments received: POST ajaxrequest/payment_folio_report_data.php
          {all_search, regid, start_date, end_date} -> HTML table.
        Booking cross-check: POST ajaxrequest/showbooking/booking_result1.php
          JSON form fields, view_type 0=Booking Date 1=Stay 2=Check In
          3=Check Out, ckin/ckout as YYYY-MM-DD -> {data: html, links: html}.
        """
        regid = self.account_regid()
        result: dict = {"date": date_ddmmyyyy}
        for r_type, label in (("0", "booking_date"), ("1", "checkin_date")):
            _, resp = self._request(
                urllib.parse.urljoin(BASE, "ajaxrequest/reneue_report_new.php"),
                data={"all_kind": "all_kind", "renenu": "reneue", "regid": regid,
                      "querydate": date_ddmmyyyy, "lastdate": date_ddmmyyyy,
                      "r_type": r_type},
                referer=urllib.parse.urljoin(BASE, "revenue_report"))
            series = re.findall(r"data\s*:\s*\[([^\]]*)\]", resp)
            values = [float(x) for x in re.findall(r"[\d.]+", series[0])] if series else []
            result[label] = {"revenue": values[0] if values else None}
            _, resp_all = self._request(
                urllib.parse.urljoin(BASE, "ajaxrequest/reneue_report_new.php"),
                data={"all_kind": "all_kind", "renenu": "All", "regid": regid,
                      "querydate": date_ddmmyyyy, "lastdate": date_ddmmyyyy,
                      "r_type": r_type},
                referer=urllib.parse.urljoin(BASE, "revenue_report"))
            all_series = [[float(x) for x in re.findall(r"[\d.]+", s_)]
                          for s_ in re.findall(r"data\s*:\s*\[([^\]]*)\]", resp_all)]
            if len(all_series) >= 3:
                result[label]["booking_count"] = all_series[1][0] if all_series[1] else None
                result[label]["room_nights"] = all_series[2][0] if all_series[2] else None
        _, resp = self._request(
            urllib.parse.urljoin(BASE, "ajaxrequest/payment_folio_report_data.php"),
            data={"all_search": "all_search", "regid": regid,
                  "start_date": date_ddmmyyyy, "end_date": date_ddmmyyyy},
            referer=urllib.parse.urljoin(BASE, "payment_folio"))
        payments = []
        for table in parse_page(resp).tables:
            header = [h.lower() for h in table[0]] if table else []
            amt_idx = next((i for i, h in enumerate(header) if "amount" in h), None)
            ref_idx = next((i for i, h in enumerate(header) if "reference" in h), None)
            for row in table[1:]:
                if amt_idx is not None and amt_idx < len(row):
                    payments.append({
                        "amount": float(re.sub(r"[^0-9.\-]", "", row[amt_idx]) or 0),
                        "reference": row[ref_idx] if ref_idx is not None else "",
                    })
        result["payments_received"] = {
            "count": len(payments),
            "total": round(sum(p_["amount"] for p_ in payments), 2),
            "items": payments,
        }
        # Booking-list cross-check (source/status/total only, no guest data)
        dd, mm, yyyy = date_ddmmyyyy.split("-")
        iso = f"{yyyy}-{mm}-{dd}"
        _, show_page = self.get("showbooking")
        defaults = form_fields(show_page.forms[0])
        for view_type, label in (("0", "bookings_made"), ("2", "checkins")):
            q = dict(defaults)
            q.update({"ckin": iso, "ckout": iso, "view_type": view_type,
                      "page": "1", "search_rplan": "all",
                      "search_book_status": "0", "paymenttype": "all",
                      "search_room": "", "userregister": "", "search_book_ota": ""})
            state = self._post_json(
                "ajaxrequest/showbooking/booking_result1.php", q, "showbooking")
            rows = []
            for table in parse_page(state.get("data", "")).tables:
                header = [h.lower() for h in table[0]] if table else []
                src = next((i for i, h in enumerate(header) if "source" in h), None)
                tot = next((i for i, h in enumerate(header) if h.strip() == "total"), None)
                st = next((i for i, h in enumerate(header) if "status" in h), None)
                for row in table[1:]:
                    rows.append({
                        "source": row[src] if src is not None else "",
                        "status": row[st] if st is not None else "",
                        "total": float(re.sub(r"[^0-9.\-]", "", row[tot]) or 0)
                                 if tot is not None else 0,
                    })
            result[label] = {"count": len(rows),
                             "total_rounded": round(sum(r["total"] for r in rows), 2),
                             "rows": rows}
        return result


    # ---------------------------------------------------------- all features
    def _ids(self) -> dict:
        if getattr(self, "_cached_ids", None):
            return self._cached_ids
        _, page = self.get("showbooking")
        ids = {}
        for form in page.forms:
            for inp in form["inputs"]:
                if inp["type"] == "hidden" and inp["name"] and inp["value"]:
                    ids[inp["name"]] = inp["value"]
        self._cached_ids = ids
        return ids

    def _post(self, path, data, referer_path):
        return self._request(urllib.parse.urljoin(BASE, path), data=data,
                             referer=urllib.parse.urljoin(BASE, referer_path))[1]

    @staticmethod
    def _html_result(html, show_pii=False):
        pg = parse_page(html)
        lines = redact_text_lines(pg.text_lines[:160], show_pii)
        if not show_pii:
            pii_values = set()
            for table in pg.tables:
                if not table:
                    continue
                cols = []
                for hrow in table[:3]:
                    cols = [i for i, h in enumerate(hrow)
                            if is_pii_header(h)]
                    if cols:
                        break
                for row in table:
                    for i in cols:
                        if i < len(row) and len(row[i]) > 2:
                            pii_values.add(row[i])
            lines = ["[redacted]" if line in pii_values else line for line in lines]
        return {"text": lines, "tables": redact_tables(pg.tables, show_pii)}

    def dashboard(self):
        ids = self._ids()
        html = self._post("ajaxrequest/index2.php",
                          {"reg_id": ids.get("regid", ""), "bs1_id1": ids.get("bs1_id", "")},
                          "index")
        ajax = self._html_result(html)
        lines = ajax["text"]
        stats = {}
        for i, line in enumerate(lines[:-1]):
            if re.fullmatch(r"[\d,]+(?:\.\d+)?", line) and any(
                    k in lines[i + 1] for k in ("Bookings", "Earning", "Check")):
                stats[lines[i + 1]] = line
        return {"stats": stats, "dashboard_ajax": ajax}

    def bookings_list(self, date_from="", date_to="", view="booking-date",
                      page_number="1", status="0", search="", booking_id="",
                      show_pii=False):
        view_map = {"booking-date": "0", "stay": "1", "checkin": "2", "checkout": "3"}
        _, show_page = self.get("showbooking")
        q = form_fields(show_page.forms[0])
        def iso(d):
            if re.match(r"^\d{2}-\d{2}-\d{4}$", d or ""):
                dd, mm, yyyy = d.split("-")
                return f"{yyyy}-{mm}-{dd}"
            return d
        q.update({"ckin": iso(date_from), "ckout": iso(date_to),
                  "view_type": view_map.get(view, view), "page": str(page_number),
                  "search_rplan": "all", "search_book_status": str(status),
                  "paymenttype": "all", "search_room": "", "userregister": "",
                  "search_book_ota": "", "username": search,
                  "booking_id": booking_id})
        state = self._post_json("ajaxrequest/showbooking/booking_result1.php", q, "showbooking")
        pg = parse_page(state.get("data", ""))
        return {"rows_tables": redact_tables(pg.tables, show_pii),
                "text": redact_text_lines(pg.text_lines[:80], show_pii),
                "pagination_text": parse_page(state.get("links", "")).text_lines}

    def booking_detail(self, order_id, show_pii=False):
        html = self._post("ajaxrequest/room_chart_book_data.php",
                          {"orderid": order_id}, "showbooking")
        return self._html_result(html, show_pii)

    def booking_logs(self, booking_id):
        ids = self._ids()
        return self._post_json("ajaxrequest/showbooking/booking_logs.php",
                               {"regid": ids.get("regid", ""), "bookingid": booking_id},
                               "showbooking")

    def lookup(self, kind, search=""):
        endpoints = {"users": "system_users.php", "channels": "booked_channel.php",
                     "rooms": "room_category.php"}
        if kind not in endpoints:
            raise ValueError(f"kind must be one of {sorted(endpoints)}")
        ids = self._ids()
        resp = self._post(f"ajaxrequest/showbooking/{endpoints[kind]}",
                          {"search": search, "type": ids.get("regid", "")},
                          "showbooking")
        try:
            return json.loads(resp)
        except json.JSONDecodeError:
            return self._html_result(resp)

    def availability(self, checkin, checkout):
        """checkin/checkout DD-MM-YYYY. POST new_reservation_ajax/AvailalbleRoom.php"""
        ids = self._ids()
        resp = self._post("new_reservation_ajax/AvailalbleRoom.php",
                          {"checkindate": checkin, "checkoutdate": checkout,
                           "regid": ids.get("regid", "")}, "reservationcreation")
        try:
            return json.loads(resp)
        except json.JSONDecodeError:
            return self._html_result(resp)

    def inventory(self, querydate, duration="14"):
        """querydate DD-MM-YYYY. POST ajaxrequest/asia-roomavailability.php"""
        ids = self._ids()
        html = self._post("ajaxrequest/asia-roomavailability.php",
                          {"regid": ids.get("regid", ""), "bs1_id": ids.get("bs1_id", ""),
                           "nextdate": querydate, "duration": str(duration)},
                          "inv-calendar")
        pg = parse_page(html)
        return {"cells": availability_cells(pg),
                "text": pg.text_lines[:160],
                "tables": redact_tables(pg.tables, False)}

    def room_options(self):
        """Room categories from rate-calendar #roomcat (value + channel id)."""
        html, _ = self.get("rate-calendar")
        m = re.search(r'<select[^>]*id="roomcat"[^>]*>(.*?)</select>', html, re.S)
        options = []
        if m:
            for om in re.finditer(r'<option value="([^"]*)"([^>]*)>([^<]*)</option>', m.group(1)):
                ch = re.search(r'data-channel_id="([^"]*)"', om.group(2))
                options.append({"value": om.group(1), "label": om.group(3).strip(),
                                "channel_room_id": ch.group(1) if ch else ""})
        return options

    def rate_plans(self, room_value, channel_room_id=""):
        ids = self._ids()
        html = self._post("cm-ajax/cm-rate/ratecal_rateplan.php",
                          {"rateplanid": room_value, "channel_room_id": channel_room_id,
                           "regid": ids.get("regid", "")}, "rate-calendar")
        pg = parse_page(html)
        selects = []
        for form in pg.forms:
            selects += form["selects"]
        # mealplan select may be outside a form; regex fallback
        opts = re.findall(r'<option value="([^"]*)"[^>]*>([^<]*)</option>', html)
        return {"options": [{"value": v, "label": t.strip()} for v, t in opts],
                "text": pg.text_lines[:40]}

    def rates(self, room_value, mealplan, querydate, channel_room_id=""):
        """Rate grid per channel. ratecal_channel.php returns channel
        accordions; each grid loads via ratecal_channel_data.php (otaval)."""
        ids = self._ids()
        html = self._post("cm-ajax/cm-rate/ratecal_channel.php",
                          {"roomcat": room_value, "mealplan": mealplan,
                           "channel_room_id": channel_room_id,
                           "querydate": querydate, "regid": ids.get("regid", "")},
                          "rate-calendar")
        toggles = re.findall(
            r'class="[^"]*toggledata[^"]*"[^>]*data-ota="([^"]*)"[^>]*data-counter="([^"]*)"',
            html)
        channels = []
        for ota, counter in toggles:
            data_html = self._post(
                "cm-ajax/cm-rate/ratecal_channel_data.php",
                {"roomcat": room_value, "mealplan": mealplan,
                 "channel_room_id": channel_room_id, "querydate": querydate,
                 "regid": ids.get("regid", ""), "otaval": ota},
                "rate-calendar")
            pg = parse_page(data_html)
            channels.append({"ota": ota, "counter": counter,
                             "text": pg.text_lines[:200],
                             "tables": redact_tables(pg.tables, False)})
        return {"room": room_value, "mealplan": mealplan, "date": querydate,
                "channels": channels}

    def revenue(self, date_from, date_to, metric="reneue", date_type="0"):
        ids = self._ids()
        resp = self._post("ajaxrequest/reneue_report_new.php",
                          {"all_kind": "all_kind", "renenu": metric,
                           "regid": ids.get("regid", ""), "querydate": date_from,
                           "lastdate": date_to, "r_type": str(date_type)},
                          "revenue_report")
        labels = re.findall(r"labels\s*:\s*\[([^\]]*)\]", resp)
        series = [[float(x) for x in re.findall(r"[\d.]+", s)]
                  for s in re.findall(r"data\s*:\s*\[([^\]]*)\]", resp)]
        return {"labels_raw": labels, "series": series,
                "metric": metric, "date_type": str(date_type),
                "from": date_from, "to": date_to}

    def occupancy(self, date):
        ids = self._ids()
        html = self._post("ajaxrequest/occupancy_report.php",
                          {"ckin": date, "regid": ids.get("regid", "")},
                          "occupancy_report")
        return self._html_result(html)

    def payments(self, date_from, date_to, page_number="1"):
        ids = self._ids()
        html = self._post("ajaxrequest/payment_folio_report_data.php",
                          {"all_search": "all_search", "regid": ids.get("regid", ""),
                           "start_date": date_from, "end_date": date_to,
                           "page": str(page_number)}, "payment_folio")
        return self._html_result(html)

    def administration(self, date_from, date_to, page_number="1"):
        ids = self._ids()
        html = self._post("ajaxrequest/administration_report_data.php",
                          {"all_search": "all_search", "regid": ids.get("regid", ""),
                           "start_date": date_from, "end_date": date_to,
                           "page": str(page_number)}, "administration_report")
        return self._html_result(html)

    def inventory_logs(self, date_from, date_to, room_cat="", ota=""):
        ids = self._ids()
        resp = self._post("ajaxrequest/inv_log_report.php",
                          {"hotelid": ids.get("regid", ""), "startDate": date_from,
                           "endDate": date_to, "roomCat": room_cat, "rate_ota": ota},
                          "inv_log_report")
        try:
            return json.loads(resp)
        except json.JSONDecodeError:
            return self._html_result(resp)

    def rate_logs(self, date_from, date_to, room_id="", ota=""):
        ids = self._ids()
        html = self._post("ajaxrequest/rate_log_report.php",
                          {"rate_regid": ids.get("regid", ""), "rate_room_id": room_id,
                           "rate_start_date": date_from, "rate_end_date": date_to,
                           "rate_ota": ota}, "rate_log_report")
        return self._html_result(html)

    def analytics(self, date_from, date_to, date_type="booking", ota="All"):
        """Booking analytics (chm_booking_report): book_report + arr_reports."""
        ids = self._ids()
        if ota in ("", "All"):
            html, _ = self.get("chm_booking_report")
            m = re.search(r'<select[^>]*id="ota_select"[^>]*>(.*?)</select>', html, re.S)
            values = []
            if m:
                values = [v for v in re.findall(r'<option value="([^"]*)"', m.group(1))
                          if v and v != "All"]
            ota = ",".join(values)
        type_map = {"booking": ("date", ""), "checkin": ("ck_in_date", ""),
                    "checkout": ("ck_out_date", ""), "stay": ("ck_in_date", "staydate")}
        datetype, stay = type_map.get(date_type, (date_type, ""))
        data = {"datetype": datetype, "to": date_to, "from": date_from,
                "ota": ota, "regid": ids.get("regid", "")}
        if stay:
            data["staydate"] = stay
        html = self._post("ajaxrequest/book_report.php", data, "chm_booking_report")
        arr_data = dict(data, type="occupancy")
        arr = self._post("ajaxrequest/arr_reports.php", arr_data, "chm_booking_report")
        try:
            arr_result = json.loads(arr)
        except json.JSONDecodeError:
            arr_result = self._html_result(arr)
        return {"report": self._html_result(html), "arr_occupancy": arr_result}

    def discounts(self):
        """OTA discounts modal data as rendered on the dashboard page."""
        html, pg = self.get("index")
        return {"text": [t for t in pg.text_lines if "discount" in t.lower()
                         or "promotion" in t.lower()][:40],
                "tables": redact_tables(pg.tables, False)}

    def api_call(self, path, data=None, json_payload=None, referer_path="index"):
        """Generic authenticated call to a discovered endpoint.
        Path is relative to /booking_engine/admin/ (or absolute asiatech URL)."""
        if path.startswith("http"):
            url = path
            host = urllib.parse.urlparse(url).hostname
            if host not in (ALLOWED_HOST, "asiatech.in", "hooks.asiatech.in"):
                raise RuntimeError(f"Refusing off-host API call to {host!r}")
        else:
            url = urllib.parse.urljoin(BASE, path)
        if json_payload is not None:
            req = urllib.request.Request(url, data=json.dumps(json_payload).encode())
            req.add_header("Content-Type", "application/json")
        elif data is not None:
            req = urllib.request.Request(
                url, data=urllib.parse.urlencode(data).encode())
            req.add_header("Content-Type", "application/x-www-form-urlencoded")
        else:
            req = urllib.request.Request(url)
        req.add_header("User-Agent", USER_AGENT)
        req.add_header("Referer", urllib.parse.urljoin(BASE, referer_path))
        req.add_header("X-Requested-With", "XMLHttpRequest")
        with self.opener.open(req, timeout=30) as resp:
            body = resp.read().decode("utf-8", "replace")
            status = resp.status
        try:
            return {"status": status, "json": json.loads(body)}
        except json.JSONDecodeError:
            return {"status": status, **self._html_result(body)}

    def create_booking(self, guest_name, guest_email, guest_phone, created_by,
                       checkin, checkout, room_id, room_count, adults_per_room,
                       price_per_room_night=None, received=0, source="walk-in",
                       confirm=False):
        """Create a front-desk booking, verified live 2026-12-30.

        Shri's standing rules: price is GST-inclusive, meal EP, collection
        Bank Transfer, special requests empty. Guest email/phone/created-by
        are mandatory real values (no dummy values unless the caller
        explicitly passes them for a test run).
        Flow: rates_check_all.php pricing (custom inclusive total) ->
        GuestData.php search / AddGuest.php -> HooksReservationCreation.php?restype=1
        Dry-run by default; sends only with confirm=True.
        """
        from datetime import datetime
        nights = (datetime.strptime(checkout, "%d-%m-%Y")
                  - datetime.strptime(checkin, "%d-%m-%Y")).days
        if nights <= 0:
            raise ValueError("checkout must be after checkin")
        if not (guest_name and guest_email and guest_phone and created_by):
            raise ValueError("guest_name, guest_email, guest_phone and "
                             "created_by are mandatory")
        if not price_per_room_night:
            raise ValueError("Price Per Room/Per Night: is mandatory "
                             "(ask Shri; never default to the system rate)")
        total = (float(price_per_room_night) * int(room_count) * nights
                 if price_per_room_night else None)
        plan = {"guest": guest_name, "checkin": checkin, "checkout": checkout,
                "nights": nights, "room_id": room_id, "rooms": int(room_count),
                "adults_per_room": int(adults_per_room), "meal": "EP",
                "price_per_room_night_gst_inclusive": price_per_room_night,
                "total": total, "received": float(received),
                "collection": "Bank Transfer", "source": source,
                "created_by": created_by, "dry_run": not confirm}
        if not confirm:
            return plan
        ids = self._ids(); regid = ids.get("regid", "")
        # pricing (all room categories, selected one with roomval rows)
        rooms_payload = []
        for room in self.room_options():
            if str(room["value"]) == str(room_id):
                rooms_payload.append({
                    "roomId": str(room_id), "roomCount": str(room_count),
                    "roomval": [{"adults": str(adults_per_room), "child": "0",
                                 "infant": "0", "meal": "1", "cost": None,
                                 "totalcost": None, "room_assign": ""}
                                for _ in range(int(room_count))]})
            else:
                rooms_payload.append({"roomId": str(room["value"]),
                                      "roomCount": "0", "roomval": []})
        payload = {"regid": int(regid), "checkin": checkin, "checkout": checkout,
                   "discount": 0, "rooms": rooms_payload,
                   "customeTax": "inclusive" if total else "",
                   "customeTaxA": str(int(total)) if total else ""}
        req = urllib.request.Request(
            "https://asiatech.in/book_now/ajaxfolder/rates_check_all.php",
            data=json.dumps(payload).encode())
        req.add_header("User-Agent", USER_AGENT)
        req.add_header("Referer", urllib.parse.urljoin(BASE, "reservationcreation"))
        req.add_header("X-Requested-With", "XMLHttpRequest")
        with self.opener.open(req, timeout=30) as resp:
            sendata = json.loads(resp.read().decode("utf-8", "replace"))
        if total and float((sendata.get("custome") or {}).get("customeAmount") or 0) != total:
            raise RuntimeError(f"custom pricing mismatch: {sendata.get('custome')}")
        payable = total or float(sendata.get("total_payble") or 0)
        # guest search / create
        guest_id = None
        for term in (guest_phone, guest_name):
            resp = self._post("new_reservation_ajax/GuestData.php",
                              {"regid": regid, "guestText": term},
                              "reservationcreation")
            try:
                found = json.loads(resp)
            except json.JSONDecodeError:
                found = []
            if found:
                guest_id = found[0]["id"]; break
        if not guest_id:
            html, _ = self.get("reservationcreation")
            m = re.search(r'id="modalGuest".*?id="modalAgent"', html, re.S)
            segment = m.group(0) if m else html
            defaults = {}
            for im in re.finditer(r'<(input|select|textarea)\b([^>]*)>', segment, re.I):
                attrs = dict(re.findall(r'([\w-]+)\s*=\s*"([^"]*)"', im.group(2)))
                if attrs.get("name") and attrs["name"] not in defaults:
                    defaults[attrs["name"]] = attrs.get("value", "")
            for sm in re.finditer(r'<select[^>]*name="([^"]*)"[^>]*>(.*?)</select>',
                                  segment, re.S):
                opts = re.findall(r'<option value="([^"]*)"', sm.group(2))
                if opts:
                    defaults[sm.group(1)] = opts[0]
            defaults.update({"guestName": guest_name, "guestMobile": guest_phone,
                             "guestEmail": guest_email, "contryCode": "+91",
                             "regid": regid})
            resp = self._post("new_reservation_ajax/AddGuest.php", defaults,
                              "reservationcreation")
            guest_data = json.loads(resp)
            if guest_data.get("status") != "success":
                raise RuntimeError(f"guest creation failed: {resp[:300]}")
            guest_id = guest_data["client_id"]
        source_map = {"walk-in": "1", "by-phone": "2", "by-email": "3",
                      "others": "4", "booking-engine": "50"}
        sendata["bokSource"] = {
            "bookingSource": "1",
            "bookingSourceType": source_map.get(source, source),
            "GuestDetails": str(guest_id), "SpecialItem": ""}
        received = float(received)
        if received <= 0:
            paymentst, amnt_type, cstamt = "1", "0", str(int(payable))
        elif received < payable:
            paymentst, amnt_type, cstamt = "0", "1", str(int(received))
        else:
            paymentst, amnt_type, cstamt = "0", "0", str(int(received))
        sendata["finaldata"] = {
            "bookingStatus": "1", "paymentst": paymentst, "collctype": "3",
            "amntType": amnt_type, "cstamt": cstamt,
            "paymentRef": "Bank Transfer", "internalRef": "",
            "createdBy": created_by}
        result = self.api_call(
            "new_reservation_ajax/HooksReservationCreation.php?restype=1",
            json_payload=sendata, referer_path="reservationcreation")
        plan.update({"guest_id": guest_id, "total_payable": payable,
                     "balance": payable - received, "result": result})
        return plan

    def create_booking_from_format(self, text, confirm=False):
        """Create a booking from the set intake format text.

        Room Type is a name (e.g. "Deluxe Room") resolved to its ID.
        Source is fixed Walk-in; EP/GST-inclusive/Bank Transfer/empty
        special requests are fixed by create_booking's standing rules.
        Dry-run by default; sends only with confirm=True.
        """
        values = parse_booking_format(text)
        room_name = values["Room Type"].strip().lower()
        room_id = None
        for room in self.room_options():
            if room["label"].strip().lower() == room_name:
                room_id = room["value"]; break
        if room_id is None:
            raise ValueError(f"Room Type not found: {values['Room Type']!r}")
        return self.create_booking(
            values["Guest Name"], values["Guest Email"],
            values["Guest Number"], values["Created By"],
            _format_date(values["Check-in"]), _format_date(values["Check-out"]),
            room_id, int(_format_number(values["Number of Rooms"])),
            int(_format_number(values["Adults Per Room"])),
            price_per_room_night=_format_number(values["Price Per Room/Per Night"]),
            received=_format_number(values["Received Amount"]),
            source="walk-in", confirm=confirm)

    def cancel_booking(self, booking_id, cancelled_by, charge="",
                       reason="", confirm=False):
        """Cancel a booking, verified live 2026-12-30.

        POST new_reservation_ajax/HooksReservationCreation.php?restype=3
        JSON {booking_id, cancel_time, cancelledBy, cancelcharge, canceltext}
        Response "success". Dry-run by default.
        """
        from datetime import datetime
        payload = {"booking_id": booking_id,
                   "cancel_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                   "cancelledBy": cancelled_by,
                   "cancelcharge": str(charge), "canceltext": reason}
        if not confirm:
            return {"dry_run": True, "endpoint":
                    "new_reservation_ajax/HooksReservationCreation.php?restype=3",
                    "payload": payload}
        return self.api_call(
            "new_reservation_ajax/HooksReservationCreation.php?restype=3",
            json_payload=payload, referer_path="showbooking")

    # ------------------------------------------------------------- writes
    # Every write method is dry-run by default in the CLI: it returns the
    # exact endpoint + payload and only sends when confirm=True.
    def write_call(self, endpoint, data=None, json_payload=None,
                   referer_path="index", confirm=False):
        plan = {"endpoint": endpoint, "method": "POST",
                "data": data, "json": json_payload, "dry_run": not confirm}
        if not confirm:
            return plan
        plan["result"] = self.api_call(endpoint, data=data,
                                       json_payload=json_payload,
                                       referer_path=referer_path)
        return plan

    def inventory_update(self, category, date_from, date_to, rooms,
                         update_type="inventory", confirm=False):
        ids = self._ids()
        return self.write_call(
            "cm-ajax/cm-inventory/bulk-inventory.php",
            data={"startdate": date_from, "enddate": date_to,
                  "ar_regid1": ids.get("regid", ""), "bs2_id": category,
                  "bs1_id1": ids.get("bs1_id", ""), "inventory": rooms,
                  "type": update_type},
            referer_path="inv-calendar", confirm=confirm)

    def inventory_sync(self, room_ids, channel_ids, date_from, date_to,
                       confirm=False):
        ids = self._ids()
        return self.write_call(
            "cm-ajax/cm-inventory/sync-inventory.php",
            data={"startdate": date_from, "enddate": date_to,
                  "ar_regid1": ids.get("regid", ""),
                  "bs2_id": ",".join(room_ids), "totalc": "",
                  "ckchannel": ",".join(channel_ids),
                  "bs1_id1": ids.get("bs1_id", "")},
            referer_path="inv-calendar", confirm=confirm)

    def discount_create(self, name, discount, date_from, date_to, confirm=False):
        ids = self._ids()
        return self.write_call(
            "ajaxrequest/discountotas.php",
            data={"promotionname": name, "promotiondiscount": discount,
                  "promotionstartdate": date_from, "promotionenddate": date_to,
                  "regid": ids.get("regid", "")},
            referer_path="index", confirm=confirm)

    def booking_action(self, action, data=None, json_payload=None, confirm=False):
        """Preset write endpoints. Payload shapes beyond the endpoint were
        captured from UI JS; supply exact fields via data/json_payload."""
        presets = {
            "cancel": "new_reservation_ajax/CancelBooking.php",
            "confirm-fdr-ota": "new_reservation_ajax/ConfirmBookingFDROTA.php",
            "send-voucher": "new_reservation_ajax/SendVoucher.php",
            "create-reservation": "new_reservation_ajax/HooksReservationCreation.php?restype=1",
            "hold-confirm": "ajaxrequest/booking-edit.php",
            "checkin": "ajaxrequest/bookings-featurs.php",
            "checkout": "ajaxrequest/bookings-featurs.php",
            "change-payment-type": "new_reservation_ajax/ChangePaymentType.php",
            "rate-inc-dec": "cm-ajax/cm-rate/ratecal_modal_inc_dec_update.php",
            "rate-sync": "cm-ajax/cm-rate/ratecal_modal_sync_update.php",
        }
        if action not in presets:
            raise ValueError(f"action must be one of {sorted(presets)}")
        return self.write_call(presets[action], data=data,
                               json_payload=json_payload,
                               referer_path="showbooking", confirm=confirm)


def redact_text_lines(lines, show_pii=False):
    if show_pii:
        return lines
    out = []
    for line in lines:
        line = re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", "[email]", line)
        line = re.sub(r"(?<![\w\-])(\+91[\s\-]?)?[6-9]\d{9}(?!\d)", "[phone]", line)
        out.append(line)
    return out


# ---------------------------------------------------------------- extraction
def redact_tables(tables, show_pii):
    if show_pii:
        return tables
    out = []
    for table in tables:
        if not table:
            continue
        header_idx, pii_cols = 0, set()
        for i, row in enumerate(table[:3]):
            cols = {j for j, h in enumerate(row)
                    if is_pii_header(h)}
            if cols:
                header_idx, pii_cols = i, cols
                break
        out.append([
            [("[redacted]" if i in pii_cols and r > header_idx and cell else cell)
             for i, cell in enumerate(row)]
            for r, row in enumerate(table)
        ])
    return out


def dashboard_stats(page: PageParser) -> dict[str, str]:
    labels = [
        "Today's Bookings", "Today's Earning", "Today's Check Out",
        "Today's Check In", "Bookings", "Earning",
    ]
    stats: dict[str, str] = {}
    lines = page.text_lines
    for i, line in enumerate(lines):
        for label in labels:
            if line.lower() == label.lower() and label not in stats:
                # Value is usually the neighbouring numeric line.
                for j in (i - 1, i + 1, i - 2, i + 2):
                    if 0 <= j < len(lines) and re.search(r"\d", lines[j]) \
                            and lines[j].lower() not in [x.lower() for x in labels]:
                        stats[label] = lines[j]
                        break
    return stats


def availability_cells(page: PageParser) -> list[dict]:
    cells = []
    pattern = re.compile(r"^inv_(\d+)_(\d{4})(\d{2})(\d{2})$")
    for form in page.forms:
        for inp in form["inputs"]:
            m = pattern.match(inp["name"] or "")
            if m:
                cells.append({
                    "room_category_id": m.group(1),
                    "date": f"{m.group(2)}-{m.group(3)}-{m.group(4)}",
                    "available": inp["value"],
                })
    return cells


def discover_page(page: PageParser) -> dict:
    """Structure-only dump for finishing the API map. No field values, so no
    tokens/CSRF values or guest data can leak through this output."""
    forms = []
    for form in page.forms:
        if form.get("_loose"):
            continue
        forms.append({
            "action": form["action"],
            "method": form["method"],
            "inputs": [{"name": i["name"], "id": i.get("id", ""), "type": i["type"]}
                       for i in form["inputs"]],
            "selects": [{"name": s["name"], "id": s.get("id", ""),
                         "options": [o["value"] for o in s["options"]]}
                        for s in form["selects"]],
        })
    endpoints = set()
    for script in page.inline_scripts:
        for m in re.finditer(r"""['"]([^'"]{2,200})['"]""", script):
            s = m.group(1)
            if any(k in s for k in ("booking_engine", "hooks.asiatech", "/api/",
                                    "ajax", ".php")) and " " not in s:
                # Drop anything token-like: long opaque strings.
                if re.fullmatch(r"[A-Za-z0-9_\-]{40,}", s):
                    continue
                endpoints.add(s)
    return {
        "forms": forms,
        "script_srcs": page.script_srcs,
        "inline_endpoint_strings": sorted(endpoints),
    }


# ---------------------------------------------------------------- CLI
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=[
        "login-check", "dashboard", "bookings", "booking-detail", "booking-logs",
        "availability", "inventory", "rooms", "rate-plans", "rates",
        "earnings", "revenue", "occupancy", "payments", "administration",
        "inventory-logs", "rate-logs", "analytics", "discounts", "lookup",
        "report", "discover", "api",
        "inventory-update", "inventory-sync", "discount-create", "booking-action", "create-booking", "cancel-booking"])
    ap.add_argument("report_name", nargs="?",
                    help="report path, e.g. occupancy_report, revenue_report")
    ap.add_argument("--from", dest="date_from", help="DD-MM-YYYY")
    ap.add_argument("--to", dest="date_to", help="DD-MM-YYYY")
    ap.add_argument("--date", help="date, DD-MM-YYYY")
    ap.add_argument("--checkin", help="check-in date, DD-MM-YYYY")
    ap.add_argument("--checkout", help="check-out date, DD-MM-YYYY")
    ap.add_argument("--view", default="booking-date",
                    help="bookings view: booking-date|stay|checkin|checkout")
    ap.add_argument("--page", default="1")
    ap.add_argument("--status", default="0", help="booking status code, 0=all")
    ap.add_argument("--search", default="")
    ap.add_argument("--id", dest="obj_id", default="", help="booking/order id")
    ap.add_argument("--room", default="", help="room category value (see rooms)")
    ap.add_argument("--plan", default="", help="meal/rate plan value (see rate-plans)")
    ap.add_argument("--channel-room-id", default="")
    ap.add_argument("--metric", default="reneue",
                    help="revenue metric: reneue|bookingcount|roomnight|All")
    ap.add_argument("--date-type", default="0",
                    help="revenue: 0=booking date 1=check-in; analytics: booking|checkin|checkout|stay")
    ap.add_argument("--ota", default="")
    ap.add_argument("--kind", default="rooms", help="lookup kind: users|channels|rooms")
    ap.add_argument("--category", default="")
    ap.add_argument("--rooms-count", default="")
    ap.add_argument("--type", dest="obj_type", default="inventory")
    ap.add_argument("--action", default="", help="booking-action preset name")
    ap.add_argument("--endpoint", default="", help="api command endpoint path")
    ap.add_argument("--data", default="", help="form data as k=v,k2=v2")
    ap.add_argument("--json", dest="json_data", default="", help="JSON payload string")
    ap.add_argument("--guest-name", default="")
    ap.add_argument("--guest-email", default="")
    ap.add_argument("--guest-phone", default="")
    ap.add_argument("--created-by", default="")
    ap.add_argument("--rooms", type=int, default=1)
    ap.add_argument("--adults-per-room", type=int, default=2)
    ap.add_argument("--price", type=float, default=None,
                    help="price per room per night, GST-inclusive")
    ap.add_argument("--received", type=float, default=0)
    ap.add_argument("--source", default="walk-in")
    ap.add_argument("--format-file", default="",
                    help="file with the set booking format text")
    ap.add_argument("--cancelled-by", default="")
    ap.add_argument("--charge", default="")
    ap.add_argument("--reason", default="")
    ap.add_argument("--format-stdin", action="store_true",
                    help="read the set booking format text from stdin")
    ap.add_argument("--confirm", action="store_true",
                    help="actually send a write command (default is dry-run)")
    ap.add_argument("--show-pii", action="store_true",
                    help="do not redact guest name/phone/email columns")
    args = ap.parse_args()

    username = os.environ.get("ASIATECH_USERNAME")
    password = os.environ.get("ASIATECH_PASSWORD")
    if not username or not password:
        print("Set ASIATECH_USERNAME and ASIATECH_PASSWORD in the environment first.",
              file=sys.stderr)
        return 2
    client = AsiaTechClient(username, password,
                            role=os.environ.get("ASIATECH_ROLE", "User"))
    if args.command == "discover":
        result: dict[str, dict] = {}
        _, login_html = client._request(urllib.parse.urljoin(BASE, "login"))
        result["login"] = discover_page(parse_page(login_html))
        dashboard_html = client.login()
        result["index"] = discover_page(parse_page(dashboard_html))
        for path in ("showbooking", "inv-calendar", "rate-calendar",
                     "reservationcreation", "revenue_report", "occupancy_report"):
            try:
                _, page = client.get(path)
                result[path] = discover_page(page)
            except RuntimeError as e:
                result[path] = {"error": str(e)}
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    dashboard_html = client.login()

    if args.command == "login-check":
        print(json.dumps({"login": "ok", "landed_on": client.last_url}, indent=2))
    elif args.command == "dashboard":
        print(json.dumps(client.dashboard(), indent=2, ensure_ascii=False))
    elif args.command == "bookings":
        result = client.bookings_list(args.date_from or "", args.date_to or "",
                                      view=args.view, page_number=args.page,
                                      status=args.status, search=args.search,
                                      booking_id=args.obj_id,
                                      show_pii=args.show_pii)
        print(json.dumps(result, indent=2, ensure_ascii=False))
    elif args.command == "booking-detail":
        print(json.dumps(client.booking_detail(args.obj_id, args.show_pii),
                         indent=2, ensure_ascii=False))
    elif args.command == "booking-logs":
        print(json.dumps(client.booking_logs(args.obj_id), indent=2, ensure_ascii=False))
    elif args.command == "lookup":
        print(json.dumps(client.lookup(args.kind, args.search), indent=2, ensure_ascii=False))
    elif args.command == "availability":
        print(json.dumps(client.availability(args.checkin or args.date_from,
                                             args.checkout or args.date_to),
                         indent=2, ensure_ascii=False))
    elif args.command == "inventory":
        print(json.dumps(client.inventory(args.date or args.date_from),
                         indent=2, ensure_ascii=False))
    elif args.command == "rooms":
        print(json.dumps(client.room_options(), indent=2, ensure_ascii=False))
    elif args.command == "rate-plans":
        print(json.dumps(client.rate_plans(args.room, args.channel_room_id),
                         indent=2, ensure_ascii=False))
    elif args.command == "rates":
        print(json.dumps(client.rates(args.room, args.plan,
                                      args.date or args.date_from,
                                      args.channel_room_id),
                         indent=2, ensure_ascii=False))
    elif args.command == "revenue":
        print(json.dumps(client.revenue(args.date_from, args.date_to,
                                        metric=args.metric,
                                        date_type=args.date_type),
                         indent=2, ensure_ascii=False))
    elif args.command == "occupancy":
        print(json.dumps(client.occupancy(args.date or args.date_from),
                         indent=2, ensure_ascii=False))
    elif args.command == "payments":
        print(json.dumps(client.payments(args.date_from, args.date_to, args.page),
                         indent=2, ensure_ascii=False))
    elif args.command == "administration":
        print(json.dumps(client.administration(args.date_from, args.date_to, args.page),
                         indent=2, ensure_ascii=False))
    elif args.command == "inventory-logs":
        print(json.dumps(client.inventory_logs(args.date_from, args.date_to,
                                               room_cat=args.category, ota=args.ota),
                         indent=2, ensure_ascii=False))
    elif args.command == "rate-logs":
        print(json.dumps(client.rate_logs(args.date_from, args.date_to,
                                          room_id=args.room, ota=args.ota),
                         indent=2, ensure_ascii=False))
    elif args.command == "analytics":
        print(json.dumps(client.analytics(args.date_from, args.date_to,
                                          date_type=args.date_type if args.date_type in
                                          ("booking", "checkin", "checkout", "stay") else "booking",
                                          ota=args.ota or "All"),
                         indent=2, ensure_ascii=False))
    elif args.command == "discounts":
        print(json.dumps(client.discounts(), indent=2, ensure_ascii=False))
    elif args.command == "api":
        form_data = dict(pair.split("=", 1) for pair in args.data.split(",") if "=" in pair) or None
        json_payload = json.loads(args.json_data) if args.json_data else None
        print(json.dumps(client.api_call(args.endpoint, data=form_data,
                                         json_payload=json_payload),
                         indent=2, ensure_ascii=False))
    elif args.command == "inventory-update":
        print(json.dumps(client.inventory_update(
            args.category, args.date_from, args.date_to, args.rooms_count,
            update_type=args.obj_type, confirm=args.confirm),
            indent=2, ensure_ascii=False))
    elif args.command == "inventory-sync":
        print(json.dumps(client.inventory_sync(
            [x for x in args.category.split(",") if x],
            [x for x in args.ota.split(",") if x],
            args.date_from, args.date_to, confirm=args.confirm),
            indent=2, ensure_ascii=False))
    elif args.command == "discount-create":
        print(json.dumps(client.discount_create(
            args.search, args.rooms_count, args.date_from, args.date_to,
            confirm=args.confirm), indent=2, ensure_ascii=False))
    elif args.command == "booking-action":
        form_data = dict(pair.split("=", 1) for pair in args.data.split(",") if "=" in pair) or None
        json_payload = json.loads(args.json_data) if args.json_data else None
        print(json.dumps(client.booking_action(
            args.action, data=form_data, json_payload=json_payload,
            confirm=args.confirm), indent=2, ensure_ascii=False))
    elif args.command == "cancel-booking":
        print(json.dumps(client.cancel_booking(
            args.obj_id, args.cancelled_by, charge=args.charge,
            reason=args.reason, confirm=args.confirm),
            indent=2, ensure_ascii=False))
    elif args.command == "create-booking" and (args.format_file or args.format_stdin):
        import pathlib as _pl
        text = (_pl.Path(args.format_file).read_text() if args.format_file
                else sys.stdin.read())
        print(json.dumps(client.create_booking_from_format(
            text, confirm=args.confirm), indent=2, ensure_ascii=False))
    elif args.command == "create-booking":
        print(json.dumps(client.create_booking(
            args.guest_name, args.guest_email, args.guest_phone, args.created_by,
            args.checkin or args.date_from, args.checkout or args.date_to,
            args.room, args.rooms, args.adults_per_room,
            price_per_room_night=args.price, received=args.received,
            source=args.source, confirm=args.confirm),
            indent=2, ensure_ascii=False))
    elif args.command == "earnings":
        if not args.date:
            print("earnings command needs --date DD-MM-YYYY", file=sys.stderr)
            return 2
        print(json.dumps(client.earnings(args.date), indent=2, ensure_ascii=False))
    elif args.command == "report":
        if not args.report_name:
            print("report command needs a report path, e.g. occupancy_report", file=sys.stderr)
            return 2
        if args.date_from and args.date_to:
            page = client.submit_report(args.report_name, args.date_from, args.date_to)
        else:
            _, page = client.get(args.report_name)
        print(json.dumps({"tables": redact_tables(page.tables, args.show_pii)},
                         indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
