"""
create_drr.py  —  Build the data release report (HTML, plus an optional Word copy)
from an EML metadata XML file, project_metadata.csv, and results_store.json.

Configuration is in the CONFIG block below.  All values can also be overridden
via command-line arguments (run with --help for details).
"""

import argparse
import json
import re
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from html import escape as html_escape
from pathlib import Path

import pandas as pd

# ── User-configurable options ──────────────────────────────────────────────────
CONFIG = {
    # Path to the EML (.xml) metadata file to process
    #"eml_file": "eml/SECN_Pilot_Terrestrial_Vegetation_metadata.xml",
    #"eml_file": "eml/WHMMO_metadata.xml",
    #"eml_file": "eml/ETV_visual_resource_inventory_metadata.xml",
    #"eml_file": "eml/NPS_VUStats_Data_2025_metadata.xml",
    
    # Path to the HTML layout template
    "layout_file": "utils/layout.html",

    # Path to the CSS stylesheet
    "css_file": "utils/NPS_SR.css",

    # Folder holding the saved results_store.json (see
    # qckit.results_store.ResultsStore.save()), which supplies the data
    # quality criteria/acceptance-rate/RRU tables
    "qc_data_directory": "data/0_project",

    # Folder holding the project_metadata.csv file (field/value/description
    # rows -- see project_metadata_manager.py), e.g. startDate/endDate/
    # dataProcessingDate/unitAccessDate
    "metadata_directory": "data/0_project",

    # embed_styles:
    #   True  → CSS is written inline inside a <style> block in the report
    #            (self-contained; good for sharing / archiving)
    #   False → the report links to the external NPS_SR.css file
    #            (easier to tweak styles without regenerating)
    "embed_styles": True,

    # create_word:
    #   True  → also export a .docx file alongside the HTML output
    #   False → HTML only
    "create_word": True,

    # Directory where the generated report (and optional .docx) is written.
    "output_directory": ".",

    # Filename prefix for the output report, e.g. "PUPS_Data_Export" ->
    # PUPS_Data_Export_data_release_report.html. Falls back to the EML
    # file's stem (e.g. "my_dataset_metadata") if not provided.
    "filename_prefix": None,
}
# ──────────────────────────────────────────────────────────────────────────────


# ── CLI argument parsing ───────────────────────────────────────────────────────
def _parse_args():
    p = argparse.ArgumentParser(description="Build the data release report (HTML) from EML metadata.")
    # Accept the EML path as a bare positional OR as --eml-file; the flag takes precedence.
    p.add_argument("eml_file",        nargs="?",  default=None,
                   help="Path to EML XML file (positional shorthand)")
    p.add_argument("--eml-file",      dest="eml_file_flag", default=None,
                   help="Path to EML XML file (named flag; overrides positional)")
    p.add_argument("--layout-file",   default=None, help="Path to HTML layout template")
    p.add_argument("--css-file",      default=None, help="Path to CSS stylesheet")
    p.add_argument("--qc-data-directory", default=None,
                   help="Folder holding results_store.json (the saved QC results)")
    p.add_argument("--metadata-directory", default=None,
                   help="Folder holding the project_metadata.csv file")
    p.add_argument("--embed-styles",  action=argparse.BooleanOptionalAction, default=None,
                   help="Embed CSS inline (--embed-styles) or link externally (--no-embed-styles)")
    p.add_argument("--word",          action=argparse.BooleanOptionalAction, default=None,
                   help="Also export a Word (.docx) file (--word) or skip it (--no-word)")
    p.add_argument("--output-directory", default=None,
                   help="Directory to write the report (and optional .docx) into")
    p.add_argument("--filename-prefix", default=None,
                   help="Filename prefix, e.g. PUPS_Data_Export -> PUPS_Data_Export_data_release_report.html")
    args = p.parse_args()

    params = dict(CONFIG)
    resolved_eml = args.eml_file_flag or args.eml_file   # named flag wins over positional
    if resolved_eml          is not None: params["eml_file"]          = resolved_eml
    if args.layout_file      is not None: params["layout_file"]       = args.layout_file
    if args.css_file         is not None: params["css_file"]          = args.css_file
    if args.qc_data_directory is not None: params["qc_data_directory"] = args.qc_data_directory
    if args.metadata_directory is not None: params["metadata_directory"] = args.metadata_directory
    if args.embed_styles     is not None: params["embed_styles"]      = args.embed_styles
    if args.word             is not None: params["create_word"]       = args.word
    if args.output_directory is not None: params["output_directory"]  = args.output_directory
    if args.filename_prefix  is not None: params["filename_prefix"]   = args.filename_prefix
    return params


# ── Helpers ────────────────────────────────────────────────────────────────────
def find_text(parent, xpath, default=""):
    """Return stripped text for the first matching element, or *default*."""
    el = parent.find(xpath)
    return el.text.strip() if el is not None and el.text else default


def find_all_text(parent, xpath):
    """Return a list of stripped text values for all matching elements."""
    return [el.text.strip() for el in parent.findall(xpath) if el is not None and el.text]


def linkify(text):
    """Wrap bare URLs in <a href> tags, without swallowing trailing punctuation."""
    return re.sub(r'(https?://[^\s\)\]>]+)', r'<a href="\1">\1</a>', text)


def markdown_inline_to_html(text):
    """Translate simple inline markdown (bold, italic, superscript, subscript)
    into HTML tags. Bold is matched before italic so **text** isn't left with
    stray single asterisks. Supported syntax:
      **bold** or __bold__      -> <strong>
      *italic* or _italic_      -> <em>
      ^superscript^             -> <sup>
      ~subscript~               -> <sub>
    """
    if not text:
        return text
    text = re.sub(r'\*\*\*(.+?)\*\*\*', r'<strong><em>\1</em></strong>', text)
    text = re.sub(r'___(.+?)___', r'<strong><em>\1</em></strong>', text)
    text = re.sub(r'\*\*(.+?)\*\*', r'<strong>\1</strong>', text)
    text = re.sub(r'__(.+?)__', r'<strong>\1</strong>', text)
    text = re.sub(r'\*(.+?)\*', r'<em>\1</em>', text)
    text = re.sub(r'_(.+?)_', r'<em>\1</em>', text)
    text = re.sub(r'\^(.+?)\^', r'<sup>\1</sup>', text)
    text = re.sub(r'~(.+?)~', r'<sub>\1</sub>', text)
    return text


def format_text(text):
    """Escape any literal HTML in *text* (it's untrusted, author-supplied EML
    content), then apply markdown-to-HTML translation and linkify any bare
    URLs. Escaping first is what makes this order safe: html_escape() never
    touches the plain '*'/'_'/'^'/'~' markdown delimiters, so markdown
    syntax survives to be converted afterwards, and the '<a>'/'<strong>'/etc.
    tags markdown_inline_to_html()/linkify() add afterwards are real markup,
    not further-escaped text."""
    return linkify(markdown_inline_to_html(html_escape(text)))


def escape_and_linkify(text):
    """Escape any literal HTML in *text*, then linkify bare URLs -- for
    fields (e.g. intellectualRights) that get linkified but not run through
    the markdown translation format_text() also applies."""
    return linkify(html_escape(text))


_NUMBER_WORDS = [
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine",
    "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen",
    "seventeen", "eighteen", "nineteen",
]


def spell_small_number(n):
    """Spell out *n* in words if it's under 20, else return its digit string."""
    if 0 <= n < len(_NUMBER_WORDS):
        return _NUMBER_WORDS[n]
    return str(n)


def _is_int_string(value):
    return bool(re.fullmatch(r'-?\d+', value.strip())) if value.strip() else False


def _is_float_string(value):
    v = value.strip()
    if not v:
        return False
    try:
        float(v)
    except ValueError:
        return False
    return '.' in v or 'e' in v.lower()


