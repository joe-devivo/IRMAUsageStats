"""
dq_evaluator.py
===============
Data Quality Evaluation Engine
--------------------------------
Usage
-----
    from qckit.dq_evaluator import DQEvaluator, read_ruleset

    evaluator = DQEvaluator(*read_ruleset("QCRuleset.xlsx"))
    results   = evaluator.evaluate("mydata.csv")

    results.df_flagged          # original data with *_flag / *_flagcode / *_flagannotation columns inserted
    results.df_flags_summary    # one row per unique field/value/flag/code/annotation combo (R/S only)
    results.df_criteria         # human-readable list of rules that were evaluated
    results.df_acceptance_rate  # per-field flag counts and acceptance rate
    results.df_rru              # per-field response/record rate (RRU)

The evaluator silently skips any rule whose referenced field(s) do not exist
in the dataset, or whose logic is incomplete (missing required columns).

Note: *_flag, *_flagcode, and *_flagannotation columns are only added for
fields that have at least one Rejected or Suspect result. *_flagcode/
*_flagannotation are further limited to fields whose ruleset rules actually
define a FailureCode/FailureCodeDef. Fields where every row passes (and/or
some rows are missing/unevaluable) are omitted from df_flagged entirely.

Missing values, and values a rule couldn't be evaluated against (e.g. a
malformed criteria/operator in the ruleset), receive no flag, code, or
annotation at all -- there is no "Unknown"/"U" flag. They render as a blank
cell in *_flag for any field that does get a *_flag column for other rows.
"""

from __future__ import annotations

import re
import warnings
from dataclasses import dataclass, field
from datetime import datetime, date
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

try:
    from qckit import processing_log
except ImportError:
    # Run directly as a script, so the repo root isn't on sys.path yet.
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from qckit import processing_log

PROCESSING_DESCRIPTION = (
    "Data were evaluated against the acceptance criteria in Section 2, and each field with any "
    "Rejected (R) or Suspect (S) values was given a data quality flag field ([FieldName]_flag), "
    "with flag codes and annotations where defined"
)
TIMESERIES_DESCRIPTION = (
    "Sampling intervals with no observations between the first and last observation were counted "
    "as not sampled (NS) when calculating response rates"
)
_INTERVAL_LABELS = {"Y": "yearly", "M": "monthly", "D": "daily", "h": "hourly", "min": "minute", "s": "second"}

# ── optional – suppress openpyxl warning about data validation ────────────────
warnings.filterwarnings("ignore", category=UserWarning, module="openpyxl")


# ─────────────────────────────────────────────────────────────────────────────
# Internal helpers
# ─────────────────────────────────────────────────────────────────────────────

_TODAY_KEYWORDS = {"today", "now"}

# Precedence order for collapsing multiple flags on the same field.
# R beats everything; S beats A; A beats the "" (not yet evaluated) default,
# so a real verdict from any rule always overwrites the placeholder.
_FLAG_RANK = {"R": 3, "S": 2, "A": 1}


def _rank(code: str) -> int:
    return _FLAG_RANK.get(code, 0)


def _coerce(value: Any, reference: Any) -> Tuple[Any, Any]:
    """Try to cast *value* to the same type as *reference* for comparison."""
    if isinstance(reference, (int, float)):
        return float(value), float(reference)
    if isinstance(reference, (datetime, date)):
        if not isinstance(value, (datetime, date)):
            return pd.to_datetime(value), reference
    return value, reference


def _parse_criteria(criteria_raw: Any) -> Any:
    """
    Normalise a criteria cell value:
      - "today" / "now"  → datetime.now()
      - numeric string   → float
      - "a, b" (pair)    → kept as string; split at comparison time
    """
    if criteria_raw is None:
        return None
    s = str(criteria_raw).strip().lower()
    if s in _TODAY_KEYWORDS:
        return datetime.now()
    # Try numeric
    try:
        return float(criteria_raw)
    except (ValueError, TypeError):
        pass
    return criteria_raw  # return as-is (string / list string)


