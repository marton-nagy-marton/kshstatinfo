"""Low-level Statinfo scraping flow.

This is the verified flow from ``ksh_statinfo.py`` (2026-12-09, live site),
repackaged with an injectable session so tests can run it against
captured pages:

1. ``GET QueryServlet?ha=<code>`` -> haDetails.jsp, submit ``tab.show.button``
2. ``POST haViewer.jsp`` with ``toolbar01.loadButton.x/y = 30``
3. Upload the built ``.ssq`` via the form with file input ``loadQueryName``
4. Check the result page (Statinfo error cell / rendered-cell count)
5. ``GET Print?cube=01&type=0`` (CSV on the live site) or ``type=2`` (.xlsx)

Fixes carried over from the verification (see ``notes/verification_fix.md``
in the workspace):
- FIX 6: no ``id="renderedCells"`` exists live; the cell count is the
  "Megjelenített cellák száma:" label's sibling cell ("N / 40000").
- FIX 7: ``Print?type=0`` returns CSV (``text/plain; charset=windows-1250``,
  ``;``-separated, cp1250), not .xls; auto-detected by Content-Type or
  by sniffing.
- Form lookup by submit-button *name*, upload form by the file input
  named ``loadQueryName``, error cell matched by class *containing*
  ``errorMessage``, and bytes parsed with BeautifulSoup so the page's
  own charset is honoured.
"""
import csv
import io
import re
import time
from datetime import datetime
from io import BytesIO

import pandas as pd
import requests
from bs4 import BeautifulSoup
from urllib.parse import urljoin

from .errors import ScrapingError

BASE = "https://statinfo.ksh.hu/Statinfo"
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; KSHStatinfoScraper-py/0.1)"}
CELL_LIMIT = 40_000


def _parse_axis(sel):
    """Port of R rowcolparser(). sel: str | list[list[str]]"""
    if isinstance(sel, str):
        sel = [[sel]]
    n = len(sel)
    if n == 1:
        return ",".join("{" + ",".join(x) + "}" for x in sel)
    if n == 2:
        return f"CrossJoin({{{', '.join(sel[0])}}}, {{{', '.join(sel[1])}}})"
    prefix = ", ".join(f"CrossJoin({{{', '.join(x)}}}" for x in sel[:-2])
    return (
        f"{prefix}, CrossJoin({{{', '.join(sel[-2])}}}, {{{', '.join(sel[-1])}}})"
        + ")" * (n - 2)
    )


def _collect_form_data(form):
    data = {}
    for inp in form.find_all("input"):
        name = inp.get("name")
        if not name:
            continue
        typ = (inp.get("type") or "text").lower()
        if typ in ("submit", "button", "image", "file"):
            continue
        if typ in ("checkbox", "radio") and not inp.has_attr("checked"):
            continue
        data[name] = inp.get("value", "")
    for sel in form.find_all("select"):
        name = sel.get("name")
        if not name:
            continue
        opt = sel.find("option", selected=True) or sel.find("option")
        if opt is not None:
            data[name] = opt.get("value", opt.text)
    for ta in form.find_all("textarea"):
        if ta.get("name"):
            data[ta.get("name")] = ta.text
    return data


def _request_with_retry(session, method, url, timeout, retries=2, **kw):
    """One request with up to ``retries`` retries on timeout/connection
    errors and 5xx (backoff 10 s, 20 s, ...). 429/403 raise immediately
    and are never retried."""
    for attempt in range(1, retries + 2):
        try:
            resp = session.request(method, url, timeout=timeout, **kw)
            if resp.status_code >= 500 and attempt <= retries:
                time.sleep(10 * attempt)
                continue
            resp.raise_for_status()
            return resp
        except requests.exceptions.RequestException as exc:
            if isinstance(exc, requests.exceptions.HTTPError):
                raise
            if attempt <= retries:
                time.sleep(10 * attempt)
                continue
            raise
    raise ScrapingError(f"request failed: {method} {url}")


