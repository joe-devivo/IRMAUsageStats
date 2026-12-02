"""
Geography Cleanser
Cleansing functions for location fields (coordinates, geometries). Each
function is switched on in the data processing sections' cleansing_steps
and records a plain-language description for the data release report.

Functions:
    split_wkt_points  Split Well-Known Text (WKT) point fields, e.g.
                      "POINT (-105.61 40.38)", into separate longitude and
                      latitude fields.
    fill_from_units   Fill missing values (park name, state, county, park
                      centroid) from the NPS units list, matched on the
                      park unit code.
    utm_to_decimal_degrees
                      Convert UTM easting/northing (with a zone) into
                      decimal-degree latitude and longitude fields, keeping
                      the source precision.
"""

import re
import warnings
from typing import Dict, List, Union

import numpy as np
import pandas as pd
from pyproj import Transformer
from shapely import wkt
from shapely.errors import ShapelyError
from shapely.geometry import Point

try:
    from qckit import processing_log
except ImportError:
    # Run directly as a script, so the repo root isn't on sys.path yet.
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from qckit import processing_log

SPLIT_WKT_POINTS_DESCRIPTION = (
    "Point locations stored as Well-Known Text (WKT), e.g. \"POINT (-105.61 40.38)\", were split into "
    "separate decimal-degree longitude and latitude fields named [field]Longitude and [field]Latitude, "
    "placed immediately after the source field; values that could not be read as a point were left missing"
)

# Fields in units.parquet that fill_from_units() can fill from
UNITS_FIELDS = ("unitFullName", "stateCode", "stateName", "countyName", "countyCode", "parkCentroid")

# Column names used by units.parquet files from the template's earlier units query
LEGACY_UNITS_COLUMNS = {"parkCode": "unitCode", "parkFullName": "unitFullName"}


def read_units(units_path: str, **kwargs) -> pd.DataFrame:
    """
    Read units.parquet with the current column names (unitCode,
    unitFullName, ...). Files written by the earlier units query, which
    named them parkCode and parkFullName, are renamed to match.
    """
    units = pd.read_parquet(units_path, **kwargs)
    return units.rename(columns={old: new for old, new in LEGACY_UNITS_COLUMNS.items()
                                 if old in units.columns and new not in units.columns})
UTM_TO_DECIMAL_DEGREES_DESCRIPTION = (
    "Point locations recorded as UTM coordinates (easting, northing, and zone) were converted to "
    "decimal-degree latitude and longitude on the same datum, rounded to match the precision of the "
    "source coordinates (whole meters to 5 decimal places, 0.1 m to 6, and so on), and placed "
    "immediately after the UTM fields; coordinates that could not be converted were left missing"
)

# Ellipsoid of each datum utm_to_decimal_degrees() accepts (keys normalized:
# upper case, no spaces/underscores/hyphens)
UTM_DATUM_ELLIPSOIDS = {
    "NAD83": "GRS80", "NAD1983": "GRS80",
    "WGS84": "WGS84", "WGS1984": "WGS84",
    "NAD27": "clrk66", "NAD1927": "clrk66",
}

# Valid UTM ranges (meters); values outside are left missing
UTM_EASTING_RANGE = (100_000, 900_000)
UTM_NORTHING_RANGE = (0, 10_000_000)


FILL_FROM_UNITS_DESCRIPTION = (
    "Missing values were filled in from the NPS units list, matched on the park unit code; values were left "
    "missing where a unit has more than one possible value (e.g. the county of a park in several counties)"
)


def _parse_wkt_point(value):
    """
    (longitude, latitude, ok) for one WKT value. Missing, blank, and
    'POINT EMPTY' values give (nan, nan, True); anything that isn't a
    readable point gives (nan, nan, False).
    """
    if pd.isna(value) or not str(value).strip():
        return np.nan, np.nan, True
    try:
        geom = wkt.loads(str(value).strip())
    except (ShapelyError, ValueError, TypeError):
        return np.nan, np.nan, False
    if not isinstance(geom, Point):
        return np.nan, np.nan, False
    if geom.is_empty:
        return np.nan, np.nan, True
    return geom.x, geom.y, True   # shapely points are (x=longitude, y=latitude)


