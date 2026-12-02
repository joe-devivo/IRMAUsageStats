import os
import re
import shutil
import urllib.parse
from string import Template
import pyodbc
from sqlalchemy import create_engine, text
from pathlib import Path

SECTIONS_BEGIN = "<!-- BEGIN DATA PROCESSING SECTIONS -->"
SECTIONS_END = "<!-- END DATA PROCESSING SECTIONS -->"
DEFAULT_SECTION_TEMPLATE = Path(__file__).resolve().parent.parent / "templates" / "data_processing_section.qmd"
RULESET_TEMPLATE = Path(__file__).resolve().parent.parent / "templates" / "QCRuleset.xlsx"

def move_column(df, col_name, new_index):
    """
    Move a column in a DataFrame to a new index position.

    Parameters:
        df (pd.DataFrame): The DataFrame to modify.
        col_name (str): The name of the column to move.
        new_index (int): The target index position (0-based).

    Returns:
        pd.DataFrame: DataFrame with the column moved.
    """
    # Validate column name
    if col_name not in df.columns:
        raise ValueError(f"Column '{col_name}' not found in DataFrame.")

    # Validate index range
    if not (0 <= new_index <= len(df.columns) - 1):
        raise ValueError(f"new_index must be between 0 and {len(df.columns) - 1}.")

    # Remove the column and store it
    col_data = df.pop(col_name)

    # Insert it at the new index
    df.insert(new_index, col_name, col_data)

    return df
  
def get_db_config(prefix):
    return {
        "Driver":             os.environ[f"{prefix}_DRIVER"],
        "Server":             os.environ[f"{prefix}_SERVER"],
        "Database":           os.environ[f"{prefix}_NAME"],
        "Trusted_Connection": os.environ[f"{prefix}_TRUSTED_CONNECTION"],
        "encoding":           os.environ[f"{prefix}_ENCODING"],
        "Port":               os.environ[f"{prefix}_PORT"],
    }
    
def get_db_config_UTF_fix(prefix):
    return {
        "Driver":             os.environ[f"{prefix}_DRIVER"],
        "Server":             os.environ[f"{prefix}_SERVER"],
        "Database":           os.environ[f"{prefix}_NAME"],
        "Trusted_Connection": os.environ[f"{prefix}_TRUSTED_CONNECTION"],
        "encoding":           os.environ[f"{prefix}_ENCODING"],
        "sqlchar_encoding":   os.environ[f"{prefix}_SQLCHAR_ENCODING"],
        "sqlwchar_encoding":  os.environ[f"{prefix}_SQLWCHAR_ENCODING"],
        "Port":               os.environ[f"{prefix}_PORT"],
    }

def build_connection_string(config):
    return ";".join(f"{k}={v}" for k, v in config.items()) + ";"

def get_engine(prefix):
    cfg = get_db_config(prefix)
    conn_str = build_connection_string(cfg)
    # URL-encode the pyodbc connection string for SQLAlchemy
    conn_url = f"mssql+pyodbc:///?odbc_connect={urllib.parse.quote_plus(conn_str)}"
    return create_engine(conn_url)
  
def get_engine_UTF_fix(prefix):
    cfg = get_db_config_UTF_fix(prefix)
    conn_str = build_connection_string(cfg)
    # URL-encode the pyodbc connection string for SQLAlchemy
    conn_url = f"mssql+pyodbc:///?odbc_connect={urllib.parse.quote_plus(conn_str)}"
    return create_engine(conn_url)
  
def rename_parquet_csv(directory, dry_run=True):
    directory = Path(directory)
    for file in directory.rglob("*.parquet.csv"):
        new_name = file.with_name(file.name.replace(".parquet.csv", ".csv"))
        if dry_run:
            print(f"Would rename: {file.name} -> {new_name.name}")
        else:
            file.replace(new_name)
            print(f"Renamed: {file.name} -> {new_name.name}")


