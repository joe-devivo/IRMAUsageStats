"""
Config-driven processing for a single data table.

Each data-processing section in the Data Packager .qmd calls
read_and_standardize() (with a standardize_steps dict of True/False switches
for dropping duplicate rows and converting column names to lowerCamelCase),
applies any dataset-specific reshaping, then hands the result to
process_dataset() along with two dictionaries that switch the standard
cleansing steps and QC tests on or off. Any optional post-processing (e.g.
moving or dropping columns) follows, and write_dataset() then writes the
analysis-ready file.

Every option in those dictionaries takes one of:
    False  -> skip the step
    True   -> run the step with its defaults
    dict   -> run the step with these options merged over the defaults
(The LIST_CLEANSING_STEPS are the exception: they take a list of field names.
clean_text lists free-text note fields that get description cleaning; every
text column always gets a baseline whitespace pass, so [] still cleans and
False skips text cleaning entirely. split_wkt_points lists WKT point fields to
split into longitude/latitude fields; [] or False skips it. The QC test
taxonomy_corrections is also an exception: it lists taxonomic fields, most
reliable first, whose unmatched names are reviewed on the QC ruleset's
Taxonomy sheet (see qckit.taxonomic_handling), matched against ITIS names in
the taxonomy step's kingdom; [] or False skips it.)
"""

import warnings
from datetime import date
from pathlib import Path

import pandas as pd

import datacleansing
import qckit
from . import project_metadata_manager


CLEANSING_DEFAULTS = {
    "utm_to_decimal_degrees": {"x_col": "utmX", "y_col": "utmY", "zone": None, "prefix": "", "datum": "NAD83"},
    "fix_types": {"auto_detect": True},
    "fill_from_units": {"unit_col": "parkCode", "fields": {}, "units_file": "units.parquet"},
    "taxonomy": {"name_col": "verbatimIdentification", "tsns_file": "tsns.parquet", "kingdom": "All"},
    "profile_report": {},
}

# Cleansing steps that take a list of field names rather than False/True/dict
LIST_CLEANSING_STEPS = {"clean_text", "split_wkt_points"}

QC_DEFAULTS = {
    "dq_rules": {
        "ruleset_path": None,   # None = the project's 0_project/QCRuleset.xlsx
        "timeseries": False,
        "date_time_col": None,
        "interval": "D",
    },
    "geography": {
        "park_col": "parkCode",
        "lat_col": "latitude",
        "lon_col": "longitude",
        "site_col": "siteCode",
        "datum_col": "coordinateSystemHorizontalDatum",
        "buffer_m": None,       # meters; None = test against the park boundary itself
    },
}

# QC tests that don't take False/True/dict (see taxonomy_corrections_options())
LIST_QC_TESTS = {"taxonomy_corrections"}


def _resolve(setting, defaults, name):
    """Turn a False/True/dict setting into None (skip) or an options dict."""
    if setting is False or setting is None:
        return None
    if setting is True:
        return dict(defaults)
    if isinstance(setting, dict):
        unknown = set(setting) - set(defaults)
        if unknown:
            raise ValueError(f"Unknown option(s) for '{name}': {sorted(unknown)}. Valid options: {sorted(defaults)}")
        return {**defaults, **setting}
    raise TypeError(f"'{name}' must be True, False, or a dict of options (got {setting!r})")


def _check_keys(settings, valid, label):
    unknown = set(settings) - set(valid)
    if unknown:
        raise ValueError(f"Unknown {label}: {sorted(unknown)}. Valid keys: {sorted(valid)}")


def ruleset_path(path, project):
    """
    The QC ruleset workbook to use: *path* if a chunk sets one in dq_rules,
    otherwise the project's copy, 0_project/QCRuleset.xlsx (made by
    write_project_metadata() in section 2).
    """
    if path:
        return path
    return project.get("ruleset_path") or f"{project['project_data_directory']}/QCRuleset.xlsx"


def chunk_ruleset_path(qc_tests, project):
    """The ruleset workbook a chunk uses: dq_rules' 'ruleset_path' if it sets one, else the project's."""
    dq_rules = qc_tests.get("dq_rules")
    return ruleset_path(dq_rules.get("ruleset_path") if isinstance(dq_rules, dict) else None, project)


def taxonomy_corrections_options(setting, cleansing_steps):
    """
    The taxonomy_corrections QC test's (fields, kingdom), or None to skip it.
    *setting* is a list of taxonomic fields, most reliable first, or
    []/False/None. The kingdom is the taxonomy cleansing step's, so both
    steps match against the same ITIS names.
    """
    if not setting:
        return None
    if isinstance(setting, dict):
        raise TypeError("'taxonomy_corrections' takes a list of fields; set the kingdom in "
                        "cleansing_steps['taxonomy'], e.g. {'name_col': 'verbatimIdentification', 'kingdom': 'Animalia'}")
    if isinstance(setting, str):
        setting = [setting]
    if not isinstance(setting, (list, tuple)):
        raise TypeError(f"'taxonomy_corrections' must be a list of fields (got {setting!r})")
    fields = [f for f in setting if f]
    return (fields, taxonomy_kingdom(cleansing_steps)) if fields else None