def split_wkt_points(df: pd.DataFrame, fields: Union[str, List[str]]) -> pd.DataFrame:
    """
    Split WKT point fields into {field}Longitude and {field}Latitude.

    The two new float fields are inserted immediately after the source field
    (source, longitude, latitude); the source field is kept. The names append
    to the source name so camelCase is kept (parkCentroid -> parkCentroidLongitude).
    WKT gives coordinates as (longitude latitude), so "POINT (-105.61 40.38)"
    becomes longitude -105.61, latitude 40.38. A third (Z) coordinate is ignored.

    Args:
        df: Data to process (not modified; a copy is returned).
        fields: WKT point field name(s).

    Returns:
        A copy of df with the longitude/latitude fields added.

    Raises:
        ValueError: if {field}Longitude or {field}Latitude already exists.

    Notes:
        - Fields not in the dataframe are skipped with a warning.
        - Values that can't be read as a point (bad WKT, or another geometry
          type such as a polygon) are left missing, with a warning showing
          a few examples.
    """
    if isinstance(fields, str):
        fields = [fields]
    df = df.copy()

    missing = [f for f in fields if f not in df.columns]
    if missing:
        warnings.warn(
            f"split_wkt_points(): field(s) not found in dataframe and were skipped: {missing}. "
            f"Available columns: {list(df.columns)}",
            stacklevel=2,
        )

    details = []
    for field in fields:
        if field not in df.columns:
            continue
        lon_col, lat_col = f"{field}Longitude", f"{field}Latitude"
        existing = [c for c in (lon_col, lat_col) if c in df.columns]
        if existing:
            raise ValueError(f"split_wkt_points(): {existing} already exist; rename or drop them first.")

        parsed = [_parse_wkt_point(v) for v in df[field]]
        lon = pd.Series([p[0] for p in parsed], index=df.index, dtype="float64")
        lat = pd.Series([p[1] for p in parsed], index=df.index, dtype="float64")
        bad = pd.Series([not p[2] for p in parsed], index=df.index)

        loc = df.columns.get_loc(field)
        df.insert(loc + 1, lon_col, lon)
        df.insert(loc + 2, lat_col, lat)

        n_split, n_bad = int(lon.notna().sum()), int(bad.sum())
        print(f"{field}: {n_split:,} value(s) split into {lon_col}, {lat_col}"
              + (f"; {n_bad:,} could not be read as a point" if n_bad else ""))
        if n_bad:
            examples = df.loc[bad, field].astype(str).unique()[:5].tolist()
            warnings.warn(
                f"split_wkt_points(): {n_bad:,} value(s) in '{field}' could not be read as a WKT point "
                f"and were left missing, e.g. {examples}",
                stacklevel=2,
            )
        details.append(f"{field}: {n_split:,} values split"
                       + (f", {n_bad:,} could not be read" if n_bad else ""))

    if details:
        processing_log.record("split_wkt_points", SPLIT_WKT_POINTS_DESCRIPTION, "; ".join(details))

    return df


_ZONE_PATTERN = re.compile(r"^(?:ZONE)?\s*(\d{1,2})\s*(N|S|NORTH|SOUTH)?$")
_utm_transformers: Dict[tuple, Transformer] = {}