def delete_project_directories(prefix, include_project=False):
    """
    Delete the data and data profiling directories for a data package prefix.
    Directories that do not exist are skipped.

    Parameters:
        prefix (str): Data package file prefix (e.g. "2026_ETV_visual_resource_inventory").
        include_project (bool): Also delete data/<prefix>/0_project (project
            metadata and results store). Defaults to False.
    """
    if not prefix or not str(prefix).strip():
        raise ValueError("prefix must be a non-empty string")

    directories = [f"data/{prefix}/0_project"] if include_project else []
    directories += [
        f"data/{prefix}/1_source",
        f"data/{prefix}/2_qcready",
        f"data/{prefix}/3_analysisready",
        f"data/{prefix}/4_emlworking",
        f"data/{prefix}/5_datapackagefiles",
    ]

    for directory in directories:
        if os.path.isdir(directory):
            shutil.rmtree(directory)
            print(f"Deleted: {directory}")
        else:
            print(f"Not found, skipped: {directory}")


def add_data_processing_sections(qmd_path, data_files, section_prefix="4", template_path=DEFAULT_SECTION_TEMPLATE,
                                 source_data_directory=None):
    """
    Add a data processing section to a .qmd file for each data file that
    doesn't already have one. Existing sections are never modified.

    Sections are inserted just before the END marker of the region delimited by
    <!-- BEGIN DATA PROCESSING SECTIONS --> and <!-- END DATA PROCESSING SECTIONS -->.
    A file already has a section if a line `filename = '...'` with the same
    file stem appears in that region, whatever its extension: a section that
    reads `Sites.parquet` covers a data_files entry of `Sites.csv`, since the
    final table is always written as `Sites.csv`. Save the .qmd before running
    this, and reload it in your editor afterwards. When run during a render,
    new sections appear on the next render.

    Parameters:
        qmd_path (str): Path to the .qmd file to edit.
        data_files (list): Dicts with at least a 'file_name' key
            (e.g. {'file_name': ..., 'data_name': ..., 'data_description': ...}).
            file_name is the source file in 1_source (.parquet or .csv); the
            analysis-ready table is always <stem>.csv.
        section_prefix (str): Section number the processing sections sit under
            (e.g. "4" -> "## 4.1.", "## 4.2.", ...).
        template_path (str): Section template with $section_number, $title,
            $label and $filename placeholders.
        source_data_directory (str): Optional 1_source folder. When a .parquet
            or .csv file with the entry's stem is already there, the new
            section reads that file (e.g. 'Sites.parquet' for 'Sites.csv').

    Returns:
        list: File names that sections were added for.
    """
    for i, entry in enumerate(data_files):
        if not isinstance(entry, dict) or not str(entry.get("file_name", "")).strip():
            raise ValueError(f"data_files[{i}] must be a dict with a non-empty 'file_name' (got {entry!r})")

    with open(qmd_path, encoding="utf-8", newline="") as f:
        content = f.read()
    newline = "\r\n" if "\r\n" in content else "\n"

    begin = content.find(SECTIONS_BEGIN)
    end = content.find(SECTIONS_END)
    if begin == -1 or end == -1 or end < begin:
        raise ValueError(f"{qmd_path} needs '{SECTIONS_BEGIN}' followed by '{SECTIONS_END}' around the data processing sections")
    region = content[begin:end]

    # Sections are matched on the file stem: the source may be .parquet or .csv,
    # and the final table is <stem>.csv either way.
    existing = {Path(f).stem.lower(): f
                for f in re.findall(r"^\s*filename\s*=\s*['\"]([^'\"]+)['\"]", region, re.M)}
    # The visual editor may escape headings as "## \4.10. \Title"; still count them.
    numbers = [int(n) for n in re.findall(rf"^##\s+\\*{re.escape(section_prefix)}\\*\.(\d+)\\*\.", region, re.M)]
    next_number = max(numbers, default=0) + 1

    template = Template(Path(template_path).read_text(encoding="utf-8"))

    added, skipped, new_sections = [], [], []
    for entry in data_files:
        file_name = entry["file_name"].strip()
        stem = Path(file_name).stem
        if stem.lower() in existing:
            skipped.append((file_name, existing[stem.lower()]))
            continue
        if source_data_directory:
            found = [Path(source_data_directory) / f"{stem}{ext}" for ext in (".parquet", ".csv")]
            found = [p for p in found if p.exists()]
            if found:
                file_name = found[0].name
        words = re.split(r"[_\-\s]+", stem)
        new_sections.append(template.substitute(
            section_number=f"{section_prefix}.{next_number}",
            title=" ".join(w[:1].upper() + w[1:] for w in words if w),
            label=f"{section_prefix}-{next_number}-{re.sub(r'[^A-Za-z0-9]+', '-', stem).strip('-')}",
            filename=file_name,
        ).strip("\n"))
        existing[stem.lower()] = file_name
        added.append(file_name)
        next_number += 1

    if new_sections:
        before = content[:end].rstrip("\r\n")
        insert = "\n\n".join(new_sections).replace("\n", newline)
        content = before + newline * 2 + insert + newline * 2 + content[end:]
        with open(qmd_path, "w", encoding="utf-8", newline="") as f:
            f.write(content)

    for file_name, section_file in skipped:
        note = "" if file_name == section_file else f" (its section reads {section_file})"
        print(f"Section exists, skipped: {file_name}{note}")
    for file_name in added:
        print(f"Section added: {file_name}")
    if added:
        print(f"Reload {qmd_path} in your editor to see the new section(s).")

    return added