def _soup(content):
    # The site's pages are UTF-8, but some templates (notably the
    # error.jsp page) declare a legacy charset in <meta>, and letting
    # BeautifulSoup honour it mojibakes Hungarian text
    # ("Nem sikerÃ¼lt..."), which breaks message classification.
    # Decode as UTF-8 when the bytes are valid UTF-8; genuine
    # ISO-8859-2/cp1250 Hungarian bytes are not valid UTF-8 and fall
    # through to BeautifulSoup's charset handling.
    if isinstance(content, (bytes, bytearray)):
        try:
            content = bytes(content).decode("utf-8")
        except UnicodeDecodeError:
            pass
    return BeautifulSoup(content, "html.parser")


def _submit_by_button(session, soup, url, submit_name, timeout=120, retries=2):
    for form in soup.find_all("form"):
        submit = form.find(
            lambda t: t.name in ("input", "button") and t.get("name") == submit_name
        )
        if submit is None:
            continue
        action = urljoin(url, form.get("action") or url)
        data = _collect_form_data(form)
        if submit.get("name"):
            data[submit.get("name")] = submit.get("value", "")
        method = (form.get("method") or "get").lower()
        if method == "post":
            resp = _request_with_retry(
                session, "post", action, timeout, retries, data=data
            )
        else:
            resp = _request_with_retry(
                session, "get", action, timeout, retries, params=data
            )
        return resp
    raise ScrapingError(f"Form with submit button {submit_name!r} not found")


def _check_error_page(resp, code):
    """Raise with the server's message on an error/denial page.

    Without this, a cube whose detail page is an error page (e.g.
    RD1A01's database failure) surfaces as a misleading
    "form with submit button 'tab.show.button' not found".
    """
    text = re.sub(r"\s+", " ",
                  _soup(resp.content).get_text(" ", strip=True)).strip()
    if ("error.jsp" in getattr(resp, "url", "")
            or "nincs engedélyezve" in text
            or "Nem sikerült csatlakozni az adatbázishoz" in text
            or "Adatbázis hiba" in text):
        raise ScrapingError(
            f"Statinfo error page for {code} ({resp.url}): "
            f"{text[:200]!r}. Server-side failure; retry later or "
            "check the cube with cube_reachable().")


def _check_result_page(html_content):
    """Raise on Statinfo error / no-data. Returns None on success."""
    soup = _soup(html_content)
    if "nincs engedélyezve" in soup.get_text(" ", strip=True):
        raise ScrapingError(
            "Statinfo error: Az adatkör nincs engedélyezve!")
    err = soup.find(class_=lambda c: c and "errorMessage" in c)
    if err is not None:
        raise ScrapingError(f"Statinfo error: {err.get_text(strip=True)}")
    # FIX 6 (live site, 2026-12-09): no id="renderedCells" exists. The
    # count is plain text: a <td> "Megjelenített cellák száma:" followed
    # by a sibling <td> "N / 40000" (N rendered cells of a 40,000 max).
    label = None
    for td in soup.find_all(["td", "th"]):
        # Leaf cell only: an ancestor <td> contains the whole page.
        if td.find(["td", "th"]) is None and "Megjelen" in td.get_text() and "sz" in td.get_text():
            label = td
            break
    if label is not None:
        sibling = label.find_next_sibling(["td", "th"])
        text = sibling.get_text() if sibling is not None else ""
        m = re.search(r"(\d+)\s*/", text)
        if m:
            if int(m.group(1)) == 0:
                raise ScrapingError(
                    f"No data returned (rendered cells = 0): {text.strip()!r}"
                )
            return None
        raise ScrapingError(
            f"Cell count label found but no count parsed: {text.strip()!r}"
        )
    # Legacy fallback: the id the R code expected (never seen live).
    cell = soup.find("td", id="renderedCells")
    if cell is None:
        return None
    text = cell.get_text()
    m = re.search(r"sz[áa]ma\D*(\d+)", text, flags=re.IGNORECASE)
    if m:
        if int(m.group(1)) == 0:
            raise ScrapingError(
                f"No data returned (rendered cells = 0): {text.strip()!r}"
            )
        return None
    if re.search(r"sz[áa]ma", text, flags=re.IGNORECASE):
        raise ScrapingError(f"No cell count found, assuming no data: {text.strip()!r}")
    return None