def _parse_zone(value):
    """
    (zone number, south) for one UTM zone value, or None if it can't be read.
    18, '18', '18N', '18 n', and 'Zone 18N' are zone 18 north; '18S' is zone
    18 south. Other letters (e.g. MGRS latitude bands such as '18T') aren't
    accepted, since 'S' would be ambiguous.
    """
    if isinstance(value, (int, np.integer)) and not isinstance(value, bool):
        number, south = int(value), False
    elif isinstance(value, (float, np.floating)):
        if not float(value).is_integer():
            return None
        number, south = int(value), False
    else:
        match = _ZONE_PATTERN.match(str(value).strip().upper())
        if not match:
            return None
        number, south = int(match.group(1)), (match.group(2) or "N").startswith("S")
    return (number, south) if 1 <= number <= 60 else None


def _datum_ellipsoid(value):
    """The ellipsoid for a datum name (e.g. 'NAD83' -> 'GRS80'), or None if unknown."""
    return UTM_DATUM_ELLIPSOIDS.get(re.sub(r"[\s_\-]", "", str(value)).upper())


def _decimals(value) -> int:
    """
    Digits after the decimal point. Text is counted as written, so '449251.50'
    gives 2; numbers use their shortest form, so 449251.0 gives 0.
    """
    if isinstance(value, (float, np.floating)):
        text = np.format_float_positional(float(value), trim="-")
    else:
        text = str(value).strip()
    return len(text.split(".", 1)[1]) if "." in text else 0


def _utm_transformer(zone: int, south: bool, ellipsoid: str) -> Transformer:
    """Inverse UTM projection to longitude/latitude on the same ellipsoid (no datum shift)."""
    key = (zone, south, ellipsoid)
    if key not in _utm_transformers:
        utm = f"+proj=utm +zone={zone}{' +south' if south else ''} +ellps={ellipsoid} +units=m +no_defs"
        _utm_transformers[key] = Transformer.from_crs(utm, f"+proj=longlat +ellps={ellipsoid} +no_defs",
                                                      always_xy=True)
    return _utm_transformers[key]


