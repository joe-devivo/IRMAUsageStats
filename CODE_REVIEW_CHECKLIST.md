# Code Review Checklist

Findings from the 2026-08-20 code review, grouped by severity. Check items off as they're fixed.

## Progress Summary

**13 of 24 findings fixed** (all 3 Critical, 8 of 9 High, 2 of 11 Medium). A `tests/` suite was added along the way — 96 tests, run with `python -m unittest discover -s tests` (needs the `dpkg` conda env: `conda run -n dpkg python -m unittest discover -s tests`).

Fixed so far:

-   **08/09 sheet-name mismatch** — `catagorical_value_definitions` typo corrected across the R scripts, `update_metadata_workbook.py`, and the three affected `.xlsx` workbooks (was blocking every fresh pipeline run).
-   **results_store.save() non-atomic, no backup** — writes are now atomic (temp file + `os.replace()`) with a rotating `.bak` of the previous version.
-   **`test_*.py` production modules renamed** — `dq_evaluator.py` / `geography_checker.py`, all references updated, and given real test coverage (previously zero).
-   **clean_names dropped accents instead of transliterating** — pipeline reordered so `remove_accents` runs before `remove_special_chars`.
-   **Empty QC tables lost their schema on save/load** — `save()`/`load()` now round-trip each table's column list, so a zero-row table doesn't come back schema-less.
-   **create_drr.py crashed on a blank cell in a numeric column** — `_format_cell()` no longer calls `float()`/`int()` on blank values.
-   **Merger re-ingested its own prior output on re-run** — `smart_file_merger()` now excludes any file named `output_filename` from its candidate list.
-   **Unescaped EML/API text injected into DRR HTML** — every raw EML/API/`project_metadata.csv`-sourced value inserted into the DRR (title, abstract/methods/licensing text, names, DOI, ORCID, geographic/taxonomic table cells, keywords, etc.) is now `html.escape()`d before it reaches the HTML.
-   **endDate could be silently blanked with no guard** — `build_project_metadata()` now skips the endDate row entirely (leaving any existing value alone) when no `end_date_fields` are given, matching `startDate`'s existing guard.
-   **Missing comma corrupted the UNITS list** — `"mgL"` and `"kg"` were concatenating into `"mgLkg"`, breaking suffix-preservation during camelCasing (fixed manually).
-   **IRMA.py crashed on an empty API response, had no request timeout** — `unit_geography()`/`unit_profile()` now take `timeout=15` and return `None` instead of raising `IndexError` when the API returns an empty list.
-   **Blank Methods/Additional Info cells became literal "NA"** — `as.character(NA)` in R returns `"NA"`, not `""`; both sections now convert to `""` before writing, and `methods` gained the same blank-cell guard `abstract`/`additional_info` already had.
-   **drop_duplicates() could collapse rows from different datasets** — `df_criteria` now carries `SourceFile` (like `df_acceptance_rate`/`df_rru` already did), so `ResultsStore.add()`'s dedup only collapses genuine same-dataset re-runs, not two different datasets' coincidentally-identical criteria rows.

Also newly logged during this pass: a Low-severity `pd.concat()` `FutureWarning` in `geography_checker.py`, found while re-running the test suite.

Remaining: 1 High, 9 Medium, 1 Low — see below.

## Critical — pipeline-breaking / data corruption