def _frame_from_export_rows(rows):
    """Build a DataFrame from raw Print-export rows.

    Export layout: title, subtitle, blank, ``(fixed dimensions)``,
    blank, then one header row per column level, then the
    row-dimension/value header row, then data. The number of
    column-header rows grows with the number of column levels, so
    a fixed ``skiprows=6`` misreads multi-level column queries
    (live KA0130 flow x indicator export, 2026-12-12: pandas
    "Expected 3 fields in line 9, saw 5"). Detect the header row
    instead: the first row at/after the metadata block with the
    export's full width and a non-empty first field (column-level
    header rows leave the row-dimension fields blank).
    """
    rows = [list(r) for r in rows]
    width = max((len(r) for r in rows), default=0)
    if width == 0:
        raise ScrapingError("Print export contains no rows")

    def _text(v):
        if v is None:
            return ""
        s = str(v)
        return "" if s == "nan" else s

    header_at = None
    for start in (5, 0):
        for i in range(start, len(rows)):
            if len(rows[i]) == width and _text(rows[i][0]).strip():
                header_at = i
                break
        if header_at is not None:
            break
    if header_at is None:
        raise ScrapingError(
            "Print export header row not found "
            f"(width={width}, rows={len(rows)})")
    columns = [
        _text(v) if _text(v).strip() else f"Unnamed: {j}"
        for j, v in enumerate(rows[header_at])
    ]
    # Mangle duplicate header names like read_csv did (name,
    # name.1, ...): exports repeat names when two column-level
    # combinations share a label (live KDA32_W, 2026-12-12).
    seen = {}
    mangled = []
    for col in columns:
        n = seen.get(col, 0)
        seen[col] = n + 1
        mangled.append(col if n == 0 else f"{col}.{n}")
    data = []
    for r in rows[header_at + 1:]:
        padded = [_text(v) for v in r] + [""] * (width - len(r))
        data.append(padded[:width])
    df = pd.DataFrame(data, columns=mangled)
    # Mimic read_csv type inference for value columns: convert a
    # column to numeric when every non-empty cell parses. Iterate
    # by position — duplicate names are mangled above, but
    # positional access stays correct regardless.
    for j in range(df.shape[1]):
        series = df.iloc[:, j]
        numeric = _numeric_column(series)
        if numeric is not None:
            df.isetitem(j, numeric)
        else:
            df.isetitem(j, series.where(series != "",
                                        other=float("nan")))
    return df


def _numeric_column(series):
    """Numeric version of an export column, or None if not numeric.

    Hungarian exports write decimals with a comma (``108,5``) and may
    group thousands with spaces or dots (``1 234 567,89`` /
    ``1.234.567,89``); plain ``pd.to_numeric`` leaves those as strings
    (live KE1013 price indices, 2026-12-12). A column converts only
    when every non-empty cell matches the numeric pattern, so member
    names containing commas are never mangled.
    """
    non_empty = series[series != ""]
    if not len(non_empty):
        return None
    pattern = r"-?\d[\d \u00a0.]*(,\d+)?|-?\d+(\.\d+)?"
    if not non_empty.str.fullmatch(pattern).all():
        return None
    cleaned = (series.str.replace("[ \u00a0]", "", regex=True)
               .str.replace(r"\.(?=\d{3}(,|$))", "", regex=True)
               .str.replace(",", ".", regex=False))
    numeric = pd.to_numeric(cleaned.where(series != ""), errors="coerce")
    if numeric[series != ""].isna().any():
        return None
    return numeric


def _read_print_csv(content):
    text = content.decode("cp1250")
    rows = list(csv.reader(io.StringIO(text), delimiter=";"))
    return _frame_from_export_rows(rows)


