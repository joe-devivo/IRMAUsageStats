# Project rules

These rules apply to every rendered report in this repository (the `* Usage Stats*.qmd` files and any new
report), whoever edits it.

## Report tables

- **Use the shared module.** Show tables with `utils.report_tables` (`style_table`, `style_grouped_table`,
  `show_table`), not a copy defined in the report. Table chunks use `#| output: asis`.
- **Grouped rows get group header rows.** When a table's rows fall into groups (e.g. Changes / Looking /
  Background), use `style_grouped_table(df, group_col, caption, formats)`. Each group gets its own header row
  (bold, on a light band, with a rule above it), and its rows follow with indented labels. Never show groups as
  merged cells or a `MultiIndex` on the rows, because readers can't tell where one group ends.
- **Totals** use `style_table(..., bold_row='Total')` (or the table's own total label).
- **Long tables scroll.** A table whose length grows with the data (e.g. one row per user, park or
  record) and can exceed 20 rows passes `max_rows=utils.report_tables.MAX_ROWS` (20) to `style_table` or
  `style_grouped_table`. The table then shows 20 rows at a time in a box that scrolls vertically, with the
  caption above the box and the column headers kept in view. Tables with a fixed set of rows (e.g. one row per
  action) are shown in full. Consider first whether the table should be shorter: for example, combine small rows into an
  "Other …" row (as the addendum's user table does with users under 1% of changes).
- **Existing reports.** `Evidence Usage Stats.qmd`, `CATER Usage Stats.qmd` and `NPSpecies Usage Stats.qmd` still
  define their own `show_table`/`style_table`. Switch each to `utils.report_tables` the next time it is
  refreshed. The functions take the same arguments, so delete the local copies and import the shared ones.

## No stray output in rendered reports

- Assign the return values of plotting and other calls whose result would otherwise print (e.g.
  `ax.bar`, `ax.text`, `ax.legend`, `ax.set_xticks`, `dict.setdefault`, `shutil.copy2`) to `_hide`, including
  inside loops: knitr prints them.
- After rendering, check that the HTML has no unintended `cell-output-stdout` blocks.
