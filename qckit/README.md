# qckit

Python code for quality control: rule-based flagging, park boundary checks, taxonomic name review, manual corrections, the processing log, and the store that carries QC results to the data release report. Most of it is run for you by `utils.dataset_pipeline`, switched on and off by the `qc_tests` dictionary in each section 4 chunk of the Data Packager .qmd (see [The qc_tests settings](#the-qc_tests-settings)).

`import qckit` loads all seven modules; call them by their full name, e.g. `qckit.dq_evaluator.run_dq(df)`.

+----------------------------------------------------+----------------------------------------------------------------------------+
| Script                                             | Purpose                                                                    |
+====================================================+============================================================================+
| [processing_log.py](#1-processing-log)             | Plain-language log of each dataset's processing steps, for the report      |
+----------------------------------------------------+----------------------------------------------------------------------------+
| [taxonomic_handling.py](#2-taxonomic-handling)     | Review names that didn't match ITIS on the QC ruleset's Taxonomy sheet     |
+----------------------------------------------------+----------------------------------------------------------------------------+
| [dq_evaluator.py](#3-data-quality-evaluator)       | Apply the QCRuleset.xlsx rules and add flag fields                         |
+----------------------------------------------------+----------------------------------------------------------------------------+
| [geography_ch](#4-geography-checker)               | Check that points fall inside their park boundary                          |
|                                                    |                                                                            |
| [ecker.py](#4-geography-checker)                   |                                                                            |
+----------------------------------------------------+----------------------------------------------------------------------------+
| [manual_corrections.py](#5-manual-corrections)     | Replace specific values, and log the correction                            |
+----------------------------------------------------+----------------------------------------------------------------------------+
| [results_store.py](#6-results-store)               | Collect QC results for every dataset and save them to `results_store.json` |
+----------------------------------------------------+----------------------------------------------------------------------------+
| [data_quality_checker.py](#7-data-quality-checker) | Quick text summary of a DataFrame                                          |
+----------------------------------------------------+----------------------------------------------------------------------------+

**How qckit fits the pipeline** (one section 4 chunk):

1.  `read_and_standardize()` starts a processing log for the file (`processing_log.start`).
2.  Step 2 can correct values by hand with `manual_corrections.update_cell_value`.
3.  `process_dataset()`, after the cleansing steps, runs the QC tests in order: `taxonomy_corrections` (`taxonomic_handling.review_taxonomy`), `dq_rules` (`dq_evaluator.run_dq`), `geography` (`geography_checker.run_boundary_check`), then adds the results to the store (`results_store.add`).
4.  `write_dataset()` writes a `data_quality_report` and saves the processing log to the store (`results_store.add_processing(processing_log.finish())`).
5.  Section 5 saves the store to `0_project/results_store.json`, which `utils/create_drr.py` reads for the data release report.

`utils/reproducible_script.py` copies `DQEvaluator`, `fill_taxonomy` and `run_boundary_check` into the exported processing script, with the rules and taxonomy corrections embedded.

Each module except `processing_log` adds the repository root to `sys.path` if `qckit` can't be imported, so it can be run directly. The `.qmd` files in `qmd_archives/` use older qckit APIs (e.g. `test_base_dq_evaluator`, `DQEvaluator("Ruleset.xlsx")`); don't copy from them.

------------------------------------------------------------------------

## The qc_tests settings {#the-qc_tests-settings}

Each setting is `False` (skip), `True` (run with the defaults), or a dict of options merged over the defaults (`QC_DEFAULTS` in `utils/dataset_pipeline.py`). `taxonomy_corrections` takes a list of fields instead.

+----------------+-------------------------------+-----------------------------------------------------------------------------------------------------------------------------------------------------------+------------------------------------------------------------------------------------+
| Order          | Key                           | Defaults                                                                                                                                                  | Calls                                                                              |
+================+===============================+===========================================================================================================================================================+====================================================================================+
| 1              | `taxonomy_corrections` (list) | `[]` = skip; the kingdom and `tsns_file` come from the `taxonomy` cleansing step                                                                          | `taxonomic_handling.review_taxonomy(df, fields, ruleset_path, tsns_path, kingdom)` |
+----------------+-------------------------------+-----------------------------------------------------------------------------------------------------------------------------------------------------------+------------------------------------------------------------------------------------+
| 2              | `dq_rules`                    | `ruleset_path=None` (the project's `0_project/QCRuleset.xlsx`), `timeseries=False`, `date_time_col=None`, `interval='D'`                                  | `dq_evaluator.run_dq(df, source_file=filename, **opts)`                            |
+----------------+-------------------------------+-----------------------------------------------------------------------------------------------------------------------------------------------------------+------------------------------------------------------------------------------------+
| 3              | `geography`                   | `park_col='parkCode'`, `lat_col='latitude'`, `lon_col='longitude'`, `site_col='siteCode'`, `datum_col='coordinateSystemHorizontalDatum'`, `buffer_m=None` | `geography_checker.run_boundary_check(df, results=results, ...)`; needs `dq_rules` |
+----------------+-------------------------------+-----------------------------------------------------------------------------------------------------------------------------------------------------------+------------------------------------------------------------------------------------+

A real setting, from `Data Packager - 2026_IRMAExportWHMMO.qmd`:

``` python
qc_tests = {
    'taxonomy_corrections': ['verbatimIdentification', 'verbatimReportedName'],
    'dq_rules':  True,
    'geography': {'buffer_m': 100},
}
```

`documents/Workflow_Overview.md` describes the settings, the flags, and the taxonomic review for users.

------------------------------------------------------------------------

## 1. Processing Log

**File**: `processing_log.py`

**Purpose**: Collects a plain-language description of each processing step applied to one data file, for the Processing section of the data release report. It imports nothing, so `datacleansing` and `qckit` can both use it.

**Functions**:

- `start(dataset)`: begin a new log for a dataset (an unfinished log is discarded).
- `record(key, text, detail=None)`: add a step. Does nothing when no log is active, so instrumented functions also work outside the pipeline. Steps with the same `key` in several datasets are merged into one bullet in the report, so use a stable key with stock text, and put counts in `detail`.
- `finish() -> list[dict]`: return the steps (`{"key", "text", "detail"}`) and clear the log; `[]` if none was active.

**Programmatic Usage**:

``` python
from qckit import processing_log

processing_log.start("site_data.csv")
processing_log.record("drop_test_sites", "Test sites were removed", "3 records")
steps = processing_log.finish()
```

**Used by**: `utils.dataset_pipeline` (start and finish, plus the read, duplicate, camelCase, merge, custom and post-processing steps), and every module in `datacleansing` and `qckit` that changes data. `utils/reproducible_script.py` removes the calls from the exported script.

------------------------------------------------------------------------

## 2. Taxonomic Handling

**File**: `taxonomic_handling.py`

**Purpose**: The review workflow for taxonomic names that the `taxonomy` cleansing step couldn't match to ITIS. Unmatched names are listed on the **Taxonomy** sheet of the project's `0_project/QCRuleset.xlsx`, you enter corrections there, and the next run fills in `scientificName`, `tsn`, `kingdom` and `taxonRank` from `tsns.parquet`.

- The sheet has one row per distinct combination of the review fields among records with no `scientificName`, a `correctedIdentification` column, and a `validated` column set to `YES` or `NEEDS REVIEW`. Only `YES` rows are applied.
- Existing rows are never overwritten, and existing data values are never changed (only blanks are filled).
- Names are matched within the kingdom (`Animalia`, `Plantae` or `All`) of the `taxonomy` cleansing step, with the same homonym rules (`resolve_homonyms`).

**Functions**:

- `review_taxonomy(df, fields, ruleset_path, tsns_path, kingdom="All") -> DataFrame`: `update_taxonomy_sheet()`, then `fill_taxonomy()` with `read_corrections()`. This is what the pipeline calls.
- `update_taxonomy_sheet(df, fields, ruleset_path, tsns_path, kingdom="All", names=None)`: add new unmatched combinations to the Taxonomy sheet, creating the sheet or adding missing columns as needed, and set `validated` on every row. Saves with openpyxl and restores the workbook's dropdown lists. Raises `PermissionError` if the workbook is open in Excel.
- `read_corrections(ruleset_path, fields) -> dict`: `{(field values...): corrected name}` for `YES` rows; `{}` if the sheet or a column is missing.
- `fill_taxonomy(df, fields, corrections, tsns_path, kingdom="All", names=None) -> DataFrame`: a copy with blank `scientificName`/`tsn`/`kingdom`/`taxonRank` filled from the corrections.
- `name_lookup(tsns_path, kingdom="All") -> dict`: `{lower-case name: {scientificName, tsn, kingdom, taxonRank}}` from `tsns.parquet`, homonyms resolved.
- `resolve_homonyms(tsns, keys) -> (kept, ambiguous)`: records of a name that differ only in rank become one record with a blank rank (e.g. Nematoda); a name with several records in one kingdom keeps its single valid record (e.g. Branchiostoma); any other shared name is dropped and returned as ambiguous. Also used by `datacleansing.taxonomic_cleanser`.
- `check_kingdom(kingdom) -> str`: the canonical kingdom name (case-insensitive), or `ValueError`.
- Constants: `TAXONOMY_SHEET`, `CORRECTED`, `VALIDATED`, `YES`, `NEEDS_REVIEW`, `FILL_FIELDS`, `KINGDOMS`, `VALID_USAGES`.

**Programmatic Usage** (as in `utils/dataset_pipeline.py`):

``` python
df = qckit.taxonomic_handling.review_taxonomy(
    df, ['verbatimIdentification', 'verbatimReportedName'],
    f'{project_data_directory}/QCRuleset.xlsx', f'{source_data_directory}/tsns.parquet', 'Animalia')
```

**Inputs/Outputs**: reads `tsns.parquet` (from `utils.ITIS_data`); reads and updates the Taxonomy sheet of `QCRuleset.xlsx`.

**Used by**: the `taxonomy_corrections` QC test. `utils/reproducible_script.py` embeds the corrections and calls `fill_taxonomy`, so the exported script doesn't need the workbook.

------------------------------------------------------------------------

## 3. Data Quality Evaluator

**File**: `dq_evaluator.py`

**Purpose**: Applies the rules on the **ConstantComparisons** and **FieldComparisons** sheets of `QCRuleset.xlsx` to a DataFrame or CSV, adds flag fields, and builds the summary tables reported in the data release report.

- **Rules**, read by column position:
  - ConstantComparisons (a field against a value): TestName, TestField, –, Operator, Criteria, –, FailureCategory, FailureCode, FailureCodeDef.
  - FieldComparisons (two fields in the same row): TestName, FirstField, –, Operator, SecondField, –, Fields (`First Field`, `Second Field` or `Both Fields`: which field gets the flag), –, FailureCategory, FailureCode, FailureCodeDef.
  - A rule that's incomplete, or names a field that isn't in the data, is skipped silently.
- **Operators**: `is null`, `is not null`, `in list`, `not in list`, `matches regex`, `contains`, `not contains`, `starts with`, `ends with`, `length equal to`, `length between`, `between`, `not between`, `equal to` (`=`, `==`), `not equal to` (`!=`, `<>`), `greater than` (`>`), `greater than or equal to` (`>=`), `less than` (`<`), `less than or equal to` (`<=`), `before`, `after`, `not before`, `not after`. A criteria of `today` or `now` means the processing date.
- **Flags**: `{field}_flag` is `A` (accepted), `S` (suspect) or `R` (rejected); the most serious wins (R over S over A). `{field}_flagcode` and `{field}_flagannotation` list the failed rules' codes and definitions. Flag fields are only added for fields with at least one R or S, and the code/annotation fields only if the ruleset defines them. Missing values and values a rule can't evaluate get a blank flag.
- **Time series**: with `timeseries=True`, sampling intervals with no record (`interval`: `A`, `M`, `D`, `H`, `T`/`min`, or `S`) between the first and last `date_time_col` value are counted as not sampled (NS) in the RRU table.

**Classes and functions**:

- `run_dq(data, ruleset_path="QCRuleset.xlsx", source_file="", timeseries=False, date_time_col=None, interval="D", **read_csv_kwargs) -> DQResults`: shorthand for `DQEvaluator(*read_ruleset(ruleset_path)).evaluate(...)`.
- `read_ruleset(ruleset_path="QCRuleset.xlsx") -> (constant_rows, field_rows)`: the rule rows of the two sheets (`[]` for a missing sheet). The workbook is closed afterwards, so Excel can still save it.
- `DQEvaluator(constant_comparisons, field_comparisons)`, with `evaluate(data, source_file="", timeseries=False, date_time_col=None, interval="D", **read_csv_kwargs) -> DQResults`. `data` is a DataFrame or a CSV path (`source_file` then defaults to the file name).
- `DQResults` (dataclass), five tables:
  - `df_flagged`: the data with the flag fields inserted after each flagged field.
  - `df_flags_summary`: Field Tested, Field Value, Flag, Flag Code, Annotation, Count (R and S only).
  - `df_criteria`: SourceFile, Measure, Acceptance Criteria.
  - `df_acceptance_rate`: SourceFile, Measure, Observations, A, C, R, S, AcceptanceRate.
  - `df_rru`: SourceFile, Measure, TotalCases, AC, RS, NS (time series only), M, RRU, where RRU = AC / (AC + RS + NS + M).
- `ConstantRule`, `FieldRule`: the rule dataclasses (internal).

**Command Line Options**:

``` bash
python qckit/dq_evaluator.py data.csv [--ruleset QCRuleset.xlsx] [--output results.xlsx]
```

Prints every table; `--output` also writes them to an Excel workbook (sheets Flagged, FlagsSummary, Criteria, AcceptanceRate, RRU).

**Programmatic Usage**:

``` python
from qckit.dq_evaluator import run_dq

results = run_dq(df, ruleset_path=f'{project_data_directory}/QCRuleset.xlsx', source_file='site_data.csv')
df = results.df_flagged
print(results.df_flags_summary)
```

**Used by**: the `dq_rules` QC test. `utils/reproducible_script.py` embeds the rule rows and calls `DQEvaluator(...).evaluate(...)`, so the exported script doesn't need the workbook.

------------------------------------------------------------------------

## 4. Geography Checker

**File**: `geography_checker.py`

**Purpose**: Checks that each latitude/longitude point falls inside its NPS park boundary, optionally with a buffer, and adds the result to the data quality results.

- **Boundaries**: one per park code, from the IRMA Unit web service (`https://irmaservices.nps.gov/Unit/v2/api/{code}/geography`, WKT, no key needed). Some parks are several units, fetched and merged (`COMPOSITE_PARKS`: DENA, LACL, GAAR, WRST, NOCA).
- **Datums**: points are reprojected to WGS84 from `datum_col` (NAD83, NAD27, ETRS89, GDA94, GDA2020, or any datum name pyproj knows); an unknown datum is treated as WGS84 with a warning. `datum_col=None` treats every point as WGS84.
- **Buffer**: `buffer_m` (meters, 0 or more) widens each boundary before testing. `None` tests against the boundary itself.
- **With `results`** (a `DQResults`): adds `location_flag` (`A` or `R`) and `location_flagcode` (`LOP`, location outside park) after `lon_col` (only if at least one point is outside), and adds a `lat/lon` measure to the criteria, acceptance-rate and RRU tables and the R values to the flags summary. Points with missing coordinates, or whose boundary couldn't be fetched, get a blank flag and count as missing.
- Prints a report and saves a map (PNG) of the parks with points outside, unless `output_map=None` or every point passed.

**Functions**:

- `run_boundary_check(df, park_col="parkCode", lat_col="latitude", lon_col="longitude", site_col="siteCode", datum_col="coordinateSystemHorizontalDatum", output_map="images/boundary_check_map.png", results=None, source_file="", buffer_m=None) -> DataFrame`: returns the points outside their boundary (`df` itself is not changed; the flags go into `results.df_flagged`).
- `processing_description(buffer_m=None) -> str`: the report sentence for the check.
- `main()`: the command line interface.

**Command Line Options**:

``` bash
python qckit/geography_checker.py --input data.csv [--park-col parkCode] [--lat-col latitude] \
    [--lon-col longitude] [--datum-col coordinateSystemHorizontalDatum|none] [--site-col siteCode|none] \
    [--buffer 100] [--output-map boundary_check_map.png|none]
```

`--input` accepts `.csv`, `.xlsx` or `.tsv`. The command line's default map is `boundary_check_map.png` in the current directory.

**Programmatic Usage** (as in `utils/dataset_pipeline.py`, which saves the map to `2_qcready/testresults/`):

``` python
qckit.geography_checker.run_boundary_check(
    df, results=results, source_file='site_data.csv', buffer_m=100,
    output_map=f'{qc_data_directory}/testresults/site_data_boundary_check_map.png')
df = results.df_flagged
```

**Inputs/Outputs**: network access to irmaservices.nps.gov; writes the map PNG. Needs requests, pyproj, shapely and matplotlib.

**Used by**: the `geography` QC test (which requires `dq_rules`). The exported processing script calls it with `output_map=None`.

**Known issues**: pandas warns (FutureWarning) about concatenating empty tables in some runs.

------------------------------------------------------------------------

## 5. Manual Corrections

**File**: `manual_corrections.py`

**Purpose**: Replaces specific cell values and records the correction for the data release report.

**Functions**:

- `update_cell_value(df, field=None, current_value=None, new_value=None, trios=None, description=None) -> DataFrame`: changes `df` **in place** (and returns it) wherever `field` equals `current_value`. Give one `field`/`current_value`/`new_value`, or several as `trios=[(field, current, new), ...]`. Prints the number of rows changed. Raises `KeyError` for an unknown field and `ValueError` for a malformed call. `description` replaces the stock sentence in the report; each different description becomes its own bullet.

**Programmatic Usage** (step 2 of a section 4 chunk):

``` python
qckit.manual_corrections.update_cell_value(
    df, trios=[("siteCode", "CAHA-1", "CAHA-01"), ("habitat", "Sound ", "Sound")],
    description="Mistyped site codes and habitats were corrected")
```

**Known issues**: a missing value can't be matched, because `NaN == NaN` is False; use `df[field] = df[field].fillna(...)` instead.

------------------------------------------------------------------------

## 6. Results Store

**File**: `results_store.py`

**Purpose**: Collects the QC results and processing logs of every dataset in a session, and saves them to `0_project/results_store.json` for the data release report.

**Classes**:

- `ResultsStore()`
  - `add(dataset, results)`: store a dataset's `DQResults`. Its flagged data and flags summary become attributes (`<dataset>_flagged`, `<dataset>_flags_summary`); its criteria, acceptance-rate and RRU rows are appended to the combined `criteria`, `acceptance_rate` and `rru` tables, with duplicate rows dropped so rerunning a chunk doesn't double-count.
  - `add_processing(dataset, steps)`: store a dataset's processing log (`processing_log.finish()`), replacing any earlier one.
  - `save(path)`: write JSON. Tables keep their column lists, so empty tables keep their columns. The write is atomic (temporary file, then replace), and the previous file is kept as `<path>.bak`.
  - `ResultsStore.load(path)` (class method): rebuild a store from a saved file, including files from older versions.

**Programmatic Usage**:

``` python
from qckit.results_store import ResultsStore

results_store = ResultsStore()                 # write_project_metadata() makes this in section 2
results_store.add('site_data', results)        # process_dataset() does this
results_store.save(f'{project_data_directory}/results_store.json')   # section 5
store = ResultsStore.load(f'{project_data_directory}/results_store.json')
```

**Used by**: `utils.general_utilities.write_project_metadata()` (creates it), `utils.dataset_pipeline` (fills it), section 5 of the .qmd (saves it), and `utils/create_drr.py` (reads the JSON).

------------------------------------------------------------------------

## 7. Data Quality Checker

**File**: `data_quality_checker.py`

**Purpose**: A quick text summary of a DataFrame: its shape, missing values per column (count and percent), the number of duplicate rows, a count of columns per data type, and IQR (1.5 × IQR) outlier counts for numeric columns.

**Functions**:

- `data_quality_report(df, filename="data_quality_report.txt")`: prints the report and writes it to `filename`. Returns nothing.

**Programmatic Usage**:

``` python
from qckit.data_quality_checker import data_quality_report

data_quality_report(df, filename='site_data_data_quality_report.txt')
```

**Used by**: `utils.dataset_pipeline.write_dataset()`, which writes `{filename}_data_quality_report.txt` to `2_qcready/dataprofiling/` as a final check.

**Known issues**: the header line prints the list of column names where it should print the number of columns.

------------------------------------------------------------------------

## Requirements

Use the `dpkg` conda environment from `environment.yml` at the repository root (pandas, numpy, openpyxl, requests, pyproj, shapely, matplotlib, fastparquet).