def _read_print_impl(content, content_type=None):
    """Auto-detect the Print export format and parse it to a DataFrame.

    OLE .xls -> xlrd, ZIP .xlsx -> openpyxl, CSV (live ``type=0``,
    ``;``-separated cp1250), HTML -> ``read_html``. The header row
    is detected, not assumed at a fixed offset (see
    :func:`_frame_from_export_rows`).
    """
    if content[:4] == b"\xD0\xCF\x11\xE0":
        raw = pd.read_excel(BytesIO(content), sheet_name=0, header=None,
                            engine="xlrd")
        return _frame_from_export_rows(raw.values.tolist())
    if content[:2] == b"PK":
        raw = pd.read_excel(BytesIO(content), sheet_name=0, header=None,
                            engine="openpyxl")
        return _frame_from_export_rows(raw.values.tolist())
    # FIX 7: CSV export (type=0 on the live site). Detect by Content-Type
    # text/plain, or by sniffing: decodable cp1250 text whose first lines
    # are ';'-separated.
    ctype = (content_type or "").split(";")[0].strip().lower()
    if ctype == "text/html" or content.lstrip()[:1] == b"<":
        raise ScrapingError(
            "Print endpoint returned HTML, not a spreadsheet. "
            f"First 500 bytes: {content[:500]!r}")
    if ctype.startswith("text/"):
        return _read_print_csv(content)
    stripped = content.lstrip()[:200].lower()
    if stripped.startswith(b"<html") or stripped.startswith(b"<table") or b"<html" in content[:2000].lower():
        try:
            tables = pd.read_html(BytesIO(content), header=None)
            if tables:
                return _frame_from_export_rows(tables[0].values.tolist())
        except Exception:
            pass
        raise ScrapingError(
            "Print endpoint returned HTML, not a spreadsheet. "
            f"First 500 bytes: {content[:500]!r}"
        )
    try:
        sample = content.decode("cp1250")
        first_lines = [ln for ln in sample.splitlines() if ln.strip()][:10]
        # Title/subtitle lines carry no ';'; the header line (row 7) does.
        if first_lines and sum(";" in ln for ln in first_lines) >= 2:
            return _read_print_csv(content)
    except UnicodeDecodeError:
        pass
    raise ScrapingError(
        f"Unknown Print format, magic={content[:8]!r}. First 200 bytes: {content[:200]!r}"
    )


def _read_print(content, content_type=None):
    """_read_print_impl with parser failures wrapped as ScrapingError."""
    try:
        return _read_print_impl(content, content_type)
    except ScrapingError:
        raise
    except Exception as exc:
        raise ScrapingError(
            f"Could not parse Print export ({type(exc).__name__}: "
            f"{exc}). First 200 bytes: {content[:200]!r}") from exc


def clean_result(df):
    """Drop artefacts of the export format from a parsed Print table.

    The CSV export ends every line with a trailing ``;``, which pandas
    reads as an all-NaN column (``Unnamed: N``). Drop all-NaN columns
    and all-NaN rows; they carry no data.
    """
    df = df.dropna(axis=1, how="all").dropna(axis=0, how="all")
    df = df.reset_index(drop=True)
    return df


def build_ssq(code, column, row):
    column_parsed = _parse_axis(column)
    row_parsed = _parse_axis(row)
    return (
        "## Statinfo Saved Query ##\n"
        f"Cube: {code}\n"
        f"MDX: SELECT {column_parsed} ON COLUMNS, {row_parsed} ON ROWS \n"
        f"Date: {datetime.now().strftime('%Y.%m.%d. %H:%M')}\n"
        "Language: hu\n"
        "CustomItemOrder: 0;;0\n\n"
    )