-   [x] [08/09 sheet-name mismatch breaks fresh pipeline runs](source_code/09_excel_to_txt.R#L14) — `08_txt_to_excel.R:92` wrote sheet `"catagorical_value_definitions"` (misspelled), `09_excel_to_txt.R:14` reads `"categorical_value_definitions"`. Fixed: `08_txt_to_excel.R`, `utils/update_metadata_workbook.py`, and the sheet name/visible label baked into `MetadataTemplate.xlsx`, `blank_form/PUPS_Data_Export.xlsx`, and `filled_form/PUPS_Data_Export.xlsx` all now use the correct spelling, so the manual rename workaround is no longer needed.
-   [x] [results_store.save() is non-atomic with no backup](qckit/results_store.py#L112) — writes directly into the \~9.5MB `results_store.json`; an interrupted write (crash, disk full) loses the whole session's QC history. Fixed: `save()` now writes to a temp file in the same directory, fsyncs it, rotates any existing `results_store.json` to `results_store.json.bak`, then atomically swaps the temp file into place via `os.replace()` — a crash mid-write leaves the previous good file (and its `.bak`) untouched.
-   [x] ["test\_" files are untested production code, not tests](qckit/dq_evaluator.py#L1) — `test_base_dq_evaluator.py` and `test_geography_checker.py` were the actual QC engine, not tests, and had zero automated coverage on rule evaluation, RRU/NS computation, and boundary checks. Fixed: renamed to `qckit/dq_evaluator.py` and `qckit/geography_checker.py` (all references updated across `qckit/__init__.py`, `qckit/results_store.py`, and `Data Packager.qmd`), and added real coverage in `tests/test_dq_evaluator.py` and `tests/test_geography_checker.py` (58 tests — operator/rule logic, RRU/NS computation, boundary checks with network calls mocked out, plus a smoke test against the real `Ruleset.xlsx`). Run with `python -m unittest discover -s tests`.

## High — silent data loss / incorrect output

-   [ ] [Per-column na.omit() can misalign rows silently](source_code/09_excel_to_txt.R#L166) — unequal-length columns get silently recycled on reassignment, shifting values between rows for keywords/custom_units.
-   [x] [clean_names deletes accents instead of transliterating](datacleansing/text_cleaner.py#L163) — `remove_special_chars` ran before `remove_accents`, so accented letters were dropped, not normalized. Fixed: reordered `clean_names()` to run `remove_accents` before `remove_special_chars` (e.g. "María García" now becomes "Maria Garcia" instead of "Mara Garca"). Covered by `tests/test_text_cleaner.py`.
-   [x] [Empty QC tables lose their schema on save/load](qckit/results_store.py#L128) — `pd.DataFrame([])` has no columns; a zero-flag table lost its column names on reload, causing `KeyError` downstream. Fixed: `save()` now also writes each table's column list alongside its records (`"<table>_columns"`), and `load()` uses it to rebuild empty tables with their original columns intact; falls back to the old zero-column behavior when reading a file saved before this fix. Covered by `tests/test_results_store.py`.
-   [x] [create_drr.py crashes on blank cell in a float column](utils/create_drr.py#L221) — `float("")` raised when any row in a "float" column had a missing value, halting DRR generation entirely. Fixed: `_format_cell()` now renders blank cells as an empty (but still right-aligned, if the column is numeric) cell instead of calling `float()`/`int()` on them; column type detection (`is_float_col`/`is_int_col`) also now ignores blank cells rather than letting one blank value knock an otherwise-int column out of number formatting. Covered by `tests/test_create_drr.py`.
-   [x] [Blank Methods/Additional Info cells become literal "NA"](source_code/09_excel_to_txt.R#L137) — missing `is.na()` guard wrote the string `"NA"` into `methods.txt`/`additional_info.txt`, since `as.character(NA)` in R returns the literal string `"NA"`, not `""`. Fixed: both sections now convert the `NA` sentinel to `""` before `writeLines()`; `methods` also gained the same blank-cell detection `additional_info`/`abstract` already had. Verified directly in R against blank/NA/empty-string/filled-cell cases.
-   [x] [Re-running merger re-ingests its own prior output](datacleansing/smart_file_merger.py#L33) — default output filename matched the source glob, so a second merge folded its own previous output back in, duplicating rows and growing further on every subsequent run. Fixed: candidates are now filtered to exclude any file named `output_filename` (case-insensitively), regardless of whether it came from the pattern glob or an explicit `files=` list. Covered by `tests/test_smart_file_merger.py`.
-   [x] [endDate can be silently blanked with no guard](utils/additional_project_metadata.py#L185) — unlike `startDate`, had no check before overwriting the existing value with `""`. Fixed: mirrored `startDate`'s guard — `end_date_fields` is filtered to drop `None`/`[]`/`['']`, and the endDate row is only touched when at least one real field name remains. Covered by `tests/test_additional_project_metadata.py`.
-   [x] [Unescaped EML/API text injected into DRR HTML](utils/create_drr.py#L869) — no `html.escape()` on EML/API-sourced text inserted into the report; risk of malformed output or stored script injection. Fixed: `format_text()` now escapes before applying markdown/linkify, a new `escape_and_linkify()` covers fields that skip the markdown pass (e.g. licensing text), and every other raw insertion point (title, file/entity/attribute names, DOI, contacts, ORCID, geographic/taxonomic table cells, keywords, `project_metadata.csv`-sourced fields) now escapes at extraction or render time. Covered by `tests/test_create_drr.py`.
-   [x] [Missing comma corrupts UNITS list, breaks suffix logic](datacleansing/data_cleanser.py#L6) — `"mgL"` and `"kg"` concatenated into `"mgLkg"`, so neither unit suffix was preserved during camelCasing. Fixed manually (missing comma added between the two list items).

## Medium

-   [x] [drop_duplicates() can collapse rows from different sets](qckit/results_store.py#L84) — `df_criteria` had no dataset key (unlike `df_acceptance_rate`/`df_rru`, which both carry `SourceFile`), so two different datasets testing the same field against the same rule produced byte-identical criteria rows that `add()`'s `drop_duplicates()` silently merged into one. Fixed: `dq_evaluator.py`'s `evaluate()` and `geography_checker.py`'s `run_boundary_check()` now both stamp `df_criteria` rows with `SourceFile`, so only genuine same-dataset re-runs collapse; no change was needed in `results_store.py` itself. Covered by `tests/test_results_store.py`, `tests/test_dq_evaluator.py`, and `tests/test_geography_checker.py`.
-   [ ] [0/1 numeric columns silently misclassified as boolean](datacleansing/datatype_fixer.py#L112) — bool inference runs before numeric inference and passes the no-data-loss check.
-   [x] [IRMA.py crashes on empty response, no request timeout](utils/IRMA.py#L18) — `response.json()[0]` raised `IndexError` on an empty result; no `timeout=` on either call. Fixed: both `unit_geography()` and `unit_profile()` now take a `timeout=15` parameter forwarded to `requests.get()`, and both return `None` (with a printed message) instead of crashing when the API returns an empty list. Covered by `tests/test_IRMA.py`.
-   [ ] [Hardcoded Excel ranges silently truncate extra rows](source_code/09_excel_to_txt.R#L160) — fixed ranges (e.g. `B4:C104`, `A13:J104`) drop rows beyond the bound with no warning.
-   [ ] [Report header prints column list, not column count](qckit/data_quality_checker.py#L11) — `df.columns` used instead of `df.shape[1]` in every generated quality report header.
-   [ ] [update_cell_value can't match/correct NaN cells](qckit/manual_corrections.py#L50) — `df[f] == cur` is always `False` for `NaN`, so blank-cell corrections silently no-op.
-   [ ] [append_metadata_row bypasses canonical metadata writer](utils/datastore.py#L112) — raw CSV append skips the "data package" stamp every other write path applies.
-   [ ] [Dead script has drifted from its inline replacement](source_code/11_Final_EML_creation.R#L1) — commented-out `source()` call is missing DOI/project/DRR linkage steps the inline replacement in `Data Packager.qmd` performs.
-   [ ] [Division by zero when profiling an empty DataFrame](utils/data_profiler.py#L70) — `generate_overview()` crashes on a zero-row subset.
-   [ ] [Unencoded EML-derived value used in URL path](utils/create_drr.py#L371) — `unit_code` from free-text EML is interpolated unescaped into the IRMA service URL path.
-   [ ] [Merge silently continues past unreadable source files](datacleansing/smart_file_merger.py#L47) — per-file read errors are caught, printed, and swallowed; no signal that data is missing from the merge.

## Low — style / future-compatibility

-   [ ] [pd.concat() on empty DQResults tables emits FutureWarning](qckit/geography_checker.py#L323) — `run_boundary_check()`'s appends to `results.df_acceptance_rate` (L323) and `results.df_rru` (L341) trigger pandas's "concatenation with empty or all-NA entries" FutureWarning when the DQResults tables being appended to are still empty (their pre-pandas-3.0 dtype-exclusion behavior is deprecated). Not breaking today, but will change behavior under a future pandas version.

## Notes

-   Full findings with detailed failure scenarios are in the conversation review; this checklist is the tracking summary.
-   All Critical items are now fixed; a fresh end-to-end pipeline run is no longer blocked. Recommend working through the remaining High items next, since those are the silent-data-loss/incorrect-output class.