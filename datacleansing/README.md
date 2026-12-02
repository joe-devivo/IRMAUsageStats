# datacleansing

Python code for cleaning and reshaping data: column names, data types, text, taxonomy, and geography. Most of it is run for you by `utils.dataset_pipeline.process_dataset()`, switched on and off by the `cleansing_steps` dictionary in each section 4 chunk of the Data Packager .qmd (see [The cleansing_steps settings](#the-cleansing_steps-settings)). A few functions (`dataframe_tidier`, `data_cleanser.rename_to_camel_case`) are called directly from a chunk's free-form steps, or by the pipeline's read and write steps.

`import datacleansing` loads all seven modules; call them by their full name, e.g. `datacleansing.geography.split_wkt_points(df, ['parkCentroid'])`.

| Script | Purpose |
|---|---|
| [data_cleanser.py](#1-data-cleanser) | lowerCamelCase column names; final conversion of every value to text |
| [dataframe_tidier.py](#2-dataframe-tidier) | Melt repeated columns into one; move columns |
| [datatype_fixer.py](#3-data-type-fixer) | Infer and convert column data types without losing values |
| [geography.py](#4-geography) | UTM to latitude/longitude, split WKT points, fill values from the NPS units list |
| [taxonomic_cleanser.py](#5-taxonomic-cleanser) | Clean taxon names and join them to ITIS (`tsns.parquet`) |
| [text_cleaner.py](#6-text-cleaner) | Text normalization (whitespace, encoding, HTML, names, addresses, codes) |
| [smart_file_merger.py](#7-smart-file-merger) | Stack every csv/Excel/json file in a folder (not used by the pipeline) |

**Shared patterns**:

- **Processing log**: every module except `smart_file_merger` records a plain-language description of each step with `qckit.processing_log.record()`, for the Processing section of the data release report. The description text is a module constant (e.g. `PROCESSING_DESCRIPTION`), which `utils/reproducible_script.py` also uses as a code comment. Outside the pipeline no log is active and recording does nothing, so the functions work on their own.
- **Running a module directly**: there are no command line interfaces. `python datacleansing/<module>.py` runs a small demo (in `dataframe_tidier`, `datatype_fixer`, `geography`, `taxonomic_cleanser` and `text_cleaner`); each module adds the repository root to `sys.path` if `qckit` can't be imported.
- **Copies, not edits**: functions return a new DataFrame and leave the input unchanged.

------------------------------------------------------------------------

## The cleansing_steps settings

Each setting is `False` (skip), `True` (run with the defaults), or a dict of options merged over the defaults; an unknown key or option name raises an error. `clean_text` and `split_wkt_points` take a list of field names instead. The steps run in this order (from `CLEANSING_DEFAULTS` and `process_dataset()` in `utils/dataset_pipeline.py`):

| Order | Key | Defaults | Calls |
|---|---|---|---|
| 1 | `utm_to_decimal_degrees` | `x_col='utmX'`, `y_col='utmY'`, `zone=None` (must be set), `prefix=''`, `datum='NAD83'` | `geography.utm_to_decimal_degrees(df, **opts)` |
| 2 | `fix_types` | `auto_detect=True` | `datatype_fixer.DataTypeFixer(df).fix_types(**opts)` |
| 3 | `split_wkt_points` (list) | `[]` = skip | `geography.split_wkt_points(df, fields)` |
| 4 | `fill_from_units` | `unit_col='parkCode'`, `fields={}`, `units_file='units.parquet'` | `geography.fill_from_units(df, f"{source_dir}/{units_file}", unit_col, fields)` |
| 5 | `taxonomy` | `name_col='verbatimIdentification'`, `tsns_file='tsns.parquet'`, `kingdom='All'` | `taxonomic_cleanser.TaxonomicCleanser(df, tsns_path, kingdom=kingdom).add_taxonomic_info(name_col)` |
| 6 | `clean_text` (list) | `[]` = whitespace cleanup of every text field only; `False` = skip | `text_cleaner.TextCleaner(df).clean_all({'description': fields})` |
| 7 | `profile_report` | `{}` | not datacleansing: a ydata-profiling HTML report in `2_qcready/dataprofiling/` |

UTM conversion runs before `fix_types` so that text coordinates keep their trailing zeros for the precision count. After the steps, the cleansed data is saved to `2_qcready/{stem}.parquet` and rows that became exact duplicates are dropped.

Real settings, from `Data Packager - 2026_IRMAExportWHMMO.qmd` and `Data Packager - CAHACALOBenthicInvertebrates.qmd`:

``` python
cleansing_steps = {
    'utm_to_decimal_degrees': {'x_col': 'utmX', 'y_col': 'utmY', 'zone': '18N'},
    'fix_types':        True,
    'split_wkt_points': ['parkCentroid'],
    'fill_from_units':  {'unit_col': 'verbatimLocality',
                         'fields': {'locality': 'unitFullName', 'stateCode': 'stateCode',
                                    'parkCentroid': 'parkCentroid', 'countyCode': 'countyCode'}},
    'taxonomy':         {'name_col': 'verbatimIdentification', 'kingdom': 'Animalia'},
    'clean_text':       [],
    'profile_report':   False,
}
```

`documents/Workflow_Overview.md` (steps 2, 3 and 5) describes each setting for users.

------------------------------------------------------------------------

## 1. Data Cleanser

**File**: `data_cleanser.py`

**Purpose**: Renames columns to lowerCamelCase, and converts every value to text just before the analysis-ready CSV is written.

**Functions**:

- `to_lower_camel_case(name) -> str`: one column name in lowerCamelCase. A trailing unit suffix from `UNITS` (e.g. `_m`, `_km2`, `_mgL`, `_pct`) is kept, longest match first, so `Depth_m` becomes `depth_m`. The rest is split on spaces, `_`, `-` and camelCase boundaries, so `Site Name` becomes `siteName`. A trailing `ID` stays upper case (`SiteID` becomes `siteID`).
- `rename_to_camel_case(df) -> DataFrame`: applies `to_lower_camel_case` to every column. It doesn't log; the pipeline records the step as `camel_case`.
- `convert_all_to_string(df) -> DataFrame`: casts every column to the pandas `string` type and writes every missing value, and the text `nan`, `NaN`, `<NA>`, `NaT`, `None`, `null` and `NoneType`, as `NA`.

**Programmatic Usage**:

``` python
from datacleansing.data_cleanser import rename_to_camel_case, convert_all_to_string

df = rename_to_camel_case(df)       # "Site Name" -> "siteName", "Depth_m" -> "depth_m"
df = convert_all_to_string(df)      # every value as text, missing values as "NA"
```

**Used by**: `utils.dataset_pipeline.read_and_standardize()` (`rename_to_camel_case`, when `standardize_steps['camel_case']` is True) and `write_dataset()` (`convert_all_to_string`, always).

------------------------------------------------------------------------

## 2. DataFrame Tidier

**File**: `dataframe_tidier.py`

**Purpose**: Reshaping helpers for a chunk's free-form steps: collapse repeated columns into one, and move columns.

**Functions**:

- `melt_repeated_columns(df, value_cols, value_name, id_cols=None) -> DataFrame`: collapses columns holding repeated instances of the same kind of value (e.g. `Pest1`, `Pest2`, `Pest3`) into one `value_name` column, with one row per non-blank value. Values are stripped of spaces, and blank or missing ones are dropped. Rows stay in their original order, then in the order of `value_cols`. `id_cols=None` carries every other column through. Raises `ValueError` if a column is missing. Logs the record counts before and after.
- `move_columns(df, columns, before=None, after=None) -> DataFrame`: moves one or more columns, in the order given, to just before or just after an anchor column, or to the end if neither is given. Raises `ValueError` if both `before` and `after` are given, a column is missing, or the anchor is one of the moved columns. Doesn't log; describe the move in `post_processing_steps` if the report should mention it.

**Programmatic Usage** (step 5 of `Data Packager - 2026_IRMAExportWHMMO.qmd`):

``` python
df = df.drop(columns=['nameUsage', 'tsnAccepted'])
df = datacleansing.dataframe_tidier.move_columns(df, ['scientificName'], after='verbatimIdentification')
df = datacleansing.dataframe_tidier.move_columns(df, ['tsn'], after='scientificName')

# step 2: one row per pest instead of Pest1..Pest3
df = datacleansing.dataframe_tidier.melt_repeated_columns(
    df, value_cols=['Pest1', 'Pest2', 'Pest3'], value_name='pest', id_cols=['siteCode', 'date'])
```

**Used by**: steps 2 and 5 of the section 4 chunks (commented examples in `templates/data_processing_section.qmd`).

------------------------------------------------------------------------

## 3. Data Type Fixer

**File**: `datatype_fixer.py`

**Purpose**: Infers each column's data type and converts it, only when no value would be lost.

- **Inference** (`infer_types`): looks at up to 500 values (`INFERENCE_SAMPLE_SIZE`) spread across the whole column, not just the first rows.
  - `boolean`: more than 90% are true/false, yes/no, y/n, 1/0, t/f or on/off (`BOOL_MAPPINGS`).
  - `percentage`, `integer`, or `numeric`: more than 80% match a number pattern (currency symbols and thousands separators allowed).
  - `datetime`: more than 70% of the first 20 values parse with one of 14 `DATE_FORMATS`.
  - otherwise `string` (or `unknown` for an empty column).
  - Each guess is then checked against every value: if any non-blank value wouldn't convert, or a number has a significant leading zero (`"0123"`, e.g. zip codes and IDs), the column falls back (`integer` to `numeric`, then to `string`).
- **Conversion** (`fix_types`): a column is converted only if every non-blank value converts (blank and whitespace-only values count as missing). Results: `numeric` → float, `integer` → nullable `Int64`, `percentage` → a decimal (divided by 100), `boolean` → nullable `boolean`, `datetime` → `datetime64` (`format='mixed'`).
- Works on a copy of the DataFrame.

**Classes**:

- `DataTypeFixer(df)`
  - `infer_types() -> DataFrame`: one row per column with `column`, `current_dtype`, `inferred_dtype`, `sample_values`, `null_count`.
  - `fix_types(type_mapping=None, auto_detect=True, coerce_errors=True) -> DataFrame`: converts each column to its `type_mapping` type (`numeric`, `integer`, `percentage`, `boolean`, `datetime` or `string`), or to its inferred type when `auto_detect` is True. A column that can't be converted losslessly is left as is when `coerce_errors=True`; with `False` it raises `ValueError`.
  - `get_report() -> DataFrame`: per column, `column`, `original_dtype`, `new_dtype`, `converted`, `success_count`, `failed_count`, `sample_failures`.
- `ConversionResult`: the dataclass behind each report row.

**Programmatic Usage**:

``` python
from datacleansing.datatype_fixer import DataTypeFixer

fixer = DataTypeFixer(df)
print(fixer.infer_types())
df = fixer.fix_types(type_mapping={'siteCode': 'string'})   # the rest auto-detected
print(fixer.get_report())
```

**Used by**: the `fix_types` cleansing step. CSV sources are read as text (`dtype=str`) so this step decides every type.

**Known issues**: a numeric column holding only 0 and 1 is typed as boolean.

------------------------------------------------------------------------

## 4. Geography

**File**: `geography.py`

**Purpose**: Coordinate conversions, and filling in values from the NPS units list.

**Functions**:

- `read_units(units_path, **kwargs) -> DataFrame`: reads `units.parquet`, renaming the legacy `parkCode`/`parkFullName` columns to `unitCode`/`unitFullName` (`LEGACY_UNITS_COLUMNS`).
- `split_wkt_points(df, fields) -> DataFrame`: for each WKT point field, adds float `{field}Longitude` and `{field}Latitude` columns right after it (the WKT field is kept). Z values are ignored; missing, blank and `POINT EMPTY` values become missing. Values that aren't points, or aren't valid WKT, become missing with a warning. Fields not in the data are skipped with a warning. Raises `ValueError` if an output column already exists.
- `utm_to_decimal_degrees(df, x_col, y_col, zone, prefix="", datum="NAD83") -> DataFrame`: converts UTM easting/northing to latitude/longitude.
  - New columns are `latitude`/`longitude`, or `{prefix}Latitude`/`{prefix}Longitude`, placed after the UTM columns.
  - `zone` and `datum` are each a field name or one value for every record. Zones: `18`, `'18N'`, `'Zone 18S'` (N/S is the hemisphere; MGRS band letters are rejected). Datums: NAD83, NAD27 or WGS84 (`UTM_DATUM_ELLIPSOIDS`). Latitude/longitude stay on the same datum; there's no datum shift.
  - Each value is rounded to the larger of the easting's and northing's decimal places plus 5 (whole meters give 5 decimal places), counted as written, so run it before `fix_types`.
  - Missing inputs stay missing. Values that can't be converted (bad numbers, zones or datums, or outside easting 100,000–900,000 / northing 0–10,000,000) are left missing with a warning giving the reason and examples.
  - Raises `ValueError` if `x_col` or `y_col` is missing or an output column already exists.
- `fill_from_units(df, units_path, unit_col, fields) -> DataFrame`: fills missing or blank values from `units.parquet`. `unit_col` is matched to `unitCode` (trimmed, case-insensitive); `fields` maps each field in `df` to a units column from `UNITS_FIELDS` (`unitFullName`, `stateCode`, `stateName`, `countyName`, `countyCode`, `parkCentroid`).
  - A value is filled only when the unit has exactly one distinct value for it (ANTI spans two counties, so its county isn't filled). Existing values are never changed.
  - A field filled from `parkCentroid` that also has `{field}Longitude`/`{field}Latitude` columns gets those filled too.
  - Raises `ValueError` for an unknown `unit_col` or units field, or if `units.parquet` lacks a column (rerun section 3 to rebuild it). Fields missing from `df` get a warning.

**Programmatic Usage**:

``` python
from datacleansing import geography

df = geography.utm_to_decimal_degrees(df, 'utmX', 'utmY', zone='18N')          # NAD83 by default
df = geography.split_wkt_points(df, ['parkCentroid'])
df = geography.fill_from_units(df, f'{source_data_directory}/units.parquet', 'parkCode',
                               {'parkName': 'unitFullName', 'state': 'stateCode'})
```

**Inputs/Outputs**: `units.parquet` in `data/{prefix}/1_source/`, written in section 3 by `utils.IRMA.units_table()` from the public IRMA Unit web services. Needs pyproj and shapely.

**Used by**: the `utm_to_decimal_degrees`, `split_wkt_points` and `fill_from_units` cleansing steps. `read_units` is also used by `utils/additional_project_metadata.py` and `utils/update_metadata_workbook.py`.

------------------------------------------------------------------------

## 5. Taxonomic Cleanser

**File**: `taxonomic_cleanser.py`

**Purpose**: Cleans a verbatim taxon name field and joins it to the ITIS lookup (`tsns.parquet`), adding `tsn`, `kingdom`, `taxonRank`, `nameUsage`, `tsnAccepted` and `scientificName`.

- The verbatim field is left unchanged. Cleaning rules run, in order, on a scratch copy used as the join key `testName`. The default rules are `strip_parentheticals`, `strip_spp` (removes `sp.`/`spp.`) and `strip_whitespace`; add your own with `add_rule()`.
- The lookup is limited to one kingdom (`Animalia`, `Plantae`, or `All`, case-insensitive), then names used for more than one taxon are resolved by `qckit.taxonomic_handling.resolve_homonyms`:
  - records of a name that differ only in rank become one record with a blank rank (e.g. Nematoda);
  - a name with several records in one kingdom keeps its single valid record (e.g. Branchiostoma);
  - any other shared name is ambiguous and left unmatched.
- Unmatched and ambiguous names are listed in a warning (up to 20 each). Review them with the `taxonomy_corrections` QC test (see `qckit/README.md`).

**Classes**:

- `TaxonomicCleanser(df, tsns_path, rules=None, kingdom="All")`
  - `lookup` (property): the cleaned, kingdom-filtered lookup table, read on first use.
  - `add_rule(rule) -> self`: add a `str -> str` cleaning rule (chainable).
  - `clean_value(value) -> str`, `preview(field_name, n=20) -> DataFrame`: see what the rules do without changing anything.
  - `add_taxonomic_info(field_name, column_rename=None) -> DataFrame`: join the lookup columns onto the data. Raises `KeyError` if the field is missing.
  - `get_report() -> DataFrame`: match rate per field (`MatchReport`: `total_rows`, `matched_rows`, `unmatched_values`, `ambiguous_values`, `match_rate`).
  - Static rules: `strip_whitespace`, `strip_parentheticals`, `strip_spp`.

**Programmatic Usage**:

``` python
from datacleansing.taxonomic_cleanser import TaxonomicCleanser

tc = TaxonomicCleanser(df, tsns_path=f'{source_data_directory}/tsns.parquet', kingdom='Animalia')
print(tc.preview('verbatimIdentification'))
df = tc.add_taxonomic_info('verbatimIdentification')
print(tc.get_report())
```

**Inputs/Outputs**: `tsns.parquet` in `data/{prefix}/1_source/`, written by `utils.ITIS_data.refresh_itis_data()` from the ITIS database download.

**Used by**: the `taxonomy` cleansing step. Its `kingdom` also applies to the `taxonomy_corrections` QC test.

------------------------------------------------------------------------

## 6. Text Cleaner

**File**: `text_cleaner.py`

**Purpose**: Normalizes text columns with preset or custom cleaning pipelines.

**Classes**:

- `TextCleaner(df)`: works on a copy of `df`.
  - Single-value operations (static, safe on missing values): `strip_whitespace` (line breaks become `' | '`, runs of spaces collapse, blank becomes missing), `lowercase`, `uppercase`, `titlecase`, `remove_html` (unescapes entities and removes tags), `remove_special_chars(text, keep_chars='')`, `remove_digits`, `remove_urls`, `remove_emails`, `normalize_unicode` (to ASCII), `remove_accents`, `fix_encoding` (common mojibake such as `â€™`, plus NUL and BOM characters); and the instance method `expand_abbreviations(text, abbrev_dict)`.
  - Preset pipelines, each taking a column name and returning a Series:
    - `clean_names(col)`: whitespace, accents, special characters, title case.
    - `clean_addresses(col, standardize_abbrev=True)`: whitespace, lower case, expand street abbreviations (`ADDRESS_ABBREV`, e.g. st → street), title case.
    - `clean_descriptions(col)`: encoding, HTML, URLs, whitespace.
    - `clean_codes(col)`: upper case with no spaces.
  - `clean_custom(col, operations, custom_abbrev=None) -> Series`: any of the operations above, by name, in order.
  - `clean_all(column_types) -> DataFrame`: `column_types` is `{column: type}` or `{type: [columns]}`, where type is `name`, `address`, `description` or `code` (anything else raises `ValueError`). Every other text column gets a baseline `strip_whitespace` pass. Warns if no listed column is in the data.
  - `get_report() -> DataFrame`: per column, the operations applied, rows modified, and before/after samples (`CleaningResult`).

**Programmatic Usage**:

``` python
from datacleansing.text_cleaner import TextCleaner

cleaner = TextCleaner(df)
df = cleaner.clean_all({'description': ['comments', 'notes'], 'code': ['siteCode']})
print(cleaner.get_report())
```

**Used by**: the `clean_text` cleansing step, as `clean_all({'description': fields})`.

**Known issues**: `clean_custom` silently ignores an unknown operation name, and `'expand_abbreviations'` without `custom_abbrev` does nothing, but both are still listed as applied in the report.

------------------------------------------------------------------------

## 7. Smart File Merger

**File**: `smart_file_merger.py`

**Purpose**: Stacks every csv, Excel and json file in a folder into one table. Not used by the Data Packager pipeline.

**Functions**:

- `smart_file_merger(folder_path, output_filename="merged_data.csv", pattern="*", files=None) -> DataFrame | None`
  - Reads `.csv`, `.xlsx`/`.xls` and `.json` files chosen by an fnmatch `pattern`, or by an explicit `files` list (which overrides `pattern`).
  - Adds a `source_file` column, stacks the files (columns aligned by name), and **writes the result to `folder_path/output_filename`**. Its own earlier output file is skipped.
  - Returns the merged DataFrame, or `None` if no file could be read.
  - Unsupported, missing and unreadable files are reported with `print()` and skipped. Doesn't use the processing log.

**Programmatic Usage**:

``` python
from datacleansing.smart_file_merger import smart_file_merger

merged = smart_file_merger('data/MyProject/1_source/raw', pattern='survey_*.csv')
```

**Known issues**: a file that fails to read is only reported in the printed output, so check it.

------------------------------------------------------------------------

## Requirements

Use the `dpkg` conda environment from `environment.yml` at the repository root (pandas, numpy, pyproj, shapely, fastparquet, openpyxl). Reading `.xls` files needs `xlrd`, which isn't in the environment.