def utm_to_decimal_degrees(
    df: pd.DataFrame,
    x_col: str,
    y_col: str,
    zone,
    prefix: str = "",
    datum: str = "NAD83",
) -> pd.DataFrame:
    """
    Convert UTM easting (x) and northing (y) into decimal-degree latitude and
    longitude fields.

    The two new float fields are named latitude and longitude, or
    {prefix}Latitude and {prefix}Longitude when a prefix is given (e.g.
    'site' -> siteLatitude, siteLongitude). They are inserted, latitude then
    longitude, immediately after whichever of x_col/y_col comes later; the
    UTM fields are kept.

    Each value is rounded to match the precision of its source coordinates:
    1 m is about 0.00001 degrees, so the number of decimal places is the
    larger of the easting's and northing's decimal places plus 5 (whole
    meters -> 5 decimal places, 0.1 m -> 6, and so on). Text values are
    counted as written, so run this before types are fixed to keep trailing
    zeros ('449251.50' -> 2 decimal places).

    Latitude and longitude stay on the UTM coordinates' datum (no datum shift
    is applied), so a NAD83 UTM point gives NAD83 latitude/longitude.

    Example:
        utm_to_decimal_degrees(df, 'utmX', 'utmY', '18N')
        utm_to_decimal_degrees(df, 'easting', 'northing', 'utmZone',
                               prefix='site', datum='coordinateSystemHorizontalDatum')

    Args:
        df: Data to process (not modified; a copy is returned).
        x_col: Field holding UTM eastings (meters).
        y_col: Field holding UTM northings (meters).
        zone: A field holding each record's UTM zone, or one zone used for
            every record, e.g. '18N' or 18. N/S gives the hemisphere ('18S'
            is the southern hemisphere); no letter means north. A value that
            names a field in df is read as that field.
        prefix: Optional prefix for the new field names ('' -> latitude,
            longitude).
        datum: A field holding each record's datum, or one datum used for
            every record: 'NAD83' (default), 'NAD27', or 'WGS84'.

    Returns:
        A copy of df with the latitude/longitude fields added.

    Raises:
        ValueError: if x_col or y_col isn't in df, or the new fields already exist.

    Notes:
        - Records missing an easting, northing, or zone are left missing.
        - Records whose easting/northing isn't a number, whose zone or datum
          can't be read, or whose easting/northing is outside the valid UTM
          range are left missing, with a warning showing a few examples.
    """
    missing = [c for c in (x_col, y_col) if c not in df.columns]
    if missing:
        raise ValueError(f"utm_to_decimal_degrees(): field(s) {missing} not found in dataframe. "
                         f"Available columns: {list(df.columns)}")
    lat_col, lon_col = (f"{prefix}Latitude", f"{prefix}Longitude") if prefix else ("latitude", "longitude")
    existing = [c for c in (lat_col, lon_col) if c in df.columns]
    if existing:
        raise ValueError(f"utm_to_decimal_degrees(): {existing} already exist; rename or drop them first.")

    df = df.copy()

    def _values(setting):
        if isinstance(setting, str) and setting in df.columns:
            return df[setting]
        return pd.Series([setting] * len(df), index=df.index, dtype=object)

    zones, datums = _values(zone), _values(datum)
    x = pd.to_numeric(df[x_col], errors="coerce")
    y = pd.to_numeric(df[y_col], errors="coerce")
    parsed_zones = zones.map(lambda v: None if pd.isna(v) else _parse_zone(v))
    ellipsoids = datums.map(lambda v: None if pd.isna(v) else _datum_ellipsoid(v))

    blank = _is_missing(df[x_col]) | _is_missing(df[y_col]) | _is_missing(zones)
    problems = {}
    problems["easting/northing is not a number"] = ~blank & (x.isna() | y.isna())
    problems["zone could not be read"] = ~blank & parsed_zones.isna()
    problems["unknown datum"] = ~blank & ellipsoids.isna()
    problems["outside the valid UTM range"] = ~blank & x.notna() & y.notna() & ~(
        x.between(*UTM_EASTING_RANGE) & y.between(*UTM_NORTHING_RANGE))
    ok = ~blank
    for mask in problems.values():
        ok &= ~mask

    lat = pd.Series(np.nan, index=df.index, dtype="float64")
    lon = pd.Series(np.nan, index=df.index, dtype="float64")
    keys = pd.Series([(*z, e) for z, e in zip(parsed_zones[ok], ellipsoids[ok])], index=df.index[ok], dtype=object)
    for key in keys.unique():
        idx = keys.index[keys.map(lambda k: k == key)]
        # Lists, not arrays: pyproj reads a one-element array as a scalar point
        lon_vals, lat_vals = _utm_transformer(*key).transform(x[idx].astype(float).tolist(),
                                                              y[idx].astype(float).tolist())
        lon[idx], lat[idx] = lon_vals, lat_vals

    # Round each record to its source precision (decimal places + 5)
    places = [max(_decimals(vx), _decimals(vy)) + 5 for vx, vy in zip(df.loc[ok, x_col], df.loc[ok, y_col])]
    lat[ok] = [round(v, p) for v, p in zip(lat[ok], places)]
    lon[ok] = [round(v, p) for v, p in zip(lon[ok], places)]

    loc = max(df.columns.get_loc(x_col), df.columns.get_loc(y_col))
    df.insert(loc + 1, lat_col, lat)
    df.insert(loc + 2, lon_col, lon)

    n_converted = int(ok.sum())
    n_bad = int((~ok & ~blank).sum())
    zone_labels = sorted({f"{z}{'S' if s else 'N'}" for z, s, _ in keys}, key=lambda t: (int(t[:-1]), t[-1]))
    datum_labels = sorted({str(d) for d in datums[ok]})
    print(f"{x_col}/{y_col}: {n_converted:,} UTM coordinate(s) converted into {lat_col}, {lon_col}"
          + (f" (zone {', '.join(zone_labels)}; datum {', '.join(datum_labels)})" if n_converted else "")
          + (f"; {n_bad:,} could not be converted" if n_bad else ""))
    if n_bad:
        reasons = []
        for reason, mask in problems.items():
            if mask.any():
                examples = [f"({vx}, {vy}, zone {vz}, datum {vd})" for vx, vy, vz, vd in
                            zip(df.loc[mask, x_col], df.loc[mask, y_col], zones[mask], datums[mask])][:5]
                reasons.append(f"{int(mask.sum()):,} {reason}, e.g. {', '.join(examples)}")
        warnings.warn(
            f"utm_to_decimal_degrees(): {n_bad:,} record(s) in '{x_col}'/'{y_col}' could not be converted "
            f"and were left missing: " + "; ".join(reasons),
            stacklevel=2,
        )

    if n_converted or n_bad:
        detail = f"{x_col}/{y_col}: {n_converted:,} converted"
        if n_converted:
            detail += f" (zone {', '.join(zone_labels)}; datum {', '.join(datum_labels)})"
        if n_bad:
            detail += f", {n_bad:,} could not be converted"
        processing_log.record("utm_to_decimal_degrees", UTM_TO_DECIMAL_DEGREES_DESCRIPTION, detail)

    return df


