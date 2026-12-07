# IRMA Usage Statistics

This repository holds reports that analyze how NPS staff use applications in IRMA (the NPS Integrated Resource Management Applications). Each report is a Quarto document that does three things: pulls data from an IRMA database or a set of log files, processes and checks the data into a data package, and renders an HTML report with tables, charts and written findings.

The repository is built on the NPS Data Packager template. The data processing, QC and metadata code comes from that template. See [Workflow Overview](documents/Workflow_Overview.md) for how the packaging workflow runs.

## Reports

| Report | What it covers | Data source |
|---|---|---|
| [NPSpecies Usage Stats.qmd](NPSpecies%20Usage%20Stats.qmd) | Use of the NPSpecies application: species records, species lists, annual snapshots and the changes between snapshots | IRMA NPSpecies database (`IRMA_NPSpecies`) |
| [NPSpecies Usage Stats Addendum.qmd](NPSpecies%20Usage%20Stats%20Addendum.qmd) | What people do in NPSpecies, from web server access logs | IIS access-log extracts (`*.zip`) in the addendum's `1_source` folder; no IRMA pull |
| [Evidence Usage Stats.qmd](Evidence%20Usage%20Stats.qmd) | Use of the Evidence application: distinct users and audit records per year | IRMA Evidence database (`IRMA_Evidence`) |
| [CATER Usage Stats.qmd](CATER%20Usage%20Stats.qmd) | Placeholder for a CATER report. It is currently an unchanged copy of the Evidence report and has not been adapted yet. | — |

Each rendered report is saved next to its `.qmd` as a self-contained `.html` file.

Some reports use data from other reports. Both NPSpecies reports read IRMA user names from the Evidence package (`data/2026_Evidence_Usage_Statistics/3_analysisready/users.csv`). The addendum also reads the species list and the Species table from the main NPSpecies package. Refresh those packages first when you need current data.

### Rerunning a report

Each report begins with a chunk that is not run and not shown, holding a `RERUN_PROMPT`. It explains step by step how to refresh the report with new data and update its written findings. You can paste it into an AI coding assistant opened in this repository or follow it by hand. To render a report:

```
quarto render "NPSpecies Usage Stats.qmd"
```

Rendering the main NPSpecies report takes about 30 minutes.

## Repository layout

| Path | Contents |
|---|---|
| `data/<package>/` | One folder per data package, named by `data_package_file_prefix` (e.g. `2026_NPSpecies_Usage_Statistics`), with subfolders `0_project` to `5_datapackagefiles`. The data are not committed (see below). |
| [utils/](utils/README.md) | Project setup and metadata, IRMA and DataStore helpers, the per-table processing pipeline, and `report_tables` (shared table styling for the reports) |
| [qckit/](qckit/README.md) | Quality control: rule-based flagging, manual corrections, the processing log and the QC results store |
| [datacleansing/](datacleansing/README.md) | Cleaning and reshaping: column names, data types, text, taxonomy, geography |
| `source_code/` | R scripts for EML metadata generation |
| `templates/` | Metadata workbook, QC ruleset and shared `.qmd` sections |
| [discombobulator/](discombobulator/README.md) | Standalone tool that makes a dummy copy of a dataset for sharing its structure |
| `Data Packager - Template.qmd`, `qmd_archives/` | The base Data Packager template and older variants |
| `documents/` | Workflow overview and environment setup |
| [CLAUDE.md](CLAUDE.md) | Rules every report follows (shared table module, grouped and scrolling tables, no stray output) |

### What is not committed

`.gitignore` keeps data out of the repository: the `1_source` to `5_datapackagefiles` folders of every package, and each package's `0_project/results_store.json` (and `.bak`). The results stores are too large for GitHub, and each report writes its own when it renders.

## Setup

- You need a working data processing environment (the `dpkg` conda environment, R, and Quarto or Positron). All the software is available from the company portal. Follow the [setup instructions](documents/Environment_Setup.md), which you only need to do once. `RETICULATE_PYTHON` in your `.Renviron` must point to the `dpkg` environment.
- To pull data from IRMA you must be on the NPS network or VPN, have read access to the database, and have its connection settings (e.g. `IRMA_NPSpecies`, `IRMA_Evidence`) in your `.Renviron`. See [utils/Renviron settings instructions.qmd](utils/Renviron%20settings%20instructions.qmd).

## Contact information

If you have questions about this repository, contact [Joe DeVivo](mailto:joe_devivo@nps.gov?subject=IRMA%20Usage%20Stats%20Repository).
