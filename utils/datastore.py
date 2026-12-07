"""
datastore.py

Creates a draft reference in NPS DataStore via the CreateDraft service, and
records the resulting reference code in a project's metadata CSV file.

DataStore API reference:
    https://irmaservices.nps.gov/datastore-secure/v8/documentation/datastore-secure-api.html
    POST /rest/Reference/CreateDraft
    (dev host: https://irmadevservices.nps.gov/datastore-secure/v8 ...)

--------------------------------------------------------------------------
AUTHENTICATION
--------------------------------------------------------------------------
The datastore-secure Swagger docs show no Authorization header on the
CreateDraft request, but the response includes `persistent-auth: true`.
That pattern matches Windows Integrated Authentication (NTLM/Kerberos),
typical for an NPS-domain-joined machine hitting an internal IIS service.

This script defaults to that via the `requests_negotiate_sspi` package
(Windows-only):

    pip install requests_negotiate_sspi

If your setup actually uses something else (API key, bearer token, a VPN
client cert, etc.), replace `get_session()` below accordingly.
--------------------------------------------------------------------------
"""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path
from typing import Literal

import requests

try:
    from requests_negotiate_sspi import HttpNegotiateAuth

    _HAS_SSPI = True
except ImportError:
    _HAS_SSPI = False

ReferenceType = Literal["PublishedReport", "Project", "Datapackage", "Script"]

VALID_REFERENCE_TYPES = ("PublishedReport", "Project", "Datapackage", "Script")

# Maps the reference type to the description text written into the metadata CSV.
REFERENCE_TYPE_DESCRIPTIONS = {
    "PublishedReport": "reference code for the data release report",
    "Project": "reference code for the associated project",
    "Datapackage": "reference code for the data package",
    "Script": "reference code for the data processing script",
}

# Maps the reference type to the field name written into the metadata CSV.
REFERENCE_TYPE_FIELD_NAMES = {
    "PublishedReport": "drr_reference_code",
    "Project": "project_reference_code",
    "Datapackage": "data_package_reference_code",
    "Script": "script_reference_code",
}

METADATA_FILENAME = "project_metadata.csv"
TITLE_PREFIX = "[DRAFT]: "

PROD_BASE_URL = "https://irmaservices.nps.gov/datastore-secure/v8"
DEV_BASE_URL = "https://irmadevservices.nps.gov/datastore-secure/v8"
CREATE_DRAFT_PATH = "/rest/Reference/CreateDraft"


def get_session() -> requests.Session:
    """
    Returns a requests.Session configured for DataStore-secure auth.

    Defaults to Windows Integrated Authentication (NTLM/Kerberos) via
    requests_negotiate_sspi, which matches the `persistent-auth: true`
    behavior seen on the CreateDraft endpoint. Requires:

        pip install requests_negotiate_sspi

    If your access actually works differently (API key, bearer token, a
    client cert, etc.), swap the auth/headers logic below accordingly.
    """
    session = requests.Session()
    if _HAS_SSPI:
        session.auth = HttpNegotiateAuth()
    else:
        raise ImportError(
            "requests_negotiate_sspi is not installed. Run "
            "'pip install requests_negotiate_sspi' for Windows Integrated "
            "Authentication, or edit get_session() in this script if your "
            "DataStore-secure access uses a different auth mechanism."
        )
    return session


def get_metadata_path(project_metadata_location: str) -> Path:
    metadata_path = Path(project_metadata_location) / METADATA_FILENAME
    if not metadata_path.exists():
        raise FileNotFoundError(
            f"Could not find {METADATA_FILENAME} in {project_metadata_location}"
        )
    return metadata_path