def _is_missing(series: pd.Series) -> pd.Series:
    """True where a value is missing or a blank string."""
    missing = series.isna()
    if not pd.api.types.is_numeric_dtype(series) and not pd.api.types.is_datetime64_any_dtype(series):
        missing |= series.astype(str).str.strip().eq("")
    return missing


def _unit_key(series: pd.Series) -> pd.Series:
    """Unit codes normalized for matching (stripped, upper case)."""
    return series.where(series.isna(), series.astype(str).str.strip().str.upper())


def fill_from_units(
    df: pd.DataFrame,
    units_path: str,
    unit_col: str,
    fields: Dict[str, str],
) -> pd.DataFrame:
    """
    Fill missing values from the NPS units list (units.parquet), matched on
    the park unit code.

    Each df field is paired with a units field. Only missing (or blank) values
    are filled; existing values are never changed. The units list has one
    record per unit and county, so a unit can have several values for a
    field. A value is only filled when the unit has exactly one value for
    that field, decided field by field: ANTI is in two counties, so its
    unitFullName, stateCode and parkCentroid are filled but its countyName
    and countyCode are not.

    When a field filled from parkCentroid has been split by split_wkt_points
    (so {field}Longitude and {field}Latitude exist), missing values in those
    two fields are filled with the centroid's coordinates too.

    Example:
        fill_from_units(df, 'data/x/1_source/units.parquet', 'parkCode',
                        {'parkName': 'unitFullName', 'state': 'stateCode',
                         'parkCentroid': 'parkCentroid'})

    Args:
        df: Data to process (not modified; a copy is returned).
        units_path: Path to units.parquet.
        unit_col: The df field holding park unit codes (matched to unitCode,
            ignoring case and surrounding spaces).
        fields: {df_field: units_field} pairs. units_field is one of
            UNITS_FIELDS.

    Returns:
        A copy of df with the missing values filled.

    Raises:
        ValueError: if unit_col isn't in df or a units field isn't one of
            UNITS_FIELDS.

    Notes:
        - df fields not in the dataframe are skipped with a warning.
        - Numeric df fields get numeric values (e.g. countyCode '24043' -> 24043).
    """
    if unit_col not in df.columns:
        raise ValueError(f"fill_from_units(): unit_col '{unit_col}' not found in dataframe. "
                         f"Available columns: {list(df.columns)}")
    unknown = sorted({u for u in fields.values() if u not in UNITS_FIELDS})
    if unknown:
        raise ValueError(f"fill_from_units(): unknown units field(s) {unknown}. Valid fields: {list(UNITS_FIELDS)}")
    missing = [f for f in fields if f not in df.columns]
    if missing:
        warnings.warn(
            f"fill_from_units(): field(s) not found in dataframe and were skipped: {missing}. "
            f"Available columns: {list(df.columns)}",
            stacklevel=2,
        )

    df = df.copy()
    units = read_units(units_path)
    absent = sorted({u for u in fields.values() if u not in units.columns} | ({"unitCode"} - set(units.columns)))
    if absent:
        raise ValueError(f"fill_from_units(): {units_path} has no {absent} column(s). Rerun section 3 with the "
                         f"template's current units query, which includes the state and county fields.")
    units = units.assign(_unit=_unit_key(units["unitCode"])).dropna(subset=["_unit"])
    keys = _unit_key(df[unit_col])

    details = []
    for field, units_field in fields.items():
        if field not in df.columns:
            continue
        values = units[["_unit", units_field]].dropna()
        values = values[values[units_field].astype(str).str.strip() != ""]
        grouped = values.groupby("_unit")[units_field]
        counts = grouped.nunique()
        lookup = grouped.first()[counts == 1]
        ambiguous = set(counts.index[counts > 1])

        targets = [field]
        lon_col, lat_col = f"{field}Longitude", f"{field}Latitude"
        if units_field == "parkCentroid" and lon_col in df.columns and lat_col in df.columns:
            targets += [lon_col, lat_col]

        for target in targets:
            to_fill = _is_missing(df[target])
            fill = keys[to_fill].map(lookup)
            if target != field:
                coords = fill.map(lambda v: _parse_wkt_point(v)[:2] if pd.notna(v) else (np.nan, np.nan))
                fill = coords.map(lambda c: c[0] if target == lon_col else c[1]).astype("float64")
            elif pd.api.types.is_numeric_dtype(df[target]):
                if df[target].isna().all():
                    # An all-empty field can be numeric only because it has no values
                    df[target] = df[target].astype(object)
                else:
                    fill = pd.to_numeric(fill, errors="coerce")
            fill = fill.dropna()
            if len(fill):
                df.loc[fill.index, target] = fill.values

            n_filled = len(fill)
            n_left = int(to_fill.sum()) - n_filled
            n_ambiguous = keys[to_fill].isin(ambiguous).sum()
            print(f"{target} <- {units_field}: {n_filled:,} filled, {n_left:,} left missing"
                  + (f" ({n_ambiguous:,} with more than one possible value)" if n_ambiguous else ""))
            if n_filled:
                details.append(f"{target} from {units_field}: {n_filled:,} filled")

    if details:
        processing_log.record("fill_from_units", FILL_FROM_UNITS_DESCRIPTION, "; ".join(details))

    return df


