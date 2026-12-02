"""
Data Type Fixer and Standardizer
Automatically detects intended data types, standardizes formats,
and converts columns to proper types with detailed reporting.

Type conversions never discard data: a column is only converted to a new
type if every genuine (non-blank) value converts successfully. Values that
are null or contain only whitespace are treated as blank, not real data,
so they don't block conversion. If any other value would be lost (turned
into NaN/NaT) by a conversion, that conversion is rejected and the column
is left exactly as it was.
"""

import re
import pandas as pd
import numpy as np
from typing import Dict, List, Optional, Tuple, Any
from dataclasses import dataclass
from datetime import datetime

try:
    from qckit import processing_log
except ImportError:
    # Run directly as a script, so the repo root isn't on sys.path yet.
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from qckit import processing_log

PROCESSING_DESCRIPTION = (
    "Field data types were inferred from their contents, and fields were converted to numeric, "
    "integer, date/time, or true/false types only where every value converted without loss; "
    "all other fields were kept as text"
)

# Plain-language names for target types, for the processing log
_TYPE_LABELS = {
    'numeric': 'numeric', 'integer': 'integer', 'percentage': 'numeric (from percentages)',
    'boolean': 'true/false', 'datetime': 'date/time',
}

@dataclass
class ConversionResult:
    column: str
    original_dtype: str
    new_dtype: str
    conversion_success: int
    conversion_failed: int
    failed_values: List[Any]
    converted: bool = True

