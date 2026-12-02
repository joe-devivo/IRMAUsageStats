# utils

Python code behind the Data Packager .qmd: project setup and metadata, data retrieval helpers, the per-table processing pipeline, the reproducible processing script, the EML metadata workbook, DataStore references, and the data release report. It also holds a few standalone tools that the pipeline doesn't use.

The cleansing and QC code the pipeline runs lives in two sibling packages, each with its own README: [`datacleansing/README.md`](../datacleansing/README.md) and [`qckit/README.md`](../qckit/README.md). `documents/Workflow_Overview.md` describes the workflow for users.

| Script | Purpose |
|---|---|
| **Data Packager workflow** | |
| [general_utilities.py](#1-general-utilities) | Project directories and metadata, processing sections, database connections |
| [project_metadata_manager.py](#2-project-metadata-manager) | Add, update and remove rows of `project_metadata.csv` |
| [IRMA.py](#3-irma) | NPS IRMA Unit web services (park units, counties, centroids, boundaries) |
| [ITIS_data.py](#4-itis-data) | Download ITIS and build the `tsns.parquet` name lookup |
| [dataset_pipeline.py](#5-dataset-pipeline) | Read, cleanse, QC and write one data table (section 4) |
| [reproducible_script.py](#6-reproducible-script) | Export and verify the self-contained processing script (section 5.1) |
| [additional_project_metadata.py](#7-additional-project-metadata) | Content units, date range and file names for the EML (section 6.1) |
| [update_metadata_workbook.py](#8-update-metadata-workbook) | Build the EML metadata workbook (section 6.3) |
| [datastore.py](#9-datastore) | Create draft NPS DataStore references (section 6.4) |
| [create_drr.py](#10-create-drr) | Build the data release report from the EML |
| **Standalone tools** | |
| [dummy_data_generator.py](#11-dummy-data-generator) | Make a synthetic copy of a dataset that is safe to share |
| [data_profiler.py](#12-data-profiler) | Column-by-column profile and quality issues |
| [dataset_profiler.py](#13-dataset-profiler) | Quick printed profile with a correlation heatmap |
| [data_type_validator.py](#14-data-type-validator) | Check columns against a type schema |
| [duplicate_detector.py](#15-duplicate-detector) | Find exact, fuzzy and partial duplicate records |
| [Supporting files](#supporting-files) | `layout.html`, `NPS_SR.css`, `Renviron settings instructions.qmd`, `__init__.py` |

------------------------------------------------------------------------

# Data Packager workflow

These modules are called from the Data Packager .qmd (in section order) as `utils.<module>.<function>`, after `import utils` in the setup chunk.

## 1. General Utilities

**File**: `general_utilities.py`

**Purpose**: Sets up a project (directories, `project_metadata.csv`, the QC ruleset, the results store), adds the per-table processing sections to the .qmd, and connects to SQL Server databases.

**Functions**:

- `write_project_metadata(project_title, data_package_title, data_package_file_prefix, project_reference_code, producing_units, cui_code, int_rights, language, data_type, data_package_start_date='', data_package_end_date='', script_reference_code='', taxonomy_tables=None, taxonomy_field='', geography_table='', geography_fields=None, abstract='') -> dict` (section 2)
  - Creates `data/{prefix}/0_project`, `1_source`, `2_qcready` (with `dataprofiling`), `3_analysisready`, `4_emlworking` and `5_datapackagefiles`.
  - Copies `templates/QCRuleset.xlsx` to `0_project/QCRuleset.xlsx` if it isn't there yet (never overwrites your edits).
  - Writes the project information, and the taxonomic and geographic coverage settings, to `project_metadata.csv`; a blank coverage setting removes its row.
  - Returns a dict of the directory paths (`project_data_directory`, `source_data_directory`, `qc_data_directory`, `final_data_directory`, `eml_working_directory`, `dpkg_data_directory`, `data_profiling_directory`), `project_metadata_path`, `ruleset_path`, the `project_metadata` DataFrame, and a new `results_store` (`qckit.results_store.ResultsStore`). The .qmd unpacks it with `globals().update(project)`.
- `add_data_processing_sections(qmd_path, data_files, section_prefix="4", template_path=DEFAULT_SECTION_TEMPLATE, source_data_directory=None) -> list`: adds a section (from `templates/data_processing_section.qmd`) for each file in `data_files` that doesn't have one yet, between the `<!-- BEGIN DATA PROCESSING SECTIONS -->` and `<!-- END DATA PROCESSING SECTIONS -->` markers. Sections are matched on the file stem, so a section that reads `Sites.parquet` covers a `data_files` entry of `Sites.csv` (the analysis-ready table is always `<stem>.csv`). When `source_data_directory` is given and a `.parquet` or `.csv` with the entry's stem is already there, the new section reads that file. Existing sections are never changed. Save the .qmd first and reload it afterwards. Returns the file names added.
- `rename_parquet_csv(directory, dry_run=True)`: renames `*.parquet.csv` files to `*.csv` (prints what it would do when `dry_run`).
- `delete_project_directories(prefix, include_project=False)`: deletes `data/{prefix}/1_source` to `5_datapackagefiles`, and `0_project` too if `include_project`.
- `get_engine(prefix)`, `get_engine_UTF_fix(prefix)`: SQLAlchemy engines for SQL Server through pyodbc, configured from environment variables `{prefix}_DRIVER`, `_SERVER`, `_NAME`, `_TRUSTED_CONNECTION`, `_ENCODING` and `_PORT` (the `UTF_fix` version also needs `_SQLCHAR_ENCODING` and `_SQLWCHAR_ENCODING`). `get_db_config`, `get_db_config_UTF_fix` and `build_connection_string` are the pieces they use. See `Renviron settings instructions.qmd`.
- `move_column(df, col_name, new_index) -> DataFrame`: moves one column to a position (unused; see `datacleansing.dataframe_tidier.move_columns`).
- Constants: `SECTIONS_BEGIN`, `SECTIONS_END`, `DEFAULT_SECTION_TEMPLATE`, `RULESET_TEMPLATE`.

**Programmatic Usage**:

``` python
project = utils.general_utilities.write_project_metadata(
    project_title, data_package_title, data_package_file_prefix, project_reference_code, producing_units,
    cui_code, int_rights, language, data_type, data_package_start_date, data_package_end_date,
    script_reference_code, taxonomy_tables, taxonomy_field, geography_table, geography_fields, abstract)
globals().update(project)
utils.general_utilities.add_data_processing_sections(qmd_file, data_files, section_prefix="4")

engine_irma_pups = utils.general_utilities.get_engine("IRMA_PUPS")
df = pd.read_sql("SELECT * FROM dbo.Observations", engine_irma_pups)
```

------------------------------------------------------------------------

## 2. Project Metadata Manager

**File**: `project_metadata_manager.py`

**Purpose**: Maintains `project_metadata.csv`, the field/value/description table that carries project information between sections (and to the R metadata chunks and the data release report).

**Functions**:

- `update_project_metadata(field, value, description, directory) -> DataFrame`: adds or updates the row for `field` in `{directory}/project_metadata.csv` (creating the file if needed). A blank value never overwrites an existing one. Returns the updated table.
- `remove_project_metadata_field(field, directory) -> DataFrame`: removes the row for `field`.

**Programmatic Usage**:

``` python
project_metadata = utils.project_metadata_manager.update_project_metadata(
    field="UNITS_Access_Date", value=date.today().strftime('%Y-%m-%d'),
    description="Date data were accessed from the NPS IRMA Unit web services", directory=project_data_directory)
```

**Used by**: the .qmd, `general_utilities`, `ITIS_data` and `dataset_pipeline` (which records `dataProcessingDate`).

------------------------------------------------------------------------

## 3. IRMA

**File**: `IRMA.py`

**Purpose**: Wrappers for the public NPS IRMA Unit web services (`https://irmaservices.nps.gov/Unit/v2/api/`). No key is needed. Certificates are checked against the operating system's certificate store (truststore), because irmaservices.nps.gov doesn't send its intermediate certificate and requests' own check fails.

**Functions**:

- `units_table(timeout=60) -> DataFrame`: one row per unit and county, with `unitCode`, `unitFullName`, state and county fields and a WKT `parkCentroid`. This is what section 3 saves as `1_source/units.parquet`, used by `datacleansing.geography`, `additional_project_metadata` and `update_metadata_workbook`.
- `unit_list(timeout=60)`, `unit_counties(timeout=60)`, `unit_points(timeout=60)`: the three tables `units_table` merges.
- `unit_geography(park, detail='feature', dataformat='wkt', timeout=15)`: one park's boundary geometry, or None.
- `unit_profile(park, timeout=15)`: one park's unit record as a dict, or None.

**Programmatic Usage**:

``` python
units = utils.IRMA.units_table()
units.to_parquet(f'{source_data_directory}/units.parquet', index=False)
```

------------------------------------------------------------------------

## 4. ITIS Data

**File**: `ITIS_data.py`

**Purpose**: Downloads the ITIS (Integrated Taxonomic Information System) database and builds `tsns.parquet`, the name lookup used by `datacleansing.taxonomic_cleanser` and `qckit.taxonomic_handling`.

**Functions**:

- `refresh_itis_data(refresh, source_data_directory, project_data_directory) -> str`: with `refresh=True`, downloads `https://www.itis.gov/downloads/itisSqlite.zip` and extracts it to `~/ITIS/ITIS.sqlite` (it's also downloaded when missing). Builds `{source_data_directory}/tsns.parquet` (names with their TSN, kingdom, rank, usage and accepted TSN) and records the database file's last-modified date as `ITISAccessDate` in `project_metadata.csv`.

**Command Line Options**:

``` bash
python -m utils.ITIS_data --source-data-directory data/{prefix}/1_source \
    --project-data-directory data/{prefix}/0_project [--refresh]
```

Run it from the repository root with `-m`; `python utils/ITIS_data.py` fails because the script imports the `utils` package.

**Programmatic Usage**:

``` python
utils.ITIS_data.refresh_itis_data(refresh=True, source_data_directory=source_data_directory,
                                  project_data_directory=project_data_directory)
```

------------------------------------------------------------------------

## 5. Dataset Pipeline

**File**: `dataset_pipeline.py`

**Purpose**: The setting-driven processing of one data table, called from each section 4 chunk: read and standardize, run the cleansing steps and QC tests, and write the analysis-ready CSV.

**Functions**:

- `read_and_standardize(filename, source_dir, drop_duplicates=True, camel_case=True, df=None, merge_steps=None) -> DataFrame`: reads `{source_dir}/{filename}` (parquet or csv; csv values are read as text, and blanks and common missing-value markers become missing), unless a merged `df` is passed in. Optionally drops exact duplicate rows and renames columns to lowerCamelCase. Starts the file's processing log; `merge_steps` describes any merge for the report.
- `process_dataset(df, filename, cleansing_steps, qc_tests, project, results_store, additional_steps=None) -> (df, DQResults)`: runs the cleansing steps in a fixed order, saves the cleansed data to `2_qcready/{stem}.parquet`, drops rows that became duplicates, runs the QC tests, and adds the QC results to `results_store`. `additional_steps` describes the chunk's own step 2 code for the report. An unknown setting or option raises an error.
- `write_dataset(df, filename, project, results_store, post_processing_steps=None) -> DataFrame`: converts every value to text (`NA` for missing), writes a summary data quality report to `2_qcready/dataprofiling/`, writes `3_analysisready/{stem}.csv`, saves the processing log to `results_store`, and records `dataProcessingDate`. `post_processing_steps` describes the chunk's step 5 code.
- Helpers: `ruleset_path`, `chunk_ruleset_path`, `taxonomy_corrections_options`, `taxonomy_kingdom`, `tsns_file`.
- Constants: `CLEANSING_DEFAULTS`, `LIST_CLEANSING_STEPS`, `QC_DEFAULTS`, `LIST_QC_TESTS`.

**Settings**: each is `False` (skip), `True` (defaults) or a dict of options; list settings take field names.

| Setting | Runs | Documented in |
|---|---|---|
| `utm_to_decimal_degrees`, `fix_types`, `split_wkt_points` (list), `fill_from_units`, `taxonomy`, `clean_text` (list) | `datacleansing` functions, in this order | [datacleansing README](../datacleansing/README.md#the-cleansing_steps-settings) |
| `profile_report` | a ydata-profiling HTML report in `2_qcready/dataprofiling/` | |
| `taxonomy_corrections` (list), `dq_rules`, `geography` | `qckit` functions, in this order | [qckit README](../qckit/README.md#the-qc_tests-settings) |

**Programmatic Usage** (the shape of a section 4 chunk, from `templates/data_processing_section.qmd`):

``` python
df = utils.dataset_pipeline.read_and_standardize(filename, source_data_directory, df=None, merge_steps=[],
                                                 drop_duplicates=True, camel_case=True)
cleansing_steps = {'utm_to_decimal_degrees': False, 'fix_types': True, 'split_wkt_points': [],
                   'fill_from_units': False, 'taxonomy': False, 'clean_text': [], 'profile_report': False}
qc_tests = {'taxonomy_corrections': [], 'dq_rules': True, 'geography': False}
df, results = utils.dataset_pipeline.process_dataset(df, filename, cleansing_steps, qc_tests, project,
                                                     results_store, additional_steps=[])
df = utils.dataset_pipeline.write_dataset(df, filename, project, results_store, post_processing_steps=[])
```

**Inputs/Outputs**: reads the source file, `units.parquet`, `tsns.parquet` and `0_project/QCRuleset.xlsx`; writes `2_qcready/{stem}.parquet`, the profiling and data quality reports, the boundary check map (`2_qcready/testresults/`), and `3_analysisready/{stem}.csv`.

**Used by**: the section 4 chunks, and `reproducible_script` (which writes the same steps out in the same order; keep the two in step).

------------------------------------------------------------------------

## 6. Reproducible Script

**File**: `reproducible_script.py`

**Purpose**: Exports one self-contained Python script that reproduces the analysis-ready files, for publishing with the data package, and checks that it does.

- The script has `retrieve_data()` (the section 3 code) and one `process_<file>()` function per section 4 chunk, with the chunk's own code (steps 0, 2 and 5) and only the cleansing steps and QC tests switched on in it.
- It includes a copy of every `datacleansing`, `qckit` and `utils` function and class those steps use, and the QC rules and taxonomy corrections embedded as Python data, so it runs without this repository or the project's `QCRuleset.xlsx`.
- Data profiling, the summary data quality reports, the processing log, the results store and metadata updates are left out; they don't change the analysis-ready files.
- The generated script takes `--data-dir` and `--skip-retrieval`.

**Functions**:

- `export(qmd_path, project, verify=True) -> Path`: writes `5_datapackagefiles/{prefix}_data_processing.py`. With `verify=True`, the script is run in a temporary directory on a copy of the source files and its output must match `3_analysisready` byte for byte.

**Programmatic Usage** (section 5.1; save the .qmd and run section 4 first):

``` python
utils.reproducible_script.export(qmd_file, project)
```

------------------------------------------------------------------------

## 7. Additional Project Metadata

**File**: `additional_project_metadata.py`

**Purpose**: Derives the EML coverage values from the analysis-ready files and records them in `project_metadata.csv` (section 6.1).

**Functions**:

- `build_project_metadata(park_unit_fields, start_date_fields, end_date_fields, data_directory, source_directory=None, project_directory=None, data_files=None, check_geography=True) -> DataFrame`
  - `contentUnits`: the park codes in `park_unit_fields` across the csv and parquet files in `data_directory` that are in `units.parquet` with a `parkCentroid`, sorted and comma-separated. With `check_geography`, units the IRMA Unit service has no geography for are dropped (units that can't be checked are kept, with a warning).
  - `startDate` / `endDate`: the earliest date in `start_date_fields` and the latest in `end_date_fields`. A blank field list leaves the existing value alone.
  - `file_names`, `data_names`, `data_descriptions`: pipe-delimited, from `data_files`.
  - `source_directory` holds `units.parquet` and `project_directory` holds `project_metadata.csv` (both default to `data_directory`).
- `remove_content_unit(park_code, project_directory) -> DataFrame`: removes one code from `contentUnits`.

**Programmatic Usage**:

``` python
utils.additional_project_metadata.build_project_metadata(
    park_unit_fields, start_date_fields, end_date_fields,
    data_directory=final_data_directory, source_directory=source_data_directory,
    project_directory=project_data_directory, data_files=data_files)
```

------------------------------------------------------------------------

## 8. Update Metadata Workbook

**File**: `update_metadata_workbook.py`

**Purpose**: Builds the Excel metadata workbook from the EMLassemblyline txt templates (section 6.3), with park and state names filled in as definitions.

**Functions**:

- `create_metadata_workbook(project, data_files=None, park_unit_fields=None, state_code_fields=None, template_path=DEFAULT_TEMPLATE) -> Path`: copies `templates/MetadataTemplate.xlsx`, writes the txt templates from `4_emlworking/` into it (attributes, categorical variables, methods, abstract, additional info, keywords, personnel, custom units), fills in `data_files` names and descriptions, and park names (from `units.parquet`) and state names as definitions for the given fields. Saves `0_project/{prefix}_blank.xlsx` and copies it to `{prefix}_filled.xlsx`, the copy you fill in; an existing `_filled.xlsx` is first renamed with a timestamp. Raises `FileNotFoundError` if section 6.2 hasn't written the templates. `09_excel_to_txt.R` reads the filled workbook back, so keep the layout.
- `update_categorical_definitions(attribute_name, workbook_path, source_data_directory="data/1_source", code_column="unitCode", definition_column="unitFullName") -> int`: fills the definitions of one attribute's codes in an existing workbook from `units.parquet`. Returns the number of rows updated.
- `update_state_definitions(attribute_name, workbook_path) -> int`: the same, with state names from `STATE_CODE_NAMES`.

**Programmatic Usage**:

``` python
utils.update_metadata_workbook.create_metadata_workbook(
    project, data_files=data_files, park_unit_fields=park_unit_fields, state_code_fields=state_code_fields)
```

------------------------------------------------------------------------

## 9. DataStore

**File**: `datastore.py`

**Purpose**: Creates draft references in NPS DataStore (the `CreateDraft` service) and records each reference code in `project_metadata.csv` (section 6.4).

- Reference types: `Datapackage`, `Script`, `PublishedReport` (the data release report) and `Project`, recorded as `data_package_reference_code`, `script_reference_code`, `drr_reference_code` and `project_reference_code`.
- A type that already has a code in `project_metadata.csv` is skipped, so rerunning creates nothing new.
- Signs in with Windows Integrated Authentication (`requests_negotiate_sspi`), so it needs an NPS-network Windows machine.
- **Defaults to the development server** (`irmadevservices`); pass `dev=False` (or `--prod`) for production.

**Functions**:

- `generate_draft_reference(reference_type, title, project_metadata_location, dev=True) -> dict | None`: creates the draft and records its code. Returns the service's response, or None if a reference of that type already existed.
- Helpers: `create_draft_reference`, `get_session`, `get_metadata_path`, `read_metadata_rows`, `get_metadata_field_name`, `reference_type_already_exists`, `write_reference_code`.

**Command Line Options**:

``` bash
python utils/datastore.py {PublishedReport,Project,Datapackage,Script} "Title" data/{prefix}/0_project [--prod]
```

**Programmatic Usage**:

``` python
utils.datastore.generate_draft_reference(reference_type='Datapackage', title=data_package_title,
                                         project_metadata_location=project_data_directory, dev=False)
```

------------------------------------------------------------------------

## 10. Create DRR

**File**: `create_drr.py`

**Purpose**: Builds the data release report (HTML, plus a Word copy) from the data package's EML metadata, `project_metadata.csv`, and the saved QC results.

- Fills `layout.html` from the EML: title, DOIs, abstract, keywords, contacts, data tables and their attributes, methods, temporal, taxonomic and geographic coverage (with a map of the park boundaries and points, fetched from the IRMA Unit service and drawn with MapLibre), licensing, CUI and additional information.
- Adds the data quality criteria, acceptance rate and RRU tables from `results_store.json`, and a Processing section built from each dataset's processing log.
- Styles come from `NPS_SR.css`, embedded in the HTML or linked.
- The Word copy is made with pandoc (found on PATH or in the Quarto install).
- Writes `{output_directory}/{filename_prefix}_data_release_report.html` (and `.docx`), and opens it.

**Functions**:

- `run(eml_file, *, layout_file=None, css_file=None, qc_data_directory=None, metadata_directory=None, embed_styles=None, create_word=None, output_directory=None, filename_prefix=None) -> Path`: options left as None use the `CONFIG` defaults (`embed_styles=True`, `create_word=True`). `qc_data_directory` holds `results_store.json`; `metadata_directory` holds `project_metadata.csv`.
- `main()`: the command line interface. The other functions are building blocks for the report.

**Command Line Options**:

``` bash
python utils/create_drr.py metadata.xml [--layout-file utils/layout.html] [--css-file utils/NPS_SR.css] \
    [--qc-data-directory DIR] [--metadata-directory DIR] [--output-directory DIR] [--filename-prefix PREFIX] \
    [--embed-styles | --no-embed-styles] [--word | --no-word]
```

**Programmatic Usage** (section 6.6):

``` python
utils.create_drr.run(
    xml_main,
    qc_data_directory=project_data_directory,   # holds results_store.json
    metadata_directory=project_data_directory,  # holds project_metadata.csv
    output_directory=dpkg_data_directory,
    filename_prefix=data_package_file_prefix,
)
```

------------------------------------------------------------------------

# Standalone tools

These aren't used by the Data Packager pipeline.

## 11. Dummy Data Generator

**File**: `dummy_data_generator.py`

**Purpose**: Creates a dummy (synthetic) copy of a dataset that looks and behaves like the source, for sharing, demos, or tests, without releasing sensitive data.

- Keeps every field and its data type, and each field's missing values in the same records, so per-field and per-dataset missing amounts are identical.
- **Numbers**: new values drawn from the field's own distribution, then adjusted so the min, max, and median match exactly and the mean and standard deviation match to within the source's rounding.
- **Categories**: every category kept, with values resampled by their source frequencies.
- **Dates**: jittered. When one date field is on or before another in at least 95% of records (`DATE_ORDER_THRESHOLD`), the later field is built from the earlier one plus gaps drawn from the source. This keeps the ordering, its exceptions, and how often the dates are equal.
- **Taxonomy**: names replaced with taxa of the same rank from the built-in `TAXA_POOL` (85 US plants and animals with a full kingdom-to-subspecies hierarchy, 20 of them ESA-endangered). Genus, family, and other rank fields stay consistent within each record, plants stay plants and animals stay animals, and one or more endangered species not in the source are always added. Common names in a scientific-name field get the replacement's common name. Pass a `tsns.parquet` for more accurate ranks and kingdoms. The endangered listings change, so check [ECOS](https://ecos.fws.gov) before relying on a status.
- **Locations**: latitude/longitude, UTM x/y, and WKT points moved to a random point within 1 km, keeping their precision. Every record with the same source point gets the same new point.
- **Long text**: neutral filler text of about the same length (within 10%).
- **Contact details**: replaced from the built-in `EMAIL_POOL`, `PHONE_POOL`, and `ADDRESS_POOL` lookup tables, which hold only fake values. Examples are `testemail@test.com`, `555-867-5309` and other numbers in the 555-01xx range reserved for fiction, and `111 Sunnyside Drive, Sunnydale, CA 12345`. Phone numbers keep the source's format, and split address fields (street, city, state, zip) stay consistent within a record.
- **URLs, IP addresses, folder paths, usernames, and people's names**: replaced with documentation-reserved or test values: `https://www.example.com/page/N`, `192.0.2.N` / `2001:db8::N`, `C:\TestFolder\SubFolder\fileN.ext` (keeping the path style and file extension), `testuserN` / `TESTDOMAIN\testuserN`, and `Test Person N`.
- **Embedded values**: URLs, emails, phone numbers, paths, IP addresses, and `DOMAIN\user` names inside text that is otherwise kept (categories, identifiers) are found and replaced too.
- **Identifiers** (site codes, sample IDs): letters and digits replaced, punctuation kept (`CAHA-01` becomes something like `QZXB-73`). No real value is reused.
- **Reproducible**: the same `--seed` gives the same output. With the same seed, an identifier, contact, or point gets the same replacement in every file, so related dummy files still join.

Each field's role is detected from its name and values. Override a role with `--role FIELD=ROLE` (or `roles={...}`). The roles are `numeric`, `integer_id`, `identifier`, `categorical`, `datetime`, `long_text`, `latitude`, `longitude`, `utm_x`, `utm_y`, `wkt_point`, `taxon:<Rank>` (e.g. `taxon:Genus`), `taxon_name`, `common_name`, `taxon_id`, `email`, `phone`, `address`, `city`, `state`, `postal_code`, `url`, `ip_address`, `file_path`, `username`, `person_name`, and `keep` (copy as is).

A comparison file (`<output>_comparison.csv`) lists each field's role, data types, missing and distinct counts, and summary statistics before and after. It also lists the dataset's missing totals, the date orderings kept, and the endangered taxa added. Review it, and the dummy file, before sharing.

**Functions**:

- `make_dummy_dataset(df, roles=None, tsns_path=None, seed=None) -> (dummy_df, comparison_df)`
- `detect_roles(df, roles=None) -> dict`: the role of every field.
- `read_dataset(path)`, `write_dataset(df, path)`, `infer_types(df)`, `main(argv=None)`.

**Command Line Options**:

``` bash
python utils/dummy_data_generator.py --input data.csv [--output data_dummy.csv] [--seed 42] \
    [--tsns data/{prefix}/1_source/tsns.parquet] [--role siteCode=identifier --role notes=long_text]
```

Inputs can be `.csv`, `.parquet`, `.xlsx` or `.xls`. Csv and Excel values are typed from their contents by the script's own `infer_types()`, as true/false, integer, decimal, date/time, or text. 0/1 fields stay integers, and numbers with a leading zero (zip codes, IDs) stay text. The output is written in the input's format, to `<input>_dummy.<ext>` by default.

**Standalone**: the script doesn't import anything else from this repository, so it can be copied and shared on its own. It needs Python 3.9+, pandas, and numpy, plus pyarrow or fastparquet for parquet and openpyxl for Excel. `utils/__init__.py` doesn't load it; importing it as `utils.dummy_data_generator` (below) works in this repository but loads the rest of `utils` and its dependencies too.

**Programmatic Usage**:

``` python
from utils.dummy_data_generator import make_dummy_dataset, read_dataset

df = read_dataset("data/MyProject/1_source/site_data.csv")
dummy, comparison = make_dummy_dataset(df, seed=42, roles={"notes": "long_text"})
dummy.to_csv("site_data_dummy.csv", index=False)
```

------------------------------------------------------------------------

## 12. Data Profiler

**File**: `data_profiler.py`

**Purpose**: Profiles a DataFrame column by column and lists likely data quality issues.

- **Overview**: rows, columns, missing cells, memory, duplicate rows (count and percent), and counts of numeric, categorical, datetime and boolean columns.
- **Every profiled column**: non-missing and missing counts, unique count and percent, and memory.
- **Numeric columns**: min, max, mean, median, standard deviation, 25th and 75th percentiles, skewness, kurtosis, zeros, and negatives.
- **Text and category columns**: the most common value with its count and percent, the top 5 values, and whether the column is high-cardinality. Datetime and boolean columns are only counted in the overview.
- **Issues**: high missing rate, zero variance, high cardinality (unique share above `high_cardinality_threshold`), and text columns that look numeric.

**Classes**:

- `DataProfiler(df, high_cardinality_threshold=0.5)`
  - `generate_full_profile() -> dict`: keys `overview` (dict), `numeric_profiles`, `categorical_profiles` and `data_quality_issues` (DataFrames; issues is an empty DataFrame when there are none).
  - `print_summary()`: prints the profile (it calls `generate_full_profile()` itself).
  - `generate_overview()`, `profile_numeric_column(col)`, `profile_categorical_column(col)`, `detect_issues()`: the parts.
- `ColumnProfile`, `NumericProfile`, `CategoricalProfile`: the dataclasses behind each row.

**Programmatic Usage**:

``` python
import pandas as pd
from utils.data_profiler import DataProfiler

df = pd.read_csv('data.csv')
report = DataProfiler(df).generate_full_profile()
report['numeric_profiles'].to_csv('numeric_profile.csv', index=False)
report['data_quality_issues'].to_csv('issues.csv', index=False)
```

`python utils/data_profiler.py` profiles a generated sample.

**Known issues**: each `generate_full_profile()` call (including the one inside `print_summary()`) adds to the same lists, so use a new `DataProfiler` for each profile, or the tables repeat rows. An empty DataFrame raises a division-by-zero error.

------------------------------------------------------------------------

## 13. Dataset Profiler

**File**: `dataset_profiler.py`

**Purpose**: A quick printed profile: shape, memory, column types, a numeric summary, unique counts of text columns (with the top 5 values for those with 20 or fewer), missing values, and memory-saving suggestions.

**Functions**:

- `quick_profile(df, save_plots=True)`: prints the profile. With more than two numeric columns and `save_plots`, it saves a correlation heatmap to `correlation_matrix_<YYYYmmdd_HHMM>.png` in the current directory and shows it. Returns nothing.

**Programmatic Usage**:

``` python
import pandas as pd
from utils.dataset_profiler import quick_profile

quick_profile(pd.read_csv('data.csv'), save_plots=False)
```

------------------------------------------------------------------------

## 14. Data Type Validator

**File**: `data_type_validator.py`

**Purpose**: Checks each column of a file against a schema of expected types, ranges, patterns and allowed values.

- Reads `.csv`, `.xlsx`, `.xls` or `.json`.
- Schema columns missing from the data are reported as critical; data columns not in the schema as warnings.
- Null values in a column with `"nullable": false` are reported (the first 5 rows only).

**Schema**: one entry per column.

| Key | Applies to | Meaning |
|---|---|---|
| `type` | all | `integer`, `float`, `string`, `boolean`, `date`, `email`, `url`, `phone` or `categorical`. Any other type (including `datetime`) is not checked. |
| `nullable` | all | default `true` |
| `range` | `integer`, `float` | `[min, max]` |
| `pattern` | `string` | regular expression, matched from the start of the value |
| `format` | `date` | `strptime` format, default `%Y-%m-%d` |
| `values` | `categorical` | allowed values; without it, every value is flagged |

``` json
{
  "user_id": {"type": "integer", "nullable": false, "range": [1, 1000000]},
  "email": {"type": "email", "nullable": false},
  "registration_date": {"type": "date", "format": "%Y-%m-%d"},
  "status": {"type": "categorical", "values": ["active", "inactive"]}
}
```

**Classes**:

- `DataTypeValidator(filepath, schema_config)`
  - `validate() -> dict`: keys `total_rows`, `total_columns`, `columns_validated`, `total_violations`, `violations_by_severity`, `violations_by_column`, `violations_by_type`, `validation_passed`. Use a new validator for each run; calling it again adds to the same violations.
  - `print_report()`, `export_violations(output_path='validation_violations.json')`.

**Command Line Options**:

``` bash
python utils/data_type_validator.py data.csv [schema.json]
```

Without `schema.json` it checks a built-in sample schema (`user_id`, `email`, `age`, `registration_date`, `status`, `website`). It always writes `validation_violations.json` to the current directory.

**Programmatic Usage**:

``` python
from utils.data_type_validator import DataTypeValidator

validator = DataTypeValidator('data.csv', schema)
summary = validator.validate()
if not summary['validation_passed']:
    print(f"Found {summary['total_violations']} violations")
    validator.export_violations('violations.json')
```

**Known issues**: integers are checked with `int(value)`, so `3.7` passes as an integer and `"3.0"` fails.

------------------------------------------------------------------------

## 15. Duplicate Detector

**File**: `duplicate_detector.py`

**Purpose**: Finds exact, fuzzy and partial duplicate records in a file.

- **Exact**: rows identical in `key_columns` (or every column).
- **Fuzzy**: pairs of rows whose text columns are, on average, at least `fuzzy_threshold` similar (`difflib.SequenceMatcher` ratio). Every row is compared with every other, so it's slow on large files.
- **Partial**: rows identical in a given subset of columns.
- Recommendations give an action and a fixed confidence level (high, medium or low) for each kind of duplicate group.

**Classes**:

- `DuplicateDetector(filepath, key_columns=None, fuzzy_threshold=0.85)`: reads `.csv`, `.xlsx`, `.xls` or `.json`.
  - `find_exact_duplicates()`, `find_fuzzy_duplicates(columns=None)`, `find_partial_duplicates(key_subset)`: each returns a list of duplicate groups.
  - `analyze_all(include_fuzzy=True, fuzzy_columns=None, partial_key_columns=None) -> dict`: runs them all (clearing earlier results) and returns summary statistics. `partial_key_columns` is a list of column lists.
  - `get_deduplication_recommendations() -> list`
  - `print_report()`: needs `analyze_all()` first.
  - `export_duplicates(output_path='duplicates_report.json')`
  - `export_deduplicated(output_path=None, strategy='keep_first')`: writes a CSV with exact duplicates removed (`keep_first` or `keep_last`; `manual` only prints a message). The default name is `<stem>_deduplicated<original extension>` in the current directory, written as CSV whatever the extension.

**Command Line Options**:

``` bash
python utils/duplicate_detector.py data.csv [--fuzzy] [--columns=name,email]
```

Write `--columns=a,b` with the `=`; `--columns a,b` is ignored. Always writes `duplicates_report.json` to the current directory.

**Programmatic Usage**:

``` python
from utils.duplicate_detector import DuplicateDetector

detector = DuplicateDetector('data.csv', key_columns=['name', 'email'])
stats = detector.analyze_all(include_fuzzy=True, fuzzy_columns=['name'], partial_key_columns=[['email']])
detector.print_report()
detector.export_deduplicated('clean_data.csv', strategy='keep_first')
```

------------------------------------------------------------------------

# Supporting files

- **`layout.html`**: the HTML template for the data release report, with `{{PLACEHOLDER}}` fields filled by `create_drr.py`.
- **`NPS_SR.css`**: the report's stylesheet.
- **`Renviron settings instructions.qmd`**: how to set the database environment variables (`{PREFIX}_DRIVER`, `_SERVER`, `_NAME`, ...) in `.Renviron` for `general_utilities.get_engine()`. Linked from `documents/Environment_Setup.md`.
- **`__init__.py`**: `import utils` loads every workflow module and the four older standalone tools (not `dummy_data_generator`). It therefore needs the whole environment, including `datacleansing`, `qckit`, pyodbc, sqlalchemy, requests, truststore, openpyxl, fastparquet, matplotlib and seaborn.

------------------------------------------------------------------------

## Requirements

Use the `dpkg` conda environment from `environment.yml` at the repository root (see `documents/Environment_Setup.md`).