def scrape(code, column, row, base=BASE, timeout=120, session=None,
           print_type=0, retries=2, _raw_out=None):
    """scrape with bounded whole-flow retry (see _scrape_once).

    The haViewer step intermittently returns a page without the
    upload form (session state lost upstream; observed repeatedly
    live 2026-12-12) — every individual request succeeds, so
    per-request retries cannot recover. Retry the whole flow up
    to ``retries`` times on that specific failure.

    ``_raw_out`` (internal, for ``get_data(raw_export=...)``): a dict
    filled on success with ``raw`` (the Print export bytes exactly
    as received) and ``ssq`` (the saved-query bytes uploaded). Only
    a successful attempt fills it, so a retried flow never leaves
    a failed attempt's artefacts behind.
    """
    for attempt in range(retries + 1):
        try:
            return _scrape_once(code, column, row, base=base,
                                timeout=timeout, session=session,
                                print_type=print_type, retries=retries,
                                _raw_out=_raw_out)
        except ScrapingError as exc:
            if ("Upload form" not in str(exc)
                    or attempt >= retries):
                raise
            time.sleep(10 * (attempt + 1))


def _scrape_once(code, column, row, base=BASE, timeout=120, session=None,
                 print_type=0, retries=2, _raw_out=None):
    """Run the full Statinfo query flow and return the parsed DataFrame.

    ``column`` / ``row`` are already-resolved MDX axis specs (str or
    list-of-lists of bracketed member codes, e.g. ``"[NTAC001]"`` or
    ``[["[2015]", "[2016]"], ["[N101_1]", "[N101_2]"]]``).
    ``print_type``: 0 = CSV export (live default), 2 = .xlsx export
    (appends methodology footnote rows — they are dropped only if
    all-NaN; real footnote text rows survive and must be handled by
    the caller).
    """
    ssq = build_ssq(code, column, row)
    own_session = session is None
    if own_session:
        session = requests.Session()
        session.headers.update(HEADERS)

    try:
        # 1. Open cube, submit tab.show.button
        resp = _request_with_retry(
            session, "get", f"{base}/QueryServlet?ha={code}", timeout, retries
        )
        _check_error_page(resp, code)
        _submit_by_button(
            session, _soup(resp.content), resp.url, "tab.show.button",
            timeout=timeout, retries=retries,
        )

        # 2. The R code posts only these two fields to haViewer.jsp
        resp3 = _request_with_retry(
            session, "post", f"{base}/haViewer.jsp", timeout, retries,
            data={"toolbar01.loadButton.x": "30",
                  "toolbar01.loadButton.y": "30"},
        )

        # 3. Upload the .ssq — find the form by file input loadQueryName
        soup3 = _soup(resp3.content)
        uploaded = None
        for form in soup3.find_all("form"):
            file_input = form.find("input", {"type": "file", "name": "loadQueryName"})
            if file_input is None:
                continue
            submit = form.find(
                lambda t: t.name in ("input", "button") and t.get("name") == "loadbutton"
            )
            if submit is None:
                continue
            action = urljoin(resp3.url, form.get("action") or resp3.url)
            data = _collect_form_data(form)
            data[submit.get("name")] = submit.get("value", "")
            files = {
                file_input.get("name"): (
                    "query.ssq",
                    ssq.encode("utf-8"),
                    "application/octet-stream",
                )
            }
            uploaded = _request_with_retry(
                session, "post", action, timeout, retries,
                data=data, files=files,
            )
            break
        if uploaded is None:
            raise ScrapingError(
                "Upload form with file input loadQueryName + loadbutton not found"
            )

        # 4. Error / no-data checks
        _check_result_page(uploaded.content)

        # 5. Download Print export
        resp_print = _request_with_retry(
            session, "get", f"{base}/Print?cube=01&type={print_type}",
            timeout, retries,
        )
        df = clean_result(
            _read_print(resp_print.content, resp_print.headers.get("Content-Type"))
        )
        if _raw_out is not None:
            # Only now — the export downloaded AND parsed — record
            # the raw artefacts, byte-identical to what was sent /
            # received (no re-encoding).
            _raw_out["raw"] = bytes(resp_print.content)
            _raw_out["ssq"] = ssq.encode("utf-8")
        return df
    finally:
        if own_session:
            session.close()
