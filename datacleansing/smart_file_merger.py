import pandas as pd
import os
from pathlib import Path
import fnmatch

def smart_file_merger(folder_path, output_filename="merged_data.csv", pattern="*", files=None):
    """
    Merge all data files in a folder into one DataFrame
    Supports CSV, Excel (.xlsx, .xls), and JSON files

    Args:
        folder_path:     Path to the folder containing data files
        output_filename: Name of the merged output file (default: merged_data.csv)
        pattern:         Wildcard pattern to filter filenames (default: "*" matches all)
                         Ignored if 'files' is provided.
                         Examples: "sales_*", "*_2024.csv", "report_??.xlsx"
        files:           Explicit list of filenames to merge (default: None)
                         If provided, 'pattern' is ignored.
                         Examples: ["jan.csv", "feb.xlsx", "mar.json"]
    """
    folder = Path(folder_path)
    output_path = folder / output_filename
    all_dataframes = []
    processed_files = []

    # Supported file extensions
    supported_formats = {'.csv', '.xlsx', '.xls', '.json'}

    if files is not None:
        # Explicit file list — resolve each filename against folder_path
        candidates = [folder / f for f in files]
    else:
        # Pattern matching across all files in the folder
        candidates = [
            p for p in folder.iterdir()
            if p.suffix.lower() in supported_formats and fnmatch.fnmatch(p.name, pattern)
        ]

    # Never re-ingest this merge's own prior output: with the default
    # pattern="*" (or any pattern broad enough to match output_filename), a
    # second run would otherwise fold merged_data.csv's already-merged rows
    # back into itself, duplicating them and growing further on every
    # subsequent run.
    candidates = [p for p in candidates if p.name.lower() != output_filename.lower()]

    for file_path in candidates:
        if file_path.suffix.lower() not in supported_formats:
            print(f"Skipping unsupported format: {file_path.name}")
            continue

        if not file_path.exists():
            print(f"File not found, skipping: {file_path.name}")
            continue

        try:
            if file_path.suffix.lower() == '.csv':
                df = pd.read_csv(file_path)
            elif file_path.suffix.lower() in ['.xlsx', '.xls']:
                df = pd.read_excel(file_path)
            elif file_path.suffix.lower() == '.json':
                df = pd.read_json(file_path)

            df['source_file'] = file_path.name
            all_dataframes.append(df)
            processed_files.append(file_path.name)

        except Exception as e:
            print(f"Error reading {file_path.name}: {str(e)}")
            continue

    if not all_dataframes:
        return None

    merged_df = pd.concat(all_dataframes, ignore_index=True, sort=False)

    merged_df.to_csv(output_path, index=False)

    return merged_df

# Usage examples:
# merged_data = smart_file_merger('/path/to/data')                                      # all supported files
# merged_data = smart_file_merger('/path/to/data', pattern='sales_*')                   # files starting with "sales_"
# merged_data = smart_file_merger('/path/to/data', pattern='*_2024.csv')                # 2024 CSVs only
# merged_data = smart_file_merger('/path/to/data', pattern='report_??.xlsx')            # e.g. report_Q1.xlsx
# merged_data = smart_file_merger('/path/to/data', files=['jan.csv', 'feb.xlsx'])       # explicit list (pattern ignored)
# merged_data = smart_file_merger('/path/to/data', files=['a.csv'], pattern='sales_*')  # pattern is ignored