def taxonomy_kingdom(cleansing_steps):
    """The kingdom ITIS names are limited to: taxonomy's 'kingdom' if the chunk sets one, else 'All'."""
    taxonomy = cleansing_steps.get("taxonomy")
    default = CLEANSING_DEFAULTS["taxonomy"]["kingdom"]
    kingdom = taxonomy.get("kingdom", default) if isinstance(taxonomy, dict) else default
    return qckit.taxonomic_handling.check_kingdom(kingdom)


def tsns_file(cleansing_steps):
    """The ITIS lookup file name: taxonomy's 'tsns_file' if the chunk sets one, else the default."""
    taxonomy = cleansing_steps.get("taxonomy")
    default = CLEANSING_DEFAULTS["taxonomy"]["tsns_file"]
    return taxonomy.get("tsns_file", default) if isinstance(taxonomy, dict) else default


def _header(text):
    print(f"\n---- {text} ----")


READ_DESCRIPTION = "Source data files were read into the processing environment"
DROP_DUPLICATES_DESCRIPTION = "Exact duplicate records were removed"
POST_CLEANSING_DUPLICATES_DESCRIPTION = "Records that became exact duplicates after cleaning were removed"
CAMEL_CASE_DESCRIPTION = (
    "Field names were standardized to lowerCamelCase, so that \"Site Name\" becomes \"siteName\""
)


def read_and_standardize(filename, source_dir, drop_duplicates=True, camel_case=True,
                         df=None, merge_steps=None):
    """
    Read a source file (parquet or csv, by extension), then optionally drop
    duplicate rows and convert column names to lowerCamelCase. CSV values are
    read as text; blank and common missing-value markers (e.g. "NA") become null.

    Also starts the processing log for *filename* (see qckit.processing_log),
    which process_dataset() saves for the data release report.

    Parameters:
        drop_duplicates (bool): Drop exact duplicate rows.
        camel_case (bool): Rename columns to lowerCamelCase. When False, the
            original names are kept, so any column names given later
            (clean_text and split_wkt_points fields, taxonomy name_col, geography column options,
            Ruleset fields) must use them; those defaults (e.g. 'parkCode')
            assume camelCase.
        df (DataFrame): Optional output of the chunk's step 0 (the source file
            already merged with other data assets). When given, the source
            file isn't read again; *filename* still names the dataset.
        merge_steps (list of str): Plain-language descriptions of what step 0
            did, one per step, recorded for the data release report right
            after the "read" step.
    """
    for name, value in (("drop_duplicates", drop_duplicates), ("camel_case", camel_case)):
        if not isinstance(value, bool):
            raise TypeError(f"'{name}' must be True or False (got {value!r})")

    qckit.processing_log.start(filename)
    if df is None:
        path = Path(source_dir) / filename
        ext = path.suffix.lower()
        if ext == ".parquet":
            df = pd.read_parquet(path)
        elif ext == ".csv":
            # Read every value as text so DataTypeFixer infers the types, as with
            # parquet sources. Letting read_csv guess would turn whole numbers with
            # blanks into floats ("1" -> "1.0") and strip leading zeros ("02134").
            df = pd.read_csv(path, dtype=str)
        else:
            raise ValueError(f"Unsupported file type '{ext}' for {filename}; expected .parquet or .csv")
        _header(f"Read {filename}: {len(df)} rows, {len(df.columns)} columns")
    elif isinstance(df, pd.DataFrame):
        _header(f"Using merged {filename} from step 0: {len(df)} rows, {len(df.columns)} columns")
    else:
        raise TypeError(f"df must be a pandas DataFrame or None (got {type(df).__name__})")
    qckit.processing_log.record("read", READ_DESCRIPTION, f"{len(df):,} records, {len(df.columns)} fields")

    if isinstance(merge_steps, str):
        merge_steps = [merge_steps]
    for text in merge_steps or []:
        text = str(text).strip()
        if text:
            qckit.processing_log.record(f"merge:{text}", text)

    if drop_duplicates:
        before = len(df)
        df = df.drop_duplicates().reset_index(drop=True)
        print(f"Dropped {before - len(df)} duplicate row(s)")
        qckit.processing_log.record("drop_duplicates", DROP_DUPLICATES_DESCRIPTION, f"{before - len(df):,} removed")

    if camel_case:
        df = datacleansing.data_cleanser.rename_to_camel_case(df)
        qckit.processing_log.record("camel_case", CAMEL_CASE_DESCRIPTION)

    return df


