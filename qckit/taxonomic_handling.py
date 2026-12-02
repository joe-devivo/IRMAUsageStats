"""
Taxonomic Handling
Review and correct taxonomic names that the taxonomy cleansing step
(datacleansing.taxonomic_cleanser) couldn't match to ITIS.

The review happens in the project's QC ruleset workbook
(0_project/QCRuleset.xlsx), on its Taxonomy sheet:

  1. update_taxonomy_sheet() adds a row for each unique combination of the
     chosen taxonomic fields (e.g. verbatimIdentification,
     verbatimReportedName) among records with no scientificName, with blank
     correctedIdentification and validated columns. Rows already on the
     sheet are never added again or overwritten.
  2. The data analyst types the correct name in correctedIdentification.
  3. On the next run, validated is set to YES for each row whose
     correctedIdentification matches an ITIS name (testName in
     tsns.parquet, optionally limited to the Animalia or Plantae kingdom),
     or NEEDS REVIEW otherwise, and fill_taxonomy() fills the
     missing scientificName, tsn, kingdom, and taxonRank of the matching
     records from the ITIS record (taxonRank stays blank for a name whose
     ITIS records differ only in rank, e.g. Nematoda).

review_taxonomy() runs all three steps; it's what the data processing
pipeline calls. fill_taxonomy() only needs the corrections themselves (see
read_corrections()), so the reproducible processing script runs it without
the workbook.
"""

import warnings
from typing import Dict, List, Optional, Sequence, Tuple

import pandas as pd

try:
    from qckit import processing_log
except ImportError:
    # Run directly as a script, so the repo root isn't on sys.path yet.
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from qckit import processing_log

TAXONOMY_SHEET = "Taxonomy"
CORRECTED = "correctedIdentification"
VALIDATED = "validated"
YES, NEEDS_REVIEW = "YES", "NEEDS REVIEW"

# Fields filled from the ITIS record matching a corrected identification
FILL_FIELDS = ("scientificName", "tsn", "kingdom", "taxonRank")

# Kingdoms the ITIS names can be limited to ("All" = no limit)
KINGDOMS = ("Animalia", "Plantae", "All")

# nameUsage values of current ITIS names: 'valid' (animals) or 'accepted' (plants and others)
VALID_USAGES = ("valid", "accepted")

PROCESSING_DESCRIPTION = (
    "Records without an ITIS match were given the scientific name, taxonomic serial number (TSN), kingdom, "
    "and taxonomic rank of a reviewed, corrected identification matched to an ITIS name"
)


def _norm(value) -> Optional[str]:
    """A cell or data value as stripped text; missing and blank values are None."""
    if value is None or (not isinstance(value, str) and pd.isna(value)):
        return None
    text = str(value).strip()
    return text or None


def _stringify_id(value):
    """An ITIS ID as text, without the '.0' a float round-trip adds."""
    if pd.isna(value):
        return None
    return value if isinstance(value, str) else str(int(value))


def check_kingdom(kingdom: str) -> str:
    """*kingdom* as one of KINGDOMS (case-insensitive), or a ValueError."""
    match = next((k for k in KINGDOMS if str(kingdom).strip().lower() == k.lower()), None)
    if match is None:
        raise ValueError(f"kingdom must be one of {list(KINGDOMS)} (got {kingdom!r})")
    return match


