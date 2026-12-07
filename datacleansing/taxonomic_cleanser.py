"""
Taxonomic Cleanser
Cleans a verbatim taxonomic identification field and joins it against the
ITIS TSN lookup table (tsns.parquet, written per-project to
data/{data_package_file_prefix}/1_source/tsns.parquet by ITIS_data.py) to
populate tsn, kingdom, taxonRank, nameUsage, tsnAccepted, and
scientificName.

A verbatim field rarely matches the lookup table's `testName` on the first
try (extra whitespace, author citations, "sp."/"spp." qualifiers, common
names in parentheses, etc.), so cleaning happens as a pipeline of small
rules applied in order -- add rules with `add_rule()` as edge cases turn
up in the data, the same way TextCleaner's pipelines are built up.
"""

from __future__ import annotations

import re
import warnings
from dataclasses import dataclass, field as dataclass_field
from typing import Callable, Dict, List, Optional

import pandas as pd

try:
    from qckit import processing_log, taxonomic_handling
except ImportError:
    # Run directly as a script, so the repo root isn't on sys.path yet.
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from qckit import processing_log, taxonomic_handling

PROCESSING_DESCRIPTION = (
    "Taxonomic names were standardized (e.g., removing parenthetical text and 'spp.' qualifiers) "
    "and matched to the Integrated Taxonomic Information System (ITIS) to add the taxonomic serial "
    "number (TSN), kingdom, taxonomic rank, name usage, accepted TSN, and scientific name; names "
    "with no ITIS match were left without these fields, as were names matching more than one ITIS record "
    "unless the records were all in one kingdom and only one was a valid name, which was then used, "
    "or the records differed only in taxonomic rank, in which case the name was matched without a rank"
)

# Columns pulled from tsns.parquet and attached to the working dataframe.
LOOKUP_KEY = "testName"
LOOKUP_COLUMNS = ["tsn", "kingdom", "taxonRank", "nameUsage", "tsnAccepted", "scientificName"]

# ID columns that must stay strings -- parquet often round-trips these
# through float64 (introducing a trailing ".0") or int64 (dropping leading
# zeroes if ever re-parsed as a number), so they're normalized on load.
ID_COLUMNS = ["tsn", "tsnAccepted"]


@dataclass
class MatchReport:
    field: str
    total_rows: int
    matched_rows: int
    unmatched_values: List[str] = dataclass_field(default_factory=list)
    ambiguous_values: List[str] = dataclass_field(default_factory=list)

    @property
    def match_rate(self) -> float:
        return round(self.matched_rows / self.total_rows, 4) if self.total_rows else 0.0