def process_dataset(df, filename, cleansing_steps, qc_tests, project, results_store, additional_steps=None,
                    drop_duplicates=True):
    """
    Run the standard cleansing steps and QC tests on *df* and record the QC
    results. Pass the result (after any post-processing) to write_dataset()
    to write the analysis-ready CSV.

    Parameters:
        df (DataFrame): Data after read_and_standardize() and any custom reshaping.
        filename (str): Source file name (e.g. 'current_data.parquet').
        cleansing_steps (dict): utm_to_decimal_degrees, fix_types, split_wkt_points, fill_from_units, taxonomy,
            clean_text, profile_report.
        qc_tests (dict): taxonomy_corrections, dq_rules, geography.
        project (dict): Directory paths returned by write_project_metadata().
        results_store (ResultsStore): Shared store the QC results and
            processing-step descriptions are added to.
        additional_steps (list of str): Plain-language descriptions of any
            dataset-specific steps done before this call, one per step, for
            the data release report's Processing section.
        drop_duplicates (bool): Drop rows that became exact duplicates during cleansing (default True). Turn
            it off when distinct records can share every kept field, e.g. a web log reduced to a few fields;
            read_and_standardize's drop_duplicates should then be off too.

    Returns:
        tuple: (df, results) - the QC-flagged DataFrame and the DQResults.

    reproducible_script.export() writes these steps (and read_and_standardize's
    and write_dataset's) out in the same order for the published processing script; keep the two
    in step. Its verification run flags any difference in the output.
    """
    _check_keys(cleansing_steps, set(CLEANSING_DEFAULTS) | LIST_CLEANSING_STEPS, "cleansing step(s)")
    _check_keys(qc_tests, set(QC_DEFAULTS) | LIST_QC_TESTS, "QC test(s)")

    if isinstance(additional_steps, str):
        additional_steps = [additional_steps]
    for text in additional_steps or []:
        text = str(text).strip()
        if text:
            qckit.processing_log.record(f"custom:{text}", text)

    stem = Path(filename).stem
    source_dir = project["source_data_directory"]
    qc_dir = project["qc_data_directory"]
    profiling_dir = project["data_profiling_directory"]

    # ---- Cleansing ----
    # UTM conversion runs before fix_types so text coordinates keep their
    # trailing zeros, which set the precision of the latitude/longitude.
    opts = _resolve(cleansing_steps.get("utm_to_decimal_degrees", False), CLEANSING_DEFAULTS["utm_to_decimal_degrees"],
                    "utm_to_decimal_degrees")
    if opts:
        if opts["zone"] is None:
            raise ValueError("'utm_to_decimal_degrees' needs a 'zone' (a field name or a zone such as '18N').")
        _header(f"Converting UTM coordinates to decimal degrees ({opts['x_col']}, {opts['y_col']})")
        df = datacleansing.geography.utm_to_decimal_degrees(df, **opts)

    opts = _resolve(cleansing_steps.get("fix_types", False), CLEANSING_DEFAULTS["fix_types"], "fix_types")
    if opts:
        _header("Fixing data types")
        df = datacleansing.datatype_fixer.DataTypeFixer(df).fix_types(**opts)

    wkt_fields = [f for f in (cleansing_steps.get("split_wkt_points") or []) if f]
    if wkt_fields:
        _header(f"Splitting WKT point fields into longitude/latitude ({', '.join(wkt_fields)})")
        df = datacleansing.geography.split_wkt_points(df, wkt_fields)

    opts = _resolve(cleansing_steps.get("fill_from_units", False), CLEANSING_DEFAULTS["fill_from_units"],
                    "fill_from_units")
    if opts:
        if opts["fields"]:
            _header(f"Filling missing values from {opts['units_file']} (matched on '{opts['unit_col']}')")
            df = datacleansing.geography.fill_from_units(df, f"{source_dir}/{opts['units_file']}",
                                                         opts["unit_col"], opts["fields"])
        else:
            warnings.warn("'fill_from_units' is on but has no 'fields' pairs, so nothing was filled.")

    opts = _resolve(cleansing_steps.get("taxonomy", False), CLEANSING_DEFAULTS["taxonomy"], "taxonomy")
    if opts:
        _header(f"Adding taxonomic info from '{opts['name_col']}' (kingdom: {opts['kingdom']})")
        cleanser = datacleansing.taxonomic_cleanser.TaxonomicCleanser(df, tsns_path=f"{source_dir}/{opts['tsns_file']}",
                                                                      kingdom=opts["kingdom"])
        df = cleanser.add_taxonomic_info(opts["name_col"])
        print(cleanser.get_report().to_string(index=False))

    note_fields = cleansing_steps.get("clean_text", [])
    if note_fields is not False:
        note_fields = [f for f in note_fields if f]
        _header("Cleaning text fields" + (f" (note fields: {', '.join(note_fields)})" if note_fields else ""))
        with warnings.catch_warnings():
            if not note_fields:
                # No note fields is expected; only the baseline whitespace pass runs.
                warnings.filterwarnings("ignore", message="clean_all\\(\\): no columns matched")
            df = datacleansing.text_cleaner.TextCleaner(df).clean_all({"description": note_fields})

    opts = _resolve(cleansing_steps.get("profile_report", False), CLEANSING_DEFAULTS["profile_report"], "profile_report")
    if opts is not None:
        _header("Creating data profiling report")
        from ydata_profiling import ProfileReport
        profile = ProfileReport(df, title=f"{filename} Data Profile Report", progress_bar=False)
        profile.to_file(f"{profiling_dir}/{filename}_data_profiling_report.html")

    # Snapshot of the cleansed (pre-QC) data, kept for traceability
    df.to_parquet(f"{qc_dir}/{stem}.parquet", index=False)
    before = len(df)
    if drop_duplicates:
        df = df.drop_duplicates().reset_index(drop=True)
    if len(df) < before:
        qckit.processing_log.record("drop_duplicates:post_cleansing", POST_CLEANSING_DUPLICATES_DESCRIPTION,
                                    f"{before - len(df):,} removed")

    # ---- QC ----
    # Taxonomic name review runs first, so the ruleset sees the corrected taxonomy
    taxon = taxonomy_corrections_options(qc_tests.get("taxonomy_corrections"), cleansing_steps)
    if taxon:
        taxon_fields, kingdom = taxon
        _header(f"Reviewing unmatched taxonomic names ({', '.join(taxon_fields)}; kingdom: {kingdom})")
        df = qckit.taxonomic_handling.review_taxonomy(df, taxon_fields, chunk_ruleset_path(qc_tests, project),
                                                     f"{source_dir}/{tsns_file(cleansing_steps)}", kingdom)

    results = None
    opts = _resolve(qc_tests.get("dq_rules", False), QC_DEFAULTS["dq_rules"], "dq_rules")
    if opts:
        opts["ruleset_path"] = ruleset_path(opts["ruleset_path"], project)
        _header(f"Evaluating data against ruleset ({opts['ruleset_path']})")
        results = qckit.dq_evaluator.run_dq(df, source_file=filename, **opts)
        df = results.df_flagged

    opts = _resolve(qc_tests.get("geography", False), QC_DEFAULTS["geography"], "geography")
    if opts:
        if results is None:
            raise ValueError("The 'geography' test adds its results to the ruleset results, so 'dq_rules' must also be enabled.")
        _header("Checking that point locations are within park boundaries")
        qckit.geography_checker.run_boundary_check(
            df, results=results, source_file=filename,
            output_map=f"{qc_dir}/testresults/{stem}_boundary_check_map.png", **opts,
        )
        df = results.df_flagged

    if results is not None:
        # Attach this dataset's QC results to the shared results_store so the
        # combined acceptance-criteria/rate and RRU tables pick it up.
        results_store.add(stem, results)

    return df, results