def resolve_homonyms(tsns: pd.DataFrame, keys: pd.Series) -> Tuple[pd.DataFrame, set]:
    """
    One tsns.parquet record per name. *keys* holds each record's name (the
    match key, index-aligned with *tsns*). Records of a name that differ
    only in taxonRank are first combined into one record with no taxonRank,
    e.g. Nematoda, listed as both a phylum and a division. A name still
    with more than one record (a homonym) then keeps its valid record
    (nameUsage 'valid' or 'accepted') when all its records are in the same
    kingdom and exactly one is valid, e.g. Branchiostoma, a valid Animalia
    genus that is also an invalid one. Any other homonym is left out, since
    there's no telling which record is meant.

    Returns:
        (the records kept, the set of names left out as ambiguous)
    """
    if "taxonRank" in tsns.columns:
        alike = tsns.drop(columns="taxonRank").assign(_name=keys)
        group_id = alike.groupby(list(alike.columns), sort=False, dropna=False).ngroup()
        mixed_ranks = tsns["taxonRank"].groupby(group_id).transform("nunique") > 1
        first = ~group_id.duplicated()
        tsns = tsns[first].assign(taxonRank=tsns.loc[first, "taxonRank"].mask(mixed_ranks[first]))
        keys = keys[first]

    groups = tsns.groupby(keys, sort=False)
    size = groups["kingdom"].transform("size")
    valid = tsns["nameUsage"].isin(VALID_USAGES)
    resolvable = (groups["kingdom"].transform("nunique") == 1) & (valid.groupby(keys, sort=False).transform("sum") == 1)
    keep = (size == 1) | (resolvable & valid)
    ambiguous = set(keys[(size > 1) & ~resolvable])
    return tsns[keep], ambiguous


def name_lookup(tsns_path: str, kingdom: str = "All") -> Dict[str, dict]:
    """
    ITIS names from tsns.parquet, keyed by lower-case testName:
    {name: {'scientificName', 'tsn', 'kingdom', 'taxonRank'}}. With kingdom
    'Animalia' or 'Plantae', only that kingdom's records are used. A testName
    with more than one record (a homonym) is resolved as in the taxonomy
    cleansing step (see resolve_homonyms()): records that differ only in
    taxonRank are used as one record with no taxonRank, and the valid record
    is used when the records are all in one kingdom and only one is valid;
    otherwise the name is left out. Limiting the kingdom resolves homonyms
    across kingdoms.
    """
    kingdom = check_kingdom(kingdom)
    tsns = pd.read_parquet(tsns_path, columns=["testName", "nameUsage"] + list(FILL_FIELDS))
    if kingdom != "All":
        tsns = tsns[tsns["kingdom"] == kingdom]
    tsns = tsns.assign(_key=tsns["testName"].map(_norm).str.lower()).dropna(subset=["_key"])
    tsns, _ = resolve_homonyms(tsns, tsns["_key"])
    tsns["tsn"] = tsns["tsn"].map(_stringify_id)
    return tsns.set_index("_key")[list(FILL_FIELDS)].to_dict("index")


def _check_fields(df: pd.DataFrame, fields: Sequence[str]) -> List[str]:
    fields = [fields] if isinstance(fields, str) else list(fields)
    if not fields:
        raise ValueError("No taxonomic fields given")
    missing = [f for f in fields if f not in df.columns]
    if missing:
        raise ValueError(f"Taxonomic field(s) not found in dataframe: {missing}. Available columns: {list(df.columns)}")
    return fields


def _keys(df: pd.DataFrame, fields: Sequence[str]) -> pd.Series:
    """Each record's combination of *fields*, as a tuple of normalized values."""
    return pd.Series(list(zip(*(df[f].map(_norm) for f in fields))), index=df.index, dtype=object)


def _header(ws) -> Dict[str, int]:
    """{column name: column number} for the sheet's header row."""
    return {str(c.value).strip(): c.column for c in ws[1] if _norm(c.value)}


