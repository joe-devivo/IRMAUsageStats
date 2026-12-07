import pandas as pd
from typing import Any, Sequence, Tuple, Union

try:
    from qckit import processing_log
except ImportError:
    # Run directly as a script, so the repo root isn't on sys.path yet.
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from qckit import processing_log

PROCESSING_DESCRIPTION = (
    "Individual values identified as errors during review were manually corrected"
)

Trio = Tuple[str, Any, Any]  # (field, current_value, new_value)


def update_cell_value(
    df: pd.DataFrame,
    field: str = None,
    current_value: Any = None,
    new_value: Any = None,
    trios: Union[Sequence[Trio], None] = None,
    description: str = None,
) -> pd.DataFrame:
    """
    Update value(s) in a DataFrame where a cell currently matches current_value.
    Supports either a single (field, current_value, new_value) update, or a
    batch of updates passed as a list of trios.

    Parameters
    ----------
    df : pd.DataFrame
        The DataFrame to update (modified in place, and returned for convenience).
    field : str, optional
        Column name to update (single-update mode).
    current_value : Any, optional
        The value to search for within `field` (single-update mode).
    new_value : Any, optional
        The value to replace it with (single-update mode).
    trios : list of (field, current_value, new_value) tuples, optional
        Batch-update mode. If provided, `field`/`current_value`/`new_value`
        are ignored and each trio in the list is applied in order.
    description : str, optional
        Plain-language description of these corrections for the data release
        report, used in place of the stock "manually corrected" sentence (the
        per-field counts are still added). Calls with different descriptions
        get separate bullets.

    Returns
    -------
    pd.DataFrame
        The updated DataFrame.

    Raises
    ------
    KeyError
        If a given field is not a column in df.
    ValueError
        If neither a single trio nor `trios` is provided.
    """
    corrected = {}  # field -> number of values changed, for the processing log

    def _apply_single(f: str, cur: Any, new: Any) -> None:
        if f not in df.columns:
            raise KeyError(f"Column '{f}' not found in DataFrame. Available columns: {list(df.columns)}")

        mask = df[f] == cur
        n_matches = mask.sum()

        if n_matches == 0:
            print(f"No rows found where {f} == {cur!r}; nothing updated.")
        else:
            df.loc[mask, f] = new
            print(f"Updated {n_matches} row(s) where {f} == {cur!r} to {new!r}.")
            corrected[f] = corrected.get(f, 0) + int(n_matches)

    if trios is not None:
        for trio in trios:
            if len(trio) != 3:
                raise ValueError(f"Each trio must have exactly 3 elements (field, current_value, new_value); got {trio!r}")
            _apply_single(*trio)
    elif field is not None:
        _apply_single(field, current_value, new_value)
    else:
        raise ValueError("Must provide either field/current_value/new_value, or a list of trios.")

    if corrected:
        description = str(description).strip() if description is not None else ""
        processing_log.record(
            f"update_cell_value:{description}" if description else "update_cell_value",
            description or PROCESSING_DESCRIPTION,
            ", ".join(f"{n:,} in {f}" for f, n in corrected.items()),
        )

    return df
