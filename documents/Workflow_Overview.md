# Data Packager Template: Overview and Workflow

This guide explains what the Data Packager Template does, how the repository is organized, and how data move through the workflow, from source data to a published data package. If you haven't set up your computer yet, start with the [Environment Setup Guide](Environment_Setup.md).

------------------------------------------------------------------------

## What the template does

The template turns one or more source data tables into a data package that's ready for DataStore:

- **Analysis-ready data files** (CSV): cleaned, standardized, and flagged for data quality.
- **EML metadata** (XML) describing the data package.
- **A data release report** (HTML and Word), generated from the metadata and the data quality evaluation results.
- **A reproducible processing script** (Python), a single file that recreates the analysis-ready data files from the source data.

All of the work happens in one Quarto document, `Data Packager - Template.qmd`, which you run section by section in RStudio or Positron. Most of the processing is driven by switches (`True`/`False`) and short settings, so you edit settings rather than write code. You can add your own code where a dataset needs it.

------------------------------------------------------------------------

## Repository layout

| Folder or file | What it holds |
|------------------------------------|------------------------------------|
| `Data Packager - Template.qmd` | The workflow. You run and edit this file. |
| `data/` | One folder per data package, holding all of its data (see below). |
| `datacleansing/` | Python code for cleaning and reshaping data (data types, text, taxonomy, geography, column names). |
| `qckit/` | Python code for quality control: rule-based flagging, park boundary checks, manual corrections, and the processing log. |
| `utils/` | Python helpers: the processing pipeline, project metadata, data retrieval, DataStore, the data release report, and the reproducible script export. |
| `source_code/` | R scripts that build the EML metadata (attributes, categorical variables, taxonomy, geography). |
| `templates/` | Templates: the per-dataset processing section added to section 4 (`data_processing_section.qmd`), the metadata workbook built in section 6.3 (`MetadataTemplate.xlsx`), and the starting data quality rules copied into each project (`QCRuleset.xlsx`, see [Data quality rules and flags](#data-quality-rules-and-flags)). |
| `documents/` | Guides, including this one. |

### Project data folders

When you run section 2, the template creates a folder for your data package, `data/{DataPackageFilePrefix}/`, with numbered subfolders that follow the data from start to finish:

| Folder | Contents |
|------------------------------------|------------------------------------|
| `0_project/` | `project_metadata.csv` (project information, access dates, DataStore reference codes), `QCRuleset.xlsx` (this project's data quality rules and taxonomic name corrections), `results_store.json` (data quality results used in the report), and the metadata workbook: `{prefix}_blank.xlsx` as generated, `{prefix}_filled.xlsx` to fill in, and any timestamped backups of earlier filled copies. |
| `1_source/` | Source data as retrieved, plus reference data such as the ITIS taxonomy lookup (`tsns.parquet`) and NPS units (`units.parquet`). |
| `2_qcready/` | Cleaned data before quality control, plus data profiling reports (`dataprofiling/`) and boundary check maps (`testresults/`). |
| `3_analysisready/` | The final, flagged CSV files. |
| `4_emlworking/` | Working files for building the EML metadata. |
| `5_datapackagefiles/` | Everything to upload: data files, metadata XML, data release report, and the reproducible processing script. |

------------------------------------------------------------------------

## The workflow, section by section

The `.qmd` is organized into numbered sections. Run them in order the first time; after that you'll mostly go back and forth between sections 4 and 5 as you clean the data.

``` mermaid
flowchart TD
    A["1. Environment setup"] --> B["2. Project information"]
    B --> C["3. Data retrieval"]
    C --> D["4.x Data processing<br/>(one section per data file)"]
    D -->|"review flags, fix data,<br/>rerun"| D
    D --> E["5. File management<br/>5.1 Export reproducible script"]
    E --> F["6. EML metadata<br/>and DataStore references"]
    F --> G["7. Stash files"]
    G --> H["8. Data release report"]
```

### 1. Environment setup

Loads the Python and R packages the workflow uses. You shouldn't need to change this section unless your data need an extra package.

### 2. Project information

This is where you describe the project. Edit the values at the top of chunk 2-1:

- Project and data package titles, and the **data package file prefix** (used to name the data folder and output files).
- Producing units, CUI code, intellectual rights, language, and whether the data are ongoing or complete.
- Optional start and end dates (leave blank to pull them from the data later).
- `data_files`: one entry per data table to process, with a file name, display name, and description. The names and descriptions are filled into the metadata workbook for you.
- `qmd_file`: the name of the `.qmd` itself. Update it if you rename the file.
- `abstract` (optional): the data package abstract. It's set last so it can use the settings above it, for example `f'''... from {data_package_start_date} through {data_package_end_date}.'''`. When it's set, section 6.4 uses it in place of the abstract sheet in the metadata workbook; leave it as `''` to use the workbook's abstract. Only section 2 values are available here: dates that 6.1 works out from the data later aren't.
- The fields used to build the metadata in section 6 (use `[]` or `''` when the data package has none):

| Setting | Used for |
|------------------------------------|------------------------------------|
| `park_unit_fields` | Fields with park unit codes. They set the content units, and the workbook gets park names as their definitions. |
| `state_code_fields` | Fields with two-letter state codes. The workbook gets state names as their definitions. |
| `start_date_fields`, `end_date_fields` | Fields whose earliest and latest dates set the period of record, when the start and end dates above are left blank. |
| `taxonomy_tables`, `taxonomy_field` | Data files with scientific names, and the field holding them, for taxonomic coverage. |
| `geography_table`, `geography_fields` | A data file with point coordinates, and its latitude, longitude, and site fields, for geographic coverage. |

Running the chunk creates the data folders, copies `templates/QCRuleset.xlsx` to `0_project/QCRuleset.xlsx` (only if the project doesn't have one yet, so your edits to it are kept), writes `project_metadata.csv`, and **adds a processing section to section 4 for each new entry in `data_files`**. Save the `.qmd` before running the chunk, and reload it afterwards to see the new sections. Existing sections are never changed.

### 3. Data retrieval

Gets the source data and saves it to `1_source/`. The template includes examples that query NPS IRMA databases (Units and PUPS) and download the ITIS taxonomy database. Replace these with whatever retrieval your project needs.

Database queries from IRMA need NPS network access, read permission on the databases, and connection settings in your `.Renviron` file. These chunks are set to `eval: false`, so they only run when you run them yourself. You don't need to rerun them every time you render. Retrieval chunks also record the date each source was accessed in `project_metadata.csv`.

### 4. Data processing

Each data file gets its own section (4.1, 4.2, ...), built from the same template. See [The processing pipeline](#the-processing-pipeline) below for what each one does.

### 5. File management and the reproducible script

Section 5 tidies up the analysis-ready files, copies them to `4_emlworking/` for metadata generation, and saves the data quality results to `results_store.json`.

Section 5.1 exports the [reproducible processing script](#the-reproducible-processing-script).

### 6. EML metadata

Builds the EML metadata. All of its settings are in section 2, so you don't need to edit these chunks. Once the analysis-ready data are final, run 6.1 to 6.3 **once** to build the metadata workbook. Then fill in the workbook and run 6.4 onward as many times as you need while you finish it.

1.  **6.1**: works out additional metadata from the data:
    - **Content units**: park unit codes from `park_unit_fields` that are in the NPS Units list. Units that the IRMA Units service has no geography for are dropped automatically, with a message naming them, because the final metadata step can't include them. If the service can't be reached, all units are kept and a warning is printed.
    - Start and end dates, and file names and descriptions.
2.  **6.2**: creates the EML text templates in `4_emlworking/`: core metadata, table attributes, and categorical variables. If `taxonomy_tables` or `geography_table` are set in section 2, it also creates taxonomic or geographic coverage. A table pops up for each data file so you can check the attribute classes.
3.  **6.3**: builds the metadata workbook from those templates and `templates/MetadataTemplate.xlsx`, and saves two copies in `0_project/` (see [The metadata workbook](#the-metadata-workbook)). Fill in `{DataPackageFilePrefix}_filled.xlsx`.
4.  **6.4**: creates draft EML from `_filled.xlsx`. Rerun it after each change to the workbook. The abstract is the `abstract` set in section 2, if there is one; otherwise it comes from the workbook's abstract sheet.
5.  **6.5**: creates draft DataStore references for the data package, the data release report, the processing script, and the project, and records their reference codes.
6.  **6.6**: adds the DOI, project link, data release report link, CUI code, rights, content and producing units, and language to the draft from 6.4, then validates the EML and writes the XML file. Run it in the same session as 6.4.

The R chunks share their setup through `source_code/00_metadata_settings.R`, which reads everything from `project_metadata.csv`.

#### The metadata workbook {#the-metadata-workbook}

Section 6.3 saves the workbook it builds twice, in `data/{DataPackageFilePrefix}/0_project/`:

| File | Purpose |
|------------------------------------|------------------------------------|
| `{prefix}_blank.xlsx` | A record of the workbook exactly as generated. Don't edit it. |
| `{prefix}_filled.xlsx` | The copy you fill in. Section 6.4 reads this file. |

Some of the workbook is already filled in for you: - the data names and descriptions (from `data_files`) - park names as the definitions of park unit codes (`park_unit_fields`) - state names as the definitions of state codes (`state_code_fields`)

A field listed in section 2 that isn't in the workbook is skipped with a message, not an error. Codes with no match (for example, a unit code that isn't in the NPS Units list) are listed as a warning for you to define by hand.

To start over, copy `_blank.xlsx` over `_filled.xlsx`. Because `_blank` already includes the filled-in definitions, you don't need to rerun anything.

Rerunning 6.3 rewrites both files. Your existing `_filled.xlsx` is first renamed with a timestamp, for example `{prefix}_filled_2026-10-07_1530.xlsx`, so nothing you entered is lost; copy anything you need from the backup into the new `_filled.xlsx`. Close the workbook in Excel before rerunning, or the backup will fail.

### 7. Stash files

Moves the metadata XML and copies the data files into `5_datapackagefiles/`, ready to upload.

### 8. Data release report

Generates the data release report (HTML, plus a Word version) from the EML metadata, `project_metadata.csv`, and `results_store.json`. The report includes the data quality criteria, acceptance rates, and response rates, and a **Processing** section that is written automatically from the steps each dataset went through (see [Describing processing for the report](#describing-processing-for-the-report)).

------------------------------------------------------------------------

## The processing pipeline {#the-processing-pipeline}

Every section 4 chunk follows the same six steps. You control them through a few settings at the top of each step, and you can add your own code in steps 0, 2, and 5.

``` mermaid
flowchart LR
    S0["0. Merge<br/>(optional)"] --> S1["1. Read and<br/>standardize"]
    S1 --> S2["2. Dataset-specific<br/>reshaping"]
    S2 --> S3["3. Cleansing"]
    S3 --> Q[("2_qcready")]
    S3 --> S4["4. QC tests<br/>(flagging)"]
    S4 --> S5["5. Post-processing<br/>(optional)"]
    S5 --> A[("3_analysisready")]
```

Settings in steps 1, 3, and 4 take one of three values:

- `False`: skip the step.
- `True`: run the step with its default options.
- `{...}`: run the step with these options (anything you leave out uses the default).

### Step 0: Merge (optional)

This is for combining the source file with other data assets before any processing, such as adding park names from `units.parquet`. Leave `df = None` to process the source file as is. Otherwise, build `df` from the source file and the other assets using the files' original column names. Describe each merge in `merge_steps` so it appears in the data release report.

### Step 1: Read and standardize

This step reads the source file from `1_source/` (parquet or CSV) and then optionally:

| Setting | What it does |
|------------------------------------|------------------------------------|
| `drop_duplicates` | Removes exact duplicate rows. |
| `camel_case` | Renames columns to lowerCamelCase (`Site Name` becomes `siteName`). Trailing unit suffixes are kept (`elevation_m`). |

CSV files are read as text so that step 3 decides the data types. This avoids losing leading zeros or turning whole numbers into decimals.

If you turn `camel_case` off, use the original column names everywhere later on: in step 2 code, cleansing options, and the ruleset.

### Step 2: Dataset-specific reshaping

This step is free-form code for anything particular to the dataset, for example:

- Reshaping wide columns into rows (`datacleansing.dataframe_tidier.melt_repeated_columns`).
- Renaming fields to match the ruleset or metadata.
- Removing records.
- Correcting individual values with `qckit.manual_corrections.update_cell_value`, which records what it changed for the report.

List anything the report should mention in `additional_steps`, one plain-language sentence per step.

### Step 3: Cleansing

| Setting | What it does |
|------------------------------------|------------------------------------|
| `utm_to_decimal_degrees` | Converts UTM coordinates to decimal-degree latitude and longitude. Runs first, before `fix_types`. Set `x_col` and `y_col` to the easting and northing fields (default `utmX`, `utmY`) and `zone` to either a field holding each record's zone or one zone for every record, such as `'18N'` or `18`. N or S gives the hemisphere (`'18S'` is the southern hemisphere); no letter means north. Other letters, such as MGRS latitude bands (`'18T'`), aren't accepted. `datum` is a field or one datum, `'NAD83'` (default), `'NAD27'`, or `'WGS84'`. Latitude and longitude stay on that datum (no datum shift), so the `geography` test's `datum_col` still applies. The new fields are named `latitude` and `longitude`, or `{prefix}Latitude` and `{prefix}Longitude` with `prefix` (e.g. `'site'` gives `siteLatitude`, `siteLongitude`), and are placed in that order right after the later of the UTM fields, which are kept. Each value is rounded to match its source precision: 1 m is about 0.00001°, so whole meters give 5 decimal places, 0.1 m gives 6, and so on (trailing zeros aren't written to the CSV). Records missing an easting, northing, or zone stay missing; records that aren't numbers, have an unreadable zone or datum, or fall outside the valid UTM range are left missing with a warning. For example, `{'x_col': 'utmX', 'y_col': 'utmY', 'zone': '18N'}`. |
| `fix_types` | Infers each field's data type and converts it to numeric, integer, date/time, or true/false. A field is only converted if every value converts without loss; otherwise it stays text. |
| `split_wkt_points` | A list of fields holding point locations as Well-Known Text (WKT), such as `['parkCentroid']` with values like `POINT (-105.61 40.38)`. Each is split into decimal-degree `{field}Longitude` and `{field}Latitude` fields (camelCase, e.g. `parkCentroidLongitude`), placed in that order immediately after the source field, which is kept. Missing values stay missing; values that can't be read as a point are left missing with a warning. The new fields can be used as the `geography` test's `lon_col` and `lat_col`. Use `[]` to skip. |
| `fill_from_units` | Fills in missing values from the NPS units list (`1_source/units.parquet`, retrieved in section 3), matched on the park unit code. Set `unit_col` to the field holding the unit codes (default `parkCode`; matched to `unitCode`, ignoring case) and `fields` to `{data field: units field}` pairs, for example `{'unit_col': 'parkCode', 'fields': {'parkName': 'unitFullName', 'state': 'stateCode'}}`. The units fields available are `unitFullName`, `stateCode`, `stateName`, `countyName`, `countyCode`, and `parkCentroid`. Only missing values are filled; existing values are never changed. The units list has one record per park and county, so a park can have several values for a field. Each field is decided separately, and a value is filled only when the park has exactly one: ANTI is in two counties, so its name, state, and centroid are filled but its county is not. When a field filled from `parkCentroid` is also in `split_wkt_points`, its `{field}Longitude` and `{field}Latitude` fields are filled with the centroid's coordinates too. Fields not in the data are skipped with a warning. |
| `taxonomy` | Standardizes scientific names (for example, removing parenthetical text and "spp.") and matches them to ITIS, adding columns for TSN, kingdom, rank, name usage, accepted TSN, and scientific name. Options: `name_col` (default `verbatimIdentification`), `tsns_file`, and `kingdom`: `'Animalia'`, `'Plantae'`, or `'All'` (the default). With `'Animalia'` or `'Plantae'`, names are only matched to ITIS records in that kingdom, which also resolves names used in more than one kingdom: `Nelsonia` is both a plant and an animal genus, so it's left unmatched with `'All'` but matched to the animal genus with `'Animalia'`. A name with more than one ITIS record in the same kingdom is matched to its valid record (name usage `valid` or `accepted`) when exactly one of the records is valid. For example, `Branchiostoma` is both a valid and an invalid animal genus, so it's matched to the valid one. A name whose ITIS records differ only in rank is matched with the rank left blank. For example, `Nematoda` is listed as both a phylum and a division, with the same TSN. Otherwise the name is left unmatched. The `taxonomy_corrections` QC test uses the same kingdom and the same rules. |
| `clean_text` | A list of free-text note fields to clean more thoroughly (repairing encoding errors, removing HTML and web addresses). Every text field always gets a basic cleanup (extra spaces, line breaks, blank values). Use `[]` for the basic cleanup only, or `False` to skip text cleaning. |
| `profile_report` | Creates an HTML data profiling report in `2_qcready/dataprofiling/` to help you review the data. |

The cleaned data are saved to `2_qcready/` before quality control. Rows that became exact duplicates during cleaning are removed.

### Step 4: QC tests

| Setting | What it does |
|------------------------------------|------------------------------------|
| `taxonomy_corrections` | A list of fields holding taxonomic information, most reliable first, such as `['verbatimIdentification', 'verbatimReportedName']`. Corrections are matched to ITIS names in the `taxonomy` step's `kingdom`. Runs first, before `dq_rules`, so the rules see the corrected taxonomy. Names the `taxonomy` cleansing step couldn't match are listed on the Taxonomy sheet of `0_project/QCRuleset.xlsx` for you to correct; corrected names that match ITIS fill in the missing `scientificName`, `tsn`, `kingdom`, and `taxonRank`. See [Reviewing taxonomic names](#reviewing-taxonomic-names). Use `[]` to skip. |
| `dq_rules` | Checks the data against the project's `0_project/QCRuleset.xlsx` and adds flag fields (see below). To use a different workbook, set `'ruleset_path'`. For time series, use `{'timeseries': True, 'date_time_col': 'date', 'interval': 'D'}` to also count sampling intervals with no data (`interval` can be `A`, `M`, `D`, `H`, `T` (minutes), or `S`). |
| `geography` | Checks that each point falls within its park's boundary (fetched from the NPS Unit Service), converting coordinates to WGS84 where needed, and saves a map of any points outside. Requires `dq_rules`. Options set the park, latitude, longitude, site, and datum columns, and an optional `buffer_m` (meters): when set, each park boundary is widened outward by that distance (keeping the park itself), so points within `buffer_m` meters of the park pass. The map shows the buffer as a dashed outline, and the data release report and reproducible script note the buffer distance. Default `None` (no buffer). |

The chunk prints a summary of flagged values. **Use it to decide what to fix**, either with corrections in step 2 or at the source, then rerun the chunk. Repeat until the data are as clean as they can be.

### Step 5: Post-processing (optional)

This step is free-form code that runs after QC, for changes to the final file that shouldn't affect cleansing or QC, for example:

- Deleting fields that were only needed for QC or that shouldn't be published (`df = df.drop(columns=['parkCentroid'])`).
- Moving fields, such as placing related fields together (`df = datacleansing.dataframe_tidier.move_columns(df, ['siteName'], after='siteCode')`; use `before=` to place them before a field, or leave both out to move them to the end).

List anything the report should mention in `post_processing_steps`, one plain-language sentence per step. Leave the step empty to skip it.

Deleting a field here doesn't remove it from the QC results already recorded (the flag summary, acceptance rates, and RRU), so delete flag fields together with the field they belong to.

The chunk ends with `write_dataset()`, which converts the final data to text (missing values written as `NA`) and saves them to `3_analysisready/{file}.csv`. Keep that call even when step 5 is empty.

------------------------------------------------------------------------

## Data quality rules and flags {#data-quality-rules-and-flags}

Each project's data quality rules are in `0_project/QCRuleset.xlsx`, copied from `templates/QCRuleset.xlsx` the first time section 2 runs. Edit the project's copy to fit its data; rerunning section 2 never overwrites it. To change the starting rules for new projects, edit `templates/QCRuleset.xlsx`. The workbook has two kinds of rules (its Taxonomy sheet is for [reviewing taxonomic names](#reviewing-taxonomic-names)):

- **ConstantComparisons** test a field against a fixed value, for example `pH between 0,14` or `elevation_m less than 4000`. The criteria `today` and `now` mean the date the data are processed.
- **FieldComparisons** compare two fields in the same row, for example `startDate before endDate`. You choose which field gets the flag.

Each rule is either **Rejected** or **Suspect** and can have a short failure code and a definition. One ruleset can cover many datasets: rules whose fields aren't in a dataset are skipped automatically. The workbook's **Instructions** sheet lists the available operators.

### How flags appear in the data

For each field with at least one failed value, three fields are added next to it:

| Field | Contents |
|------------------------------------|------------------------------------|
| `{field}_flag` | `A` (accepted), `S` (suspect), or `R` (rejected). Missing values, and values a rule couldn't evaluate, are left blank. |
| `{field}_flagcode` | The failure codes of the rules that failed, comma-separated. Only added if the ruleset defines codes for that field. |
| `{field}_flagannotation` | The failure code definitions, comma-separated. Only added if the ruleset defines them. |

If a value fails several rules, the most serious flag wins (R over S over A). Fields where every value passes get no flag fields at all. The boundary check adds `location_flag` and `location_flagcode` (`LOP`, location outside park) in the same way.

The flag summaries, the criteria applied, acceptance rates, and response rates (RRU) are saved to `results_store.json` and reported in the data release report.

### Reviewing taxonomic names {#reviewing-taxonomic-names}

The `taxonomy` step leaves `scientificName`, `tsn`, `kingdom`, and `taxonRank` empty for names it can't match to ITIS: misspellings (`Bubu virginianus`), outdated names (`Vulpes fulva`), common names, or records where the main name field is blank but another field holds a usable name. The `taxonomy_corrections` QC test lets you correct these in the ruleset workbook's **Taxonomy** sheet:

1.  In the chunk's `qc_tests`, list the fields that hold taxonomic information, most reliable first, for example `'taxonomy_corrections': ['verbatimIdentification', 'verbatimReportedName']`. It runs at the start of QC, before `dq_rules`. Set the kingdom on the `taxonomy` cleansing step, for example `'taxonomy': {'name_col': 'verbatimIdentification', 'kingdom': 'Animalia'}`; both steps then match only ITIS names in that kingdom, so a name used in more than one kingdom (such as `Nelsonia`) is matched in the first pass and never needs review.
2.  Run the chunk. Each unique combination of those fields among records with no `scientificName` is added to the Taxonomy sheet of `0_project/QCRuleset.xlsx` (the sheet is created if needed), with blank `correctedIdentification` and `validated` columns. Combinations already on the sheet are never added again, and your entries are never overwritten.
3.  For each row, type the correct scientific name in `correctedIdentification`. It must match an ITIS name (`testName` in `tsns.parquet`); synonyms resolve to the accepted name, as in the `taxonomy` step.
4.  Save and close the workbook, then rerun the chunk. `validated` is set on every run: `YES` if the name matches exactly one ITIS name (in the `taxonomy` step's kingdom), or several records in one kingdom of which only one is valid (that record is used), or several records that differ only in rank (such as `Nematoda`, a phylum and a division), `NEEDS REVIEW` if it's blank or doesn't match. The records of each `YES` row get their missing `scientificName`, `tsn`, `kingdom`, and `taxonRank` from the ITIS record (`taxonRank` stays blank for names whose records differ only in rank); values that are already there are never changed.

Repeat steps 3 and 4 until the rows you can resolve are `YES`. Close the workbook in Excel before running the chunk, since it's saved during the run. The validated corrections are written into the reproducible processing script, so the script doesn't need the workbook.

------------------------------------------------------------------------

## Describing processing for the report {#describing-processing-for-the-report}

The **Processing** section of the data release report is written for you. Each standard step records a plain-language description of what it did (with counts, such as how many duplicates were removed), and the descriptions you give in `merge_steps`, `additional_steps`, and `post_processing_steps` are added in order. Steps that ran the same way on several files are combined into one bullet.

------------------------------------------------------------------------

## The reproducible processing script {#the-reproducible-processing-script}

Section 5.1 exports a single, self-contained Python script, `5_datapackagefiles/{DataPackageFilePrefix}_data_processing.py`, that reproduces the analysis-ready data files from the source data. It's meant to be published with the data package (DataStore has a "Script" reference type for it), so that anyone with access to the source data can recreate the published files.

The script contains:

- `retrieve_data()`, the code from section 3.
- One `process_{file}()` function per section 4 chunk, with that chunk's own code (steps 0, 2, and 5) and **only** the cleansing steps and QC tests switched on in it, written out step by step with plain-language comments.
- A copy of every function and class from the template's packages that those steps use, and nothing else. The script doesn't need this repository.
- The data quality rules, embedded as Python lists, limited to fields that appear in your data.

The script leaves out everything that doesn't change the analysis-ready files: data profiling, summary data quality reports, metadata, and the data release report. It contains no data and no database connection settings; database connections are read from environment variables, which are listed in the script's header. The header also records the template version (git commit), the Python and package versions used, and the dates the source data were accessed.

To run it:

``` bash
python {DataPackageFilePrefix}_data_processing.py [--data-dir DATA_DIR] [--skip-retrieval]
```

Source files are read from `DATA_DIR/1_source` and the analysis-ready files are written to `DATA_DIR/3_analysisready`. Use `--skip-retrieval` if the source files are already there.

**Verification.** When you export the script, section 5.1 runs it on a copy of the source files, isolated from the repository, and checks that its output matches `3_analysisready` byte for byte. If anything differs, the export stops with an error. Run section 4 before exporting so the analysis-ready files are current.

**Things to know:**

- Settings in each section 4 chunk (`filename`, `standardize_steps`, `cleansing_steps`, `qc_tests`, `merge_steps`, `additional_steps`, `post_processing_steps`) must be written as plain values (text, lists, dictionaries, `True`/`False`) so the export can read them.
- ITIS taxonomy and park boundaries come from web services, so a later run uses their current data and could differ if those sources have changed.
- Rules with a criteria of `today` are evaluated on the date the script runs.

------------------------------------------------------------------------

## Creating a dummy dataset

To share a dataset's structure (for a demo, a test, or help with a problem) without releasing the real data, make a dummy copy with `utils/dummy_data_generator.py`:

``` bash
python utils/dummy_data_generator.py --input data/{prefix}/1_source/site_data.csv --seed 42
```

The copy keeps every field, its data type, and its missing values. Numbers keep their min, max, median, mean, and standard deviation. Every category is kept, and so are orderings between date fields. Taxa become other species of the same rank, including at least one US endangered species. Locations move up to 1 km. Long text is replaced with filler of the same length. Contact details, URLs, IP addresses, folder paths, usernames, and people's names become standard fake values. A `_comparison.csv` file shows the before and after for each field; review it before sharing. See the Dummy Data Generator section of `utils/README.md` for the options.

------------------------------------------------------------------------

## Typical session

1.  Fill in section 2 (including `data_files`), run it, and save the file; reload the `.qmd` to see the new section 4 chunks.
2.  Run section 3 to retrieve the source data (or place source files in `1_source/` yourself).
3.  For each section 4 chunk: set the switches, add any merge, reshaping, or post-processing code, run it, review the flag summary, fix what you can, and rerun.
4.  Run section 5, then 5.1 to export and verify the reproducible processing script.
5.  Work through section 6 to build the metadata: run 6.1 to 6.3 once to generate the workbook, fill in `0_project/{prefix}_filled.xlsx`, then run 6.4 to 6.6 (repeating as needed) to create the draft and final EML.
6.  Run sections 7 and 8 to stage the files and create the data release report.
7.  Upload the contents of `5_datapackagefiles/` to DataStore.