def update_taxonomy_sheet(df: pd.DataFrame, fields: Sequence[str], ruleset_path: str, tsns_path: str,
                          kingdom: str = "All", names: Optional[Dict[str, dict]] = None) -> None:
    """
    Add the unmatched taxonomic field combinations in *df* to the ruleset's
    Taxonomy sheet and set every row's validated value.

    Records count as unmatched when scientificName is missing (or *df* has
    no scientificName). Combinations already on the sheet aren't added
    again, and no cell other than validated is ever changed. The sheet is
    created if the workbook doesn't have one; a field the sheet has no
    column for gets a new column before correctedIdentification, so
    datasets with different taxonomic fields can share the sheet.

    Args:
        df: Data to review (not modified).
        fields: Taxonomic fields, most reliable first
            (e.g. ['verbatimIdentification', 'verbatimReportedName']).
        ruleset_path: The QC ruleset workbook (e.g. 0_project/QCRuleset.xlsx).
        tsns_path: tsns.parquet.
        kingdom: 'Animalia', 'Plantae', or 'All': the ITIS names matched against.
        names: name_lookup(tsns_path, kingdom), if already loaded.
    """
    import openpyxl
    from openpyxl.styles import Font
    from openpyxl.worksheet.datavalidation import DataValidation
    # Imported here: utils imports qckit, so a module-level import would be circular
    from utils.update_metadata_workbook import _template_list_validations

    fields = _check_fields(df, fields)
    names = name_lookup(tsns_path, kingdom) if names is None else names

    unmatched = df["scientificName"].map(_norm).isna() if "scientificName" in df.columns else pd.Series(True, df.index)
    combos = {k for k in _keys(df[unmatched], fields) if any(v is not None for v in k)}

    # openpyxl drops the workbook's Excel 2010 dropdowns when it saves; note them to put back
    dropdowns = _template_list_validations(ruleset_path)
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="Data Validation extension is not supported")
        wb = openpyxl.load_workbook(ruleset_path)

    changed = False
    if TAXONOMY_SHEET not in wb.sheetnames:
        index = wb.sheetnames.index("Instructions") if "Instructions" in wb.sheetnames else None
        wb.create_sheet(TAXONOMY_SHEET, index)
        changed = True
    ws = wb[TAXONOMY_SHEET]

    columns = _header(ws)
    if not columns:
        for n, name in enumerate(fields + [CORRECTED, VALIDATED], start=1):
            ws.cell(1, n, name).font = Font(bold=True)
        columns, changed = _header(ws), True
    else:
        for name in (CORRECTED, VALIDATED):
            if name not in columns:
                ws.cell(1, max(columns.values()) + 1, name).font = Font(bold=True)
                columns, changed = _header(ws), True
        for field in fields:
            if field not in columns:
                at = columns[CORRECTED]
                ws.insert_cols(at)
                ws.cell(1, at, field).font = Font(bold=True)
                columns, changed = _header(ws), True

    rows = [r for r in range(2, ws.max_row + 1)
            if any(_norm(ws.cell(r, c).value) for c in columns.values())]
    existing = {tuple(_norm(ws.cell(r, columns[f]).value) for f in fields) for r in rows}
    new = sorted(combos - existing, key=lambda k: tuple("" if v is None else v.lower() for v in k))
    next_row = (rows[-1] if rows else 1) + 1
    for offset, combo in enumerate(new):
        for field, value in zip(fields, combo):
            ws.cell(next_row + offset, columns[field], value)
        rows.append(next_row + offset)
    changed = changed or bool(new)

    review = 0
    for r in rows:
        corrected = _norm(ws.cell(r, columns[CORRECTED]).value)
        status = YES if corrected and corrected.lower() in names else NEEDS_REVIEW
        review += status == NEEDS_REVIEW
        if ws.cell(r, columns[VALIDATED]).value != status:
            ws.cell(r, columns[VALIDATED], status)
            changed = True

    print(f"{TAXONOMY_SHEET} sheet: {len(new):,} new name combination(s) added; "
          f"{review:,} of {len(rows):,} row(s) need review")
    if not changed:
        return
    for sheet, validations in dropdowns.items():
        for options in validations:
            dv = DataValidation(type="list", formula1=options["formula1"], allow_blank=options["allow_blank"],
                                showErrorMessage=options["showErrorMessage"],
                                showInputMessage=options["showInputMessage"])
            dv.add(options["sqref"])
            wb[sheet].add_data_validation(dv)
    try:
        wb.save(ruleset_path)
    except PermissionError as exc:
        raise PermissionError(f"Couldn't save {ruleset_path}; close it in Excel and rerun.") from exc