def _apply_operator(value: Any, operator: str, criteria: Any) -> Optional[bool]:
    """
    Apply *operator* between *value* and *criteria*.
    Returns True (pass), False (fail), or None (cannot evaluate).
    """
    op = operator.strip().lower()

    # ── existence checks ─────────────────────────────────────────────────────
    is_null = value is None or (isinstance(value, float) and np.isnan(value))
    if op == "is null":
        return is_null
    if op == "is not null":
        return not is_null
    if is_null:
        return None  # can't compare a null with anything else

    # ── date/time convenience keywords ───────────────────────────────────────
    if isinstance(criteria, datetime):
        try:
            value = pd.to_datetime(value)
        except Exception:
            return None

    # ── set membership ───────────────────────────────────────────────────────
    if op in ("in list", "not in list"):
        items = [x.strip() for x in str(criteria).split(",")]
        # try numeric cast for each item
        cast_items: List[Any] = []
        for it in items:
            try:
                cast_items.append(float(it))
            except ValueError:
                cast_items.append(it)
        try:
            v_num = float(value)
            hit = v_num in cast_items or str(value).strip() in [str(i) for i in cast_items]
        except (ValueError, TypeError):
            hit = str(value).strip() in [str(i) for i in cast_items]
        return hit if op == "in list" else not hit

    # ── string pattern operators ──────────────────────────────────────────────
    if op == "matches regex":
        try:
            return bool(re.fullmatch(str(criteria), str(value)))
        except re.error:
            return None
    if op == "contains":
        return str(criteria).lower() in str(value).lower()
    if op == "not contains":
        return str(criteria).lower() not in str(value).lower()
    if op == "starts with":
        return str(value).lower().startswith(str(criteria).lower())
    if op == "ends with":
        return str(value).lower().endswith(str(criteria).lower())

    # ── string length ─────────────────────────────────────────────────────────
    if op == "length equal to":
        try:
            return len(str(value)) == int(float(criteria))
        except Exception:
            return None
    if op == "length between":
        try:
            lo, hi = [x.strip() for x in str(criteria).split(",")]
            return int(lo) <= len(str(value)) <= int(hi)
        except Exception:
            return None

    # ── range operators ───────────────────────────────────────────────────────
    if op in ("between", "not between"):
        try:
            parts = [x.strip() for x in str(criteria).split(",")]
            lo_raw, hi_raw = parts[0], parts[1]
            if isinstance(value, (datetime, date)):
                lo = pd.to_datetime(lo_raw)
                hi = pd.to_datetime(hi_raw)
            else:
                lo = float(lo_raw)
                hi = float(hi_raw)
                value = float(value)
            result = lo <= value <= hi
            return result if op == "between" else not result
        except Exception:
            return None

    # ── scalar comparisons ────────────────────────────────────────────────────
    try:
        v, c = _coerce(value, criteria)
    except Exception:
        return None

    try:
        if op in ("equal to", "=", "=="):
            return v == c
        if op in ("not equal to", "!=", "<>"):
            return v != c
        if op in ("greater than", ">"):
            return v > c
        if op in ("greater than or equal to", ">="):
            return v >= c
        if op in ("less than", "<"):
            return v < c
        if op in ("less than or equal to", "<="):
            return v <= c
        if op in ("before",):
            return pd.to_datetime(v) < pd.to_datetime(c)
        if op in ("after",):
            return pd.to_datetime(v) > pd.to_datetime(c)
        if op in ("not before",):
            return pd.to_datetime(v) >= pd.to_datetime(c)
        if op in ("not after",):
            return pd.to_datetime(v) <= pd.to_datetime(c)
    except Exception:
        return None

    return None  # unknown operator


# ─────────────────────────────────────────────────────────────────────────────
# Rule data classes
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class ConstantRule:
    test_name:        str
    test_field:       str
    operator:         str
    criteria_raw:     Any
    failure_category: str   # "Rejected" | "Suspect"
    failure_code:     str
    failure_code_def: str

    @property
    def criteria(self) -> Any:
        return _parse_criteria(self.criteria_raw)

    def is_complete(self, columns: List[str]) -> bool:
        return (
            bool(self.test_field)
            and bool(self.operator)
            and self.criteria_raw is not None
            and bool(self.failure_category)
            and self.test_field in columns
        )

    def acceptance_description(self) -> str:
        op  = self.operator.strip()
        val = str(self.criteria_raw).strip()
        if val.lower() in _TODAY_KEYWORDS:
            val = "date of data processing"
        return f"{self.test_field} {op} {val}"