class TaxonomicCleanser:
    """
    Cleans a verbatim taxonomic field and joins it to the ITIS TSN lookup
    table (tsns.parquet) to populate scientificName/tsn/taxonRank/etc.

    Cleaning rules run, in order, against a scratch copy of the verbatim
    field to build the key used for the join -- the verbatim field itself
    is left untouched in the returned dataframe. Pass `rules=[...]` at
    construction, or call `add_rule()` afterward, to grow the pipeline as
    new messy patterns are found in the source data.
    """

    def __init__(
        self,
        df: pd.DataFrame,
        tsns_path: str,
        rules: Optional[List[Callable[[str], str]]] = None,
        kingdom: str = "All",
    ):
        self.df = df.copy()
        self.tsns_path = tsns_path
        # 'Animalia' or 'Plantae' limits the lookup to that kingdom ('All' = no limit)
        self.kingdom = taxonomic_handling.check_kingdom(kingdom)
        self.rules: List[Callable[[str], str]] = list(rules) if rules else [
            self.strip_parentheticals,
            self.strip_spp,
            self.strip_whitespace,
        ]
        self.reports: List[MatchReport] = []
        self._lookup: Optional[pd.DataFrame] = None
        self._ambiguous_keys: set = set()

    # === Reference data ===

    @property
    def lookup(self) -> pd.DataFrame:
        """Lazily load + dedupe the tsns.parquet reference table."""
        if self._lookup is None:
            self._lookup = self._load_lookup()
        return self._lookup

    def _load_lookup(self) -> pd.DataFrame:
        lookup = pd.read_parquet(self.tsns_path)
        if self.kingdom != "All":
            lookup = lookup[lookup["kingdom"] == self.kingdom]
        for col in ID_COLUMNS:
            if col in lookup.columns:
                lookup[col] = lookup[col].apply(self._stringify_id).astype("string")
        # testName isn't unique (homonyms across kingdoms/ranks; limiting the
        # kingdom resolves those across kingdoms). Rows that differ only in
        # taxonRank become one row with no taxonRank (e.g. Nematoda, a phylum
        # and a division). A testName whose rows are then
        # all in one kingdom with exactly one valid/accepted row keeps that
        # row (e.g. Branchiostoma); rather than guessing which row is "right"
        # for any other, it's dropped entirely -- those keys are left out of
        # the join and fall through as unmatched.
        lookup, self._ambiguous_keys = taxonomic_handling.resolve_homonyms(lookup, lookup[LOOKUP_KEY])
        return lookup

    @staticmethod
    def _stringify_id(value):
        """
        Format an ID value as a string, preserving leading zeroes already
        present as text and dropping any trailing '.0' left over from
        parquet round-tripping the column through float64.
        """
        if pd.isna(value):
            return pd.NA
        if isinstance(value, str):
            return value
        return str(int(value))

    # === Individual cleaning rules (add more here as edge cases surface) ===

    @staticmethod
    def strip_whitespace(text: str) -> str:
        """Collapse internal whitespace and strip leading/trailing space."""
        if pd.isna(text):
            return text
        return ' '.join(str(text).split())

    @staticmethod
    def strip_parentheticals(text: str) -> str:
        """Remove parenthetical text, including the parentheses (e.g. common names, subgenera)."""
        if pd.isna(text):
            return text
        return re.sub(r'\([^)]*\)', '', str(text))

    @staticmethod
    def strip_spp(text: str) -> str:
        """Remove 'spp.' qualifiers."""
        if pd.isna(text):
            return text
        return re.sub(r'\bspp\.?', '', str(text), flags=re.IGNORECASE)

    # === Rule pipeline management ===

    def add_rule(self, rule: Callable[[str], str]) -> "TaxonomicCleanser":
        """Append a cleaning rule (str -> str) to the pipeline. Returns self for chaining."""
        self.rules.append(rule)
        return self

    def clean_value(self, value: str) -> str:
        """Run a single value through the full rule pipeline."""
        for rule in self.rules:
            value = rule(value)
        return value

    def preview(self, field_name: str, n: int = 20) -> pd.DataFrame:
        """
        Show verbatim values next to what the current rule pipeline turns
        them into, without touching self.df or the lookup table -- handy
        for iterating on rules before committing to add_taxonomic_info().
        """
        sample = self.df[field_name].dropna().drop_duplicates().head(n)
        return pd.DataFrame({
            field_name: sample,
            "cleaned": sample.apply(self.clean_value),
        })

    # === Public API ===

    def add_taxonomic_info(
        self, field_name: str, column_rename: Optional[Dict[str, str]] = None
    ) -> pd.DataFrame:
        """
        Clean `field_name` and join in taxonomic info from tsns.parquet.

        Adds tsn, kingdom, taxonRank, nameUsage, tsnAccepted, and
        scientificName (renamed per `column_rename` if given). `field_name`
        itself is left untouched; unmatched rows get null values in the
        new columns.
        """
        if field_name not in self.df.columns:
            raise KeyError(f"'{field_name}' not found in dataframe columns: {list(self.df.columns)}")

        key_column = "_taxonCleanKey"
        working = self.df.copy()
        working[key_column] = working[field_name].apply(self.clean_value)

        lookup = self.lookup  # trigger load so self._ambiguous_keys is populated
        ambiguous_mask = working[key_column].isin(self._ambiguous_keys).to_numpy()

        merged = working.merge(
            lookup[[LOOKUP_KEY] + LOOKUP_COLUMNS],
            how="left",
            left_on=key_column,
            right_on=LOOKUP_KEY,
        )
        merged = merged.drop(columns=[key_column, LOOKUP_KEY])
        if column_rename:
            merged = merged.rename(columns=column_rename)

        matched_mask = merged[column_rename.get("tsn", "tsn") if column_rename else "tsn"].notna()
        unmatched_values = sorted(
            merged.loc[~matched_mask & ~ambiguous_mask, field_name].dropna().unique().tolist()
        )
        ambiguous_values = sorted(
            merged.loc[ambiguous_mask, field_name].dropna().unique().tolist()
        )

        report = MatchReport(
            field=field_name,
            total_rows=len(merged),
            matched_rows=int(matched_mask.sum()),
            unmatched_values=unmatched_values,
            ambiguous_values=ambiguous_values,
        )
        self.reports.append(report)
        processing_log.record(
            "add_taxonomic_info",
            PROCESSING_DESCRIPTION,
            f"{field_name}: {report.match_rate:.1%} of {report.total_rows:,} records matched"
            + (f" (kingdom {self.kingdom})" if self.kingdom != "All" else ""),
        )
        if unmatched_values:
            preview_values = unmatched_values[:20]
            suffix = " ..." if len(unmatched_values) > 20 else ""
            warnings.warn(
                f"TaxonomicCleanser: {len(unmatched_values)} distinct '{field_name}' "
                f"value(s) had no match in {self.tsns_path}: {preview_values}{suffix}",
                stacklevel=2,
            )
        if ambiguous_values:
            preview_values = ambiguous_values[:20]
            suffix = " ..." if len(ambiguous_values) > 20 else ""
            warnings.warn(
                f"TaxonomicCleanser: {len(ambiguous_values)} distinct '{field_name}' "
                f"value(s) matched more than one row in {self.tsns_path} and were left "
                f"unpopulated: {preview_values}{suffix}",
                stacklevel=2,
            )

        self.df = merged
        return self.df

    def get_report(self) -> pd.DataFrame:
        """Match-rate summary across every add_taxonomic_info() call so far."""
        return pd.DataFrame([{
            "field": r.field,
            "total_rows": r.total_rows,
            "matched_rows": r.matched_rows,
            "match_rate": r.match_rate,
            "unmatched_values": r.unmatched_values,
            "ambiguous_values": r.ambiguous_values,
        } for r in self.reports])


# Example usage
if __name__ == "__main__":
    df = pd.DataFrame({
        "verbatimIdentification": [
            "  Rhyacophila triloba ",
            "Rhyacophila   triloba",
            "Some Unmatched Name",
        ]
    })

    print("Original Data:")
    print(df)
    print("\n" + "=" * 60 + "\n")

    cleanser = TaxonomicCleanser(df, tsns_path="data/DataPackageFilePrefix/1_source/tsns.parquet")
    print("Preview of cleaning pipeline:")
    print(cleanser.preview("verbatimIdentification"))
    print("\n" + "=" * 60 + "\n")

    cleaned_df = cleanser.add_taxonomic_info("verbatimIdentification")
    print("Data with taxonomic info joined in:")
    print(cleaned_df)
    print("\n" + "=" * 60 + "\n")

    print("Match report:")
    print(cleanser.get_report())
