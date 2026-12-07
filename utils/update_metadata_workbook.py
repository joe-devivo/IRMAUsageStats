"""
update_metadata_workbook.py

Builds the metadata workbook from the EMLassemblyline txt templates, and fills
in the `definition` column of its `categorical_value_definitions` sheet from
code -> definition lookups (park names for park unit codes, state names for
state codes).

create_metadata_workbook() (section 6.3) copies templates/MetadataTemplate.xlsx,
writes the txt templates from the EML working directory into it, fills in the
definitions, and saves data/<prefix>/0_project/<prefix>_blank.xlsx plus a copy
to fill in, <prefix>_filled.xlsx. 09_excel_to_txt.R reads the filled workbook
back into txt files, so the layout written here must match what it expects.

categorical_value_definitions sheet layout:
  column A = source txt file name (only set on the first row of each group)
  column B = attributeName
  column C = code
  column D = definition   <- the column the lookups write to
"""

from __future__ import annotations

import io
import os
import posixpath
import shutil
import zipfile
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

import openpyxl
import pandas as pd
from openpyxl.styles import Protection
from openpyxl.worksheet.datavalidation import DataValidation

_RELS_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
ET.register_namespace("", _RELS_NS)

PARQUET_ENGINE = "fastparquet"

DEFAULT_TEMPLATE = Path(__file__).resolve().parent.parent / "templates" / "MetadataTemplate.xlsx"


SHEET_NAME = "categorical_value_definitions"
ATTRIBUTE_NAME_COL = 2  # column B
CODE_COL = 3  # column C
DEFINITION_COL = 4  # column D

# Standard USPS two-letter codes for the 50 states, DC, and the populated
# territories (the set NPS units can fall under). This is fixed reference
# data that doesn't change, so it's kept as a static table rather than a
# runtime lookup - it keeps this step reproducible without a network call.
STATE_CODE_NAMES = {
    "AL": "Alabama",
    "AK": "Alaska",
    "AZ": "Arizona",
    "AR": "Arkansas",
    "CA": "California",
    "CO": "Colorado",
    "CT": "Connecticut",
    "DE": "Delaware",
    "DC": "District of Columbia",
    "FL": "Florida",
    "GA": "Georgia",
    "HI": "Hawaii",
    "ID": "Idaho",
    "IL": "Illinois",
    "IN": "Indiana",
    "IA": "Iowa",
    "KS": "Kansas",
    "KY": "Kentucky",
    "LA": "Louisiana",
    "ME": "Maine",
    "MD": "Maryland",
    "MA": "Massachusetts",
    "MI": "Michigan",
    "MN": "Minnesota",
    "MS": "Mississippi",
    "MO": "Missouri",
    "MT": "Montana",
    "NE": "Nebraska",
    "NV": "Nevada",
    "NH": "New Hampshire",
    "NJ": "New Jersey",
    "NM": "New Mexico",
    "NY": "New York",
    "NC": "North Carolina",
    "ND": "North Dakota",
    "OH": "Ohio",
    "OK": "Oklahoma",
    "OR": "Oregon",
    "PA": "Pennsylvania",
    "RI": "Rhode Island",
    "SC": "South Carolina",
    "SD": "South Dakota",
    "TN": "Tennessee",
    "TX": "Texas",
    "UT": "Utah",
    "VT": "Vermont",
    "VA": "Virginia",
    "WA": "Washington",
    "WV": "West Virginia",
    "WI": "Wisconsin",
    "WY": "Wyoming",
    "AS": "American Samoa",
    "GU": "Guam",
    "MP": "Northern Mariana Islands",
    "PR": "Puerto Rico",
    "VI": "U.S. Virgin Islands",
}


def _check_workbook(workbook_path: str) -> str:
    if not os.path.isfile(workbook_path):
        raise FileNotFoundError(f"Metadata workbook not found: {workbook_path} (run section 6.3 to create it)")
    return workbook_path