@dataclass
class FieldRule:
    test_name:        str
    first_field:      str
    operator:         str
    second_field:     str
    fields:           str   # "First Field" | "Second Field" | "Both Fields"
    failure_category: str
    failure_code:     str
    failure_code_def: str

    def is_complete(self, columns: List[str]) -> bool:
        return (
            bool(self.first_field)
            and bool(self.operator)
            and bool(self.second_field)
            and bool(self.fields)
            and bool(self.failure_category)
            and self.first_field  in columns
            and self.second_field in columns
        )

    def acceptance_description(self) -> Tuple[str, str]:
        """Return (field_name, description) for each flagged field."""
        op   = self.operator.strip()
        desc = f"{self.first_field} {op} {self.second_field}"
        entries = []
        if self.fields.lower() in ("first field", "both fields"):
            entries.append((self.first_field, desc))
        if self.fields.lower() in ("second field", "both fields"):
            entries.append((self.second_field, desc))
        return entries


# ─────────────────────────────────────────────────────────────────────────────
# Results container
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class DQResults:
    df_flagged:        pd.DataFrame
    df_flags_summary:  pd.DataFrame
    df_criteria:       pd.DataFrame
    df_acceptance_rate: pd.DataFrame
    df_rru:            pd.DataFrame


# ─────────────────────────────────────────────────────────────────────────────
# Main evaluator
# ─────────────────────────────────────────────────────────────────────────────

def read_ruleset(ruleset_path: str = "QCRuleset.xlsx") -> Tuple[List[list], List[list]]:
    """
    Read the rule rows from a QCRuleset.xlsx workbook.

    Returns (constant_comparisons, field_comparisons): one list of cell
    values per row of the ConstantComparisons and FieldComparisons sheets
    (an empty list for a missing sheet), as passed to DQEvaluator.
    """
    sheets = []
    # Closed on exit; left open, it locks the workbook and Excel can't save over it
    with pd.ExcelFile(ruleset_path) as xls:
        for sheet in ("ConstantComparisons", "FieldComparisons"):
            if sheet in xls.sheet_names:
                df = pd.read_excel(xls, sheet_name=sheet, header=0)
                sheets.append([row.tolist() for _, row in df.iterrows()])
            else:
                sheets.append([])
    return sheets[0], sheets[1]


