"""
NPS Park Boundary Point Validator
==================================
Reads a DataFrame with parkCode, latitude, and longitude columns.
For each unique parkCode, retrieves the park boundary polygon from
NPS IRMA services, then tests whether each point falls within its
park's boundary. Produces a text report and a map of any failures.

An optional buffer (in meters) widens each park boundary outward before
testing, so points within that distance of the park still pass.

Usage
-----
    python geography_checker.py --input your_data.csv \
        [--park-col parkCode] \
        [--lat-col latitude] \
        [--lon-col longitude] \
        [--buffer 0] \
        [--output-map boundary_check_map.png]

Or import and call `run_boundary_check(df)` directly from another script.
"""

import argparse
import sys
from pathlib import Path

import pandas as pd
import requests
from pyproj import Transformer
from shapely import wkt
from shapely.geometry import Point, MultiPolygon, Polygon
from shapely.ops import transform, unary_union

try:
    from qckit import processing_log
except ImportError:
    # Run directly as a script, so the repo root isn't on sys.path yet.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from qckit import processing_log

PROCESSING_DESCRIPTION = (
    "Point locations were checked against park boundaries from the NPS Unit Service (IRMA), "
    "after converting coordinates to WGS84 where needed; points outside their park boundary "
    "were flagged as Rejected (R) with flag code LOP (Location Outside Park)"
)


def processing_description(buffer_m: float | None = None) -> str:
    """
    PROCESSING_DESCRIPTION, adjusted for a boundary buffer of *buffer_m*
    meters (None or 0 = no buffer, which returns PROCESSING_DESCRIPTION).
    """
    if not buffer_m:
        return PROCESSING_DESCRIPTION
    return (
        f"Point locations were checked against park boundaries from the NPS Unit Service (IRMA), "
        f"buffered outward by {buffer_m:g} m, after converting coordinates to WGS84 where needed; "
        f"points outside the buffered park boundary were flagged as Rejected (R) with flag code "
        f"LOP (Location Outside Park)"
    )


# ──────────────────────────────────────────────────────────────────────────────
# Datum / CRS helpers
# ──────────────────────────────────────────────────────────────────────────────

# IRMA boundaries are always returned in WGS84 (EPSG:4326).
_BOUNDARY_CRS = "EPSG:4326"

# Flag code recorded (in location_flagcode / df_flags_summary) for points
# found outside their park boundary: "Location Outside Park".
_LOCATION_OUTSIDE_PARK_CODE = "LOP"

# Cache Transformer objects so we don't rebuild them for every row.
_transformer_cache: dict[str, Transformer] = {}

def _to_wgs84(lat: float, lon: float, datum: str) -> tuple[float, float]:
    """
    Reproject (lat, lon) from *datum* to WGS84 if needed.
    *datum* is matched case-insensitively; WGS84/WGS 84 are passed through
    unchanged.  Any unrecognised datum is also passed through with a warning.
    Returns (lat, lon) in WGS84.
    """
    if datum is None:
        return lat, lon
    norm = datum.strip().upper().replace(" ", "")
    if norm in ("WGS84", "WGS1984", "EPSG:4326"):
        return lat, lon

    # Map common datum names to EPSG codes
    epsg_map = {
        "NAD83":     "EPSG:4269",
        "NAD27":     "EPSG:4267",
        "ETRS89":    "EPSG:4258",
        "GDA94":     "EPSG:4283",
        "GDA2020":   "EPSG:7844",
    }
    src_crs = epsg_map.get(norm)
    if src_crs is None:
        # Try passing the raw string directly to pyproj
        try:
            src_crs = datum
            _ = Transformer.from_crs(src_crs, _BOUNDARY_CRS, always_xy=True)
        except Exception:
            print(f"  [WARNING] Unrecognised datum '{datum}' — treating as WGS84.")
            return lat, lon

    if src_crs not in _transformer_cache:
        _transformer_cache[src_crs] = Transformer.from_crs(
            src_crs, _BOUNDARY_CRS, always_xy=True
        )
    lon_wgs, lat_wgs = _transformer_cache[src_crs].transform(lon, lat)
    return lat_wgs, lon_wgs


