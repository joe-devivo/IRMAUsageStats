import re
import pandas as pd
import numpy as np

try:
    from qckit import processing_log
except ImportError:
    # Run directly as a script, so the repo root isn't on sys.path yet.
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from qckit import processing_log

CONVERT_TO_STRING_DESCRIPTION = (
    "All values were formatted as text for export to comma-separated values (CSV) files, "
    "with missing values written as 'NA'"
)

# Updatable list of known units
UNITS = [
    "m", "km", "cm", "mm", "mgL",
    "kg", "g", "mg",
    "l", "ml",
    "s", "min", "hr",
    "c", "f", "k",
    "ha", "km2", "m2",
    "ppm", "ppb",
    "percent", "pct", "bytes",
]

# Acronyms kept in capitals when they end a name (e.g. "SiteID" -> "siteID", "ContainsCUI" -> "containsCUI")
TRAILING_ACRONYMS = ["ID", "CUI"]

def to_lower_camel_case(name: str) -> str:
    """Convert a single string to lowerCamelCase, preserving trailing _<unit> suffixes."""
    # Check for a trailing unit suffix (e.g. "_m", "_km2")
    unit_suffix = ""
    for unit in sorted(UNITS, key=len, reverse=True):  # longest match first
        if name.lower().endswith(f"_{unit}"):
            unit_suffix = f"_{unit}"
            name = name[: -len(unit_suffix)]
            break

    # Split on spaces, underscores, hyphens
    words = re.split(r'[\s_\-]+', name)

    # Also split on camelCase boundaries
    split_words = []
    for word in words:
        parts = re.sub(r'([A-Z]+)([A-Z][a-z])', r'\1 \2', word)
        parts = re.sub(r'([a-z\d])([A-Z])', r'\1 \2', parts)
        split_words.extend(parts.split())

    if not split_words:
        return name + unit_suffix

    # Preserve a trailing acronym (e.g. "SiteID" -> "siteID", not "siteId")
    acronym_suffix = ""
    if len(split_words) > 1 and split_words[-1] in TRAILING_ACRONYMS:
        acronym_suffix = split_words[-1]
        split_words = split_words[:-1]

    camel = split_words[0].lower() + ''.join(w.capitalize() for w in split_words[1:])
    return camel + acronym_suffix + unit_suffix


def rename_to_camel_case(df):
    """Rename all DataFrame columns to lowerCamelCase."""
    return df.rename(columns={col: to_lower_camel_case(col) for col in df.columns})
  
  

def convert_all_to_string(df: pd.DataFrame) -> pd.DataFrame:
    """
    Converts all columns in a DataFrame to string dtype
    and replaces various null-like values with the string "NA".
    """

    # Convert all values to string
    df = df.astype("string")

    # Define all values to treat as null
    null_like = ["nan", "NaN", "<NA>", "NaT", "None", "null", "NoneType"]

    # Replace them (case-insensitive)
    df = df.replace(null_like, "NA", regex=False)

    # Also replace actual pandas/NumPy nulls
    df = df.fillna("NA")

    processing_log.record("convert_all_to_string", CONVERT_TO_STRING_DESCRIPTION, f"{len(df):,} records")
    return df