def _sanitize_dangling_worksheet_rels(workbook_path: str) -> io.BytesIO:
    """
    Workbooks built by the old R step (08_txt_to_excel.R, openxlsx), which
    (after the repeated load/saveWorkbook cycles that script does per sheet)
    can leave worksheet .rels entries pointing at drawing/legacyDrawing parts
    (used for the template's dropdown/data-validation controls) that never
    actually get written into the archive. openpyxl's reader errors out on
    those dangling references, so strip any worksheet relationship whose
    target isn't actually present before handing the archive to openpyxl.
    """
    with zipfile.ZipFile(workbook_path) as src:
        names = set(src.namelist())
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as dst:
            for item in src.infolist():
                data = src.read(item.filename)
                if item.filename.startswith("xl/worksheets/_rels/") and item.filename.endswith(".rels"):
                    root = ET.fromstring(data)
                    base_dir = posixpath.dirname(posixpath.dirname(item.filename))
                    changed = False
                    for rel in list(root):
                        target = rel.get("Target")
                        if target is None or rel.get("TargetMode") == "External":
                            continue
                        resolved = posixpath.normpath(posixpath.join(base_dir, target))
                        if resolved not in names:
                            root.remove(rel)
                            changed = True
                    if changed:
                        data = ET.tostring(root, xml_declaration=True, encoding="UTF-8")
                dst.writestr(item, data)
    buffer.seek(0)
    return buffer


def _apply_code_lookup_to_sheet(ws, attribute_name: str, lookup: dict[str, str]) -> int:
    """
    Write lookup[code] into the definition column of every row of the
    categorical_value_definitions sheet *ws* matching attribute_name.

    Returns the number of rows updated. An attribute that isn't in the sheet
    isn't an error: it's reported and 0 is returned.
    """
    updated = 0
    found = False
    unmatched_codes = set()

    for attr_cell, code_cell, def_cell in ws.iter_rows(
        min_col=ATTRIBUTE_NAME_COL, max_col=DEFINITION_COL
    ):
        if attr_cell.value != attribute_name:
            continue
        found = True

        code_value = str(code_cell.value).strip() if code_cell.value is not None else ""
        if not code_value:
            continue

        if code_value in lookup:
            def_cell.value = lookup[code_value]
            updated += 1
        else:
            unmatched_codes.add(code_value)

    if not found:
        print(f"No {attribute_name} values in the workbook's categorical definitions; skipped.")
    if unmatched_codes:
        print(
            f"Warning: no match for {attribute_name} codes: {sorted(unmatched_codes)}"
        )

    return updated


def _apply_code_lookup(
    workbook_path: str, attribute_name: str, lookup: dict[str, str]
) -> int:
    """Apply a lookup to the workbook at *workbook_path*, and save it."""
    wb = openpyxl.load_workbook(_sanitize_dangling_worksheet_rels(workbook_path))
    updated = _apply_code_lookup_to_sheet(wb[SHEET_NAME], attribute_name, lookup)
    wb.save(workbook_path)
    return updated


def _build_park_code_lookup(
    units_path: str, code_column: str, definition_column: str
) -> dict[str, str]:
    from datacleansing.geography import read_units
    units_df = read_units(units_path, engine=PARQUET_ENGINE)[[code_column, definition_column]]
    units_df = units_df.dropna(subset=[code_column, definition_column])

    # Some unit codes cover a Park, a Preserve, and a combined
    # "Park and Preserve" designation (e.g. DENA -> "Denali National Park",
    # "Denali National Preserve", "Denali National Park and Preserve"). In
    # every such case in the units data, the combined/official name is the
    # longest of the variants, so that's used as the tiebreaker.
    units_df = units_df.assign(_len=units_df[definition_column].str.len())
    units_df = units_df.sort_values("_len").drop_duplicates(
        subset=[code_column], keep="last"
    )

    return dict(zip(units_df[code_column], units_df[definition_column]))


def _park_code_lookup_or_none(
    source_data_directory: str, code_column: str = "unitCode", definition_column: str = "unitFullName"
) -> dict[str, str] | None:
    """The park name lookup from units.parquet, or None (with a warning) if it isn't there."""
    units_path = os.path.join(source_data_directory, "units.parquet")
    if not os.path.isfile(units_path):
        print(f"Warning: {units_path} not found; park names were not filled in.")
        return None
    from datacleansing.geography import read_units
    columns = read_units(units_path, engine=PARQUET_ENGINE).columns
    missing = [c for c in (code_column, definition_column) if c not in columns]
    if missing:
        print(f"Warning: {units_path} has no {', '.join(missing)} column; park names were not filled in. "
              f"Rerun section 3 with a units query that selects it (see the template).")
        return None
    return _build_park_code_lookup(units_path, code_column, definition_column)