# ──────────────────────────────────────────────────────────────────────────────
# Composite park definitions
# ──────────────────────────────────────────────────────────────────────────────
# Some NPS units are split across multiple IRMA unit codes. When a park code
# listed here is encountered, boundaries for all associated unit codes are
# fetched and merged into a single geometry that is used as the authoritative
# boundary for that park code.
COMPOSITE_PARKS: dict[str, list[str]] = {
    "DENA": ["DENA", "DENG", "DENP"],
    "LACL": ["LACL","LACP"],
    "GAAR": ["GAAR","GAAP","GAAG"],
    "WRST": ["WRST","WRSP"],
    "NOCA": ["NOCA","ROLA","LACH"]
}

# ──────────────────────────────────────────────────────────────────────────────
# IRMA helper functions (adapted from IRMA.py)
# ──────────────────────────────────────────────────────────────────────────────

def _fetch_park_boundary(park_code: str) -> str | None:
    """
    Return a WKT string covering the FULL boundary of *park_code*, or None on
    failure.

    The IRMA API may return multiple records per park (e.g. separate polygons
    for different management units). We fetch all of them with detail=full and
    union them into a single geometry so that points inside any part of the park
    are correctly identified as within the boundary.
    """
    url = f"https://irmaservices.nps.gov/Unit/v2/api/{park_code}/geography"
    params = {"detail": "feature", "dataformat": "wkt"}
    headers = {"Accept": "application/json"}
    try:
        response = requests.get(url, headers=headers, params=params, timeout=30)
        if response.status_code == 200:
            data = response.json()
            if not data:
                return None
            # Parse every returned geometry and union them together
            geoms = []
            for record in data:
                wkt_str = record.get("Geography")
                if wkt_str:
                    try:
                        geoms.append(wkt.loads(wkt_str))
                    except Exception:
                        pass
            if not geoms:
                return None
            union_geom = unary_union(geoms)
            return union_geom.wkt
        else:
            print(
                f"  [WARNING] Could not retrieve boundary for '{park_code}' "
                f"(HTTP {response.status_code})"
            )
    except requests.RequestException as exc:
        print(f"  [WARNING] Network error for '{park_code}': {exc}")
    return None


# ──────────────────────────────────────────────────────────────────────────────
# Core validation logic
# ──────────────────────────────────────────────────────────────────────────────

def _load_boundaries(park_codes: list[str]) -> dict:
    """
    Fetch boundaries for each unique park code (once per code).
    Returns {park_code: {"geom": shapely geometry or None, "wkt": str or None}}.
    """
    boundaries = {}
    unique_codes = sorted(set(park_codes))
    print(f"\nFetching boundaries for {len(unique_codes)} unique park(s)…")
    for code in unique_codes:
        if code in COMPOSITE_PARKS:
            unit_codes = COMPOSITE_PARKS[code]
            print(f"  → {code} (composite: {', '.join(unit_codes)})", end=" ", flush=True)
            geoms = []
            for unit in unit_codes:
                wkt_str = _fetch_park_boundary(unit)
                if wkt_str:
                    try:
                        geoms.append(wkt.loads(wkt_str))
                    except Exception:
                        pass
            if geoms:
                merged = unary_union(geoms)
                boundaries[code] = {"geom": merged, "wkt": merged.wkt}
                print("✓")
            else:
                print("[no geometry retrieved]")
                boundaries[code] = {"geom": None, "wkt": None}
        else:
            print(f"  → {code}", end=" ", flush=True)
            wkt_str = _fetch_park_boundary(code)
            if wkt_str:
                try:
                    geom = wkt.loads(wkt_str)
                    boundaries[code] = {"geom": geom, "wkt": wkt_str}
                    print("✓")
                except Exception as exc:
                    print(f"[parse error: {exc}]")
                    boundaries[code] = {"geom": None, "wkt": None}
            else:
                boundaries[code] = {"geom": None, "wkt": None}
    return boundaries


