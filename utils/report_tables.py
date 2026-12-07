"""Shared table styling for the rendered usage reports.

Every rendered report shows its tables through this module (see CLAUDE.md, "Report tables"), so tables look
the same across reports and stay readable:

- ``style_table``: a plain table, optionally with one bold row (e.g. a total).
- ``style_grouped_table``: a table whose rows fall into groups. Each group gets its own header row (the group
  name in bold on a light band, with a rule above it) and its rows follow with indented labels. Never merge
  cells or use a MultiIndex for row groups: merged cells don't show where a group ends.
- ``max_rows`` (both functions): a table with more rows than this scrolls vertically, showing ``max_rows`` rows
  at a time, with the caption above and the column headers kept in view. Use ``max_rows=MAX_ROWS`` (20) for
  any table that can be longer than that.

In a Quarto chunk with ``#| output: asis``, the table is printed as HTML; in Jupyter/IPython it is displayed.
"""
import itertools

import pandas as pd

MAX_ROWS = 20   # the most rows a table shows before it scrolls

# Padding and right-aligned numbers, as the reports have always used
TABLE_STYLES = [{'selector': 'td, th', 'props': 'padding: 2px 10px;'},
                {'selector': 'td', 'props': 'text-align: right;'}]

# For scrolling tables: column headers stay in view while the rows scroll under them
STICKY_HEADER_STYLES = [{'selector': 'thead th',
                         'props': 'position: sticky; top: 0; z-index: 1; background-color: #ffffff; '
                                  'box-shadow: inset 0 -1px 0 #bfbfbf;'}]
CAPTION_CSS = 'color: #6c757d; padding: 0.5rem 0 0.25rem 0; text-align: center;'

GROUP_ROW_CSS = 'font-weight: bold; background-color: #f2f2f2; border-top: 1px solid #bfbfbf;'
GROUP_LABEL_CSS = GROUP_ROW_CSS + ' text-align: left;'
MEMBER_LABEL_CSS = 'font-weight: normal; text-align: left; padding-left: 1.6em;'

_scroll_ids = itertools.count(1)


def show_table(sty, caption=None, max_rows=None, n_rows=None):
    """Print the styled table as HTML (Quarto, output: asis), or display it under IPython.

    With ``max_rows`` and ``n_rows`` > ``max_rows``, the table is wrapped in a box that scrolls vertically and
    shows ``max_rows`` rows; ``caption`` (if given) is shown above the box so it doesn't scroll away.
    """
    if max_rows is None or n_rows is None or n_rows <= max_rows:
        html = sty.set_caption(caption).to_html() if caption is not None else sty.to_html()
    else:
        box = f'scroll-table-{next(_scroll_ids)}'
        table = sty.set_table_styles(STICKY_HEADER_STYLES, overwrite=False).to_html()
        # The box's height is set to the top of row max_rows+1 once the page has laid the table out;
        # the CSS max-height is a fallback of about max_rows rows.
        html = (f'<div style="{CAPTION_CSS}">{caption}</div>' if caption is not None else '') + (
            f'<div id="{box}" style="position: relative; overflow-y: auto; max-height: calc({max_rows + 1} * 1.9em); '
            f'border-bottom: 1px solid #bfbfbf; margin-bottom: 1rem;">{table}</div>'
            f'<script>(function () {{ var box = document.getElementById("{box}");'
            f' var rows = box.querySelectorAll("tbody tr");'
            f' if (rows.length > {max_rows}) {{ box.style.maxHeight = rows[{max_rows}].offsetTop + "px"; }} }})();</script>')
    try:
        get_ipython  # noqa: F821 - defined only under IPython
    except NameError:
        print(html)
    else:
        from IPython.display import HTML, display
        display(HTML(html))


def style_table(df, caption, formats, bold_row=None, max_rows=None):
    """Show a plain table. ``formats`` maps columns to format strings; ``bold_row`` is an index label;
    ``max_rows`` makes a longer table scroll (see the module notes)."""
    df = df.rename_axis(columns=None)   # a name on the columns (e.g. left by unstack) would show as a stray header
    sty = (df.style
             .format(formats, na_rep='')
             .set_table_styles(TABLE_STYLES))
    if bold_row is not None:
        sty = sty.set_properties(subset=pd.IndexSlice[bold_row, :], **{'font-weight': 'bold'})
    show_table(sty, caption, max_rows, len(df))


def style_grouped_table(df, group_col, caption, formats, max_rows=None):
    """Show a table whose rows are grouped by ``group_col``, with a header row for each group.

    ``df`` has one row per item, its row labels in the index and its group in ``group_col``. Groups appear in
    the order they first occur, and rows keep their order within a group. ``group_col`` is not shown as a
    column. Row labels and group names together must be unique. ``max_rows`` makes a longer table scroll.
    """
    if df.index.has_duplicates:
        raise ValueError('style_grouped_table needs unique row labels')
    values = df.drop(columns=group_col).rename_axis(columns=None)
    pieces, is_group = [], []
    for group in pd.unique(df[group_col]):
        if group in df.index:
            raise ValueError(f'group name {group!r} is also a row label')
        members = values[df[group_col].eq(group)]
        pieces += [pd.DataFrame(index=pd.Index([group]), columns=values.columns), members]
        is_group += [True] + [False] * len(members)
    out = pd.concat(pieces)
    out.index.name = df.index.name

    flags = pd.Series(is_group, index=out.index)
    def row_css(row):
        return [GROUP_ROW_CSS if flags[row.name] else ''] * len(row)

    sty = (out.style
              .format(formats, na_rep='')
              .set_table_styles(TABLE_STYLES)
              .apply(row_css, axis=1)
              .apply_index(lambda labels: [GROUP_LABEL_CSS if flags[v] else MEMBER_LABEL_CSS for v in labels],
                           axis=0))
    show_table(sty, caption, max_rows, len(out))