class DQEvaluator:
    """
    Apply a ruleset to any CSV file or DataFrame.

    Parameters
    ----------
    constant_comparisons, field_comparisons : list of row value lists
        The ConstantComparisons and FieldComparisons sheet rows, as returned
        by read_ruleset().
    """

    def __init__(self, constant_comparisons: List[list], field_comparisons: List[list]) -> None:
        self._constant_rules: List[ConstantRule] = []
        self._field_rules:    List[FieldRule]    = []
        self._build_rules(constant_comparisons, field_comparisons)

    # ── rule loading ──────────────────────────────────────────────────────────

    def _build_rules(self, constant_comparisons: List[list], field_comparisons: List[list]) -> None:
        # ConstantComparisons
        # Expected headers (by position, 0-indexed):
        #   0=TestName 1=TestField 2=connector 3=Operator 4=Criteria
        #   5=connector 6=FailureCategory 7=FailureCode 8=FailureCodeDef
        for row in constant_comparisons:
            vals = list(row)
            while len(vals) < 9:
                vals.append(None)
            self._constant_rules.append(ConstantRule(
                test_name        = str(vals[0]) if pd.notna(vals[0]) else "",
                test_field       = str(vals[1]).strip() if pd.notna(vals[1]) else "",
                operator         = str(vals[3]).strip().lower() if pd.notna(vals[3]) else "",
                criteria_raw     = vals[4] if pd.notna(vals[4]) else None,
                failure_category = str(vals[6]).strip() if pd.notna(vals[6]) else "",
                failure_code     = str(vals[7]).strip() if pd.notna(vals[7]) else "",
                failure_code_def = str(vals[8]).strip() if pd.notna(vals[8]) else "",
            ))

        # FieldComparisons
        # Expected headers (by position, 0-indexed):
        #   0=TestName 1=FirstField 2=connector 3=Operator 4=SecondField
        #   5=connector 6=Fields 7=connector 8=FailureCategory
        #   9=FailureCode 10=FailureCodeDef
        for row in field_comparisons:
            vals = list(row)
            while len(vals) < 11:
                vals.append(None)
            self._field_rules.append(FieldRule(
                test_name        = str(vals[0]) if pd.notna(vals[0]) else "",
                first_field      = str(vals[1]).strip() if pd.notna(vals[1]) else "",
                operator         = str(vals[3]).strip().lower() if pd.notna(vals[3]) else "",
                second_field     = str(vals[4]).strip() if pd.notna(vals[4]) else "",
                fields           = str(vals[6]).strip() if pd.notna(vals[6]) else "",
                failure_category = str(vals[8]).strip() if pd.notna(vals[8]) else "",
                failure_code     = str(vals[9]).strip() if pd.notna(vals[9]) else "",
                failure_code_def = str(vals[10]).strip() if pd.notna(vals[10]) else "",
            ))

    # ── evaluation entry point ────────────────────────────────────────────────

    def evaluate(self,
                 data,
                 source_file: str = "",
                 timeseries: bool = False,
                 date_time_col: Optional[str] = None,
                 interval: str = "D",
                 **read_csv_kwargs) -> DQResults:
        """
        Evaluate a dataset against the loaded ruleset.

        Parameters
        ----------
        data          : either a file path (str) to a CSV, or a
                        pandas DataFrame.  When a file path is given,
                        *source_file* defaults to its basename and any
                        extra keyword arguments are forwarded to
                        ``pd.read_csv()``.
        source_file   : label stored in the SourceFile column of
                        df_acceptance_rate and df_rru.  Defaults to the
                        CSV basename when *data* is a path, or "" when
                        *data* is a DataFrame (override as needed).
        timeseries    : if True, compute non-sampled interval gaps (NS)
                        in df_rru using *date_time_col* and *interval*.
        date_time_col : column name holding the timestamp (required when
                        timeseries=True).
        interval      : sampling frequency when timeseries=True.
                        Accepted values (case-insensitive):
                          A  – annually
                          M  – monthly
                          D  – daily          (default)
                          H  – hourly
                          T  – minutes
                          S  – seconds
                        Note: use "T" for minutes to avoid ambiguity
                        with "M" (monthly).  Both "T" and "min" are
                        accepted.

        Returns a :class:`DQResults` object with five DataFrames.
        """
        import os
        if isinstance(data, pd.DataFrame):
            df = data
            # Use caller-supplied source_file; default stays ""
        else:
            df = pd.read_csv(data, **read_csv_kwargs)
            if not source_file:
                source_file = os.path.basename(data)
        columns   = list(df.columns)
        n_rows    = len(df)

        # Per-field accumulators
        # field → list of per-row [flag, failure_codes, failure_annotations]
        # entries, where failure_codes/failure_annotations are lists (joined
        # into ", "-separated strings only when df_flagged is assembled).
        # flag : "" (not yet evaluated -- missing input or an unevaluable
        # rule/criteria; renders as blank, never shown to the user) | "A" | "R" | "S"
        FieldAcc  = Dict[str, List[List[Any]]]
        field_acc: Dict[str, List[List[Any]]] = {}

        def _ensure(fld: str):
            if fld not in field_acc:
                field_acc[fld] = [["", [], []] for _ in range(n_rows)]

        def _update(fld: str, idx: int, new_flag: str, code: str, annotation: str = ""):
            cur_flag, cur_codes, cur_annotations = field_acc[fld][idx]
            # Merge flag by precedence
            merged = cur_flag if _rank(cur_flag) >= _rank(new_flag) else new_flag
            # Append failure code/annotation (only when flag is not A)
            if new_flag not in ("A",):
                if code and code not in cur_codes:
                    cur_codes.append(code)
                if annotation and annotation not in cur_annotations:
                    cur_annotations.append(annotation)
            field_acc[fld][idx] = [merged, cur_codes, cur_annotations]

        criteria_rows: List[Dict] = []

        # ── constant comparison rules ──────────────────────────────────────────
        for rule in self._constant_rules:
            if not rule.is_complete(columns):
                continue

            fld = rule.test_field
            _ensure(fld)
            criteria_rows.append({
                "SourceFile":            source_file,
                "Measure":               fld,
                "Acceptance Criteria": rule.acceptance_description(),
            })

            for idx, raw_val in enumerate(df[fld]):
                is_null = raw_val is None or (
                    isinstance(raw_val, float) and np.isnan(raw_val)
                ) or pd.isna(raw_val)
                if is_null:
                    continue  # no flag/code/annotation for missing values

                try:
                    result = _apply_operator(raw_val, rule.operator, rule.criteria)
                except Exception:
                    result = None

                if result is None:
                    continue  # rule couldn't be evaluated for this value -- leave unflagged
                elif result:
                    _update(fld, idx, "A", rule.failure_code, rule.failure_code_def)
                else:
                    flag = "R" if rule.failure_category.lower() == "rejected" else "S"
                    _update(fld, idx, flag, rule.failure_code, rule.failure_code_def)

        # ── field comparison rules ─────────────────────────────────────────────
        for rule in self._field_rules:
            if not rule.is_complete(columns):
                continue

            flagged_fields = rule.acceptance_description()
            for fld, desc in flagged_fields:
                _ensure(fld)
                criteria_rows.append({
                    "SourceFile":            source_file,
                    "Measure":               fld,
                    "Acceptance Criteria": desc,
                })

            for idx in range(n_rows):
                v1 = df[rule.first_field].iloc[idx]
                v2 = df[rule.second_field].iloc[idx]
                v1_null = v1 is None or (isinstance(v1, float) and np.isnan(v1)) or pd.isna(v1)
                v2_null = v2 is None or (isinstance(v2, float) and np.isnan(v2)) or pd.isna(v2)

                if v1_null or v2_null:
                    continue  # no flag/code/annotation for missing values

                try:
                    result = _apply_operator(v1, rule.operator, v2)
                except Exception:
                    result = None

                if result is None:
                    continue  # rule couldn't be evaluated for this pair -- leave unflagged
                elif result:
                    flag_val = "A"
                else:
                    flag_val = "R" if rule.failure_category.lower() == "rejected" else "S"

                for fld, _ in flagged_fields:
                    _update(fld, idx, flag_val, rule.failure_code, rule.failure_code_def)

        # ── determine which fields have any failure codes/annotations defined
        # in the ruleset ──────────────────────────────────────────────────────
        fields_with_codes: set = set()
        fields_with_annotations: set = set()
        for rule in self._constant_rules:
            if rule.test_field not in field_acc:
                continue
            if rule.failure_code:
                fields_with_codes.add(rule.test_field)
            if rule.failure_code_def:
                fields_with_annotations.add(rule.test_field)
        for rule in self._field_rules:
            for fld, _ in rule.acceptance_description():
                if fld not in field_acc:
                    continue
                if rule.failure_code:
                    fields_with_codes.add(fld)
                if rule.failure_code_def:
                    fields_with_annotations.add(fld)

        # ── identify fields that have at least one R/S (i.e. actually failed)
        # flag ──────────────────────────────────────────────────────────────
        # Only these fields will receive *_flag (and *_flagcode/*_flagannotation)
        # columns in df_flagged. Fields where every evaluated row passed (and/or
        # some rows were missing/unevaluable) are omitted entirely.
        fields_with_failures: set = {
            fld for fld, rows in field_acc.items()
            if any(flag in ("R", "S") for flag, _, _ in rows)
        }

        # ── assemble df_flagged ───────────────────────────────────────────────
        # Build in original column order, inserting *_flag immediately after
        # each tested field, then *_flagcode and *_flagannotation only when
        # failure codes/definitions exist for that field in the ruleset.
        # *_flag columns are only added for fields that have at least one
        # R/S (failed) result; all-passing/all-missing fields are left as-is.
        new_cols: List[Tuple[str, pd.Series]] = []
        for col in columns:
            new_cols.append((col, df[col].copy()))
            if col in fields_with_failures:
                flags = [row[0] for row in field_acc[col]]
                codes = [", ".join(row[1]) for row in field_acc[col]]
                annotations = [", ".join(row[2]) for row in field_acc[col]]
                new_cols.append((f"{col}_flag", pd.Series(flags, name=f"{col}_flag")))
                if col in fields_with_codes:
                    new_cols.append((f"{col}_flagcode", pd.Series(codes, name=f"{col}_flagcode")))
                if col in fields_with_annotations:
                    new_cols.append((f"{col}_flagannotation", pd.Series(annotations, name=f"{col}_flagannotation")))

        df_flagged = pd.DataFrame({name: series for name, series in new_cols})

        # ── df_flags_summary ───────────────────────────────────────────────────
        # One row per unique (Field Tested, Field Value, Flag, Flag Code,
        # Annotation) combination found across all tested fields, restricted to
        # R/S flags only. This is the table meant to guide corrections -- 'A'
        # (accepted) rows and missing/unevaluable (blank) rows are never included.
        summary_frames: List[pd.DataFrame] = []
        for col in fields_with_failures:
            flag_col  = f"{col}_flag"
            code_col  = f"{col}_flagcode"       if col in fields_with_codes       else None
            annot_col = f"{col}_flagannotation" if col in fields_with_annotations else None

            sub = pd.DataFrame({
                "Field Tested": col,
                "Field Value":  df_flagged[col],
                "Flag":         df_flagged[flag_col],
                "Flag Code":    df_flagged[code_col]  if code_col  else "",
                "Annotation":   df_flagged[annot_col] if annot_col else "",
            })
            sub = sub[sub["Flag"].isin(["R", "S"])]
            if sub.empty:
                continue

            summary_frames.append(
                sub.groupby(
                    ["Field Tested", "Field Value", "Flag", "Flag Code", "Annotation"],
                    dropna=False,
                )
                .size()
                .reset_index(name="Count")
            )

        df_flags_summary = (
            pd.concat(summary_frames, ignore_index=True)
            if summary_frames
            else pd.DataFrame(columns=[
                "Field Tested", "Field Value", "Flag", "Flag Code", "Annotation", "Count"
            ])
        )

        # ── df_criteria ───────────────────────────────────────────────────────
        # Includes SourceFile (like df_acceptance_rate/df_rru below) so that
        # ResultsStore.add()'s cross-dataset drop_duplicates() can't collapse
        # two different datasets' identical Measure/Acceptance Criteria rows
        # into one -- only genuine same-dataset duplicates share a SourceFile.
        df_criteria = (
            pd.DataFrame(criteria_rows)
            .drop_duplicates()
            .reset_index(drop=True)
        ) if criteria_rows else pd.DataFrame(columns=["SourceFile", "Measure", "Acceptance Criteria"])

        # ── df_acceptance_rate ────────────────────────────────────────────────
        acc_rows = []
        for fld in field_acc:
            flags = [t[0] for t in field_acc[fld]]
            # Observations = rows that were actually evaluated (excludes the
            # blank "" placeholder left on missing/unevaluable rows)
            obs   = sum(1 for f in flags if f != "")
            cnt_a = flags.count("A")
            cnt_r = flags.count("R")
            cnt_s = flags.count("S")
            cnt_c = flags.count("C")
            rate  = (cnt_a + cnt_c) / obs if obs > 0 else float("nan")
            acc_rows.append({
                "SourceFile":     source_file,
                "Measure":        fld,
                "Observations":   obs,
                "A":              cnt_a,
                "C":              cnt_c,
                "R":              cnt_r,
                "S":              cnt_s,
                "AcceptanceRate": rate,
            })
        df_acceptance_rate = pd.DataFrame(acc_rows) if acc_rows else pd.DataFrame(
            columns=["SourceFile", "Measure", "Observations", "A", "C", "R", "S", "AcceptanceRate"]
        )

        # ── compute NS (non-sampled intervals) when timeseries=True ─────────────
        # NS = count of calendar periods (at the chosen granularity) that fall
        # between the first and last observed timestamp, inclusive of both
        # ends, for which there is no observation in the data.
        #
        # We do this entirely with pandas Period objects rather than raw
        # Timestamps. This matters: pd.date_range(start=ts.min(), end=ts.max(),
        # freq=...) anchors on the *exact* time-of-day of ts.min(), so if
        # ts.min() and ts.max() don't share the same time-of-day (very common
        # with real sensor/recorder data), the generated range silently drops
        # or shifts a boundary period and no longer lines up with the floored
        # actual timestamps used for comparison -- producing badly wrong (in
        # bad cases, wildly overstated) NS counts. Period objects sidestep
        # this: two timestamps that fall on the same calendar day/hour/etc.
        # always map to the same Period, regardless of time-of-day, and
        # period_range is unambiguously inclusive of both endpoints.
        ns_count: int = 0
        if timeseries and date_time_col and date_time_col in df.columns:
            # Normalise interval alias to a pandas Period frequency
            _period_freq_map = {
                "a": "Y", "m": "M", "d": "D",
                "h": "h", "t": "min", "min": "min", "s": "s",
            }
            period_freq = _period_freq_map.get(interval.strip().lower(), "D")
            try:
                ts = pd.to_datetime(df[date_time_col], errors="coerce").dropna()
                if len(ts) >= 2:
                    ts_periods = pd.PeriodIndex(ts, freq=period_freq)
                    full_period_range = pd.period_range(
                        start=ts_periods.min(), end=ts_periods.max(), freq=period_freq
                    )
                    ns_count = len(set(full_period_range) - set(ts_periods))
            except Exception:
                ns_count = 0

        # ── df_rru ────────────────────────────────────────────────────────────
        # RRU = AC / (AC+RS+NS+M), where AC = A+C and RS = R+S.
        rru_rows = []
        for fld in field_acc:
            flags   = [t[0] for t in field_acc[fld]]
            cnt_a   = flags.count("A")
            cnt_c   = flags.count("C")
            cnt_r   = flags.count("R")
            cnt_s   = flags.count("S")
            # M = missing/unevaluable rows, i.e. the blank "" placeholder that
            # was never overwritten by a real A/R/S verdict.
            cnt_m   = flags.count("")
            cnt_ac  = cnt_a + cnt_c
            cnt_rs  = cnt_r + cnt_s
            if timeseries:
                total   = cnt_ac + cnt_rs + ns_count + cnt_m
                rru_val = cnt_ac / total if total > 0 else float("nan")
                rru_rows.append({
                    "SourceFile": source_file,
                    "Measure":      fld,
                    "TotalCases": total,
                    "AC":         cnt_ac,
                    "RS":         cnt_rs,
                    "NS":         ns_count,
                    "M":          cnt_m,
                    "RRU":        rru_val,
                })
            else:
                total   = cnt_ac + cnt_rs + cnt_m
                rru_val = cnt_ac / total if total > 0 else float("nan")
                rru_rows.append({
                    "SourceFile": source_file,
                    "Measure":      fld,
                    "TotalCases": total,
                    "AC":         cnt_ac,
                    "RS":         cnt_rs,
                    "M":          cnt_m,
                    "RRU":        rru_val,
                })
        if timeseries:
            empty_cols = ["SourceFile", "Measure", "TotalCases", "AC", "RS", "NS", "M", "RRU"]
        else:
            empty_cols = ["SourceFile", "Measure", "TotalCases", "AC", "RS", "M", "RRU"]
        df_rru = pd.DataFrame(rru_rows) if rru_rows else pd.DataFrame(columns=empty_cols)

        if field_acc:
            all_flags = [row[0] for rows in field_acc.values() for row in rows]
            n_fields = len(field_acc)
            processing_log.record(
                "dq_rules",
                PROCESSING_DESCRIPTION,
                f"{n_fields} field{'s' if n_fields != 1 else ''} evaluated, "
                f"{len(fields_with_failures)} flagged; {all_flags.count('R'):,} R and "
                f"{all_flags.count('S'):,} S values",
            )
        if field_acc and timeseries and date_time_col and date_time_col in df.columns:
            processing_log.record(
                "dq_rules:timeseries",
                TIMESERIES_DESCRIPTION,
                f"{ns_count:,} {_INTERVAL_LABELS.get(period_freq, period_freq)} "
                f"interval{'s' if ns_count != 1 else ''} not sampled, based on {date_time_col}",
            )

        return DQResults(
            df_flagged         = df_flagged,
            df_flags_summary   = df_flags_summary,
            df_criteria        = df_criteria,
            df_acceptance_rate = df_acceptance_rate,
            df_rru             = df_rru,
        )


