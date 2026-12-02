"""
additional_project_metadata.py

Scans a directory of CSV/Parquet data files to derive:
  - contentUnits : alphabetically-sorted, comma-separated list of NPS parkCode
                   values (only codes that resolve to a units.parquet record
                   with a non-missing parkCentroid)
  - startDate    : earliest date found across start_date_fields
  - endDate      : latest date found across end_date_fields

...plus, from an optional data_files list, pipe-delimited file_names,
data_names and data_descriptions rows, and writes/updates those rows in
project_metadata.csv.

Notes on assumptions (since only 4 parameters were specified but the source
units.parquet and target project_metadata.csv live in separate locations):
  - `source_data_directory` : folder containing units.parquet
  - `project_data_directory`: folder containing project_metadata.csv
  These are added as extra keyword parameters with the directory itself as a
  sensible default, so the function still works if all three files/paths are
  co-located.
  - Files are scanned non-recursively (top level of `directory` only).
  - The alphabetized parkCode string is comma-separated (e.g. "ACAD,DENA,YELL").
  - Parquet files are read with engine="fastparquet" to avoid pyarrow/
    reticulate conflicts.
"""

from __future__ import annotations

import glob
import os
from pathlib import Path
from typing import Iterable

import pandas as pd
import requests

from datacleansing.geography import read_units

PARQUET_ENGINE = "fastparquet"

# The service EMLeditor::set_content_units() gets each unit's polygon from
# (section 6.6); it fails for a unit this returns no geography for.
UNIT_GEOGRAPHY_URL = "https://irmaservices.nps.gov/Unit/v2/api/{code}/geography"


def _list_data_files(data_directory: str) -> list[str]:
    files = glob.glob(os.path.join(data_directory, "*.csv"))
    files += glob.glob(os.path.join(data_directory, "*.parquet"))
    return files


def _read_columns(filepath: str, wanted_fields: Iterable[str]) -> pd.DataFrame:
    """Read only the wanted_fields that actually exist as columns in this file."""
    if filepath.lower().endswith(".csv"):
        header_cols = pd.read_csv(filepath, nrows=0).columns
        cols_present = [c for c in wanted_fields if c in header_cols]
        if not cols_present:
            return pd.DataFrame()
        return pd.read_csv(filepath, usecols=cols_present)
    else:
        pf_cols = pd.read_parquet(filepath, engine=PARQUET_ENGINE).columns
        cols_present = [c for c in wanted_fields if c in pf_cols]
        if not cols_present:
            return pd.DataFrame()
        return pd.read_parquet(filepath, engine=PARQUET_ENGINE, columns=cols_present)


def _collect_unique_park_codes(data_directory: str, park_unit_fields: list[str]) -> set:
    codes: set = set()
    for filepath in _list_data_files(data_directory):
        df = _read_columns(filepath, park_unit_fields)
        for field in park_unit_fields:
            if field in df.columns:
                vals = df[field].dropna().astype(str).str.strip()
                codes.update(v for v in vals if v)
    return codes


def _collect_extreme_date(
    data_directory: str, date_fields: list[str], how: str
) -> pd.Timestamp | None:
    """how = 'min' or 'max'"""
    best = None
    for filepath in _list_data_files(data_directory):
        df = _read_columns(filepath, date_fields)
        for field in date_fields:
            if field in df.columns:
                parsed = pd.to_datetime(df[field], errors="coerce").dropna()
                if parsed.empty:
                    continue
                candidate = parsed.min() if how == "min" else parsed.max()
                if best is None:
                    best = candidate
                elif how == "min" and candidate < best:
                    best = candidate
                elif how == "max" and candidate > best:
                    best = candidate
    return best