class DataTypeFixer:
    # Common date formats to try
    DATE_FORMATS = [
        '%Y-%m-%d', '%d-%m-%Y', '%m-%d-%Y',
        '%Y/%m/%d', '%d/%m/%Y', '%m/%d/%Y',
        '%Y-%m-%d %H:%M:%S', '%d-%m-%Y %H:%M:%S',
        '%b %d, %Y', '%B %d, %Y', '%d %b %Y', '%d %B %Y',
        '%Y%m%d', '%m%d%Y'
    ]

    # Boolean mappings
    BOOL_MAPPINGS = {
        'true': True, 'false': False,
        'yes': True, 'no': False,
        'y': True, 'n': False,
        '1': True, '0': False,
        't': True, 'f': False,
        'on': True, 'off': False
    }

    # Max number of values inspected when inferring a column's type. Values
    # are spread evenly across the *entire* column rather than just the
    # first N rows, so a pattern that only shows up later in the data (e.g.
    # alphanumeric IDs like "116a" mixed in after purely numeric IDs) isn't
    # missed and doesn't lead to a bad type inference.
    INFERENCE_SAMPLE_SIZE = 500

    # Matches a numeric-looking string whose leading zero is significant,
    # e.g. "0123" or "007.5" (a zip code, ID, etc.) as opposed to "0" or
    # "0.5" where the leading zero carries no extra information.
    _LEADING_ZERO_RE = re.compile(r'^0\d')

    # A time of day with no date, e.g. "02:20:00" or "2:20 PM". pandas parses
    # these as today's date at that time, which invents a date and makes the
    # output change from one day to the next, so they stay as text.
    _TIME_ONLY_RE = re.compile(r'^\d{1,2}:\d{2}(:\d{2}(\.\d+)?)?(\s?[AaPp]\.?[Mm]\.?)?$')

    def __init__(self, df: pd.DataFrame):
        self.df = df.copy()
        self.results: List[ConversionResult] = []

    @staticmethod
    def _is_blank(series: pd.Series) -> pd.Series:
        """True for values that are null or strings containing only
        whitespace. Blank-looking values haven't been through TextCleaner
        yet at this point in the pipeline, so they still show up as
        literal whitespace strings rather than NaN - without this, they'd
        be treated as real data that a type conversion "loses" (turns to
        null), which blocks conversion of the entire column even when
        every genuine value converts cleanly."""
        if pd.api.types.is_object_dtype(series) or pd.api.types.is_string_dtype(series):
            return series.isna() | (series.astype(str).str.strip() == '')
        return series.isna()

    def _representative_sample(self, col: str) -> pd.Series:
        """Sample values spread across the full column, not just the head."""
        series = self.df[col]
        non_blank = series[~self._is_blank(series)]
        if len(non_blank) <= self.INFERENCE_SAMPLE_SIZE:
            return non_blank
        positions = np.linspace(0, len(non_blank) - 1, self.INFERENCE_SAMPLE_SIZE).astype(int)
        return non_blank.iloc[positions]

    def infer_types(self) -> pd.DataFrame:
        """Analyze each column and infer the intended data type."""
        analysis = []
        for col in self.df.columns:
            sample = self._representative_sample(col)
            candidate = self._infer_column_type(sample)
            inferred = self._safe_type_for_column(col, candidate)
            analysis.append({
                'column': col,
                'current_dtype': str(self.df[col].dtype),
                'inferred_dtype': inferred,
                'sample_values': sample.head(3).tolist(),
                'null_count': self.df[col].isna().sum()
            })
        return pd.DataFrame(analysis)

    def _infer_column_type(self, sample: pd.Series) -> str:
        """Infer the intended type from sample values."""
        if sample.empty:
            return 'unknown'

        str_sample = sample.astype(str).str.lower().str.strip()

        # Check for boolean
        bool_matches = str_sample.isin(self.BOOL_MAPPINGS.keys()).sum()
        if bool_matches / len(sample) > 0.9:
            return 'boolean'

        # Check for numeric (including currency/formatted numbers)
        numeric_pattern = r'^[\$€£¥]?[\s]?[-+]?[\d,]+\.?\d*%?$'
        numeric_matches = str_sample.str.match(numeric_pattern, na=False).sum()
        if numeric_matches / len(sample) > 0.8:
            if any('%' in str(v) for v in sample):
                return 'percentage'
            # Whole numbers written without a decimal point (e.g. counts,
            # years) become nullable integers, so blanks in the column don't
            # force a float type that writes 1 as "1.0".
            if str_sample.str.match(r'^[\$€£¥]?\s?[-+]?[\d,]+$', na=False).all():
                return 'integer'
            return 'numeric'

        # Check for datetime
        date_matches = 0
        checked = sample.head(20)
        for val in checked:
            if self._try_parse_date(str(val)):
                date_matches += 1
        if date_matches / len(checked) > 0.7:
            return 'datetime'

        # Check for integer-like strings
        int_matches = str_sample.str.match(r'^-?\d+$', na=False).sum()
        if int_matches / len(sample) > 0.9:
            return 'integer'

        return 'string'

    def _try_parse_date(self, value: str) -> Optional[datetime]:
        """Try to parse a string as a date using multiple formats. A time of
        day on its own isn't a date (see _TIME_ONLY_RE)."""
        if not isinstance(value, str) or self._TIME_ONLY_RE.match(value.strip()):
            return None
        for fmt in self.DATE_FORMATS:
            try:
                return datetime.strptime(value.strip(), fmt)
            except (ValueError, AttributeError):
                continue
        # Try pandas parser as fallback
        try:
            return pd.to_datetime(value, format='mixed')
        except Exception:
            return None

    def _has_leading_zero(self, value: str) -> bool:
        """True if a numeric-looking string has a significant leading
        zero, e.g. "0123" or "007.5" (zip codes, IDs, etc.). "0" and
        "0.5" don't count - their leading zero carries no information
        and converting them numerically loses nothing."""
        stripped = re.sub(r'^[\$€£¥]\s?', '', value.strip()).lstrip('+-')
        return bool(self._LEADING_ZERO_RE.match(stripped))

    def _safe_type_for_column(self, col: str, candidate: str) -> str:
        """Downgrade a candidate type to 'string' if applying it to the
        full column would turn any genuine (non-blank) value into null, or
        would silently drop a significant leading zero (e.g. "0123" ->
        123). Inference should never claim a type that can't actually be
        applied without losing data (e.g. a mostly-numeric ID column
        with a handful of alphanumeric values, like "116a", is a string
        column - not a numeric one with bad rows). Whitespace-only values
        don't count as data being lost - see _is_blank.

        An 'integer' candidate that fails on the full column (e.g. a "2.5"
        outside the inference sample) falls back to 'numeric' before
        'string'."""
        if candidate in ('string', 'unknown'):
            return candidate
        if candidate in ('numeric', 'integer', 'percentage'):
            non_null_str = self.df[col].dropna().astype(str)
            if non_null_str.apply(self._has_leading_zero).any():
                return 'string'
        if self._converts_without_loss(col, candidate):
            return candidate
        if candidate == 'integer' and self._converts_without_loss(col, 'numeric'):
            return 'numeric'
        return 'string'

    def _converts_without_loss(self, col: str, target_type: str) -> bool:
        """True if converting the full column to target_type turns no
        genuine (non-blank) value into null."""
        series = self.df[col]
        try:
            converted = self._apply_conversion(series, target_type)
        except Exception:
            return False
        return not (~self._is_blank(series) & converted.isna()).any()

    def fix_types(
        self,
        type_mapping: Optional[Dict[str, str]] = None,
        auto_detect: bool = True,
        coerce_errors: bool = True
    ) -> pd.DataFrame:
        """
        Convert columns to appropriate data types.

        A column is only ever converted if every one of its genuine
        (non-blank) values converts successfully - conversions are never
        allowed to turn real data into nulls, regardless of how confident
        the type inference was. Whitespace-only values are treated as
        blank, not real data, so they don't block conversion.

        Args:
            type_mapping: Dict mapping column names to target types
            auto_detect: If True, automatically detect types for unmapped columns
            coerce_errors: If True (default), a column whose values can't all
                be converted is left unchanged and the failure is recorded in
                the report. If False, a ValueError is raised instead.
        """
        type_mapping = type_mapping or {}
        converted_by_type: Dict[str, List[str]] = {}  # for the processing log

        for col in self.df.columns:
            original_dtype = str(self.df[col].dtype)

            # Determine target type
            if col in type_mapping:
                target_type = type_mapping[col]
            elif auto_detect:
                sample = self._representative_sample(col)
                candidate = self._infer_column_type(sample)
                target_type = self._safe_type_for_column(col, candidate)
            else:
                continue

            # Apply conversion
            success, failed, failed_vals, converted = self._convert_column(col, target_type, coerce_errors)

            self.results.append(ConversionResult(
                column=col,
                original_dtype=original_dtype,
                new_dtype=str(self.df[col].dtype),
                conversion_success=success,
                conversion_failed=failed,
                failed_values=failed_vals[:10],  # Keep first 10 failed values
                converted=converted
            ))
            if converted and target_type in _TYPE_LABELS:
                converted_by_type.setdefault(_TYPE_LABELS[target_type], []).append(col)

        detail = ", ".join(f"{len(cols)} {label}" for label, cols in converted_by_type.items())
        processing_log.record("fix_types", PROCESSING_DESCRIPTION, detail or "none converted")
        return self.df

    def _convert_column(
        self, col: str, target_type: str, coerce: bool
    ) -> Tuple[int, int, List, bool]:
        """Attempt to convert a single column to the target type.

        The conversion is computed on a copy first and only committed to
        self.df if it doesn't turn any genuine (non-blank) original value
        into a null value. If it would, the column is left completely
        untouched - no partial conversion, no dropped values. Whitespace-
        only values are treated as blank rather than real data - see
        _is_blank - so they don't block conversion of an otherwise-clean
        column; they end up null as a side effect of the conversion.
        """
        original = self.df[col]
        blank = self._is_blank(original)

        try:
            converted_series = self._apply_conversion(original, target_type)
        except Exception:
            # Target type genuinely doesn't apply to this column (e.g. an
            # Int64 cast on values with a fractional part). Leave the
            # column untouched rather than risk a partial conversion.
            non_blank = original[~blank]
            return 0, len(non_blank), non_blank.tolist()[:10], False

        failed_mask = ~blank & converted_series.isna()
        failed_values = original[failed_mask].tolist()

        if failed_values:
            if not coerce:
                raise ValueError(
                    f"Column '{col}' cannot be fully converted to '{target_type}': "
                    f"{len(failed_values)} value(s) would be lost, e.g. {failed_values[:5]}"
                )
            # Refuse the conversion outright - do not drop data.
            return 0, len(failed_values), failed_values[:10], False

        self.df[col] = converted_series
        success = int((~blank).sum())
        return success, 0, [], True

    def _apply_conversion(self, series: pd.Series, target_type: str) -> pd.Series:
        """Compute a converted version of series without mutating self.df."""
        if target_type == 'numeric':
            return self._to_numeric(series)
        elif target_type == 'integer':
            return self._to_integer(series)
        elif target_type == 'percentage':
            return self._to_percentage(series)
        elif target_type == 'boolean':
            return self._to_boolean(series)
        elif target_type == 'datetime':
            return self._to_datetime(series)
        elif target_type == 'string':
            converted = series.astype(str)
            return converted.mask(series.isna(), np.nan)
        else:
            raise ValueError(f"Unknown target type: {target_type}")

    def _to_numeric(self, series: pd.Series) -> pd.Series:
        """Convert to numeric, handling currency symbols and commas."""
        cleaned = series.astype(str).str.replace(r'[\$€£¥,\s]', '', regex=True)
        return pd.to_numeric(cleaned, errors='coerce')

    def _to_integer(self, series: pd.Series) -> pd.Series:
        """Convert to integer type. Values with a fractional part can't be
        represented as an integer without losing precision, so they're
        treated as null here and caught by the no-data-loss check."""
        numeric = self._to_numeric(series)
        fractional = numeric.notna() & (numeric % 1 != 0)
        numeric = numeric.mask(fractional, np.nan)
        return numeric.astype('Int64')  # Nullable integer

    def _to_percentage(self, series: pd.Series) -> pd.Series:
        """Convert percentage strings to decimal values."""
        def parse_pct(val):
            if pd.isna(val):
                return np.nan
            val = str(val).strip()
            try:
                if '%' in val:
                    return float(val.replace('%', '').replace(',', '')) / 100
                return float(val.replace(',', ''))
            except ValueError:
                return np.nan
        return series.apply(parse_pct)

    def _to_boolean(self, series: pd.Series) -> pd.Series:
        """Convert to boolean using common mappings."""
        def parse_bool(val):
            if pd.isna(val):
                return pd.NA
            return self.BOOL_MAPPINGS.get(str(val).lower().strip(), pd.NA)
        return series.apply(parse_bool).astype('boolean')

    def _to_datetime(self, series: pd.Series) -> pd.Series:
        """Convert to datetime trying multiple formats."""
        return pd.to_datetime(series, format='mixed', errors='coerce')

    def get_report(self) -> pd.DataFrame:
        """Get conversion report as DataFrame."""
        report_data = []
        for r in self.results:
            report_data.append({
                'column': r.column,
                'original_dtype': r.original_dtype,
                'new_dtype': r.new_dtype,
                'converted': r.converted,
                'success_count': r.conversion_success,
                'failed_count': r.conversion_failed,
                'sample_failures': str(r.failed_values) if r.failed_values else None
            })
        return pd.DataFrame(report_data)