def update_categorical_definitions(
    attribute_name: str,
    workbook_path: str,
    source_data_directory: str = "data/1_source",
    code_column: str = "unitCode",
    definition_column: str = "unitFullName",
) -> int:
    """
    Update the `definition` column of the categorical_value_definitions sheet
    for every row matching `attribute_name`, looking up each row's `code`
    against units.parquet.

    Parameters
    ----------
    attribute_name : str
        The attributeName to update (e.g. "unitCode").
    workbook_path : str
        The metadata workbook to update (data/<prefix>/0_project/<prefix>_filled.xlsx).
    source_data_directory : str
        Directory containing units.parquet.
    code_column : str
        Column in units.parquet holding the code to match against.
    definition_column : str
        Column in units.parquet supplying the definition text.

    Returns
    -------
    int
        The number of rows updated (0 if the attribute isn't in the workbook
        or units.parquet is missing).
    """
    workbook_path = _check_workbook(workbook_path)
    lookup = _park_code_lookup_or_none(source_data_directory, code_column, definition_column)
    if lookup is None:
        return 0
    return _apply_code_lookup(workbook_path, attribute_name, lookup)


def update_state_definitions(
    attribute_name: str,
    workbook_path: str,
) -> int:
    """
    Update the `definition` column of the categorical_value_definitions sheet
    for every row matching `attribute_name`, looking up each row's `code`
    (a two-letter USPS state/territory abbreviation) against the built-in
    STATE_CODE_NAMES table.

    Parameters
    ----------
    attribute_name : str
        The attributeName to update (e.g. "state").
    workbook_path : str
        The metadata workbook to update (data/<prefix>/0_project/<prefix>_filled.xlsx).

    Returns
    -------
    int
        The number of rows updated (0 if the attribute isn't in the workbook).
    """
    workbook_path = _check_workbook(workbook_path)
    return _apply_code_lookup(workbook_path, attribute_name, STATE_CODE_NAMES)


# ─────────────────────────────────────────────────────────────────────────────
# Building the workbook from the EMLassemblyline txt templates
# ─────────────────────────────────────────────────────────────────────────────

def _r_sorted(names):
    """File names in the order R's list.files() gives on Windows (case-insensitive)."""
    return sorted(names, key=lambda n: (n.lower(), n))


def _read_template_txt(path: Path, keep_na_text: bool) -> tuple[list[str], list[list]]:
    """
    Read a tab-delimited txt template as (header, rows) of text, matching how
    the workbook was built in R: values are trimmed, and blanks are left empty.
    The text "NA" is kept for attribute tables (it can be a real
    missingValueCode) and treated as blank everywhere else.
    """
    df = pd.read_csv(path, sep="\t", dtype=str, keep_default_na=False, encoding="utf-8")
    missing = {""} if keep_na_text else {"", "NA"}
    rows = []
    for record in df.itertuples(index=False):
        values = [str(v).strip() for v in record]
        rows.append([None if v in missing else v for v in values])
    return [str(c) for c in df.columns], rows


def _write_rows(ws, rows, start_row: int, start_col: int) -> None:
    for r, row in enumerate(rows):
        for c, value in enumerate(row):
            ws.cell(row=start_row + r, column=start_col + c, value=value)


def _unlock(ws, rows, cols) -> None:
    for r in rows:
        for c in cols:
            ws.cell(row=r, column=c).protection = Protection(locked=False)


def _write_text_cell(ws, txt_path: Path) -> None:
    """Write a txt template's lines (joined with newlines) into B2."""
    if not txt_path.is_file():
        print(f"Note: {txt_path.name} not found; the {ws.title} sheet was left as is.")
        return
    lines = txt_path.read_text(encoding="utf-8").splitlines()
    ws.cell(row=2, column=2, value="\n".join(lines) if lines else None)