def _validate_buffer(buffer_m) -> float | None:
    """Return *buffer_m* as a float (None for no buffer); reject bad values."""
    if buffer_m is None:
        return None
    try:
        buffer_m = float(buffer_m)
    except (TypeError, ValueError):
        raise ValueError(f"buffer_m must be a number of meters (got {buffer_m!r})")
    if buffer_m < 0 or buffer_m != buffer_m:   # negative or NaN
        raise ValueError(f"buffer_m must be zero or positive (got {buffer_m!r})")
    return buffer_m or None


def _buffer_geometry(geom, buffer_m: float):
    """
    Return *geom* (WGS84) grown outward by *buffer_m* meters, inclusive of the
    original polygon(s).

    The buffer is drawn in an azimuthal equidistant projection centred on the
    geometry, so the distance is in true meters rather than degrees, then the
    result is projected back to WGS84.
    """
    centre = geom.centroid
    local_crs = (
        f"+proj=aeqd +lat_0={centre.y} +lon_0={centre.x} "
        "+x_0=0 +y_0=0 +datum=WGS84 +units=m +no_defs"
    )
    to_local = Transformer.from_crs(_BOUNDARY_CRS, local_crs, always_xy=True)
    to_wgs84 = Transformer.from_crs(local_crs, _BOUNDARY_CRS, always_xy=True)
    buffered = transform(to_local.transform, geom).buffer(buffer_m)
    # Union with the original so nothing inside the park can be lost to
    # round-trip reprojection error along the boundary.
    return unary_union([transform(to_wgs84.transform, buffered), geom])


def _point_in_boundary(lat: float, lon: float, geom, datum: str = None):
    """
    Return True/False if (lat, lon) lies within *geom*.
    Returns None if geom is unavailable (boundary fetch failed).
    If datum is provided and is not WGS84, reprojects to WGS84 first.
    """
    if geom is None:
        return None           # boundary unavailable — cannot test
    lat, lon = _to_wgs84(lat, lon, datum)
    point = Point(lon, lat)   # shapely uses (x=lon, y=lat)
    return geom.contains(point)