# Example usage
if __name__ == "__main__":
    # Create sample data with messy types
    df = pd.DataFrame({
        'idnum': ['1', '2', '3', '4', '116a', '116b'],
        'price': ['$1,234.56', '$999.00', '2500', '$45.99', 'N/A', '$10.00'],
        'quantity': ['100', '50', '75', '200', '30', '40'],
        'is_active': ['Yes', 'No', 'Y', 'N', 'true', 'false'],
        'discount': ['10%', '25%', '5%', '15%', '0%', '20%'],
        'created_date': ['2024-01-15', '15/02/2024', 'Jan 20, 2024', '2024-03-01', '03-15-2024', '2024-04-01'],
        'rating': ['4.5', '3.8', '5.0', '4.2', 'four', '3.0']
    })

    print("Original Data:")
    print(df)
    print("\nOriginal Data Types:")
    print(df.dtypes)
    print("\n" + "="*60 + "\n")

    fixer = DataTypeFixer(df)

    # Infer types
    print("Type Inference:")
    print(fixer.infer_types())
    print("\n" + "="*60 + "\n")

    # Fix types automatically
    fixed_df = fixer.fix_types(auto_detect=True, coerce_errors=True)

    print("Fixed Data:")
    print(fixed_df)
    print("\nFixed Data Types:")
    print(fixed_df.dtypes)
    print("\n" + "="*60 + "\n")

    print("Conversion Report:")
    print(fixer.get_report())