def _template_list_validations(template_path) -> dict[str, list[dict]]:
    """
    The template's Excel 2010 (x14) list validations, by sheet name, e.g. the
    attributes sheet's unit dropdown. openpyxl drops these when it saves, so
    they're re-added as standard validations (which Excel also supports for
    lists on another sheet).
    """
    ns = {
        "main": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
        "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
        "rel": _RELS_NS,
        "x14": "http://schemas.microsoft.com/office/spreadsheetml/2009/9/main",
        "xm": "http://schemas.microsoft.com/office/excel/2006/main",
    }
    out = {}
    with zipfile.ZipFile(template_path) as z:
        workbook = ET.fromstring(z.read("xl/workbook.xml"))
        rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
        targets = {rel.get("Id"): rel.get("Target") for rel in rels.findall("rel:Relationship", ns)}
        for sheet in workbook.find("main:sheets", ns):
            target = targets[sheet.get(f"{{{ns['r']}}}id")].lstrip("/")
            part = target if target.startswith("xl/") else posixpath.join("xl", target)
            root = ET.fromstring(z.read(part))
            for dv in root.iter(f"{{{ns['x14']}}}dataValidation"):
                if dv.get("type") != "list":
                    continue
                formula = dv.find("x14:formula1/xm:f", ns)
                sqref = dv.find("xm:sqref", ns)
                if formula is None or sqref is None:
                    continue
                out.setdefault(sheet.get("name"), []).append({
                    "formula1": formula.text,
                    "sqref": sqref.text,
                    "allow_blank": dv.get("allowBlank") == "1",
                    "showErrorMessage": dv.get("showErrorMessage") == "1",
                    "showInputMessage": dv.get("showInputMessage") == "1",
                })
    return out


def _backup_and_copy(blank_path: Path, filled_path: Path) -> Path | None:
    """Copy the blank workbook to the filled one, first backing up any existing filled copy."""
    backup = None
    if filled_path.exists():
        backup = filled_path.with_name(f"{filled_path.stem}_{datetime.now():%Y-%m-%d_%H%M}{filled_path.suffix}")
        try:
            filled_path.rename(backup)
        except OSError as exc:
            raise OSError(f"Couldn't back up {filled_path} (is it open in Excel?)") from exc
    shutil.copy2(blank_path, filled_path)
    return backup