def run_boundary_check(
    df: pd.DataFrame,
    park_col: str = "parkCode",
    lat_col: str = "latitude",
    lon_col: str = "longitude",
    site_col: str | None = "siteCode",
    datum_col: str | None = "coordinateSystemHorizontalDatum",
    output_map: str | Path | None = "images/boundary_check_map.png",
    results=None,
    source_file: str = "",
    buffer_m: float | None = None,
) -> pd.DataFrame:
    """
    Validate that each (lat, lon) point lies within its park boundary.

    Parameters
    ----------
    df          : Input DataFrame with at least *park_col*, *lat_col*, *lon_col*.
    park_col    : Column name holding the NPS park code.
    lat_col     : Column name holding latitude (decimal degrees).
    lon_col     : Column name holding longitude (decimal degrees).
    site_col    : Column name holding the site code label (None = no labels).
    datum_col   : Column name holding the horizontal datum (e.g. "WGS84",
                  "NAD83"). Points are reprojected to WGS84 before testing if
                  needed. Pass None to skip reprojection entirely.
    output_map  : File path for the output map PNG (None = skip map).
    results     : Optional DQResults object. When provided, the boundary check
                  appends location_flag and location_flagcode to df_flagged,
                  and adds rows to df_criteria, df_acceptance_rate, df_rru,
                  and df_flags_summary. Points outside their park boundary get
                  location_flag='R' and location_flagcode='LOP' (Location
                  Outside Park); points with a missing latitude/longitude,
                  or whose park boundary couldn't be retrieved, are left
                  blank and counted as missing (M);
                  location_flag/location_flagcode are only
                  added to df_flagged when at least one point fails (if all
                  points pass, both columns are omitted, and no rows are
                  added to df_flags_summary).
    source_file : Label for the SourceFile column in results tables.
    buffer_m    : Optional buffer distance in meters. When given (and > 0),
                  each park boundary is grown outward by this distance
                  (keeping the original polygon) and points are tested
                  against the buffered boundary, so points within *buffer_m*
                  meters of the park pass. None or 0 = test against the park
                  boundary itself.

    Returns
    -------
    DataFrame of rows whose points are OUTSIDE their park boundary (or the
    buffered boundary, when *buffer_m* is given); empty if all pass.
    """

    # ── validate columns ──────────────────────────────────────────────────────
    missing = [c for c in (park_col, lat_col, lon_col) if c not in df.columns]
    if missing:
        raise ValueError(f"Column(s) not found in DataFrame: {missing}")

    buffer_m = _validate_buffer(buffer_m)

    # ── deduplicate for API calls ─────────────────────────────────────────────
    boundaries = _load_boundaries(df[park_col].dropna().unique().tolist())

    # ── buffer boundaries if requested ────────────────────────────────────────
    # "test_geom" is what points are tested against; "geom"/"wkt" stay the
    # park's own boundary (returned as boundary_wkt and drawn on the map).
    if buffer_m:
        print(f"\nBuffering park boundaries by {buffer_m:g} m…")
    for entry in boundaries.values():
        geom = entry["geom"]
        entry["test_geom"] = (
            _buffer_geometry(geom, buffer_m) if buffer_m and geom is not None else geom
        )

    # ── test each row (de-duplicate identical park+point combos) ─────────────
    # Build a lookup for unique (park, lat, lon) triples so we don't retest.
    combo_cache: dict[tuple, bool] = {}

    datum_present = datum_col and datum_col in df.columns

    def _check_row(row):
        if pd.isna(row[lat_col]) or pd.isna(row[lon_col]):
            return None       # no coordinates — cannot test
        datum = row[datum_col] if datum_present else None
        key = (row[park_col], row[lat_col], row[lon_col], datum)
        if key not in combo_cache:
            entry = boundaries.get(row[park_col], {})
            combo_cache[key] = _point_in_boundary(
                row[lat_col], row[lon_col], entry.get("test_geom"), datum=datum
            )
        return combo_cache[key]

    print("\nTesting point locations…")
    df = df.copy()
    df["_within_boundary"] = df.apply(_check_row, axis=1)
    missing_coords = df[lat_col].isna() | df[lon_col].isna()

    if buffer_m:
        criteria_text = f"Location within park boundary or within {buffer_m:g} m of it"
        annotation_text = f"Location more than {buffer_m:g} m outside park boundary"
    else:
        criteria_text = "Location within park boundary"
        annotation_text = "Location outside park boundary"

    # ── update DQResults if provided ─────────────────────────────────────────
    if results is not None:
        field_name = f"{lat_col}/{lon_col}"
        # Points that couldn't be checked (missing coordinates, or park
        # boundary unavailable) are left
        # unflagged (blank), matching how dq_evaluator treats values it can't
        # evaluate: excluded from Observations and counted as missing (M).
        location_flag = df["_within_boundary"].map(
            {True: "A", False: "R"}
        ).fillna("")

        # Only insert location_flag/location_flagcode into df_flagged when at
        # least one point failed (received an 'R'); columns of all 'A'/blank
        # values are not useful.
        if (location_flag == "R").any():
            location_flagcode = location_flag.map(
                {"R": _LOCATION_OUTSIDE_PARK_CODE}
            ).fillna("")

            flagged = results.df_flagged
            if lon_col in flagged.columns:
                insert_pos = flagged.columns.get_loc(lon_col) + 1
            else:
                insert_pos = len(flagged.columns)
            flagged.insert(insert_pos, "location_flag", location_flag.values)
            flagged.insert(insert_pos + 1, "location_flagcode", location_flagcode.values)

        # Append criteria row. SourceFile matches dq_evaluator.py's df_criteria
        # rows, so ResultsStore.add()'s cross-dataset drop_duplicates() can't
        # collapse this row with an identical one from a different dataset.
        new_criteria = pd.DataFrame([{
            "SourceFile": source_file,
            "Measure": field_name,
            "Acceptance Criteria": criteria_text,
        }])
        results.df_criteria = pd.concat(
            [results.df_criteria, new_criteria], ignore_index=True
        )

        # Compute and append acceptance rate row
        n_total = len(location_flag)
        cnt_a = int((location_flag == "A").sum())
        cnt_r = int((location_flag == "R").sum())
        cnt_m = int((location_flag == "").sum())
        n_obs = cnt_a + cnt_r
        rate = cnt_a / n_obs if n_obs > 0 else float("nan")
        new_acc = pd.DataFrame([{
            "SourceFile":     source_file,
            "Measure":          field_name,
            "Observations":   n_obs,
            "A":              cnt_a,
            "C":              0,
            "R":              cnt_r,
            "S":              0,
            "AcceptanceRate":  rate,
        }])
        results.df_acceptance_rate = pd.concat(
            [results.df_acceptance_rate, new_acc], ignore_index=True
        )

        # Compute and append RRU row
        rru_val = cnt_a / n_total if n_total > 0 else float("nan")
        rru_row = {
            "SourceFile": source_file,
            "Measure":      field_name,
            "TotalCases": n_total,
            "AC":         cnt_a,
            "RS":         cnt_r,
            "M":          cnt_m,
            "RRU":        rru_val,
        }
        if "NS" in results.df_rru.columns:
            rru_row["NS"] = 0
        new_rru = pd.DataFrame([rru_row])
        results.df_rru = pd.concat(
            [results.df_rru, new_rru], ignore_index=True
        )

        # Append to df_flags_summary (R-only, mirroring DQEvaluator's own
        # unique-combo aggregation) so out-of-boundary points show up in the
        # table used to guide corrections.
        failing = df[location_flag == "R"]
        if not failing.empty:
            if site_col and site_col in failing.columns:
                field_values = failing.apply(
                    lambda row: f"{row[site_col]} ({row[park_col]}: {row[lat_col]}, {row[lon_col]})",
                    axis=1,
                )
            else:
                field_values = failing.apply(
                    lambda row: f"{row[park_col]}: {row[lat_col]}, {row[lon_col]}",
                    axis=1,
                )
            new_summary = pd.DataFrame({
                "Field Tested": field_name,
                "Field Value":  field_values.values,
                "Flag":         "R",
                "Flag Code":    _LOCATION_OUTSIDE_PARK_CODE,
                "Annotation":   annotation_text,
            })
            new_summary = (
                new_summary.groupby(
                    ["Field Tested", "Field Value", "Flag", "Flag Code", "Annotation"],
                    dropna=False,
                )
                .size()
                .reset_index(name="Count")
            )
            results.df_flags_summary = pd.concat(
                [results.df_flags_summary, new_summary], ignore_index=True
            )

    outside_df     = df[df["_within_boundary"] == False].drop(columns=["_within_boundary"])  # noqa: E712
    unverified_df  = df[df["_within_boundary"].isna() & ~missing_coords].drop(columns=["_within_boundary"])
    n_missing      = int(missing_coords.sum())
    df.drop(columns=["_within_boundary"], inplace=True)

    # ── attach WKT boundary, reprojected coords to failing/unverified rows ───
    wkt_map = {code: entry["wkt"] for code, entry in boundaries.items()}

    def _enrich(result_df):
        result_df = result_df.copy()
        result_df["boundary_wkt"] = result_df[park_col].map(wkt_map)
        if datum_present and not result_df.empty:
            coords = result_df.apply(
                lambda row: _to_wgs84(row[lat_col], row[lon_col], row[datum_col]),
                axis=1, result_type="expand"
            )
            coords.columns = ["_plot_lat", "_plot_lon"]
            result_df["_plot_lat"] = coords["_plot_lat"]
            result_df["_plot_lon"] = coords["_plot_lon"]
        else:
            result_df["_plot_lat"] = result_df[lat_col]
            result_df["_plot_lon"] = result_df[lon_col]
        return result_df

    outside_df    = _enrich(outside_df)
    unverified_df = _enrich(unverified_df)

    # ── trim returned DataFrame to requested columns ───────────────────────────
    return_cols = [c for c in [park_col, site_col, lat_col, lon_col,
                               "_plot_lat", "_plot_lon", "boundary_wkt"]
                   if c and c in outside_df.columns]
    outside_df    = outside_df[return_cols]
    unverified_df = unverified_df[[c for c in return_cols if c in unverified_df.columns]]

    # ── text report ───────────────────────────────────────────────────────────
    _print_report(df, outside_df, unverified_df, park_col, lat_col, lon_col, site_col=site_col,
                  n_missing=n_missing, buffer_m=buffer_m)

    boundary_label = f"park boundary (buffered by {buffer_m:g} m)" if buffer_m else "park boundary"
    detail = f"{len(outside_df):,} of {len(df):,} points outside their {boundary_label}"
    if n_missing:
        detail += f"; {n_missing:,} left unflagged because coordinates were missing"
    if len(unverified_df):
        detail += f"; {len(unverified_df):,} left unflagged because the park boundary was unavailable"
    processing_log.record("boundary_check", processing_description(buffer_m), detail)

    # ── map ───────────────────────────────────────────────────────────────────
    map_df = pd.concat([outside_df, unverified_df], ignore_index=False)
    if output_map is not None and not map_df.empty:
        plot_lat_col = "_plot_lat" if "_plot_lat" in map_df.columns else lat_col
        plot_lon_col = "_plot_lon" if "_plot_lon" in map_df.columns else lon_col
        _generate_map(map_df, boundaries, park_col, plot_lat_col, plot_lon_col,
                      output_map, site_col=site_col, buffer_m=buffer_m)
    elif output_map is not None:
        print("\n[INFO] No failed points — map not generated.")

    return outside_df