# Example usage
if __name__ == "__main__":
    df = pd.DataFrame({
        'siteCode': ['A', 'B', 'C', 'D', 'E', 'F'],
        'parkCentroid': [
            'POINT (-105.61202036694823 40.379084211666324)',
            'POINT Z (-105.5 40.3 2500)',
            None,
            '   ',
            'POLYGON ((0 0, 1 0, 1 1, 0 0))',
            'not wkt',
        ],
        'parkCode': ['ROMO'] * 6,
    })
    print("Original Data:")
    print(df.to_string())
    print("\n" + "=" * 60 + "\n")

    result = split_wkt_points(df, ['parkCentroid'])
    print("\nSplit Data:")
    print(result.to_string())
    print("\n" + "=" * 60 + "\n")

    utm = pd.DataFrame({
        'siteCode': ['CAHACALO01', 'CAHACALO04', 'X1', 'X2'],
        'utmX': ['449251', '357379.5', None, 'bad'],
        'utmY': ['3960740', '3836695.25', '3960740', '3960740'],
        'depth': [0.76, 1.07, 1.0, 1.2],
    })
    print("UTM Data:")
    print(utm.to_string())
    result = utm_to_decimal_degrees(utm, 'utmX', 'utmY', '18N')
    print("\nConverted Data:")
    print(result.to_string())