def read_metadata_rows(metadata_path: Path) -> list[dict]:
    with open(metadata_path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        return list(reader)


def get_metadata_field_name(reference_type: str) -> str:
    return REFERENCE_TYPE_FIELD_NAMES.get(reference_type, reference_type)


def reference_type_already_exists(rows: list[dict], reference_type: str) -> bool:
    # A row whose value is blank (e.g. written as '' by write_project_metadata)
    # is a placeholder, not an existing reference.
    field_name = get_metadata_field_name(reference_type)
    return any(
        row.get("field") == field_name and (row.get("value") or "").strip()
        for row in rows
    )


def write_reference_code(
    metadata_path: Path, reference_type: str, reference_code: str
) -> None:
    """
    Fills in the reference code on the existing row for this reference type
    if there is one (e.g. a blank placeholder), otherwise appends a new row.
    """
    field_name = get_metadata_field_name(reference_type)

    with open(metadata_path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        fieldnames = reader.fieldnames
        rows = list(reader)

    existing = [row for row in rows if row.get("field") == field_name]
    if not existing:
        description = REFERENCE_TYPE_DESCRIPTIONS[reference_type]
        with open(metadata_path, "a", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow([field_name, reference_code, description])
        return

    for row in existing:
        row["value"] = reference_code

    with open(metadata_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def create_draft_reference(
    reference_type: ReferenceType, title: str, dev: bool = True
) -> dict:
    """
    Calls the DataStore CreateDraft service and returns the parsed JSON
    response (expected to include at least referenceType and referenceCode).
    """
    base_url = DEV_BASE_URL if dev else PROD_BASE_URL
    url = f"{base_url}{CREATE_DRAFT_PATH}"

    full_title = f"{TITLE_PREFIX}{title}"

    payload = {
        "referenceTypeId": reference_type,
        "title": full_title,
    }

    session = get_session()
    response = session.post(
        url,
        json=payload,
        headers={"Accept": "application/json", "Content-Type": "application/json"},
    )
    response.raise_for_status()
    return response.json()


def generate_draft_reference(
    reference_type: str,
    title: str,
    project_metadata_location: str,
    dev: bool = True,
) -> dict | None:
    """
    Main entry point. Validates inputs, checks for an existing reference of
    this type in the metadata CSV, creates the draft via the DataStore API
    if needed, and records the result in the metadata CSV (filling in a blank
    placeholder row if one exists).

    Returns the API response dict if a new draft was created, or None if a
    non-blank reference of this type already existed (in which case nothing
    is created or written).
    """
    if reference_type not in VALID_REFERENCE_TYPES:
        raise ValueError(
            f"reference_type must be one of {VALID_REFERENCE_TYPES}, "
            f"got {reference_type!r}"
        )

    metadata_path = get_metadata_path(project_metadata_location)
    rows = read_metadata_rows(metadata_path)

    if reference_type_already_exists(rows, reference_type):
        print(
            f"A reference of type '{reference_type}' already exists in "
            f"{metadata_path}. No new draft reference was created."
        )
        return None

    result = create_draft_reference(reference_type, title, dev=dev)

    returned_reference_type = result.get("referenceType", reference_type)
    reference_code = result.get("referenceCode")

    if reference_code is None:
        raise KeyError(
            f"CreateDraft response did not include a referenceCode: {result}"
        )

    write_reference_code(metadata_path, returned_reference_type, str(reference_code))

    print(
        f"Created draft '{returned_reference_type}' reference "
        f"{reference_code} and added it to {metadata_path}."
    )

    return result


def main():
    parser = argparse.ArgumentParser(
        description="Create a draft NPS DataStore reference and log it to project_metadata.csv"
    )
    parser.add_argument(
        "reference_type",
        choices=VALID_REFERENCE_TYPES,
        help="Type of reference to create",
    )
    parser.add_argument("title", help="Title for the new reference")
    parser.add_argument(
        "project_metadata_location",
        help="Directory containing project_metadata.csv",
    )
    parser.add_argument(
        "--prod",
        action="store_true",
        help="Use the production DataStore service instead of dev (default: dev)",
    )

    args = parser.parse_args()

    try:
        generate_draft_reference(
            reference_type=args.reference_type,
            title=args.title,
            project_metadata_location=args.project_metadata_location,
            dev=not args.prod,
        )
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()