# ─────────────────────────────────────────────────────────────────────────────
# Convenience wrapper – call as a plain function
# ─────────────────────────────────────────────────────────────────────────────

def run_dq(data,
           ruleset_path: str = "QCRuleset.xlsx",
           source_file: str = "",
           timeseries: bool = False,
           date_time_col: Optional[str] = None,
           interval: str = "D",
           **read_csv_kwargs) -> DQResults:
    """
    Shorthand for::

        DQEvaluator(*read_ruleset(ruleset_path)).evaluate(data, ...)

    *data* may be a CSV file path (str) or a pandas DataFrame.

    Returns a :class:`DQResults` with:
      .df_flagged          – original data + *_flag / *_flagcode /
                             *_flagannotation columns (only for fields with
                             at least one R/S result)
      .df_flags_summary    – one row per unique Field Tested/Field Value/Flag/
                             Flag Code/Annotation combination, R/S only, with
                             a Count column (the table meant to guide corrections)
      .df_criteria         – rules applied (Field + Acceptance Criteria)
      .df_acceptance_rate  – per-field A/R/S counts and acceptance rate
      .df_rru              – per-field response/record rate (+ NS when
                             timeseries=True)
    """
    return DQEvaluator(*read_ruleset(ruleset_path)).evaluate(
        data,
        source_file=source_file,
        timeseries=timeseries,
        date_time_col=date_time_col,
        interval=interval,
        **read_csv_kwargs,
    )