def write_project_metadata(
    project_title,
    data_package_title,
    data_package_file_prefix,
    project_reference_code,
    producing_units,
    cui_code,
    int_rights,
    language,
    data_type,
    data_package_start_date='',
    data_package_end_date='',
    script_reference_code='',
    taxonomy_tables=None,
    taxonomy_field='',
    geography_table='',
    geography_fields=None,
    abstract='',
):
    """
    Create the project directory structure, copy the QC ruleset template
    (templates/QCRuleset.xlsx) to 0_project/QCRuleset.xlsx if it isn't there
    yet, and write the basic project information to the project_metadata.csv
    file.

    Parameters:
        project_title (str): Project title.
        data_package_title (str): Data package title.
        data_package_file_prefix (str): Prefix used for the data package directories/files.
        project_reference_code (str): DataStore reference code for the associated project.
        producing_units (list): Producing unit codes.
        cui_code (str): CUI code.
        int_rights (str): Intellectual rights.
        language (str): Language.
        data_type (str): "ongoing" or "complete".
        data_package_start_date (str): Start date of the period of record ('' if pulled from data).
        data_package_end_date (str): End date of the period of record ('' if pulled from data).
        script_reference_code (str): DataStore reference code for the data processing script ('' if created later).
        taxonomy_tables (list): Data files with scientific names, for taxonomic coverage ([] = none).
        taxonomy_field (str): The field holding the scientific names.
        geography_table (str): Data file with point coordinates, for geographic coverage ('' = none).
        geography_fields (dict): Its 'latitude', 'longitude' and 'site' field names.
        abstract (str): Data package abstract. When set, section 6.4 uses it in place of
            the metadata workbook's abstract ('' = use the workbook's).

    The taxonomy and geography settings are recorded for the section 6 R
    chunks, with table names given as the analysis-ready .csv names.

    Returns:
        dict: Directory paths, project_metadata_path, ruleset_path, the project_metadata
        DataFrame, and a new results_store, keyed by variable name.
    """
    import qckit
    from . import project_metadata_manager

    project_data_directory = f"data/{data_package_file_prefix}/0_project"

    def update(field, value, description):
        return project_metadata_manager.update_project_metadata(
            field=field,
            value=value,
            description=description,
            directory=project_data_directory
        )

    # Create data directory structure
    directories = {
        "project_data_directory": (project_data_directory, "project data directory"),
        "source_data_directory": (f"data/{data_package_file_prefix}/1_source", "source data directory"),
        "qc_data_directory": (f"data/{data_package_file_prefix}/2_qcready", "QC data directory"),
        "final_data_directory": (f"data/{data_package_file_prefix}/3_analysisready", "final data directory"),
        "eml_working_directory": (f"data/{data_package_file_prefix}/4_emlworking", "eml working directory"),
        "dpkg_data_directory": (f"data/{data_package_file_prefix}/5_datapackagefiles", "data package directory"),
        "data_profiling_directory": (f"data/{data_package_file_prefix}/2_qcready/dataprofiling", "data profiling report directory"),
    }

    for field, (directory, description) in directories.items():
        os.makedirs(directory, exist_ok=True)
        update(field, directory, description)

    project_metadata_path = f'{project_data_directory}/project_metadata.csv'
    update("project_metadata_path", project_metadata_path, "project metadata file location")

    # The project's own copy of the QC ruleset, edited for this project. Only
    # copied when missing, so rerunning section 2 never overwrites the edits.
    ruleset_path = f'{project_data_directory}/QCRuleset.xlsx'
    if not os.path.exists(ruleset_path):
        shutil.copy2(RULESET_TEMPLATE, ruleset_path)
        print(f"Copied the QC ruleset template to {ruleset_path}")

    # Persistent, growing store for per-dataset QC results (flagged data + flags
    # summary). Each dataset's results.add() call attaches them under
    # dataset-specific names (e.g. time_series_example_data_flagged), so nothing
    # gets overwritten as you move on to additional datasets in the same session.
    results_store = qckit.results_store.ResultsStore()

    # Update project metadata file.
    update("project_title", project_title, "Project Title")
    update("data_package_title", data_package_title, "Data Package Title")
    update("producing_units", ",".join(str(v) for v in producing_units), "Producing Units")
    update("startDate", data_package_start_date, "Start date of the period of record")
    update("endDate", data_package_end_date, "End date of the period of record")
    update("data_package_file_prefix", data_package_file_prefix, "Data Package File Prefix")
    update("cui_code", cui_code, "CUI Code")
    update("int_rights", int_rights, "Intellectual Rights")
    update("language", language, "Language")
    update("data_type", data_type, "Data Type")
    update("script_title", f'{data_package_title}: Data Processing Script', "Script DataStore Reference Title")
    update("drr_title", f'{data_package_title}: Data Release Report', "Data Release Report DataStore Reference Title")
    update("script_reference_code", script_reference_code, "reference code for the data processing script")
    project_metadata = update("project_reference_code", project_reference_code, "reference code for the associated project")

    # Coverage settings and the abstract, for the section 6 R chunks. A blank
    # setting removes the row (update() keeps an old value rather than
    # blanking it), so switching coverage off, or going back to the
    # workbook's abstract, takes effect.
    def as_csv_name(name):
        return f"{Path(str(name).strip()).stem}.csv" if str(name).strip() else ""

    # Anything other than a dict (e.g. {''}, a set) means no geography fields
    geography_fields = geography_fields if isinstance(geography_fields, dict) else {}
    coverage = [
        ("taxonomy_tables", "|".join(as_csv_name(t) for t in taxonomy_tables or [] if str(t).strip()),
         "Data files with scientific names, for taxonomic coverage (pipe-delimited)"),
        ("taxonomy_field", taxonomy_field or "", "Field holding the scientific names"),
        ("geography_table", as_csv_name(geography_table or ""), "Data file with point coordinates, for geographic coverage"),
        ("geography_latitude", geography_fields.get("latitude", ""), "Latitude field in geography_table"),
        ("geography_longitude", geography_fields.get("longitude", ""), "Longitude field in geography_table"),
        ("geography_site", geography_fields.get("site", ""), "Site name field in geography_table"),
        ("abstract", (abstract or "").strip(), "Data package abstract; used in place of the metadata workbook's abstract"),
    ]
    for field, value, description in coverage:
        if value:
            project_metadata = update(field, value, description)
        else:
            project_metadata = project_metadata_manager.remove_project_metadata_field(field, project_data_directory)

    result = {field: directory for field, (directory, _) in directories.items()}
    result["project_metadata_path"] = project_metadata_path
    result["ruleset_path"] = ruleset_path
    result["project_metadata"] = project_metadata
    result["results_store"] = results_store
    return result