def write_dataset(df, filename, project, results_store, post_processing_steps=None):
    """
    Write the analysis-ready CSV for *filename* and save its processing log.

    Parameters:
        df (DataFrame): Data from process_dataset(), after any post-processing.
        filename (str): Source file name (e.g. 'current_data.parquet').
        project (dict): Directory paths returned by write_project_metadata().
        results_store (ResultsStore): Shared store the processing-step
            descriptions are added to.
        post_processing_steps (list of str): Plain-language descriptions of any
            post-processing done after process_dataset(), one per step, for
            the data release report's Processing section.

    Returns:
        DataFrame: the final string-typed DataFrame, as written.
    """
    if isinstance(post_processing_steps, str):
        post_processing_steps = [post_processing_steps]
    for text in post_processing_steps or []:
        text = str(text).strip()
        if text:
            qckit.processing_log.record(f"post:{text}", text)

    stem = Path(filename).stem
    final_dir = project["final_data_directory"]
    profiling_dir = project["data_profiling_directory"]

    df = datacleansing.data_cleanser.convert_all_to_string(df)

    # Final quick quality check (no fields should have any missing values at this point)
    qckit.data_quality_checker.data_quality_report(df, filename=f"{profiling_dir}/{filename}_data_quality_report.txt")

    df.to_csv(f"{final_dir}/{stem}.csv", index=False)
    print(f"\nWrote {final_dir}/{stem}.csv ({len(df)} rows)")

    results_store.add_processing(stem, qckit.processing_log.finish())

    project_metadata_manager.update_project_metadata(
        field="dataProcessingDate",
        value=date.today().strftime('%Y-%m-%d'),
        description="Data processing date",
        directory=project["project_data_directory"],
    )

    return df
