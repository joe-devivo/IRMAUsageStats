"""
ITIS_data.py

Downloads/refreshes the ITIS SQLite database, builds the tsn/scientific-name
lookup table tsns.parquet, and records the database file's last-modified date
as ITISAccessDate in project_metadata.csv.
"""

import os
import zipfile
import sqlite3
from pathlib import Path
from datetime import datetime
from urllib.request import urlretrieve
import fastparquet

import pandas as pd

# adjust this import path as needed for your project structure
import utils


def _download_and_extract_itis(source_data_directory: str) -> Path:
    """Download itisSqlite.zip and extract ITIS.sqlite to ~/ITIS/ITIS.sqlite."""
    url = "https://www.itis.gov/downloads/itisSqlite.zip"
    filename = f'{source_data_directory}/itisSqlite.zip'
    urlretrieve(url, filename)

    dest_dir = Path.home() / "ITIS"
    dest_dir.mkdir(parents=True, exist_ok=True)
    target_path = dest_dir / "ITIS.sqlite"

    with zipfile.ZipFile(filename, 'r') as z:
        sqlite_entries = [n for n in z.namelist() if n.lower().endswith('.sqlite')]
        if not sqlite_entries:
            raise FileNotFoundError("No .sqlite file found inside the downloaded zip.")
        member = sqlite_entries[0]
        with z.open(member) as src, open(target_path, 'wb') as dst:
            dst.write(src.read())

    os.unlink(filename)
    return target_path


def _build_tsn_lookup(itis_path: Path, source_data_directory: str) -> None:
    """Build the filtered tsn/scientific-name lookup and write tsns.parquet."""
    conn = sqlite3.connect(itis_path)

    taxonomic_units = pd.read_sql_query("SELECT * FROM taxonomic_units", conn)
    synonym_links = pd.read_sql_query("SELECT * FROM synonym_links", conn)
    kingdoms = pd.read_sql_query("SELECT * FROM kingdoms", conn)
    taxon_unit_types = pd.read_sql_query("SELECT * FROM taxon_unit_types", conn)

    df = pd.merge(taxonomic_units, kingdoms, on='kingdom_id', how='left')
    df = pd.merge(df, taxon_unit_types, on='rank_id', how='left')
    df = df[['complete_name', 'tsn', 'kingdom_name', 'rank_name', 'name_usage']].drop_duplicates()
    df = pd.merge(df, synonym_links, on='tsn', how='left')
    df = df.drop(columns=['update_date']).drop_duplicates()
    df['tsn_accepted'] = df['tsn_accepted'].fillna(df['tsn'])
    df = df.rename(columns={
        "complete_name": "testName",
        "rank_name": "taxonRank",
        "kingdom_name": "kingdom",
        "name_usage": "nameUsage",
        "tsn_accepted": "tsnAccepted"
    })
    df["tsnAccepted"] = df["tsnAccepted"].astype(int)
    df = pd.merge(df, taxonomic_units, how='left', left_on='tsnAccepted', right_on='tsn')
    df = df[['testName', 'tsn_x', 'kingdom', 'taxonRank', 'nameUsage', 'tsnAccepted', 'complete_name']].drop_duplicates()
    df = df.rename(columns={
        "complete_name": "scientificName",
        "tsn_x": "tsn"
    })
    #df = df[df['kingdom'] == 'Animalia']
    df.to_parquet(f'{source_data_directory}/tsns.parquet', index=False)

    del taxonomic_units, kingdoms, df, synonym_links, taxon_unit_types
    conn.close()


def refresh_itis_data(
    refresh: bool,
    source_data_directory: str,
    project_data_directory: str
) -> str:
    """
    Refresh (optionally) and process the ITIS SQLite database.

    Parameters
    ----------
    refresh : bool
        If True, redownload and unpack itisSqlite.zip before processing.
        If False, use the existing ITIS.sqlite file as-is — unless it
        doesn't exist yet, in which case it's downloaded automatically.
    source_data_directory : str
        Directory where tsns.parquet (and the temp zip, if refreshed) are written.
    project_data_directory : str
        Directory passed to update_project_metadata.

    Returns
    -------
    str
        The ITISAccessDate value written to project metadata
        (the ITIS.sqlite file's last-modified date, YYYY-MM-DD).
    """
    itis_path = Path.home() / "ITIS" / "ITIS.sqlite"

    if refresh or not itis_path.exists():
        itis_path = _download_and_extract_itis(source_data_directory)

    _build_tsn_lookup(itis_path, source_data_directory)

    # Use the file's actual last-modified date, regardless of whether
    # it was just downloaded or already existed.
    mod_timestamp = itis_path.stat().st_mtime
    mod_date = datetime.fromtimestamp(mod_timestamp).strftime('%Y-%m-%d')

    utils.project_metadata_manager.update_project_metadata(
        field="ITISAccessDate",
        value=mod_date,
        description="Date taxonomic data were downloaded from ITIS",
        directory=project_data_directory
    )

    return mod_date


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Refresh/process ITIS data.")
    parser.add_argument("--refresh", action="store_true",
                         help="Redownload and unpack itisSqlite.zip")
    parser.add_argument("--source-data-directory", required=True)
    parser.add_argument("--project-data-directory", required=True)
    args = parser.parse_args()

    result_date = refresh_itis_data(
        refresh=args.refresh,
        source_data_directory=args.source_data_directory,
        project_data_directory=args.project_data_directory
    )
    print(f"ITISAccessDate set to {result_date}")