def _units_without_geography(codes: Iterable[str]) -> tuple[list[str], list[str]]:
    """
    Check each unit against the IRMA Units geography service.

    Returns (no_geography, unchecked): units the service has no geography for,
    and units that couldn't be checked (network or service errors).
    """
    no_geography, unchecked = [], []
    for code in codes:
        try:
            response = requests.get(UNIT_GEOGRAPHY_URL.format(code=code),
                                    headers={"Accept": "application/json"}, timeout=60)
            response.raise_for_status()
            records = response.json()
        except (requests.RequestException, ValueError):
            unchecked.append(code)
            continue
        if not records or not isinstance(records, list) or not (records[0] or {}).get("Geography"):
            no_geography.append(code)
    return no_geography, unchecked


def _upsert_metadata_row(
    metadata_path: str, field: str, value: str, description: str
) -> pd.DataFrame:
    if os.path.exists(metadata_path):
        meta_df = pd.read_csv(metadata_path)
    else:
        meta_df = pd.DataFrame(columns=["field", "value", "description"])

    mask = meta_df["field"] == field
    if mask.any():
        meta_df.loc[mask, "value"] = value
        meta_df.loc[mask, "description"] = description
    else:
        new_row = pd.DataFrame(
            [{"field": field, "value": value, "description": description}]
        )
        meta_df = pd.concat([meta_df, new_row], ignore_index=True)

    return meta_df


def build_project_metadata(
    park_unit_fields: list[str],
    start_date_fields: list[str],
    end_date_fields: list[str],
    data_directory: str,
    source_directory: str | None = None,
    project_directory: str | None = None,
    data_files: list[dict] | None = None,
    check_geography: bool = True,
) -> pd.DataFrame:
    """
    Derive contentUnits / startDate / endDate metadata from the CSV and
    Parquet files in `data_directory`, record file_names / data_names /
    data_descriptions from `data_files`, and upsert the results into
    project_metadata.csv.

    Parameters
    ----------
    park_unit_fields : list[str]
        Candidate column names holding park unit (parkCode) values.
    start_date_fields : list[str]
        Candidate column names holding start/observation dates.
    end_date_fields : list[str]
        Candidate column names holding end/observation dates.
    data_directory : str
        Folder containing the csv/parquet files to inspect.
    source_directory : str, optional
        Folder containing units.parquet (defaults to `data_directory`).
    project_directory : str, optional
        Folder containing project_metadata.csv (defaults to `data_directory`).
    data_files : list[dict], optional
        Dicts with 'file_name', 'data_name' and 'data_description' keys (the
        data_files list from the project information chunk). Written as
        pipe-delimited file_names (final .csv names), data_names and
        data_descriptions rows, in list order. If omitted, those rows are
        left untouched.
    check_geography : bool
        Drop content units that the IRMA Units service has no geography for
        (EMLeditor::set_content_units() fails on them). Units that can't be
        checked (e.g. no network) are kept, with a warning.

    Returns
    -------
    pd.DataFrame
        The updated project_metadata dataframe (also written to disk).
    """
    source_data_directory = source_directory or data_directory
    project_data_directory = project_directory or data_directory

    units_path = os.path.join(source_data_directory, "units.parquet")
    metadata_path = os.path.join(project_data_directory, "project_metadata.csv")

    # --- 1. contentUnits ---
    found_codes = _collect_unique_park_codes(data_directory, park_unit_fields)
    found_df = pd.DataFrame({"unitCode": sorted(found_codes)})

    units_df = read_units(units_path, engine=PARQUET_ENGINE)
    merged = found_df.merge(units_df[["unitCode", "parkCentroid"]], on="unitCode", how="left")
    merged = merged[merged["parkCentroid"].notna()]

    codes = sorted(merged["unitCode"].unique())

    if check_geography and codes:
        no_geography, unchecked = _units_without_geography(codes)
        if no_geography:
            print("Removed from content units (no geography in the IRMA Units service): "
                  + ", ".join(no_geography))
            codes = [c for c in codes if c not in no_geography]
        if unchecked:
            print("Warning: couldn't check these units against the IRMA Units service, so they were kept: "
                  + ", ".join(unchecked))

    content_units = ",".join(codes)

    meta_df = _upsert_metadata_row(
        metadata_path,
        "contentUnits",
        content_units,
        "Park units where data in this data package were collected",
    )
    meta_df.to_csv(metadata_path, index=False)

    # --- 2. startDate ---
    # If no start_date_fields were given, this table has no date field to
    # derive a startDate from - leave whatever's already in
    # project_metadata.csv untouched rather than blanking it out. Covers
    # both None/[] and the [''] convention used elsewhere in this project
    # to mean "none" (e.g. note_fields).
    start_date_fields = [f for f in (start_date_fields or []) if f]
    if start_date_fields:
        min_date = _collect_extreme_date(data_directory, start_date_fields, "min")
        start_date_str = min_date.strftime("%Y-%m-%d") if min_date is not None else ""
        meta_df = _upsert_metadata_row(
            metadata_path, "startDate", start_date_str, "Start date of the period of record"
        )
        meta_df.to_csv(metadata_path, index=False)

    # --- 3. endDate ---
    # Same guard as startDate above: if no end_date_fields were given, leave
    # whatever's already in project_metadata.csv untouched rather than
    # blanking it out.
    end_date_fields = [f for f in (end_date_fields or []) if f]
    if end_date_fields:
        max_date = _collect_extreme_date(data_directory, end_date_fields, "max")
        end_date_str = max_date.strftime("%Y-%m-%d") if max_date is not None else ""
        meta_df = _upsert_metadata_row(
            metadata_path, "endDate", end_date_str, "End date of the period of record"
        )
        meta_df.to_csv(metadata_path, index=False)

    # --- 4. file_names / data_names / data_descriptions ---
    # Same guard as the dates: no data_files leaves existing rows untouched.
    # Values are pipe-delimited (names/descriptions can contain commas) and
    # kept in data_files order so the three lists line up by position.
    if data_files:
        for i, entry in enumerate(data_files):
            if not isinstance(entry, dict) or not str(entry.get("file_name", "")).strip():
                raise ValueError(f"data_files[{i}] must be a dict with a non-empty 'file_name' (got {entry!r})")

        rows = [
            ("file_names",
             "|".join(Path(e["file_name"].strip()).stem + ".csv" for e in data_files),
             "Data package file names, in data_files order (pipe-delimited)"),
            ("data_names",
             "|".join(str(e.get("data_name", "")) for e in data_files),
             "Data table names, in the same order as file_names (pipe-delimited)"),
            ("data_descriptions",
             "|".join(str(e.get("data_description", "")) for e in data_files),
             "Data table descriptions, in the same order as file_names (pipe-delimited)"),
        ]
        for field, value, description in rows:
            meta_df = _upsert_metadata_row(metadata_path, field, value, description)
            meta_df.to_csv(metadata_path, index=False)

    return meta_df