# ──────────────────────────────────────────────────────────────────────────────
# Reporting
# ──────────────────────────────────────────────────────────────────────────────

def _print_report(df, outside_df, unverified_df, park_col, lat_col, lon_col, site_col=None,
                  n_missing=0, buffer_m=None):
    total      = len(df)
    n_fail     = len(outside_df)
    n_unverif  = len(unverified_df)
    n_pass     = total - n_fail - n_unverif - n_missing
    bar = "═" * 60
    print(f"\n{bar}")
    print("  NPS PARK BOUNDARY CHECK — RESULTS")
    if buffer_m:
        print(f"  (boundaries buffered by {buffer_m:g} m)")
    print(bar)
    print(f"  Total records checked : {total}")
    print(f"  Within boundary       : {n_pass}")
    print(f"  Outside boundary      : {n_fail}")
    print(f"  Boundary unavailable  : {n_unverif}")
    print(f"  Missing coordinates   : {n_missing}")
    print(bar)

    if n_fail == 0 and n_unverif == 0 and n_missing == 0:
        print(
            "\n  ✅  All latitude/longitude point locations are within\n"
            "      their associated park boundary."
        )
    else:
        if n_fail > 0:
            print(
                f"\n  ⚠️   {n_fail} record(s) have point locations OUTSIDE\n"
                "      their associated park boundary:\n"
            )
            for code, grp in outside_df.groupby(park_col):
                print(f"  Park: {code}  ({len(grp)} point(s) outside boundary)")

        if n_unverif > 0:
            print(
                f"\n  ⚠️   {n_unverif} record(s) could NOT be verified because\n"
                "      their park boundary could not be retrieved:\n"
            )
            for code, grp in unverified_df.groupby(park_col):
                print(f"  Park: {code}  ({len(grp)} point(s) unverified)")

        if n_missing > 0:
            print(
                f"\n  ⚠️   {n_missing} record(s) could NOT be checked because\n"
                f"      {lat_col} and/or {lon_col} is missing."
            )

    print(f"\n{bar}\n")


