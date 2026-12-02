"""
DataFrame Tidier
Reshapes "wide" columns that hold repeated instances of the same kind of
observation (e.g. Pest1, Pest2, Pest3) into a single "long" column with one
row per non-empty value - the classic tidy-data melt/gather operation - and
reorders columns (move_columns).
"""

import numpy as np
import pandas as pd
from typing import List, Optional, Union

try:
    from qckit import processing_log
except ImportError:
    # Run directly as a script, so the repo root isn't on sys.path yet.
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from qckit import processing_log

PROCESSING_DESCRIPTION = (
    "Repeated fields holding the same kind of value were combined into a single field, "
    "with one record for each non-empty value"
)


def melt_repeated_columns(
    df: pd.DataFrame,
    value_cols: List[str],
    value_name: str,
    id_cols: Optional[Union[str, List[str]]] = None,
) -> pd.DataFrame:
    """
    Collapse several wide-format columns holding repeated instances of the
    same kind of value into a single tidy column, with one row per
    non-empty value. Blank/NaN values are dropped entirely, so a source
    row expands into zero, one, or several output rows depending on how
    many of its value_cols were actually populated.

    Example - given value_cols=['Pest1', 'Pest2', 'Pest3'],
    value_name='verbatimIdentification', id_cols='Proposal Number':

        Proposal Number | Pest1            | Pest2                  | Pest3
        ABLI-2015-001    | Aedes albopictus | Dermacentor variabilis |

    becomes:

        Proposal Number | verbatimIdentification
        ABLI-2015-001    | Aedes albopictus
        ABLI-2015-001    | Dermacentor variabilis

    Args:
        df: Source dataframe.
        value_cols: Columns to collapse, in the order their values should
            appear for a given row (e.g. ['Pest1', 'Pest2', 'Pest3']).
        value_name: Name of the resulting collapsed column.
        id_cols: Column(s) to carry through unchanged and repeat for each
            expanded row (e.g. 'Proposal Number'). If None (default), every
            column other than value_cols is treated as an id column and
            carried through.

    Returns:
        A new dataframe with value_cols replaced by a single value_name
        column. Row order preserves the original row order, then the
        given value_cols order, within each id.
    """
    missing = [c for c in value_cols if c not in df.columns]
    if missing:
        raise ValueError(f"value_cols not found in dataframe: {missing}")

    if id_cols is None:
        id_cols = [c for c in df.columns if c not in value_cols]
    elif isinstance(id_cols, str):
        id_cols = [id_cols]

    missing_id = [c for c in id_cols if c not in df.columns]
    if missing_id:
        raise ValueError(f"id_cols not found in dataframe: {missing_id}")

    working = df.reset_index(drop=True).reset_index().rename(columns={'index': '_row_order'})

    long_df = working.melt(
        id_vars=id_cols + ['_row_order'],
        value_vars=value_cols,
        var_name='_source_col',
        value_name=value_name,
    )

    # melt() groups its output by source column by default (all Pest1
    # values, then all Pest2 values, ...). Re-sort so rows instead follow
    # the original row order, then the given value_cols order within each
    # row - the order a reader would expect.
    long_df['_source_col'] = pd.Categorical(long_df['_source_col'], categories=value_cols, ordered=True)
    long_df = long_df.sort_values(['_row_order', '_source_col'])

    def _clean(value):
        if pd.isna(value):
            return np.nan
        value = str(value).strip()
        return value if value else np.nan

    long_df[value_name] = long_df[value_name].apply(_clean)
    long_df = long_df.dropna(subset=[value_name])
    long_df = long_df.drop(columns=['_row_order', '_source_col']).reset_index(drop=True)

    processing_log.record(
        "melt_repeated_columns",
        PROCESSING_DESCRIPTION,
        f"{', '.join(value_cols)} combined into {value_name}; {len(df):,} records became {len(long_df):,}",
    )
    return long_df


def move_columns(
    df: pd.DataFrame,
    columns: Union[str, List[str]],
    before: Optional[str] = None,
    after: Optional[str] = None,
) -> pd.DataFrame:
    """
    Move columns, kept in the given order, to sit just before or just after
    another column, or at the end if neither is given.

    Example: move_columns(df, ['siteName', 'siteType'], after='siteCode')

    Args:
        df: Source dataframe.
        columns: Column(s) to move.
        before: Column to place them immediately before.
        after: Column to place them immediately after.

    Returns:
        A new dataframe with the columns reordered.
    """
    if isinstance(columns, str):
        columns = [columns]
    if before is not None and after is not None:
        raise ValueError("Give either 'before' or 'after', not both")
    anchor = before if before is not None else after
    missing = [c for c in columns + ([anchor] if anchor is not None else []) if c not in df.columns]
    if missing:
        raise ValueError(f"Columns not found in dataframe: {missing}")
    if anchor in columns:
        raise ValueError(f"'{anchor}' can't be both moved and used as the anchor")

    rest = [c for c in df.columns if c not in columns]
    if anchor is None:
        at = len(rest)
    else:
        at = rest.index(anchor) + (0 if before is not None else 1)
    return df[rest[:at] + columns + rest[at:]]


# Example usage
if __name__ == "__main__":
    df = pd.DataFrame({
        'Proposal Number': ['ABLI-2013-001', 'ABLI-2013-003', 'ABLI-2015-001', 'ABLI-2015-003'],
        'Pest1': ['Dermacentor variabilis', 'Popillia japonica', 'Aedes albopictus', 'Ixodidae spp. (ticks)'],
        'Pest2': [np.nan, np.nan, 'Dermacentor variabilis', np.nan],
        'Pest3': [np.nan, np.nan, np.nan, np.nan],
    })

    print("Original Data:")
    print(df)
    print("\n" + "=" * 60 + "\n")

    tidy_df = melt_repeated_columns(
        df,
        value_cols=['Pest1', 'Pest2', 'Pest3'],
        value_name='verbatimIdentification',
        id_cols='Proposal Number',
    )

    print("Tidied Data:")
    print(tidy_df)