def create_metadata_workbook(
    project: dict,
    data_files: list[dict] | None = None,
    park_unit_fields: list[str] | None = None,
    state_code_fields: list[str] | None = None,
    template_path: str | Path = DEFAULT_TEMPLATE,
) -> Path:
    """
    Build the metadata workbook from the txt templates that section 6.2 writes
    to the EML working directory, with park and state definitions filled in.

    Saves data/<prefix>/0_project/<prefix>_blank.xlsx (a record of the
    workbook as generated) and copies it to <prefix>_filled.xlsx, the copy to
    fill in. An existing _filled.xlsx is first renamed with a timestamp.

    Parameters
    ----------
    project : dict
        Directory paths returned by write_project_metadata().
    data_files : list of dict, optional
        The data_files list from section 2; each file's data_name and
        data_description are filled in on the table_info sheet.
    park_unit_fields : list of str, optional
        Attributes holding park unit codes; their definitions are filled in
        with park names from units.parquet.
    state_code_fields : list of str, optional
        Attributes holding two-letter state codes; their definitions are
        filled in with state names.
    template_path : str or Path
        The workbook template.

    Returns
    -------
    Path
        The _filled.xlsx workbook.
    """
    project_dir = Path(project["project_data_directory"])
    working_dir = Path(project["eml_working_directory"])
    prefix = project_dir.parent.name
    blank_path = project_dir / f"{prefix}_blank.xlsx"
    filled_path = project_dir / f"{prefix}_filled.xlsx"
    if not any(working_dir.glob("attributes_*.txt")):
        raise FileNotFoundError(f"No attribute templates in {working_dir}; run section 6.2 first.")

    wb = openpyxl.load_workbook(template_path)

    # Attributes: one table per data file, each headed by its txt file name in
    # column A, with a blank row between tables. "NA" is kept as text.
    ws = wb["attributes"]
    row = 3
    for txt in _r_sorted(p.name for p in working_dir.glob("attributes*.txt")):
        header, rows = _read_template_txt(working_dir / txt, keep_na_text=True)
        ws.cell(row=row, column=1, value=txt)
        _write_rows(ws, [header] + rows, row, 2)
        row += len(rows) + 2

    # Categorical values: same arrangement, starting on row 2, with the
    # definition column unlocked for editing.
    ws = wb[SHEET_NAME]
    row = 2
    for txt in _r_sorted(p.name for p in working_dir.glob("catvars*.txt")):
        header, rows = _read_template_txt(working_dir / txt, keep_na_text=False)
        ws.cell(row=row, column=1, value=txt)
        _write_rows(ws, [header] + rows, row, 2)
        _unlock(ws, range(row, row + len(rows) + 1), [DEFINITION_COL])
        row += len(rows) + 2

    # Definitions for park unit and state code fields
    park_lookup = _park_code_lookup_or_none(project["source_data_directory"]) if park_unit_fields else None
    for field in [f for f in park_unit_fields or [] if f]:
        if park_lookup is not None:
            n = _apply_code_lookup_to_sheet(ws, field, park_lookup)
            if n:
                print(f"Filled in {n} park name definition(s) for {field}.")
    for field in [f for f in state_code_fields or [] if f]:
        n = _apply_code_lookup_to_sheet(ws, field, STATE_CODE_NAMES)
        if n:
            print(f"Filled in {n} state name definition(s) for {field}.")

    # Data file names, with names and descriptions from section 2
    ws = wb["table_info"]
    csv_files = _r_sorted(p.name for p in working_dir.glob("*.csv"))
    described = {Path(d["file_name"]).stem: d for d in data_files or [] if isinstance(d, dict) and d.get("file_name")}
    for i, name in enumerate(csv_files):
        entry = described.get(Path(name).stem, {})
        ws.cell(row=4 + i, column=1, value=name)
        ws.cell(row=4 + i, column=2, value=entry.get("data_name") or None)
        ws.cell(row=4 + i, column=3, value=entry.get("data_description") or None)
    _unlock(ws, range(4, 4 + len(csv_files)), [2, 3])

    # Free text and the remaining tables
    for sheet in ("methods", "abstract", "additional_info"):
        _write_text_cell(wb[sheet], working_dir / f"{sheet}.txt")
    for sheet, start_row, start_col in (("keywords", 5, 2), ("personnel", 14, 1), ("custom_units", 9, 1)):
        txt = working_dir / f"{sheet}.txt"
        if txt.is_file():
            _write_rows(wb[sheet], _read_template_txt(txt, keep_na_text=False)[1], start_row, start_col)

    # Restore the template's dropdowns (e.g. units on the attributes sheet)
    for sheet, validations in _template_list_validations(template_path).items():
        for options in validations:
            dv = DataValidation(type="list", formula1=options["formula1"], allow_blank=options["allow_blank"],
                                showErrorMessage=options["showErrorMessage"],
                                showInputMessage=options["showInputMessage"])
            dv.add(options["sqref"])
            wb[sheet].add_data_validation(dv)

    project_dir.mkdir(parents=True, exist_ok=True)
    wb.save(blank_path)
    backup = _backup_and_copy(blank_path, filled_path)
    print(f"Wrote {blank_path} (a record of the generated workbook)")
    if backup:
        print(f"Backed up the existing filled workbook to {backup}")
    print(f"Fill in the metadata workbook: {filled_path}")
    return filled_path


if __name__ == "__main__":
    # Example usage
    n = update_categorical_definitions(
        attribute_name="unitCode",
        workbook_path="./data/MyPackage/0_project/MyPackage_filled.xlsx",
        source_data_directory="./data/MyPackage/1_source",
    )
    print(f"Updated {n} park name definitions")

    n = update_state_definitions(
        attribute_name="state",
        workbook_path="./data/MyPackage/0_project/MyPackage_filled.xlsx",
    )
    print(f"Updated {n} state name definitions")