# ──────────────────────────────────────────────────────────────────────────────
# Map generation
# ──────────────────────────────────────────────────────────────────────────────

def _generate_map(outside_df, boundaries, park_col, lat_col, lon_col,
                  output_path, site_col=None, buffer_m=None):
    """
    Draw one subplot per affected park showing:
      • the park boundary polygon (blue fill, darker blue edge)
      • the buffered boundary (dashed orange outline), when *buffer_m* is set
      • failed points (red ×) labelled with siteCode when site_col is provided
    """
    try:
        import matplotlib.pyplot as plt
        import matplotlib.patches as mpatches
        from matplotlib.patches import PathPatch
        from matplotlib.path import Path as MplPath
        import numpy as np
    except ImportError:
        print("[WARNING] matplotlib not available — skipping map.")
        return

    affected_parks = outside_df[park_col].unique()
    n_parks = len(affected_parks)

    cols = min(n_parks, 3)
    rows = (n_parks + cols - 1) // cols
    fig, axes = plt.subplots(rows, cols,
                             figsize=(6 * cols, 5 * rows),
                             squeeze=False)
    fig.suptitle("Points Outside Park Boundary", fontsize=14, fontweight="bold",
                 y=1.01)

    for idx, code in enumerate(affected_parks):
        ax = axes[idx // cols][idx % cols]
        geom = boundaries.get(code, {}).get("geom")
        buffered = boundaries.get(code, {}).get("test_geom") if buffer_m else None
        pts  = outside_df[outside_df[park_col] == code]

        # ── draw boundary ─────────────────────────────────────────────────────
        if buffered is not None:
            _plot_geometry(ax, buffered, facecolor="none", edgecolor="#e6550d",
                           linestyle="--", alpha=1.0, zorder=3)
        if geom is not None:
            _plot_geometry(ax, geom)

        # ── plot failed points ────────────────────────────────────────────────
        ax.scatter(
            pts[lon_col], pts[lat_col],
            marker="x", color="red", s=80, linewidths=2,
            zorder=5, label="Outside boundary",
        )

        # ── label each point with its site code ───────────────────────────────
        if site_col and site_col in pts.columns:
            for _, row in pts.iterrows():
                ax.annotate(
                    str(row[site_col]),
                    xy=(row[lon_col], row[lat_col]),
                    xytext=(5, 5),
                    textcoords="offset points",
                    fontsize=7,
                    color="darkred",
                    zorder=6,
                )

        # ── set axis limits to cover both the full park boundary and all failed points ────
        all_lons = list(pts[lon_col].dropna())
        all_lats = list(pts[lat_col].dropna())
        extent_geom = buffered if buffered is not None else geom
        if extent_geom is not None:
            bnd = extent_geom.bounds  # (minx, miny, maxx, maxy)
            all_lons += [bnd[0], bnd[2]]
            all_lats += [bnd[1], bnd[3]]
        if all_lons and all_lats:
            x_min, x_max = min(all_lons), max(all_lons)
            y_min, y_max = min(all_lats), max(all_lats)
            x_pad = max((x_max - x_min) * 0.12, 0.05)
            y_pad = max((y_max - y_min) * 0.12, 0.05)
            ax.set_xlim(x_min - x_pad, x_max + x_pad)
            ax.set_ylim(y_min - y_pad, y_max + y_pad)

        title = f"Park: {code}" if geom is not None else f"Park: {code} (boundary unavailable)"
        ax.set_title(title, fontweight="bold")
        ax.set_xlabel("Longitude")
        ax.set_ylabel("Latitude")

        legend_handles = [
            plt.Line2D([0], [0], marker="x", color="red", linestyle="None",
                       markersize=8, markeredgewidth=2,
                       label="Outside boundary"),
        ]
        if buffered is not None:
            legend_handles.insert(0, plt.Line2D(
                [0], [0], color="#e6550d", linestyle="--",
                label=f"{buffer_m:g} m buffer",
            ))
        if geom is not None:
            legend_handles.insert(0, mpatches.Patch(
                facecolor="#aec6e8", edgecolor="#2171b5", label="Park boundary"
            ))
        ax.legend(handles=legend_handles, fontsize=8, loc="best")
        ax.grid(True, linestyle="--", alpha=0.4)

    # hide any unused subplots
    for idx in range(n_parks, rows * cols):
        axes[idx // cols][idx % cols].set_visible(False)

    plt.tight_layout()
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    plt.savefig(output_path, dpi=150, bbox_inches="tight")
    plt.close(fig)
    print(f"[INFO] Map saved to: {output_path}")


def _plot_geometry(ax, geom, facecolor="#aec6e8", edgecolor="#2171b5",
                   linestyle="-", alpha=0.5, zorder=2):
    """Fill (or outline) a Shapely Polygon or MultiPolygon on *ax*."""
    import matplotlib.pyplot as plt
    from matplotlib.patches import Polygon as MplPolygon
    from matplotlib.collections import PatchCollection
    import numpy as np

    polys = []
    if isinstance(geom, Polygon):
        polys = [geom]
    elif isinstance(geom, MultiPolygon):
        polys = list(geom.geoms)
    else:
        # For any other geometry type attempt to extract coords
        try:
            polys = list(geom.geoms)
        except AttributeError:
            return

    patches = []
    for poly in polys:
        coords = np.array(poly.exterior.coords)
        patches.append(MplPolygon(coords, closed=True))

    collection = PatchCollection(
        patches,
        facecolor=facecolor,
        edgecolor=edgecolor,
        linewidth=1.0,
        linestyle=linestyle,
        alpha=alpha,
        zorder=zorder,
    )
    ax.add_collection(collection)


# ──────────────────────────────────────────────────────────────────────────────
# CLI entry-point
# ──────────────────────────────────────────────────────────────────────────────

def _parse_args():
    parser = argparse.ArgumentParser(
        description="Validate that lat/lon points lie within NPS park boundaries."
    )
    parser.add_argument("--input", required=True,
                        help="Path to CSV (or Excel) file with park/lat/lon data.")
    parser.add_argument("--park-col", default="parkCode",
                        help="Column name for the NPS park code (default: parkCode).")
    parser.add_argument("--lat-col",  default="latitude",
                        help="Column name for latitude (default: latitude).")
    parser.add_argument("--lon-col",  default="longitude",
                        help="Column name for longitude (default: longitude).")
    parser.add_argument("--datum-col", default="coordinateSystemHorizontalDatum",
                        help="Column name for the horizontal datum (default: "
                             "coordinateSystemHorizontalDatum). "
                             "Pass 'none' to skip reprojection.")
    parser.add_argument("--site-col", default="siteCode",
                        help="Column name for the site code label on the map "
                             "(default: siteCode). Pass 'none' to disable labels.")
    parser.add_argument("--buffer", type=float, default=None,
                        help="Optional buffer distance in meters. Each park "
                             "boundary is grown outward by this distance and "
                             "points within the buffered boundary pass "
                             "(default: no buffer).")
    parser.add_argument("--output-map", default="boundary_check_map.png",
                        help="Output path for the failure map PNG "
                             "(default: boundary_check_map.png). "
                             "Pass 'none' to skip map generation.")
    return parser.parse_args()


def main():
    args = _parse_args()

    # ── load input ────────────────────────────────────────────────────────────
    input_path = Path(args.input)
    if not input_path.exists():
        sys.exit(f"ERROR: input file not found: {input_path}")

    suffix = input_path.suffix.lower()
    if suffix in (".xls", ".xlsx"):
        df = pd.read_excel(input_path)
    elif suffix in (".csv",):
        df = pd.read_csv(input_path)
    elif suffix in (".tsv",):
        df = pd.read_csv(input_path, sep="\t")
    else:
        sys.exit(f"ERROR: unsupported file type '{suffix}'. Use CSV or Excel.")

    print(f"Loaded {len(df)} row(s) from '{input_path}'.")

    map_out = None if args.output_map.lower() == "none" else args.output_map

    # ── run check ─────────────────────────────────────────────────────────────
    site_col_arg  = None if args.site_col.lower()  == "none" else args.site_col
    datum_col_arg = None if args.datum_col.lower() == "none" else args.datum_col

    run_boundary_check(
        df,
        park_col=args.park_col,
        lat_col=args.lat_col,
        lon_col=args.lon_col,
        site_col=site_col_arg,
        datum_col=datum_col_arg,
        output_map=map_out,
        buffer_m=args.buffer,
    )


if __name__ == "__main__":
    main()