def read_corrections(ruleset_path: str, fields: Sequence[str]) -> Dict[Tuple, str]:
    """
    The validated corrections on the ruleset's Taxonomy sheet for *fields*:
    {(field values...): correctedIdentification} for each row marked YES.
    Returns {} if the workbook has no Taxonomy sheet or it lacks a field.
    """
    fields = [fields] if isinstance(fields, str) else list(fields)
    try:
        sheet = pd.read_excel(ruleset_path, sheet_name=TAXONOMY_SHEET, dtype=object)
    except ValueError:   # no Taxonomy sheet
        return {}
    sheet.columns = [str(c).strip() for c in sheet.columns]
    if any(c not in sheet.columns for c in fields + [CORRECTED, VALIDATED]):
        return {}
    sheet = sheet[sheet[VALIDATED].map(_norm) == YES]
    return {key: _norm(corrected) for key, corrected in zip(_keys(sheet, fields), sheet[CORRECTED])}


def fill_taxonomy(df: pd.DataFrame, fields: Sequence[str], corrections: Dict[Tuple, str], tsns_path: str,
                  kingdom: str = "All", names: Optional[Dict[str, dict]] = None) -> pd.DataFrame:
    """
    Fill missing scientificName, tsn, kingdom, and taxonRank values from the
    ITIS record (testName in tsns.parquet) matching each record's corrected
    identification. Existing values are never changed; the four fields are
    added if *df* doesn't have them.

    Args:
        df: Data to process (not modified; a copy is returned).
        fields: The taxonomic fields the corrections are keyed on.
        corrections: {(field values...): corrected name}, from read_corrections().
        tsns_path: tsns.parquet.
        kingdom: 'Animalia', 'Plantae', or 'All': the ITIS names matched against.
        names: name_lookup(tsns_path, kingdom), if already loaded.

    Returns:
        A copy of df with the missing values filled.
    """
    fields = _check_fields(df, fields)
    df = df.copy()
    for field in FILL_FIELDS:
        if field not in df.columns:
            df[field] = pd.Series([None] * len(df), index=df.index, dtype=object)
    if not corrections:
        print("No validated taxonomic corrections to apply")
        return df
    names = name_lookup(tsns_path, kingdom) if names is None else names

    matches = _keys(df, fields).map(lambda k: names.get((corrections.get(k) or "").lower()))
    filled = pd.Series(False, index=df.index)
    for field in FILL_FIELDS:
        to_fill = df[field].map(_norm).isna() & matches.notna()
        if not to_fill.any():
            continue
        values = matches[to_fill].map(lambda m: m[field])
        if pd.api.types.is_numeric_dtype(df[field]) and not df[field].isna().all():
            values = pd.to_numeric(values, errors="coerce")
        elif pd.api.types.is_numeric_dtype(df[field]):
            df[field] = df[field].astype(object)
        values = values.dropna()
        df.loc[values.index, field] = values.values
        filled[values.index] = True

    n = int(filled.sum())
    print(f"{n:,} record(s) filled from {len(corrections):,} validated taxonomic correction(s)")
    if n:
        processing_log.record("fill_taxonomy", PROCESSING_DESCRIPTION,
                              f"{n:,} records filled from {len(corrections):,} corrected identifications")
    return df


def review_taxonomy(df: pd.DataFrame, fields: Sequence[str], ruleset_path: str, tsns_path: str,
                    kingdom: str = "All") -> pd.DataFrame:
    """
    Add *df*'s unmatched taxonomic names to the ruleset's Taxonomy sheet
    (update_taxonomy_sheet()), then fill the records whose corrected
    identification is validated (fill_taxonomy()).

    Returns:
        A copy of df with the missing values filled.
    """
    names = name_lookup(tsns_path, kingdom)
    update_taxonomy_sheet(df, fields, ruleset_path, tsns_path, kingdom, names=names)
    return fill_taxonomy(df, fields, read_corrections(ruleset_path, fields), tsns_path, kingdom, names=names)
