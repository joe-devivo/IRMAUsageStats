import pandas as pd
from typing import Sequence

REDACTION_LANGUAGE = 'Data Redacted to Prevent Accidental Release of Controlled Unclassified Information (CUI)'


def redact_cui_fields(
    df: pd.DataFrame,
    fields: Sequence[str],
    cui_flag_field: str = 'containsCUI',
    redaction_language: str = REDACTION_LANGUAGE,
) -> pd.DataFrame:
    """
    Replace non-null values in each of `fields` with `redaction_language`
    for every row where `cui_flag_field` is 'Yes'.

    The CUI flag column must already be on `df` (e.g. merged in from
    data/1_source/CUI_viewpoints.xlsx).

    Parameters
    ----------
    df : pd.DataFrame
        The DataFrame to redact (modified in place, and returned for convenience).
    fields : list of str
        Columns to redact, e.g. a chunk's `note_fields`. Blank entries
        (such as the [''] placeholder) are ignored.
    cui_flag_field : str, optional
        Column indicating whether a row contains CUI. Defaults to 'containsCUI'.
    redaction_language : str, optional
        Replacement text for redacted values.

    Returns
    -------
    pd.DataFrame
        The redacted DataFrame.
    """
    if cui_flag_field not in df.columns:
        raise KeyError(f"CUI flag column '{cui_flag_field}' not found in DataFrame.")

    is_cui = df[cui_flag_field].astype(str).str.strip() == 'Yes'

    for field in fields:
        if not field:
            continue
        if field not in df.columns:
            print(f"Warning: field '{field}' not found in DataFrame; skipping CUI redaction.")
            continue
        mask = is_cui & df[field].notna()
        df.loc[mask, field] = redaction_language

    return df