def load_results_store(json_path):
    """Read a results_store.json file (see qckit.results_store.ResultsStore.save())
    and return the parsed payload, or {} if the file doesn't exist."""
    path = Path(json_path)
    if not path.exists():
        print(f"WARNING: results store not found at {path}; data quality tables will be empty")
        return {}
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def records_table_html(records, *, drop_columns=(), rename_columns=None):
    """Render a list of dict records — e.g. one of results_store.json's
    "criteria" / "acceptance_rate" / "rru" tables — as an HTML table.

    Drops *drop_columns* (e.g. a per-source-file column), applies
    *rename_columns*, and de-duplicates the remaining rows — mirroring the
    pandas ``.drop(columns=[...]).rename(columns={...}).drop_duplicates()``
    pattern used in the qmd's display chunks.

    Columns where every value looks like a whole number are formatted with
    thousands separators; columns with decimal values are formatted to 2
    decimal places with thousands separators — matching the qmd's
    ``.format({...})`` + right-aligned numeric columns. Returns "" if
    *records* is empty.
    """
    rename_columns = rename_columns or {}
    if not records:
        return ""

    raw_columns = [c for c in records[0].keys() if c not in drop_columns]
    seen = set()
    raw_rows = []
    for record in records:
        row = tuple("" if record.get(c) is None else str(record.get(c)) for c in raw_columns)
        if row not in seen:
            seen.add(row)
            raw_rows.append(row)

    if not raw_rows:
        return ""

    columns = [rename_columns.get(c, c) for c in raw_columns]

    # A column is "float" if any (non-blank) value has a decimal point,
    # "int" if every non-blank value is a whole number, otherwise left as
    # plain text. Blank cells (missing values) never disqualify a column
    # from being numeric -- they're just rendered blank in _format_cell.
    is_float_col = [
        any(_is_float_string(row[i]) for row in raw_rows if row[i] != "")
        for i in range(len(columns))
    ]
    is_int_col = [
        not is_float_col[i]
        and any(row[i] != "" for row in raw_rows)
        and all(_is_int_string(row[i]) for row in raw_rows if row[i] != "")
        for i in range(len(columns))
    ]

    def _format_cell(value, i):
        if value == "":
            return "", is_float_col[i] or is_int_col[i]
        if is_float_col[i]:
            return f"{float(value):,.2f}", True
        if is_int_col[i]:
            return f"{int(value):,}", True
        return value, False

    header_html = "\n".join(f'      <th scope="col">{c}</th>' for c in columns)
    body_rows_html = []
    for row in raw_rows:
        cells = []
        for i, value in enumerate(row):
            text, numeric = _format_cell(value, i)
            style = ' style="text-align:right;"' if numeric else ''
            cells.append(f"      <td{style}>{text}</td>")
        body_rows_html.append("    <tr>\n" + "\n".join(cells) + "\n    </tr>")
    body_html = "\n".join(body_rows_html)

    return (
        f'  <table>\n'
        f'    <thead>\n'
        f'      <tr>\n{header_html}\n      </tr>\n'
        f'    </thead>\n'
        f'    <tbody>\n{body_html}\n    </tbody>\n'
        f'  </table>'
    )


def build_processing_html(processing):
    """Render results_store.json's "processing" entry (dataset stem -> list of
    {key, text, detail} steps, see qckit.processing_log) as one combined
    bulleted list for the Processing section.

    Steps sharing a key (the same step run on several files) become a single
    bullet, with each file's run details in parentheses. Bullets follow the
    order the steps ran: a step not yet listed is placed right after the
    latest already-listed step from the same file.
    """
    if not processing:
        return "<p>No processing steps were recorded for this data package.</p>"

    order = []   # step keys, in report order
    steps = {}   # key -> {"text": str, "files": {label: [detail, ...]}}
    for dataset, dataset_steps in processing.items():
        label = f"{dataset}.csv"
        last_pos = -1
        for step in dataset_steps:
            key = step["key"]
            if key not in steps:
                order.insert(last_pos + 1, key)
                steps[key] = {"text": step["text"], "files": {}}
            last_pos = max(last_pos, order.index(key))
            details = steps[key]["files"].setdefault(label, [])
            if step.get("detail"):
                details.append(step["detail"])

    n_files = len(processing)
    items = []
    for key in order:
        text = steps[key]["text"].strip().rstrip(".")
        files = steps[key]["files"]
        if any(files.values()):
            parts = [
                "; ".join(details) if n_files == 1 else f"{label}: {', '.join(details) or 'applied'}"
                for label, details in files.items()
            ]
            text += f" ({'; '.join(parts)})"
        elif n_files > 1:
            text += " (all files)" if len(files) == n_files else f" ({', '.join(files)})"
        items.append(f"    <li>{html_escape(text)}.</li>")

    subject = "the data file" if n_files == 1 else "the data files"
    return (
        f"<p>The following processing steps were applied to {subject} in this data package, "
        f"listed in the order they were applied:</p>\n"
        f"  <ul>\n" + "\n".join(items) + "\n  </ul>"
    )


def read_project_metadata(metadata_path):
    """Read a project_metadata.csv file (field/value/description rows --
    see project_metadata_manager.py) into a dict keyed by field name:
    ``{field: {"value": str, "description": str}}``.

    Returns an empty dict (with a printed warning, unless the file simply
    doesn't exist) rather than raising, so a missing/unreadable metadata file
    degrades gracefully instead of failing the whole report.
    """
    metadata_path = Path(metadata_path)
    if not metadata_path.exists():
        return {}
    try:
        df = pd.read_csv(metadata_path)
    except Exception as e:
        print(f"⚠️  Could not read project metadata file '{metadata_path}': {e}")
        return {}

    result = {}
    for _, row in df.iterrows():
        field = str(row.get("field", "") or "").strip()
        if not field:
            continue
        value = row.get("value", "")
        description = row.get("description", "") if "description" in df.columns else ""
        result[field] = {
            "value": "" if pd.isna(value) else str(value).strip(),
            "description": "" if pd.isna(description) else str(description).strip(),
        }
    return result


# DOI prefix shared by NPS DataStore references (data packages, scripts, DRRs).
DOI_URL_PREFIX = "https://doi.org/10.57830"


def doi_link_html(project_metadata, field):
    """Return an <a> link to ``DOI_URL_PREFIX/<reference code>`` using the
    reference code stored under ``field`` in project_metadata.csv, or "" if
    that field is missing/blank (e.g. the draft DataStore reference hasn't
    been created yet)."""
    entry = project_metadata.get(field)
    code = entry["value"] if entry else ""
    # pandas may read an all-numeric code column as float ("1234567.0")
    code = re.sub(r"\.0$", "", code)
    if not code:
        return ""
    url = html_escape(f"{DOI_URL_PREFIX}/{code}")
    return f'<a href="{url}">{url}</a>'


# NPS Park Tiles 4 Standard, served as raster tiles from the GeoPlatform
# endpoint with the public access token published at
#  https://www.nps.gov/maps/web/blog/maplibre/index.html. See also
#  https://www.nps.gov/maps/tools/park-tiles/view/index.html for the
#  interactive NPS viewer this basemap is drawn from.
# The raster source is written inline into the page (rather than referencing
# an external style JSON) so there's no style document to go stale, and the
# endpoint sends CORS headers and doesn't require a Referer -- so the map
# works when the report is opened straight from disk (file://), unlike
# tile.openstreetmap.org, which blocks referer-less requests.
_NPS_PARK_TILES_TILE_URL = (
    "https://atlas-stg.geoplatform.gov/styles/v1/atlas-user/ck58pyquo009v01p99xebegr9"
    "/tiles/256/{z}/{x}/{y}@2x"
    "?access_token=pk.eyJ1IjoiYXRsYXMtdXNlciIsImEiOiJjazFmdGx2bjQwMDAwMG5wZmYwbmJwbmE2In0.lWXK2UexpXuyVitesLdwUg"
)
_MAPLIBRE_JS_URL  = "https://unpkg.com/maplibre-gl@4.7.1/dist/maplibre-gl.js"
_MAPLIBRE_CSS_URL = "https://unpkg.com/maplibre-gl@4.7.1/dist/maplibre-gl.css"

