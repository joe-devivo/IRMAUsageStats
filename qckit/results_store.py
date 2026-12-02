"""
results_store.py
=================
A small persistent container for QC results across a multi-dataset workflow.

Usage
-----
    results_store = qckit.results_store.ResultsStore()

    # ... run QC on time_series_example_data.csv, producing `results` (a
    # DQResults from DQEvaluator.evaluate()) ...
    results_store.add("time_series_example_data", results)

    # ... run QC on geographic_example.csv, producing a new `results` ...
    results_store.add("geographic_example", results)

    results_store.time_series_example_data_flagged
    results_store.time_series_example_data_flags_summary
    results_store.geographic_example_flagged
    results_store.geographic_example_flags_summary

    results_store.criteria         # all datasets' criteria, combined
    results_store.acceptance_rate  # all datasets' acceptance rates, combined
    results_store.rru              # all datasets' RRU rows, combined

    results_store.save("data/MyProject/0_project/results_store.json")

    # ... later, e.g. in a fresh session ...
    results_store = qckit.results_store.ResultsStore.load("data/MyProject/0_project/results_store.json")

Each call to add() handles the five DQResults tables two different ways:

  - df_flagged / df_flags_summary are kept *separate per dataset*, attached
    as dataset-named attributes (<dataset>_flagged, <dataset>_flags_summary)
    rather than overwriting a single shared name, so results from every
    dataset processed in a session remain accessible side by side.
  - df_criteria / df_acceptance_rate / df_rru are *combined* into single,
    growing summary tables (self.criteria, self.acceptance_rate, self.rru)
    that accumulate rows from every dataset's results as you go.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

import pandas as pd

from .dq_evaluator import DQResults


class ResultsStore:
    """Accumulates QC results across datasets: some per-dataset, some combined."""

    def __init__(self) -> None:
        self.criteria = pd.DataFrame()
        self.acceptance_rate = pd.DataFrame()
        self.rru = pd.DataFrame()
        self._datasets: list[str] = []
        # Processing-step descriptions per dataset (see processing_log.py), in
        # the order the datasets were processed.
        self.processing: dict[str, list[dict]] = {}

    def add(self, dataset: str, results: DQResults) -> None:
        """
        Attach *results* (from DQEvaluator.evaluate(), optionally augmented by
        e.g. geography_checker.run_boundary_check()) to this store.

        *dataset* is the source filename minus its extension (e.g.
        "time_series_example_data").

        - results.df_flagged / df_flags_summary go to <dataset>_flagged /
          <dataset>_flags_summary. Calling add() again with the same *dataset*
          name overwrites only that dataset's own attributes; it never touches
          attributes belonging to other datasets.
        - results.df_criteria / df_acceptance_rate / df_rru are appended onto
          this store's combined summary tables (self.criteria,
          self.acceptance_rate, self.rru). Exact-duplicate rows are dropped
          after each append, so re-running the same dataset's QC chunk twice
          in one session doesn't double-count it.
        """
        setattr(self, f"{dataset}_flagged", results.df_flagged)
        setattr(self, f"{dataset}_flags_summary", results.df_flags_summary)
        if dataset not in self._datasets:
            self._datasets.append(dataset)

        self.criteria = (
            pd.concat([self.criteria, results.df_criteria], ignore_index=True)
            .drop_duplicates()
            .reset_index(drop=True)
        )
        self.acceptance_rate = (
            pd.concat([self.acceptance_rate, results.df_acceptance_rate], ignore_index=True)
            .drop_duplicates()
            .reset_index(drop=True)
        )
        self.rru = (
            pd.concat([self.rru, results.df_rru], ignore_index=True)
            .drop_duplicates()
            .reset_index(drop=True)
        )

    def add_processing(self, dataset: str, steps: list[dict]) -> None:
        """
        Record the processing-step descriptions (from processing_log.finish())
        for *dataset*, replacing any earlier entry for that dataset.
        """
        self.processing.pop(dataset, None)
        self.processing[dataset] = list(steps)

    def save(self, path: str | Path) -> None:
        """
        Write this store to *path* as JSON, for retrieval later in a
        different session (e.g. re-loading QC results without re-running QC).

        Includes the combined summary tables (criteria, acceptance_rate, rru)
        plus every per-dataset table attached via add() (<dataset>_flagged,
        <dataset>_flags_summary), each serialized as a list of row records.

        Each table's column names are also written alongside it (as
        "<table>_columns") so that a table with zero rows -- e.g.
        df_flags_summary for a dataset with no R/S flags -- still comes back
        from load() with its columns intact instead of a schema-less,
        zero-column DataFrame that raises KeyError on the first column
        access.

        The write is atomic: the payload is written to a temp file in the
        same directory first, so a crash or full disk mid-write can't leave
        *path* truncated or corrupt. If *path* already exists, its previous
        contents are preserved at *path*.bak (overwriting any prior backup)
        before the new version is swapped in, so an interrupted or bad save
        can be recovered from rather than losing the whole session's QC
        history.
        """
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)

        payload = {
            "criteria": self.criteria.to_dict(orient="records"),
            "criteria_columns": list(self.criteria.columns),
            "acceptance_rate": self.acceptance_rate.to_dict(orient="records"),
            "acceptance_rate_columns": list(self.acceptance_rate.columns),
            "rru": self.rru.to_dict(orient="records"),
            "rru_columns": list(self.rru.columns),
            "processing": self.processing,
            "datasets": {
                dataset: {
                    "flagged": getattr(self, f"{dataset}_flagged").to_dict(orient="records"),
                    "flagged_columns": list(getattr(self, f"{dataset}_flagged").columns),
                    "flags_summary": getattr(self, f"{dataset}_flags_summary").to_dict(orient="records"),
                    "flags_summary_columns": list(getattr(self, f"{dataset}_flags_summary").columns),
                }
                for dataset in self._datasets
            },
        }

        fd, tmp_path = tempfile.mkstemp(
            dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(payload, f, indent=2, default=str)
                f.flush()
                os.fsync(f.fileno())

            if path.exists():
                backup_path = path.with_suffix(path.suffix + ".bak")
                os.replace(path, backup_path)

            os.replace(tmp_path, path)
        except BaseException:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            raise

    @staticmethod
    def _records_to_df(records: list, columns: list | None) -> pd.DataFrame:
        """
        Rebuild a DataFrame from save()'s "<table>"/"<table>_columns" pair.

        Passing *columns* explicitly (when present) is what lets a table
        that had zero rows at save time come back with its original column
        names instead of no columns at all. Older files saved before this
        column-preserving format existed simply won't have the "_columns"
        key, so *columns* will be None and this falls back to inferring
        columns from the records, same as before.
        """
        if columns is not None:
            return pd.DataFrame(records, columns=columns)
        return pd.DataFrame(records)

    @classmethod
    def load(cls, path: str | Path) -> "ResultsStore":
        """
        Read a JSON file previously written by save() and return a new
        ResultsStore reconstructed from it. Assign the result over an
        existing results_store variable to replace the in-memory ("working")
        version with the saved one, e.g.:

            results_store = qckit.results_store.ResultsStore.load(path)
        """
        path = Path(path)
        with open(path) as f:
            payload = json.load(f)

        store = cls()
        store.criteria = cls._records_to_df(payload["criteria"], payload.get("criteria_columns"))
        store.acceptance_rate = cls._records_to_df(
            payload["acceptance_rate"], payload.get("acceptance_rate_columns")
        )
        store.rru = cls._records_to_df(payload["rru"], payload.get("rru_columns"))
        store.processing = payload.get("processing", {})

        for dataset, tables in payload["datasets"].items():
            setattr(
                store, f"{dataset}_flagged",
                cls._records_to_df(tables["flagged"], tables.get("flagged_columns")),
            )
            setattr(
                store, f"{dataset}_flags_summary",
                cls._records_to_df(tables["flags_summary"], tables.get("flags_summary_columns")),
            )
            store._datasets.append(dataset)

        return store