# ─────────────────────────────────────────────────────────────────────────────
# CLI
# ─────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import sys
    import argparse

    parser = argparse.ArgumentParser(
        description="Run data-quality evaluation on a CSV file."
    )
    parser.add_argument("csv_file",    help="Path to input CSV file.")
    parser.add_argument(
        "--ruleset", default="QCRuleset.xlsx",
        help="Path to QCRuleset.xlsx (default: QCRuleset.xlsx in current directory)."
    )
    parser.add_argument(
        "--output", default=None,
        help="Optional path to write results as an Excel workbook."
    )
    args = parser.parse_args()

    results = run_dq(args.csv_file, ruleset_path=args.ruleset)

    print("\n── df_criteria ──────────────────────────────────────")
    print(results.df_criteria.to_string(index=False))

    print("\n── df_acceptance_rate ───────────────────────────────")
    print(results.df_acceptance_rate.to_string(index=False))

    print("\n── df_rru ───────────────────────────────────────────")
    print(results.df_rru.to_string(index=False))

    print("\n── df_flags_summary ──────────────────────────────────")
    print(results.df_flags_summary.to_string(index=False))

    print("\n── df_flagged (first 10 rows) ───────────────────────")
    print(results.df_flagged.head(10).to_string(index=False))

    if args.output:
        with pd.ExcelWriter(args.output, engine="openpyxl") as writer:
            results.df_flagged.to_excel(        writer, sheet_name="Flagged",         index=False)
            results.df_flags_summary.to_excel(  writer, sheet_name="FlagsSummary",     index=False)
            results.df_criteria.to_excel(        writer, sheet_name="Criteria",        index=False)
            results.df_acceptance_rate.to_excel( writer, sheet_name="AcceptanceRate",  index=False)
            results.df_rru.to_excel(             writer, sheet_name="RRU",             index=False)
        print(f"\nResults written to: {args.output}")