def remove_content_unit(park_code: str, project_directory: str) -> pd.DataFrame:
    """
    Remove a single park code (and its comma) from the contentUnits field of
    project_metadata.csv.

    Parameters
    ----------
    park_code : str
        The parkCode to remove, e.g. "VALR".
    project_directory : str
        Folder containing project_metadata.csv.

    Returns
    -------
    pd.DataFrame
        The updated project_metadata dataframe (also written to disk).
    """
    metadata_path = os.path.join(project_directory, "project_metadata.csv")
    meta_df = pd.read_csv(metadata_path)

    mask = meta_df["field"] == "contentUnits"
    if mask.any():
        current_codes = [c for c in str(meta_df.loc[mask, "value"].iloc[0]).split(",") if c]
        remaining_codes = [c for c in current_codes if c != park_code]
        meta_df.loc[mask, "value"] = ",".join(remaining_codes)
        meta_df.to_csv(metadata_path, index=False)

    return meta_df


if __name__ == "__main__":
    # Example usage
    result = build_project_metadata(
        park_unit_fields=["parkCode", "Park", "unit"],
        start_date_fields=["startDate", "beginDate", "observationDate"],
        end_date_fields=["endDate", "observationDate"],
        data_directory="./data",
        source_directory="./reference",
        project_directory="./project",
    )
    print(result)