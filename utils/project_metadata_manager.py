import pandas as pd
from pathlib import Path

def update_project_metadata(field, value, description, directory):
    """
    Create or update a project metadata CSV file with an upsert on `field`.

    Parameters
    ----------
    field : str
        The field name to set/update.
    value : any
        The value associated with the field.
    description : str
        Description of the field.
    directory : str or Path
        Directory holding the CSV file storing metadata.

    Returns
    -------
    pd.DataFrame
        The updated metadata dataframe.
    """
    metadata_path = Path(f"{directory}/project_metadata.csv")

    def _is_empty(v):
        return v is None or v == '' or (isinstance(v, float) and pd.isna(v))

    if not metadata_path.exists():
        # Create the empty CSV file first
        metadata = pd.DataFrame(columns=["field", "value", "description"])
        metadata.to_csv(metadata_path, index=False)

        # Then add the row from the parameters passed in
        new_row = pd.DataFrame([{"field": field, "value": value, "description": description}])
        metadata = pd.concat([metadata, new_row], ignore_index=True)

    else:
        # File exists — load it and either append or update
        metadata = pd.read_csv(metadata_path)

        if field in metadata["field"].values:
            existing_value = metadata.loc[metadata["field"] == field, "value"].iloc[0]
            if _is_empty(value) and not _is_empty(existing_value):
                # A blank/null value from a fresh script run shouldn't wipe
                # out a value that was deliberately set in a prior run -
                # only an explicit new value should override it.
                pass
            else:
                # Update existing row
                metadata.loc[metadata["field"] == field, ["value", "description"]] = [value, description]
        else:
            # Append new row
            new_row = pd.DataFrame([{"field": field, "value": value, "description": description}])
            metadata = pd.concat([metadata, new_row], ignore_index=True)

    # Stamp every row with the data package identifier, sourced from the
    # "data_package_file_prefix" field (or the value just passed in, if
    # this call is the one setting that field).
    if field == "data_package_file_prefix":
        data_package = value
    elif "data_package_file_prefix" in metadata["field"].values:
        data_package = metadata.loc[metadata["field"] == "data_package_file_prefix", "value"].iloc[0]
    else:
        data_package = None
    metadata["data package"] = data_package

    metadata.to_csv(metadata_path, index=False)

    return metadata


def remove_project_metadata_field(field, directory):
    """
    Remove a row from the project metadata CSV file based on `field`.

    Parameters
    ----------
    field : str
        The field name to remove.
    directory : str or Path
        Directory holding the CSV file storing metadata.

    Returns
    -------
    pd.DataFrame
        The updated metadata dataframe (unchanged if the file or field
        did not exist).
    """
    metadata_path = Path(f"{directory}/project_metadata.csv")

    if not metadata_path.exists():
        # Nothing to remove from — return an empty schema-only dataframe
        return pd.DataFrame(columns=["field", "value", "description"])

    metadata = pd.read_csv(metadata_path)

    if field in metadata["field"].values:
        metadata = metadata.loc[metadata["field"] != field].reset_index(drop=True)
        metadata.to_csv(metadata_path, index=False)
    # If the field isn't present, just return the dataframe as-is (no-op)

    return metadata