# ── WKT -> GeoJSON (build-time, Python side) ───────────────────────────────────
_WKT_TYPE_MAP = {
    "POINT": "Point", "MULTIPOINT": "MultiPoint",
    "LINESTRING": "LineString", "MULTILINESTRING": "MultiLineString",
    "POLYGON": "Polygon", "MULTIPOLYGON": "MultiPolygon",
}
_WKT_NUM_PAIR_RE = re.compile(
    r'(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s+(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)'
)
_WKT_GEOM_RE = re.compile(r'^([A-Za-z]+)\s*\((.*)\)$', re.S)


def wkt_to_geojson(wkt):
    """Convert a WKT geometry string to a GeoJSON geometry dict, or None if
    *wkt* isn't recognized. Mirrors the client-side JS parser used as a
    fallback in the generated report (see _GEO_MAP_JS_TEMPLATE)."""
    m = _WKT_GEOM_RE.match(wkt.strip())
    if not m:
        return None
    geo_type = _WKT_TYPE_MAP.get(m.group(1).upper())
    if geo_type is None:
        return None
    body = m.group(2)
    if geo_type == "Point":
        try:
            coords = [float(x) for x in body.strip().split()]
        except ValueError:
            return None
        return {"type": "Point", "coordinates": coords}
    # Wrapping the body in an extra pair of brackets lines up WKT's paren
    # nesting with GeoJSON's array nesting for every other geometry type.
    s = "[" + body + "]"
    s = s.replace("(", "[").replace(")", "]")
    s = _WKT_NUM_PAIR_RE.sub(lambda mm: f"[{mm.group(1)},{mm.group(2)}]", s)
    try:
        coords = json.loads(s)
    except json.JSONDecodeError:
        return None
    return {"type": geo_type, "coordinates": coords}


def _extract_wkt_from_response(text):
    """irmaservices.nps.gov's geography endpoint wraps the WKT payload in an
    XML envelope (typically a bare ``<string>...</string>`` element, per
    .NET's default XML string serialization) rather than returning plain
    text. Unwrap that if present; otherwise assume *text* is already WKT."""
    text = text.strip()
    if not text:
        return None
    if text.startswith("<"):
        try:
            root = ET.fromstring(text)
        except ET.ParseError:
            root = None
        if root is not None:
            candidate = (root.text or "").strip()
            if _WKT_GEOM_RE.match(candidate):
                return candidate
            for tag in ("Geography", "geography"):
                el = root.find(f".//{tag}")
                if el is not None and el.text and _WKT_GEOM_RE.match(el.text.strip()):
                    return el.text.strip()
        # Fall back to a raw scan for an embedded WKT geometry token.
        m = re.search(r'\b([A-Za-z]+)\s*\(.*\)', text, re.S)
        if m and m.group(1).upper() in _WKT_TYPE_MAP:
            return m.group(0).strip()
        return None
    return text


def fetch_unit_boundary_wkt(unit_code, timeout=15):
    """Fetch the WKT boundary for an NPS unit code from irmaservices.nps.gov.
    Returns the raw WKT string, or None (with a printed warning) on any
    network/parsing failure -- callers should degrade gracefully rather than
    fail the whole report over a boundary fetch."""
    url = (
        f"https://irmaservices.nps.gov/Unit/v2/api/"
        f"{unit_code}/geography?detail=feature&dataformat=wkt"
    )
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            raw = resp.read()
    except (urllib.error.URLError, OSError, ValueError) as e:
        print(f"⚠️  Could not fetch NPS boundary for unit '{unit_code}': {e}")
        return None

    text = raw.decode("utf-8-sig", errors="replace")
    wkt = _extract_wkt_from_response(text)
    if wkt is None:
        print(f"⚠️  Unrecognized boundary response format for unit '{unit_code}' "
              f"(first 120 chars: {text[:120]!r})")
    return wkt


def _find_key_ci(obj, key):
    """Recursively search a JSON-decoded structure for a case-insensitive
    key match, returning the first non-empty string value found."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k.lower() == key.lower() and isinstance(v, str) and v.strip():
                return v.strip()
        for v in obj.values():
            found = _find_key_ci(v, key)
            if found:
                return found
    elif isinstance(obj, list):
        for item in obj:
            found = _find_key_ci(item, key)
            if found:
                return found
    return None


def fetch_unit_full_name(unit_code, timeout=15):
    """Fetch a park unit's full name from irmaservices.nps.gov's Unit info
    endpoint (the ``FullName`` field). Returns None (with a printed warning)
    on any network/parsing failure."""
    url = f"https://irmaservices.nps.gov/Unit/v2/api/{unit_code}"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except (urllib.error.URLError, OSError, ValueError) as e:
        print(f"⚠️  Could not fetch unit info for '{unit_code}': {e}")
        return None

    text = raw.decode("utf-8-sig", errors="replace").strip()
    if not text:
        return None

    # Expected format (per the Accept header above): a JSON object with a
    # "FullName" field -- but search recursively/case-insensitively in case
    # it's nested or differently-cased.
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        data = None
    if data is not None:
        full_name = _find_key_ci(data, "FullName")
        if full_name:
            return full_name

    # Fall back to XML, in case the service ignores the Accept header (this
    # endpoint, like the boundary one, typically wraps its payload in a
    # default XML namespace -- e.g. <FullName> becomes
    # {NRPC.IrmaServices.Rest.Unit}FullName -- so match on the local tag name
    # only rather than a namespace-naive ElementTree lookup).
    if text.startswith("<"):
        try:
            root = ET.fromstring(text)
        except ET.ParseError:
            root = None
        if root is not None:
            for el in root.iter():
                local_tag = el.tag.rsplit("}", 1)[-1]
                if local_tag.lower() == "fullname" and el.text and el.text.strip():
                    return el.text.strip()

    print(f"⚠️  Could not find a FullName for unit '{unit_code}' "
          f"(first 120 chars: {text[:120]!r})")
    return None


# JS template for the geographic-coverage map. Tokens substituted:
#   __MAP_ID__    a per-report, HTML-id-safe string
#   __MAP_DATA__  a JSON blob -- see build_geo_map_html()'s docstring for the shape.
# Written with token substitution (not str.format/f-string) so the JS's own
# curly braces don't need escaping.
_GEO_MAP_JS_TEMPLATE = r"""
(function () {
  var containerId = "__MAP_ID__";
  var mapData = __MAP_DATA__;
  var container = document.getElementById(containerId);
  if (!container || typeof maplibregl === "undefined") return;

  // Minimal WKT -> GeoJSON geometry converter, used only as a fallback for
  // units whose boundary wasn't already resolved to GeoJSON at report-build
  // time (see fetch_unit_boundary_wkt() in create_drr.py).
  function wktToGeoJSON(wkt) {
    var m = /^([A-Za-z]+)\s*\(([\s\S]*)\)$/.exec(wkt.trim());
    if (!m) return null;
    var typeMap = {
      POINT: "Point", MULTIPOINT: "MultiPoint",
      LINESTRING: "LineString", MULTILINESTRING: "MultiLineString",
      POLYGON: "Polygon", MULTIPOLYGON: "MultiPolygon"
    };
    var geoType = typeMap[m[1].toUpperCase()];
    if (!geoType) return null;
    var body = m[2];
    if (geoType === "Point") {
      var nums = body.trim().split(/\s+/).map(Number);
      return { type: "Point", coordinates: nums };
    }
    var s = "[" + body + "]";
    s = s.replace(/\(/g, "[").replace(/\)/g, "]");
    s = s.replace(
      /(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s+(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)/g,
      function (_, a, b) { return "[" + a + "," + b + "]"; }
    );
    var coords;
    try { coords = JSON.parse(s); } catch (e) { return null; }
    return { type: geoType, coordinates: coords };
  }

  // The endpoint wraps WKT in an XML envelope (typically a bare
  // <string>...</string> element); unwrap it if the response looks like XML.
  function extractWKT(text) {
    text = (text || "").trim();
    if (!text) return null;
    if (text.charAt(0) === "<" && window.DOMParser) {
      try {
        var doc = new DOMParser().parseFromString(text, "application/xml");
        var errEl = doc.querySelector("parsererror");
        if (!errEl) {
          var root = doc.documentElement;
          var candidate = (root.textContent || "").trim();
          if (/^[A-Za-z]+\s*\(/.test(candidate)) return candidate;
          var geo = doc.getElementsByTagName("Geography")[0];
          if (geo && geo.textContent) return geo.textContent.trim();
        }
      } catch (e) { /* fall through to raw-text handling below */ }
      var m = /[A-Za-z]+\s*\([\s\S]*\)/.exec(text);
      return m ? m[0] : null;
    }
    return text;
  }

  function extendBoundsWithGeometry(bounds, geom) {
    function walk(c) {
      if (typeof c[0] === "number") { bounds.extend(c); }
      else { c.forEach(walk); }
    }
    if (geom && geom.coordinates) walk(geom.coordinates);
  }

  function addBoundaryLayer(map, srcId, label, geom) {
    map.addSource(srcId, {
      type: "geojson",
      data: { type: "Feature", properties: { label: label }, geometry: geom }
    });
    map.addLayer({
      id: srcId + "-fill", type: "fill", source: srcId,
      paint: { "fill-color": "#2c5c34", "fill-opacity": 0.08 }
    });
    map.addLayer({
      id: srcId + "-line", type: "line", source: srcId,
      paint: { "line-color": "#2c5c34", "line-width": 2 }
    });
  }

  function rectRing(loc) {
    return [
      [loc.west, loc.south], [loc.east, loc.south],
      [loc.east, loc.north], [loc.west, loc.north], [loc.west, loc.south]
    ];
  }

  // Inline NPS Park Tiles raster style -- no external style-document fetch,
  // so the map initializes even when opened from file://.
  var PARK_TILES_STYLE = {
    version: 8,
    sources: {
      "nps-park-tiles": {
        type: "raster",
        tiles: ["__PARK_TILES_TILE_URL__"],
        tileSize: 256,
        attribution: "<a href=\"https://www.nps.gov/maps/tools/park-tiles/\">National Park Service</a>"
      }
    },
    layers: [{ id: "nps-park-tiles-layer", type: "raster", source: "nps-park-tiles" }]
  };

  // A plain background-only fallback (no tile requests at all) so our own
  // boundary/marker layers still render if the basemap style can't load.
  var FALLBACK_STYLE = {
    version: 8,
    sources: {},
    layers: [{ id: "fallback-background", type: "background", paint: { "background-color": "#f2efe9" } }]
  };

  var map = new maplibregl.Map({
    container: containerId,
    style: PARK_TILES_STYLE,
    attributionControl: true
  });
  map.addControl(new maplibregl.NavigationControl(), "top-right");

  var initialBounds = mapData.initialBounds; // [west, south, east, north]
  if (initialBounds) {
    map.fitBounds(
      [[initialBounds[0], initialBounds[1]], [initialBounds[2], initialBounds[3]]],
      { padding: 40, animate: false }
    );
  }

  var overlaysAdded = false;
  var fallbackApplied = false;

  function addOverlays() {
    if (overlaysAdded) return;
    overlaysAdded = true;

    var bounds = initialBounds
      ? new maplibregl.LngLatBounds(
          [initialBounds[0], initialBounds[1]], [initialBounds[2], initialBounds[3]]
        )
      : new maplibregl.LngLatBounds();

    // 1. Park-unit boundaries. Geometry embedded at report-build time is
    // used directly (works fully offline); if that wasn't available, fall
    // back to fetching WKT live, then finally to a plain bbox rectangle.
    (mapData.units || []).forEach(function (unit, i) {
      var srcId = "nps-unit-" + i + "-" + containerId;

      function useGeom(geom) {
        if (!geom) { useBboxFallback(); return; }
        addBoundaryLayer(map, srcId, unit.label, geom);
        extendBoundsWithGeometry(bounds, geom);
        if (!initialBounds) map.fitBounds(bounds, { padding: 40, animate: false });
      }

      function useBboxFallback() {
        if (!unit.bbox) return;
        var loc = { west: unit.bbox[0], south: unit.bbox[1], east: unit.bbox[2], north: unit.bbox[3] };
        addBoundaryLayer(map, srcId, unit.label, { type: "Polygon", coordinates: [rectRing(loc)] });
        bounds.extend([loc.west, loc.south]);
        bounds.extend([loc.east, loc.north]);
      }

      if (unit.boundaryGeometry) {
        useGeom(unit.boundaryGeometry);
      } else if (unit.boundaryUrl) {
        fetch(unit.boundaryUrl)
          .then(function (r) { return r.text(); })
          .then(function (text) {
            var wkt = extractWKT(text);
            useGeom(wkt ? wktToGeoJSON(wkt) : null);
          })
          .catch(function (err) {
            console.warn("Could not load NPS boundary for " + unit.code, err);
            useBboxFallback();
          });
      } else {
        useBboxFallback();
      }
    });

    // 2. Point locations / bounding boxes from <boundingCoordinates>.
    (mapData.locations || []).forEach(function (loc, i) {
      var isPoint = loc.west === loc.east && loc.north === loc.south;
      if (isPoint) {
        new maplibregl.Marker({ color: "#a0522d" })
          .setLngLat([loc.west, loc.north])
          .setPopup(new maplibregl.Popup({ offset: 12 }).setText(loc.label))
          .addTo(map);
        bounds.extend([loc.west, loc.north]);
      } else {
        var rectId = "nps-loc-" + i + "-" + containerId;
        map.addSource(rectId, {
          type: "geojson",
          data: { type: "Feature", properties: { label: loc.label }, geometry: { type: "Polygon", coordinates: [rectRing(loc)] } }
        });
        map.addLayer({
          id: rectId + "-fill", type: "fill", source: rectId,
          paint: { "fill-color": "#a0522d", "fill-opacity": 0.15 }
        });
        map.addLayer({
          id: rectId + "-line", type: "line", source: rectId,
          paint: { "line-color": "#a0522d", "line-width": 2 }
        });
        map.on("click", rectId + "-fill", function () {
          new maplibregl.Popup()
            .setLngLat([(loc.west + loc.east) / 2, (loc.north + loc.south) / 2])
            .setText(loc.label)
            .addTo(map);
        });
        bounds.extend([loc.west, loc.south]);
        bounds.extend([loc.east, loc.north]);
      }
    });

    if (!initialBounds && !bounds.isEmpty()) {
      map.fitBounds(bounds, { padding: 40, animate: false });
    }
  }

  map.on("load", addOverlays);

  // If the primary basemap style fails to load (network error, CORS, a
  // stale URL, etc.), MapLibre never fires "load" for it -- which, left
  // unhandled, would silently prevent our own boundary/marker layers from
  // ever being added too. Swap in a minimal inline fallback style instead,
  // so the map (and our overlays) still come up; only the fancy NPS
  // basemap graphic is lost.
  map.on("error", function (e) {
    if (overlaysAdded || fallbackApplied) return; // ignore later tile-level errors
    console.warn("Primary NPS Park Tiles style failed to load; falling back to a basic basemap.", e && e.error);
    fallbackApplied = true;
    map.setStyle(FALLBACK_STYLE);
    map.once("load", addOverlays);
  });
})();
"""


def build_geo_map_html(map_id, map_data, title):
    """Return a self-contained <div> + <script> block rendering an
    interactive MapLibre map of park-unit boundaries and site locations.

    *map_id* must be unique within the page (used as the map's container id).
    *map_data* is a dict:
        {
          "units": [{"code", "label", "boundaryUrl", "boundaryGeometry", "bbox"}, ...],
          "locations": [{"label", "west", "east", "north", "south"}, ...],
          "initialBounds": [west, south, east, north] | None,
        }
    "boundaryGeometry" (a GeoJSON geometry dict) is populated when
    fetch_unit_boundary_wkt() succeeded at build time, letting the boundary
    render with no network access; "boundaryUrl" and "bbox" are kept as
    live-fetch / static-rectangle fallbacks respectively.
    *title* is the dataset title, substituted into the figure caption. It's
    untrusted EML content, so it's HTML-escaped here before use -- it's
    embedded both in an HTML attribute (aria-label) and as text content.
    """
    title = html_escape(title)
    map_data_json = json.dumps(map_data).replace("</", "<\\/")
    script = (
        _GEO_MAP_JS_TEMPLATE
        .replace("__MAP_ID__", map_id)
        .replace("__MAP_DATA__", map_data_json)
        .replace("__PARK_TILES_TILE_URL__", _NPS_PARK_TILES_TILE_URL)
    )
    return (
        f'  <link rel="stylesheet" href="{_MAPLIBRE_CSS_URL}" />\n'
        f'  <div id="{map_id}" class="nps-geo-map" role="img" '
        f'aria-label="Geographic coverage of data within the {title} data package." '
        f'style="height:500px;width:100%;margin:1em 0;border:1px solid #000;"></div>\n'
        f'  <p class="map-caption"><strong>Figure 1.3.2.1. </strong>Geographic coverage of data within the {title} data \n'
        f'                                package. [Basemap tiles from <a href="https://www.nps.gov/maps/tools/park-tiles/view/index.html#4/39.06/-95.98">National Park Service Park Tiles mapping service</a>; \n'
        f'                                an internet connection is required to display.]</p>\n'
        f'  <script src="{_MAPLIBRE_JS_URL}"></script>\n'
        f'  <script>{script}</script>'
    )


def _show_in_viewer(path: Path) -> None:
    """Display the output file in Positron's viewer pane, or the system browser."""
    url = path.resolve().as_uri()
    try:
        from positron.viewer import viewer_set_url  # type: ignore[import]
        viewer_set_url(url)
    except ImportError:
        import webbrowser
        webbrowser.open(url)


def _create_word_doc(html_path: Path) -> None:
    """Convert *html_path* to a .docx file using pandoc."""
    import shutil
    import subprocess
    docx_path = html_path.with_suffix(".docx")

    pandoc = shutil.which("pandoc")
    if pandoc is None:
        # Quarto bundles pandoc; try the most common Windows install location.
        candidate = Path.home() / "AppData/Local/Programs/Quarto/bin/tools/pandoc.exe"
        pandoc = str(candidate) if candidate.exists() else None

    if pandoc is None:
        print("⚠️  pandoc not found — Word export skipped. Add pandoc to PATH or install Quarto.")
        return

    result = subprocess.run(
        [pandoc, str(html_path), "-o", str(docx_path)],
        capture_output=True, text=True,
    )
    if result.returncode == 0:
        print(f"✅  Word doc written → {docx_path.resolve()}")
    else:
        print(f"⚠️  pandoc error:\n{result.stderr}")


# ── Public API ────────────────────────────────────────────────────────────────
def run(eml_file, *, layout_file=None, css_file=None, qc_data_directory=None,
        metadata_directory=None, embed_styles=None, create_word=None,
        output_directory=None, filename_prefix=None):
    """Build the data release report for *eml_file*.

    Programmatic entry point — call directly from another script or a Quarto
    Python code block without touching sys.argv::

        from utils.create_drr import run
        out_path = run("eml/my_dataset.xml")

    Parameters
    ----------
    eml_file : str or Path
        Path to the EML (.xml) metadata file.
    layout_file, css_file : str or Path, optional
        Override the CONFIG defaults for template / stylesheet paths.
    qc_data_directory : str or Path, optional
        Override the CONFIG default for the folder holding results_store.json.
    metadata_directory : str or Path, optional
        Override the CONFIG default for the folder holding project_metadata.csv.
    embed_styles : bool, optional
        True  -> embed CSS in a <style> block; False -> link externally.
    create_word : bool, optional
        True -> also export a .docx via pandoc.
    output_directory : str or Path, optional
        Directory to write the report (and optional .docx) into.
    filename_prefix : str, optional
        Filename prefix, e.g. "PUPS_Data_Export" ->
        PUPS_Data_Export_data_release_report.html. Falls back to the EML
        file's stem if not given.

    Returns
    -------
    pathlib.Path
        The path of the HTML file that was written.
    """
    params = dict(CONFIG)
    params["eml_file"] = str(eml_file)
    if layout_file       is not None: params["layout_file"]       = str(layout_file)
    if css_file          is not None: params["css_file"]          = str(css_file)
    if qc_data_directory is not None: params["qc_data_directory"] = str(qc_data_directory)
    if metadata_directory is not None: params["metadata_directory"] = str(metadata_directory)
    if embed_styles      is not None: params["embed_styles"]      = embed_styles
    if create_word       is not None: params["create_word"]       = create_word
    if output_directory  is not None: params["output_directory"]  = str(output_directory)
    if filename_prefix   is not None: params["filename_prefix"]   = filename_prefix
    return _run(params)


# ── Main (CLI entry point) ─────────────────────────────────────────────────────
def main():
    return _run(_parse_args())


# ── Core implementation ────────────────────────────────────────────────────────
def _run(params):
    eml_path    = Path(params["eml_file"])
    layout_path = Path(params["layout_file"])
    css_path    = Path(params["css_file"])
    qc_path     = Path(params["qc_data_directory"])
    metadata_dir = Path(params["metadata_directory"])
    output_dir  = Path(params["output_directory"])
    output_dir.mkdir(parents=True, exist_ok=True)
    filename_prefix = params["filename_prefix"] or eml_path.stem
    out_path    = output_dir / f"{filename_prefix}_data_release_report.html"

    print(f"eml_file    : {eml_path}")
    print(f"layout_file : {layout_path}")
    print(f"css_file    : {css_path}")
    print(f"qc_data_dir : {qc_path}")
    print(f"metadata_dir: {metadata_dir}")
    print(f"output_file : {out_path}")
    print(f"embed_styles: {params['embed_styles']}")

    # Parse EML
    # Note: EML 2.2 puts a namespace only on the root <eml> element.
    # All child elements (dataset, title, abstract, ...) are un-namespaced,
    # so plain XPath strings work without any namespace prefix mapping.
    tree = ET.parse(eml_path)
    root = tree.getroot()

    template = layout_path.read_text(encoding="utf-8")
    css_text  = css_path.read_text(encoding="utf-8")

    # ── Extract EML fields ─────────────────────────────────────────────────────
    dataset = root.find("dataset")
    if dataset is None:
        raise ValueError("Could not locate <dataset> element in the EML file.")

    # TITLE
    # title is untrusted EML content; title_html is the HTML-safe form used
    # everywhere it's embedded directly (build_geo_map_html() escapes its
    # own title parameter, so it's passed the raw value, not title_html).
    title = find_text(dataset, "title")
    title_html = html_escape(title)

    # ABSTRACT
    abstract_html = ""
    abstract_el = dataset.find("abstract")
    if abstract_el is not None:
        paras = abstract_el.findall("para")
        if paras:
            abstract_html = "\n".join(
                f"<p>{format_text(p.text.strip())}</p>" for p in paras if p.text
            )
        elif abstract_el.text:
            abstract_html = f"<p>{format_text(abstract_el.text.strip())}</p>"

    # METHODS
    methods_html = ""
    methods_el = dataset.find("methods")
    if methods_el is not None:
        steps = methods_el.findall("methodStep")
        step_blocks = []
        for step in steps:
            desc_el = step.find("description")
            if desc_el is not None:
                paras = desc_el.findall("para")
                if paras:
                    step_blocks.append(
                        "\n".join(f"<p>{format_text(p.text.strip())}</p>" for p in paras if p.text)
                    )
                elif desc_el.text:
                    step_blocks.append(f"<p>{format_text(desc_el.text.strip())}</p>")
        if len(step_blocks) == 1:
            methods_html = step_blocks[0]
        elif len(step_blocks) > 1:
            methods_html = "\n".join(
                f'<section class="method-step">\n<h2>Step {i+1}</h2>\n{block}\n</section>'
                for i, block in enumerate(step_blocks)
            )

    # DATASETS (file manifest: File Name / Number of Records / File Size / File Description)
    dataset_rows = []
    for i, dt in enumerate(dataset.findall("dataTable"), start=1):
        phys = dt.find("physical")
        file_name = html_escape(phys.findtext("objectName") or "") if phys is not None else ""
        file_description = html_escape(dt.findtext("entityDescription") or "")

        records_text = ""
        records_raw = dt.findtext("numberOfRecords")
        if records_raw and records_raw.strip():
            try:
                records_text = f"{int(records_raw.strip()):,}"
            except ValueError:
                pass

        size_text = ""
        size_el = phys.find("size") if phys is not None else None
        if size_el is not None and size_el.text:
            try:
                size_kb = float(size_el.text.strip()) / 1024
                size_text = f"{size_kb:,.1f}"
            except ValueError:
                pass

        file_name_html = f'<a href="#datatable-{i}">{file_name}</a>' if file_name else ""

        dataset_rows.append(
            f"    <tr>\n"
            f"      <td>{file_name_html}</td>\n"
            f'      <td style="text-align:right;">{records_text}</td>\n'
            f'      <td style="text-align:right;">{size_text}</td>\n'
            f"      <td>{file_description}</td>\n"
            f"    </tr>"
        )

    table_count = len(dataset_rows)

    datasets_content = ""
    if dataset_rows:
        dataset_rows_html = "\n".join(dataset_rows)
        datasets_content = (
            f'  <table>\n'
            f'    <thead>\n'
            f'      <tr><th scope="col">File Name</th><th scope="col">Number of Records</th><th scope="col">File Size (KB)</th><th scope="col">File Description</th></tr>\n'
            f'    </thead>\n'
            f'    <tbody>\n'
            f'{dataset_rows_html}\n'
            f'    </tbody>\n'
            f'  </table>'
        )

    # DATATABLES
    dt_sections = []
    for i, dt in enumerate(dataset.findall("dataTable"), start=1):
        entity_name = html_escape(dt.findtext("entityName") or "")
        phys = dt.find("physical")
        object_name = html_escape(phys.findtext("objectName") or "") if phys is not None else ""

        heading = entity_name
        if object_name:
            heading += f" ({object_name})"

        rows = []
        attr_list = dt.find("attributeList")
        if attr_list is not None:
            for attr in attr_list.findall("attribute"):
                name  = html_escape(attr.findtext("attributeName") or "")
                stype = html_escape(attr.findtext("storageType") or "")
                defn  = html_escape(attr.findtext("attributeDefinition") or attr.findtext("definition") or "")
                rows.append(
                    f"    <tr>\n"
                    f"      <td>{name}</td>\n"
                    f"      <td>{stype}</td>\n"
                    f"      <td>{defn}</td>\n"
                    f"    </tr>"
                )

        rows_html = "\n".join(rows)
        dt_sections.append(
            f'<section class="datatable-section" id="datatable-{i}">\n'
            f'  <h3>{heading}</h3>\n'
            f'  <p class="table-caption"><strong>Table 1.2.{i}. </strong>Data fields, types, and '
            f'descriptions within the &quot;{entity_name}&quot; data table ({object_name}).</p>\n'
            f'  <table>\n'
            f'    <thead>\n'
            f'      <tr><th scope="col">Attribute</th><th scope="col">Type</th><th scope="col">Definition</th></tr>\n'
            f'    </thead>\n'
            f'    <tbody>\n'
            f'{rows_html}\n'
            f'    </tbody>\n'
            f'  </table>\n'
            f'</section>'
        )
    datatables_html = "\n\n".join(dt_sections)

    # LICENSING
    licensing_html = ""
    ir_el = dataset.find("intellectualRights")
    if ir_el is not None:
        paras = ir_el.findall("para")
        if paras:
            raw_blocks = [p.text.strip() for p in paras if p.text]
        elif ir_el.text and ir_el.text.strip():
            raw_blocks = [ir_el.text.strip()]
        else:
            raw_blocks = []
        licensing_html = "\n".join(f"<p>{escape_and_linkify(block)}</p>" for block in raw_blocks)

    # Project metadata (field/value/description rows -- see
    # project_metadata_manager.py); read here because the DOIs below need it.
    project_metadata = read_project_metadata(metadata_dir / "project_metadata.csv")

    # DOIs (data package, data processing script, data release report), each
    # built as <DOI prefix>/<DataStore reference code> from the reference codes
    # utils.datastore writes to project_metadata.csv.
    doi_html        = doi_link_html(project_metadata, "data_package_reference_code")
    script_doi_html = doi_link_html(project_metadata, "script_reference_code")
    drr_doi         = doi_link_html(project_metadata, "drr_reference_code")

    # CUI (additionalMetadata[@id='CUI']/metadata/CUI off the root element)
    cui_section = ""
    cui_el = root.find("additionalMetadata[@id='CUI']/metadata/CUI")
    if cui_el is not None and cui_el.text and cui_el.text.strip().upper() != "PUBLIC":
        cui_section = (
            f'<section id="CUI">'
            f'<p class="cui">This data package has been determined to contain '
            f"Controlled Unclassified Information (CUI) or other material that cannot be "
            f"publicly released. Please refer to the DataStore record at ({doi_html}) "
            f"for more information on access limitations.</p>"
            f"</section>"
        )

    # CONTACTS
    def _person_row(el, default_role=""):
        name_el = el.find("individualName")
        if name_el is not None:
            given = " ".join(g.text.strip() for g in name_el.findall("givenName") if g.text)
            sur   = (name_el.findtext("surName") or "").strip()
            name  = f"{given} {sur}".strip()
        else:
            name = (el.findtext("organizationName") or "").strip()
        name = html_escape(name)

        role      = html_escape((el.findtext("role") or default_role).strip())
        raw_email = (el.findtext("electronicMailAddress") or "").strip()
        email     = ""
        if raw_email:
            safe_email = html_escape(raw_email)
            email = f'<a href="mailto:{safe_email}">{safe_email}</a>'

        orcid  = ""
        uid_el = el.find("userId")
        if uid_el is not None and uid_el.text:
            uid = uid_el.text.strip()
            # Membership check runs on the raw value; only the HTML output
            # below needs escaping.
            if "orcid.org" in (uid_el.get("directory", "") + uid):
                safe_uid = html_escape(uid)
                orcid = f'<a href="{safe_uid}">{safe_uid}</a>'

        return (name, role, orcid, email)

    contacts_rows = (
        [_person_row(el, "Creator")  for el in dataset.findall("creator")] +
        [_person_row(el, "Contact")  for el in dataset.findall("contact")] +
        [_person_row(el)             for el in dataset.findall("associatedParty")]
    )

    contacts_html = ""
    if contacts_rows:
        rows_html = "\n".join(
            f"    <tr><td>{n}</td><td>{r}</td><td>{o}</td><td>{e}</td></tr>"
            for n, r, o, e in contacts_rows
        )
        contacts_html = (
            f'  <table>\n'
            f'    <thead><tr><th scope="col">Name</th><th scope="col">Role</th>'
            f'<th scope="col">ORCID</th><th scope="col">Email</th></tr></thead>\n'
            f'    <tbody>\n{rows_html}\n    </tbody>\n'
            f'  </table>'
        )

    # GEOGRAPHIC COVERAGE
    # Any <geographicDescription> of the form "NPS Content Unit Link: <code>"
    # identifies a park unit whose boundary we can pull live from
    # irmaservices.nps.gov; every other <geographicCoverage> is treated as a
    # site location (a point when west==east and north==south, otherwise a
    # bounding box), labeled with its own <geographicDescription>.
    _NPS_UNIT_LINK_PREFIX = "NPS Content Unit Link: "

    geo_coverage_html = ""
    map_units = []       # [{"code", "label", "boundaryUrl", "bbox", "boundaryGeometry", "full_name"}]
    map_locations = []   # [{"label", "west", "east", "north", "south"}]
    map_bboxes = []      # [(west, south, east, north)] used to seed initial map extent

    coverage_el = dataset.find("coverage")
    if coverage_el is not None:
        # Only elements that actually carry a <geographicDescription> count --
        # skip (and, if none qualify, omit the whole section/map) otherwise.
        geo_els = [
            el for el in coverage_el.findall("geographicCoverage")
            if el.find("geographicDescription") is not None
        ]

        for el in geo_els:
            desc = (el.findtext("geographicDescription") or "").strip()
            bc = el.find("boundingCoordinates")
            west  = bc.findtext("westBoundingCoordinate")  if bc is not None else None
            east  = bc.findtext("eastBoundingCoordinate")  if bc is not None else None
            north = bc.findtext("northBoundingCoordinate") if bc is not None else None
            south = bc.findtext("southBoundingCoordinate") if bc is not None else None

            if desc.startswith(_NPS_UNIT_LINK_PREFIX):
                unit_code = desc[len(_NPS_UNIT_LINK_PREFIX):].strip()
                unit_bbox = None
                try:
                    if west and east and north and south:
                        unit_bbox = [float(west), float(south), float(east), float(north)]
                except ValueError:
                    unit_bbox = None
                if unit_code:
                    map_units.append({
                        "code": unit_code,
                        "label": unit_code,
                        "boundaryUrl": (
                            f"https://irmaservices.nps.gov/Unit/v2/api/"
                            f"{unit_code}/geography?detail=feature&dataformat=wkt"
                        ),
                        "bbox": unit_bbox,
                        "boundaryGeometry": None,
                        "full_name": None,
                    })
                if unit_bbox:
                    map_bboxes.append(tuple(unit_bbox))
            elif west and east and north and south:
                try:
                    w, e, n, s = float(west), float(east), float(north), float(south)
                except ValueError:
                    continue
                map_locations.append({"label": desc, "west": w, "east": e, "north": n, "south": s})
                map_bboxes.append((w, s, e, n))

    # Pull each park unit's boundary WKT and full name at build time (rather
    # than leaving it to a client-side fetch), so the geometry ships with the
    # report and renders with no internet connection. The WKT itself is only
    # an intermediate value here -- it's converted to GeoJSON and embedded in
    # the report, not written to disk.
    for unit in map_units:
        wkt = fetch_unit_boundary_wkt(unit["code"])
        if wkt is not None:
            geom = wkt_to_geojson(wkt)
            if geom is None:
                print(f"⚠️  Could not parse boundary WKT for unit '{unit['code']}' into GeoJSON")
            else:
                unit["boundaryGeometry"] = geom

        unit["full_name"] = fetch_unit_full_name(unit["code"])

    # Table of NPS content units referenced by the metadata (rows limited to
    # <geographicCoverage> entries whose description is an
    # "NPS Content Unit Link: <code>" -- other geographicCoverage entries are
    # site locations shown only on the map, not in this table).
    if map_units:
        rows = "\n".join(
            f'    <tr><td>{html_escape(unit["code"])}</td>'
            f'<td>{html_escape(unit["full_name"] or "")}</td></tr>'
            for unit in map_units
        )
        geo_coverage_html = (
            f'  <p class="table-caption"><strong>Table 1.3.2.1. </strong>National Park '
            f'Service units where data in the {title_html} data package were collected.</p>\n'
            f'  <table>\n'
            f'    <thead><tr><th scope="col">Unit Code</th><th scope="col">Park/Unit Name</th></tr></thead>\n'
            f'    <tbody>\n{rows}\n    </tbody>\n'
            f'  </table>'
        )

    initial_bounds = None
    if map_bboxes:
        initial_bounds = [
            min(b[0] for b in map_bboxes),
            min(b[1] for b in map_bboxes),
            max(b[2] for b in map_bboxes),
            max(b[3] for b in map_bboxes),
        ]

    if map_units or map_locations:
        geo_map_id = "nps-geo-map-" + re.sub(r"[^a-zA-Z0-9_-]", "_", out_path.stem)
        geo_coverage_html += "\n" + build_geo_map_html(geo_map_id, {
            "units": map_units,
            "locations": map_locations,
            "initialBounds": initial_bounds,
        }, title)

    # TEMPORAL COVERAGE (dates of interest, sourced from project_metadata.csv --
    # see project_metadata_manager.py for the field/value/description schema)

    _TEMPORAL_EVENTS = [
        ("startDate",          "Start Date"),
        ("endDate",            "End Date"),
        ("dataProcessingDate", "Data Processing Date"),
        ("unitAccessDate",     "Unit Query Date"),
    ]

    # TAXONOMIC COVERAGE
    def _collect_taxa(el, ctx):
        rank  = (el.findtext("taxonRankName")  or "").strip()
        value = (el.findtext("taxonRankValue") or "").strip()
        tid_el = el.find("taxonId")

        new_ctx = dict(ctx)
        if rank.lower() == "kingdom":
            new_ctx["kingdom"] = value

        children = el.findall("taxonomicClassification")

        if not children:
            # Deepest-nested node for this taxon -- this is the row.
            tid      = (tid_el.text            or "").strip() if tid_el is not None else ""
            provider = (tid_el.get("provider") or "").strip() if tid_el is not None else ""
            return [{
                "kingdom": new_ctx.get("kingdom", ""), "taxon": value, "rank": rank,
                "taxon_id": tid, "provider": provider,
            }]

        rows = []
        for child in children:
            rows.extend(_collect_taxa(child, new_ctx))
        return rows

    taxon_rows = []
    taxon_cov_el = dataset.find("coverage/taxonomicCoverage")
    if taxon_cov_el is not None:
        for top in taxon_cov_el.findall("taxonomicClassification"):
            taxon_rows.extend(_collect_taxa(top, {}))

    def _taxon_id_sort_key(r):
        tid = r["taxon_id"]
        try:
            return (0, int(tid))
        except ValueError:
            return (1, tid)

    taxon_rows.sort(key=_taxon_id_sort_key)

    taxonomic_coverage_html = ""
    if taxon_rows:
        rows_html = "\n".join(
            f'    <tr><td>{html_escape(r["kingdom"])}</td><td>{html_escape(r["taxon"])}</td>'
            f'<td>{html_escape(r["rank"])}</td>'
            f'<td>{html_escape(r["taxon_id"])}</td><td>{html_escape(r["provider"])}</td></tr>'
            for r in taxon_rows
        )
        taxonomic_coverage_html = (
            f'  <table>\n'
            f'    <thead><tr>'
            f'<th scope="col">Kingdom</th><th scope="col">Taxon</th><th scope="col">Taxonomic Rank</th>'
            f'<th scope="col">Taxon ID</th><th scope="col">Provider</th>'
            f'</tr></thead>\n'
            f'    <tbody>\n{rows_html}\n    </tbody>\n'
            f'  </table>'
        )

    # KEYWORDS
    keywords_html = ""
    kw_sets = dataset.findall("keywordSet")
    if kw_sets:
        all_keywords = [
            html_escape(kw.text.strip())
            for ks in kw_sets
            for kw in ks.findall("keyword")
            if kw.text
        ]
        keywords_html = ", ".join(all_keywords)

    # ADDITIONAL INFO
    additional_info_html = ""
    ai_info_el = dataset.find("additionalInfo")
    if ai_info_el is not None:
        # Skip whitespace-only paras (e.g. a lone "&#13;\n" left by the
        # metadata workbook) so an effectively empty additionalInfo still
        # triggers the section 3.3 omission below.
        paras = ai_info_el.findall("para")
        if paras:
            additional_info_html = "\n".join(
                f"<p>{format_text(p.text.strip())}</p>"
                for p in paras if p.text and p.text.strip()
            )
        elif ai_info_el.text and ai_info_el.text.strip():
            additional_info_html = f"<p>{format_text(ai_info_el.text.strip())}</p>"

    # ── Content fragments ───────────────────────────────────────────────────────
    # layout.html owns all heading markup and <section> wrapping for the outline;
    # everything here is just the raw inner content dropped into a content-only
    # placeholder. (Per-item content that repeats a variable number of times —
    # one block per data table, one per method step — still builds its own
    # heading above, since that structure can't be authored statically.)
    keywords_content = keywords_html

    methods_content          = methods_html
    datatables_content       = datatables_html
    licensing_content        = licensing_html
    additionalinfo_content   = additional_info_html
    contacts_content         = contacts_html

    # Not yet backed by EML-derived content — empty until someone fills in
    # the corresponding extraction logic above.
    dataquality_content      = ""
    acquiring_content        = ""

    # CODE AVAILABILITY (script DOI built above)
    codeavailability_content = script_doi_html

    # Data quality tables — read from the saved results_store.json (see
    # qckit.results_store.ResultsStore.save()) rather than re-merging the
    # per-site files, matching what the qmd's display chunks show.
    results_store_data = load_results_store(qc_path / "results_store.json")

    # PROCESSING (per-dataset step descriptions recorded during processing --
    # see qckit.processing_log)
    dataprocessing_content = build_processing_html(results_store_data.get("processing", {}))

    acceptance_criteria_content = records_table_html(
        results_store_data.get("criteria", []), drop_columns=("source_file",)
    )
    acceptance_rates_content = records_table_html(
        results_store_data.get("acceptance_rate", []), drop_columns=("source_file",),
        rename_columns={"SourceFile": "Dataset", "AcceptanceRate": "Acceptance Rate"},
    )
    response_rates_content = records_table_html(
        results_store_data.get("rru", []), drop_columns=("source_file",),
        rename_columns={"SourceFile": "Dataset","TotalCases": "Total Cases"},
    )

    temporal_rows = []
    for field, event_label in _TEMPORAL_EVENTS:
        entry = project_metadata.get(field)
        if entry is None:
            continue
        temporal_rows.append(
            f'    <tr><td>{event_label}</td>'
            f'<td>{html_escape(entry["value"])}</td>'
            f'<td>{html_escape(entry["description"])}</td></tr>'
        )

    if temporal_rows:
        rows_html = "\n".join(temporal_rows)
        temporal_content = (
            f'  <p class="table-caption"><strong>Table 1.3.1.1. </strong>Dates of interest '
            f'pertaining to the {title_html} data package.</p>\n'
            f'  <table>\n'
            f'    <thead><tr><th scope="col">Event</th><th scope="col">Date</th><th scope="col">Description</th></tr></thead>\n'
            f'    <tbody>\n{rows_html}\n    </tbody>\n'
            f'  </table>'
        )
    else:
        temporal_content = ""

    geographic_content = geo_coverage_html

    taxonomic_content = (
        taxonomic_coverage_html
        if taxonomic_coverage_html else "<p>This data package contains no taxonomic information.</p>"
    )

    # ── Build the style block ──────────────────────────────────────────────────
    if params["embed_styles"]:
        style_block = f"<style>\n{css_text}\n</style>"
    else:
        style_block = f'<link rel="stylesheet" href="{css_path.name}" />'

    # ── Apply substitutions to the template ───────────────────────────────────
    replacements = {
        "{{TITLE}}":                  title_html,
        "{{SUBTITLE}}":               out_path.name,
        "{{ABSTRACT}}":               abstract_html,
        "{{KEYWORDS}}":               keywords_content,
        "{{DATASETS_CONTENT}}":       datasets_content,
        "{{TABLECOUNT}}":             spell_small_number(table_count),
        "{{DATATABLES_CONTENT}}":     datatables_content,
        "{{TEMPORAL_CONTENT}}":       temporal_content,
        "{{GEOGRAPHIC_CONTENT}}":     geographic_content,
        "{{TAXONOMIC_CONTENT}}":      taxonomic_content,
        "{{DATAQUALITY_CONTENT}}":    dataquality_content,
        "{{ACCEPTANCE_CRITERIA_CONTENT}}": acceptance_criteria_content,
        "{{ACCEPTANCE_RATES_CONTENT}}":    acceptance_rates_content,
        "{{RESPONSE_RATES_CONTENT}}":      response_rates_content,
        "{{ACQUIRING_CONTENT}}":      acquiring_content,
        "{{LICENSING_CONTENT}}":      licensing_content,
        "{{ADDITIONALINFO_CONTENT}}": additionalinfo_content,
        "{{METHODS_CONTENT}}":          methods_content,
        "{{DATAPROCESSING_CONTENT}}":   dataprocessing_content,
        "{{CODEAVAILABILITY_CONTENT}}": codeavailability_content,
        "{{CONTACTS_CONTENT}}":       contacts_content,
        "{{DOI}}":                    doi_html,
        "{{DRR_DOI}}":                drr_doi,
        "{{CUI_SECTION}}":            cui_section,
    }

    output_html = template

    # No acceptance criteria → omit sections 2.1 (Acceptance Criteria) and
    # 2.2 (Response Rates) entirely, since both depend on defined criteria.
    if not results_store_data.get("criteria"):
        output_html = re.sub(
            r'[ \t]*<section id="(?:acceptance-criteria|response-rates)">.*?</section>[ \t]*\n?',
            "", output_html, flags=re.DOTALL,
        )

    # No additionalInfo in the EML → omit section 3.3 (Additional Information).
    if not additionalinfo_content.strip():
        output_html = re.sub(
            r'[ \t]*<section id="additionalinfo">.*?</section>[ \t]*\n?',
            "", output_html, flags=re.DOTALL,
        )

    for placeholder, value in replacements.items():
        output_html = output_html.replace(placeholder, value)

    output_html = output_html.replace("</head>", f"    {style_block}\n</head>", 1)

    # ── Write output ───────────────────────────────────────────────────────────
    out_path.write_text(output_html, encoding="utf-8")
    print(f"✅  readme written → {out_path.resolve()}")
    print(f"    title      : {title}")
    print(f"    abstract   : {len(abstract_html)} characters of HTML")
    print(f"    methods    : {len(methods_html)} characters of HTML")
    print(f"    datatables : {len(dataset.findall('dataTable'))} table(s), {len(datatables_html)} characters of HTML")
    print(f"    licensing  : {len(licensing_html)} characters of HTML")
    print(f"    doi        : {doi_html}")
    print(f"    drr doi    : {drr_doi}")
    print(f"    styles     : {'embedded <style> block' if params['embed_styles'] else f'external link to {css_path.name}'}")

    if params["create_word"]:
        _create_word_doc(out_path)

    _show_in_viewer(out_path)
    return out_path


if __name__ == "__main__":
    main()
