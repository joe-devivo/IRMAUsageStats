"""
Dummy Data Generator
====================
Builds a dummy (synthetic) copy of a dataset that has the same fields, data
types, and amounts of missing data as the source, and can be shared or used
for testing without releasing sensitive data.

Each field is given a role (detected from its name and values, or set with
`roles`) that decides how it is replaced:

    numeric       New values that follow the source distribution, adjusted so
                  min, max, and median match exactly and mean and standard
                  deviation match to within the source's rounding.
    integer_id    Unique integer IDs: replaced with other unique integers.
    identifier    Codes and IDs (site codes, sample IDs): letters and digits
                  replaced, punctuation kept ("CAHA-01" -> "QZXB-73").
    categorical   Every category kept; values resampled by their frequencies.
    datetime      Dates jittered; a field that is always on or after another
                  date field stays that way.
    long_text     Neutral filler text of about the same length.
    latitude, longitude, utm_x, utm_y, wkt_point
                  Points moved to a random location within 1 km. Every copy of
                  the same source point moves to the same new point.
    taxon:<Rank>, taxon_name, common_name, taxon_id
                  Taxa replaced with species of the same rank from TAXA_POOL,
                  keeping genus/family/... columns consistent within a record,
                  and adding one or more US endangered species.
    email, phone, address, city, state, postal_code
                  Fake values from EMAIL_POOL, PHONE_POOL, and ADDRESS_POOL.
    url, ip_address, file_path, username, person_name
                  Documentation-reserved or test values (example.com,
                  192.0.2.x, C:\\TestFolder\\..., testuser1, Test Person 1).
    keep          Copied as is.

URLs, IP addresses, folder paths, DOMAIN\\user names, email addresses, and
phone numbers embedded in any text that is kept (categories, identifiers,
`keep` fields) are also found and replaced.

Each field keeps its source missing-value positions, so per-field and
per-dataset missing amounts are the same.

This file is self-contained: it doesn't import anything else from the Data
Packager repository, so it can be copied and used on its own.

Requirements: Python 3.9+, pandas, and numpy; plus pyarrow for parquet files
and openpyxl for Excel files.

Usage
-----
    python dummy_data_generator.py --input data.csv \
        [--output data_dummy.csv] [--seed 42] [--tsns tsns.parquet] \
        [--role siteCode=identifier --role notes=long_text]

Or from Python:
    from dummy_data_generator import make_dummy_dataset
    dummy, comparison = make_dummy_dataset(df, seed=42)

The same seed and input give the same output, and with the same seed an
identifier, contact, or point gets the same replacement in every file, so
related dummy files still join.
"""

from __future__ import annotations

import argparse
import hashlib
import ipaddress
import math
import re
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd


# ──────────────────────────────────────────────────────────────────────────────
# Parsing helpers (kept in this file so it can be distributed on its own)
# ──────────────────────────────────────────────────────────────────────────────

_NUMBER = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"
_WKT_POINT_RE = re.compile(rf"^\s*POINT\s*(?:Z|M|ZM)?\s*\(\s*({_NUMBER})\s+({_NUMBER})(?:\s+{_NUMBER}){{0,2}}\s*\)\s*$", re.I)
_WKT_EMPTY_RE = re.compile(r"^\s*POINT\s*(?:Z|M|ZM)?\s+EMPTY\s*$", re.I)


def _parse_wkt_point(value):
    """
    (longitude, latitude, ok) for one WKT point such as 'POINT (-105.61 40.38)'.
    Missing, blank, and 'POINT EMPTY' give (nan, nan, True); anything that
    isn't a readable point gives (nan, nan, False). Z/M values are ignored.
    """
    if value is None or (isinstance(value, float) and math.isnan(value)) or not str(value).strip():
        return np.nan, np.nan, True
    text = str(value)
    if _WKT_EMPTY_RE.match(text):
        return np.nan, np.nan, True
    match = _WKT_POINT_RE.match(text)
    if not match:
        return np.nan, np.nan, False
    return float(match.group(1)), float(match.group(2)), True


def _decimals(value) -> int:
    """
    Digits after the decimal point. Text is counted as written, so '449251.50'
    gives 2; numbers use their shortest form, so 449251.0 gives 0.
    """
    if isinstance(value, (float, np.floating)):
        text = np.format_float_positional(float(value), trim="-")
    else:
        text = str(value).strip()
    return len(text.split(".", 1)[1]) if "." in text else 0


_TRUE, _FALSE = {"true", "t", "yes", "y"}, {"false", "f", "no", "n"}
_INT_RE = re.compile(r"^[-+]?\d+$")
_FLOAT_RE = re.compile(rf"^{_NUMBER}$")
_DATE_HINT_RE = re.compile(r"\d{1,4}[-/.]\d{1,2}[-/.]\d{1,4}|\d{4}-\d{2}|[A-Za-z]{3,9}\.? \d{1,2},? \d{4}")


def infer_types(df: pd.DataFrame) -> pd.DataFrame:
    """
    Type text fields (as read from csv or Excel) from their contents: true/false,
    integer, decimal, or date/time where every non-blank value converts, else
    text. Blank strings become missing. Numbers with a significant leading
    zero ('0123', e.g. zip codes and IDs) stay text.
    """
    df = df.copy()
    for col in df.columns:
        s = df[col]
        if not (pd.api.types.is_object_dtype(s) or pd.api.types.is_string_dtype(s)):
            continue
        s = s.map(lambda v: v.strip() if isinstance(v, str) else v)
        s = s.mask(s.map(lambda v: isinstance(v, str) and v == ""))
        values = s.dropna().astype(str)
        if values.empty:
            df[col] = s.astype(object)
            continue
        lower = values.str.lower()
        if lower.isin(_TRUE | _FALSE).all():
            df[col] = s.map(lambda v: v if pd.isna(v) else str(v).lower() in _TRUE).astype("boolean")
        elif values.str.match(r"^[-+]?0\d").any():
            df[col] = s
        elif values.str.match(_INT_RE).all():
            df[col] = pd.to_numeric(s).astype("Int64")
        elif values.str.replace(",", "", regex=False).str.match(_FLOAT_RE).all():
            df[col] = pd.to_numeric(s.map(lambda v: v if pd.isna(v) else str(v).replace(",", ""))).astype(float)
        elif values.str.contains(_DATE_HINT_RE).all():
            parsed = pd.to_datetime(s, format="mixed", errors="coerce")
            df[col] = parsed if parsed.notna().sum() == len(values) else s
        else:
            df[col] = s
    return df


# ──────────────────────────────────────────────────────────────────────────────
# Lookup tables
# ──────────────────────────────────────────────────────────────────────────────

# Replacement taxa: (kingdom, phylum, class, order, family, genus, species,
# subspecies, common name, endangered). Endangered = listed as Endangered under
# the US Endangered Species Act; listings change, so check
# https://ecos.fws.gov before relying on the status of a particular species.
_TAXA_ROWS = [
    # Animals
    ("Animalia", "Chordata", "Mammalia", "Artiodactyla", "Cervidae", "Odocoileus", "Odocoileus virginianus", None, "white-tailed deer", False),
    ("Animalia", "Chordata", "Mammalia", "Artiodactyla", "Cervidae", "Odocoileus", "Odocoileus hemionus", "Odocoileus hemionus columbianus", "black-tailed deer", False),
    ("Animalia", "Chordata", "Mammalia", "Artiodactyla", "Cervidae", "Cervus", "Cervus canadensis", None, "elk", False),
    ("Animalia", "Chordata", "Mammalia", "Carnivora", "Procyonidae", "Procyon", "Procyon lotor", None, "raccoon", False),
    ("Animalia", "Chordata", "Mammalia", "Carnivora", "Ursidae", "Ursus", "Ursus americanus", None, "American black bear", False),
    ("Animalia", "Chordata", "Mammalia", "Carnivora", "Ursidae", "Ursus", "Ursus arctos", "Ursus arctos horribilis", "grizzly bear", False),
    ("Animalia", "Chordata", "Mammalia", "Carnivora", "Canidae", "Canis", "Canis latrans", None, "coyote", False),
    ("Animalia", "Chordata", "Mammalia", "Carnivora", "Felidae", "Lynx", "Lynx rufus", None, "bobcat", False),
    ("Animalia", "Chordata", "Mammalia", "Rodentia", "Castoridae", "Castor", "Castor canadensis", None, "American beaver", False),
    ("Animalia", "Chordata", "Mammalia", "Rodentia", "Sciuridae", "Sciurus", "Sciurus carolinensis", None, "eastern gray squirrel", False),
    ("Animalia", "Chordata", "Mammalia", "Lagomorpha", "Leporidae", "Sylvilagus", "Sylvilagus floridanus", None, "eastern cottontail", False),
    ("Animalia", "Chordata", "Mammalia", "Didelphimorphia", "Didelphidae", "Didelphis", "Didelphis virginiana", None, "Virginia opossum", False),
    ("Animalia", "Chordata", "Aves", "Passeriformes", "Turdidae", "Turdus", "Turdus migratorius", None, "American robin", False),
    ("Animalia", "Chordata", "Aves", "Passeriformes", "Cardinalidae", "Cardinalis", "Cardinalis cardinalis", None, "northern cardinal", False),
    ("Animalia", "Chordata", "Aves", "Accipitriformes", "Accipitridae", "Haliaeetus", "Haliaeetus leucocephalus", None, "bald eagle", False),
    ("Animalia", "Chordata", "Aves", "Accipitriformes", "Accipitridae", "Buteo", "Buteo jamaicensis", None, "red-tailed hawk", False),
    ("Animalia", "Chordata", "Aves", "Pelecaniformes", "Ardeidae", "Ardea", "Ardea herodias", None, "great blue heron", False),
    ("Animalia", "Chordata", "Aves", "Anseriformes", "Anatidae", "Anas", "Anas platyrhynchos", None, "mallard", False),
    ("Animalia", "Chordata", "Aves", "Galliformes", "Phasianidae", "Meleagris", "Meleagris gallopavo", None, "wild turkey", False),
    ("Animalia", "Chordata", "Aves", "Strigiformes", "Strigidae", "Bubo", "Bubo virginianus", None, "great horned owl", False),
    ("Animalia", "Chordata", "Reptilia", "Testudines", "Emydidae", "Chrysemys", "Chrysemys picta", None, "painted turtle", False),
    ("Animalia", "Chordata", "Reptilia", "Squamata", "Colubridae", "Thamnophis", "Thamnophis sirtalis", None, "common garter snake", False),
    ("Animalia", "Chordata", "Reptilia", "Squamata", "Viperidae", "Crotalus", "Crotalus horridus", None, "timber rattlesnake", False),
    ("Animalia", "Chordata", "Amphibia", "Anura", "Ranidae", "Lithobates", "Lithobates catesbeianus", None, "American bullfrog", False),
    ("Animalia", "Chordata", "Amphibia", "Caudata", "Ambystomatidae", "Ambystoma", "Ambystoma maculatum", None, "spotted salamander", False),
    ("Animalia", "Chordata", "Actinopterygii", "Salmoniformes", "Salmonidae", "Salvelinus", "Salvelinus fontinalis", None, "brook trout", False),
    ("Animalia", "Chordata", "Actinopterygii", "Salmoniformes", "Salmonidae", "Oncorhynchus", "Oncorhynchus mykiss", None, "rainbow trout", False),
    ("Animalia", "Chordata", "Actinopterygii", "Perciformes", "Centrarchidae", "Micropterus", "Micropterus salmoides", None, "largemouth bass", False),
    ("Animalia", "Chordata", "Actinopterygii", "Perciformes", "Centrarchidae", "Lepomis", "Lepomis macrochirus", None, "bluegill", False),
    ("Animalia", "Arthropoda", "Insecta", "Lepidoptera", "Nymphalidae", "Danaus", "Danaus plexippus", None, "monarch", False),
    ("Animalia", "Arthropoda", "Insecta", "Hymenoptera", "Apidae", "Apis", "Apis mellifera", None, "western honey bee", False),
    ("Animalia", "Arthropoda", "Insecta", "Odonata", "Libellulidae", "Libellula", "Libellula pulchella", None, "twelve-spotted skimmer", False),
    ("Animalia", "Arthropoda", "Insecta", "Ephemeroptera", "Ephemeridae", "Hexagenia", "Hexagenia limbata", None, "giant mayfly", False),
    ("Animalia", "Arthropoda", "Malacostraca", "Amphipoda", "Gammaridae", "Gammarus", "Gammarus fasciatus", None, "scud", False),
    ("Animalia", "Arthropoda", "Malacostraca", "Decapoda", "Portunidae", "Callinectes", "Callinectes sapidus", None, "blue crab", False),
    ("Animalia", "Mollusca", "Bivalvia", "Ostreida", "Ostreidae", "Crassostrea", "Crassostrea virginica", None, "eastern oyster", False),
    ("Animalia", "Mollusca", "Bivalvia", "Unionida", "Unionidae", "Elliptio", "Elliptio complanata", None, "eastern elliptio", False),
    ("Animalia", "Annelida", "Clitellata", "Haplotaxida", "Lumbricidae", "Lumbricus", "Lumbricus terrestris", None, "common earthworm", False),
    # Endangered animals
    ("Animalia", "Chordata", "Aves", "Gruiformes", "Gruidae", "Grus", "Grus americana", None, "whooping crane", True),
    ("Animalia", "Chordata", "Aves", "Accipitriformes", "Cathartidae", "Gymnogyps", "Gymnogyps californianus", None, "California condor", True),
    ("Animalia", "Chordata", "Mammalia", "Carnivora", "Canidae", "Canis", "Canis rufus", None, "red wolf", True),
    ("Animalia", "Chordata", "Mammalia", "Carnivora", "Mustelidae", "Mustela", "Mustela nigripes", None, "black-footed ferret", True),
    ("Animalia", "Chordata", "Mammalia", "Carnivora", "Felidae", "Puma", "Puma concolor", "Puma concolor coryi", "Florida panther", True),
    ("Animalia", "Chordata", "Mammalia", "Chiroptera", "Vespertilionidae", "Myotis", "Myotis sodalis", None, "Indiana bat", True),
    ("Animalia", "Chordata", "Mammalia", "Chiroptera", "Vespertilionidae", "Myotis", "Myotis grisescens", None, "gray bat", True),
    ("Animalia", "Chordata", "Reptilia", "Testudines", "Cheloniidae", "Eretmochelys", "Eretmochelys imbricata", None, "hawksbill sea turtle", True),
    ("Animalia", "Chordata", "Reptilia", "Testudines", "Cheloniidae", "Lepidochelys", "Lepidochelys kempii", None, "Kemp's ridley sea turtle", True),
    ("Animalia", "Chordata", "Actinopterygii", "Acipenseriformes", "Acipenseridae", "Scaphirhynchus", "Scaphirhynchus albus", None, "pallid sturgeon", True),
    ("Animalia", "Arthropoda", "Insecta", "Hymenoptera", "Apidae", "Bombus", "Bombus affinis", None, "rusty patched bumble bee", True),
    ("Animalia", "Arthropoda", "Insecta", "Odonata", "Corduliidae", "Somatochlora", "Somatochlora hineana", None, "Hine's emerald dragonfly", True),
    ("Animalia", "Arthropoda", "Insecta", "Lepidoptera", "Lycaenidae", "Lycaeides", "Lycaeides melissa", "Lycaeides melissa samuelis", "Karner blue butterfly", True),
    ("Animalia", "Mollusca", "Bivalvia", "Unionida", "Unionidae", "Potamilus", "Potamilus capax", None, "fat pocketbook", True),
    # Plants
    ("Plantae", "Tracheophyta", "Magnoliopsida", "Fagales", "Fagaceae", "Quercus", "Quercus alba", None, "white oak", False),
    ("Plantae", "Tracheophyta", "Magnoliopsida", "Fagales", "Fagaceae", "Quercus", "Quercus rubra", None, "northern red oak", False),
    ("Plantae", "Tracheophyta", "Magnoliopsida", "Fagales", "Betulaceae", "Betula", "Betula papyrifera", None, "paper birch", False),
    ("Plantae", "Tracheophyta", "Magnoliopsida", "Sapindales", "Sapindaceae", "Acer", "Acer rubrum", None, "red maple", False),
    ("Plantae", "Tracheophyta", "Magnoliopsida", "Malpighiales", "Salicaceae", "Populus", "Populus tremuloides", None, "quaking aspen", False),
    ("Plantae", "Tracheophyta", "Magnoliopsida", "Malpighiales", "Salicaceae", "Salix", "Salix nigra", None, "black willow", False),
    ("Plantae", "Tracheophyta", "Magnoliopsida", "Magnoliales", "Magnoliaceae", "Liriodendron", "Liriodendron tulipifera", None, "tuliptree", False),
    ("Plantae", "Tracheophyta", "Magnoliopsida", "Ericales", "Ericaceae", "Rhododendron", "Rhododendron maximum", None, "great laurel", False),
    ("Plantae", "Tracheophyta", "Magnoliopsida", "Ericales", "Ericaceae", "Vaccinium", "Vaccinium angustifolium", None, "lowbush blueberry", False),
    ("Plantae", "Tracheophyta", "Magnoliopsida", "Asterales", "Asteraceae", "Solidago", "Solidago canadensis", None, "Canada goldenrod", False),
    ("Plantae", "Tracheophyta", "Magnoliopsida", "Asterales", "Asteraceae", "Rudbeckia", "Rudbeckia hirta", None, "black-eyed Susan", False),
    ("Plantae", "Tracheophyta", "Magnoliopsida", "Asterales", "Asteraceae", "Artemisia", "Artemisia tridentata", "Artemisia tridentata wyomingensis", "Wyoming big sagebrush", False),
    ("Plantae", "Tracheophyta", "Magnoliopsida", "Gentianales", "Apocynaceae", "Asclepias", "Asclepias syriaca", None, "common milkweed", False),
    ("Plantae", "Tracheophyta", "Magnoliopsida", "Fabales", "Fabaceae", "Trifolium", "Trifolium repens", None, "white clover", False),
    ("Plantae", "Tracheophyta", "Magnoliopsida", "Fabales", "Fabaceae", "Lupinus", "Lupinus perennis", None, "sundial lupine", False),
    ("Plantae", "Tracheophyta", "Magnoliopsida", "Caryophyllales", "Cactaceae", "Opuntia", "Opuntia humifusa", None, "eastern prickly pear", False),
    ("Plantae", "Tracheophyta", "Magnoliopsida", "Rosales", "Rosaceae", "Rosa", "Rosa carolina", None, "Carolina rose", False),
    ("Plantae", "Tracheophyta", "Magnoliopsida", "Rosales", "Rosaceae", "Prunus", "Prunus serotina", None, "black cherry", False),
    ("Plantae", "Tracheophyta", "Liliopsida", "Poales", "Typhaceae", "Typha", "Typha latifolia", None, "broadleaf cattail", False),
    ("Plantae", "Tracheophyta", "Liliopsida", "Poales", "Poaceae", "Andropogon", "Andropogon gerardii", None, "big bluestem", False),
    ("Plantae", "Tracheophyta", "Liliopsida", "Poales", "Poaceae", "Spartina", "Spartina alterniflora", None, "smooth cordgrass", False),
    ("Plantae", "Tracheophyta", "Liliopsida", "Poales", "Cyperaceae", "Carex", "Carex stricta", None, "upright sedge", False),
    ("Plantae", "Tracheophyta", "Liliopsida", "Alismatales", "Zosteraceae", "Zostera", "Zostera marina", None, "eelgrass", False),
    ("Plantae", "Tracheophyta", "Pinopsida", "Pinales", "Pinaceae", "Pinus", "Pinus ponderosa", None, "ponderosa pine", False),
    ("Plantae", "Tracheophyta", "Pinopsida", "Pinales", "Pinaceae", "Pseudotsuga", "Pseudotsuga menziesii", None, "Douglas-fir", False),
    ("Plantae", "Tracheophyta", "Pinopsida", "Pinales", "Pinaceae", "Tsuga", "Tsuga canadensis", None, "eastern hemlock", False),
    ("Plantae", "Tracheophyta", "Polypodiopsida", "Polypodiales", "Dryopteridaceae", "Polystichum", "Polystichum acrostichoides", None, "Christmas fern", False),
    # Endangered plants
    ("Plantae", "Tracheophyta", "Liliopsida", "Poales", "Poaceae", "Zizania", "Zizania texana", None, "Texas wild-rice", True),
    ("Plantae", "Tracheophyta", "Liliopsida", "Liliales", "Melanthiaceae", "Trillium", "Trillium persistens", None, "persistent trillium", True),
    ("Plantae", "Tracheophyta", "Magnoliopsida", "Asterales", "Asteraceae", "Pityopsis", "Pityopsis ruthii", None, "Ruth's golden aster", True),
    ("Plantae", "Tracheophyta", "Magnoliopsida", "Sapindales", "Anacardiaceae", "Rhus", "Rhus michauxii", None, "Michaux's sumac", True),
    ("Plantae", "Tracheophyta", "Magnoliopsida", "Ericales", "Primulaceae", "Lysimachia", "Lysimachia asperulifolia", None, "rough-leaved loosestrife", True),
    ("Plantae", "Tracheophyta", "Pinopsida", "Pinales", "Taxaceae", "Torreya", "Torreya taxifolia", None, "Florida torreya", True),
]
_TAXA_COLUMNS = ["Kingdom", "Phylum", "Class", "Order", "Family", "Genus", "Species", "Subspecies",
                 "commonName", "endangered"]
TAXA_POOL = pd.DataFrame(_TAXA_ROWS, columns=_TAXA_COLUMNS)

# Ranks the pool covers, most general first; other ranks map to the nearest one
RANKS = ["Kingdom", "Phylum", "Class", "Order", "Family", "Genus", "Species", "Subspecies"]
_RANK_ALIASES = {
    "kingdom": "Kingdom", "subkingdom": "Kingdom",
    "phylum": "Phylum", "division": "Phylum", "subphylum": "Phylum", "subdivision": "Phylum",
    "class": "Class", "subclass": "Class", "infraclass": "Class", "superorder": "Class",
    "order": "Order", "suborder": "Order", "infraorder": "Order", "superfamily": "Order",
    "family": "Family", "subfamily": "Family", "tribe": "Family", "subtribe": "Family",
    "genus": "Genus", "subgenus": "Genus",
    "species": "Species",
    "subspecies": "Subspecies", "variety": "Subspecies", "form": "Subspecies", "morph": "Subspecies",
}

EMAIL_POOL = [
    "testemail@test.com", "test.user@test.com", "contact@test.com", "field.tech@example.org",
    "parkdata@example.net", "ranger.station@example.com", "survey.crew@example.org",
    "data.manager@example.com", "biologist@example.net", "volunteer@example.org", "info@example.com",
    "monitoring@example.net", "lab.results@example.org", "permits@example.com",
    "visitor.center@example.org", "research@example.net", "hydrology@example.com", "botany@example.org",
    "wildlife@example.net", "gis.team@example.com", "qa.review@example.org", "inventory@example.net",
    "archive@example.com", "sampling@example.org", "project.lead@example.net",
]

# 555-867-5309, then numbers in the 555-0100 to 555-0199 block reserved for
# fictional use, as 10-digit strings
PHONE_POOL = ["5558675309"] + [f"{area}5550{100 + i:03d}" for i, area in enumerate(
    ["303", "970", "202", "415", "907", "808", "406", "307", "505", "801", "208", "541",
     "828", "865", "252", "919", "617", "207", "802", "603", "860", "401", "302", "410"])]

ADDRESS_POOL = pd.DataFrame([
    ("111 Sunnyside Drive", "Sunnydale", "CA", "12345"),
    ("100 Test Lane", "Testville", "CO", "00001"),
    ("200 Sample Street", "Sampleton", "WY", "00002"),
    ("300 Example Avenue", "Exampleburg", "MT", "00003"),
    ("400 Placeholder Road", "Placeholder City", "UT", "00004"),
    ("500 Demo Drive", "Demoville", "NM", "00005"),
    ("600 Mock Court", "Mocktown", "AZ", "00006"),
    ("700 Dummy Way", "Dummyton", "ID", "00007"),
    ("800 Specimen Boulevard", "Specimen Falls", "OR", "00008"),
    ("900 Fictional Place", "Fakeston", "WA", "00009"),
    ("1010 Anywhere Street", "Anytown", "NC", "00010"),
    ("1111 Nowhere Lane", "Notaplace", "TN", "00011"),
    ("1212 Trial Road", "Trialburg", "VA", "00012"),
    ("1313 Pretend Avenue", "Pretendville", "PA", "00013"),
    ("1414 Imaginary Court", "Imagine City", "NY", "00014"),
    ("1515 Hypothetical Drive", "Hypothetica", "ME", "00015"),
    ("1616 Template Way", "Templeton Test", "VT", "00016"),
    ("1717 Prototype Street", "Prototypia", "MI", "00017"),
    ("1818 Sandbox Lane", "Sandbox Springs", "WI", "00018"),
    ("1919 Simulation Road", "Simulburg", "MN", "00019"),
    ("2020 Draft Avenue", "Draftwood", "IA", "00020"),
    ("2121 Mockup Boulevard", "Mockup Mesa", "TX", "00021"),
    ("2222 Testing Place", "Testing Hollow", "FL", "00022"),
    ("2323 Fakery Court", "Fakery Flats", "GA", "00023"),
    ("2424 Pseudonym Drive", "Pseudoville", "AK", "00024"),
], columns=["street", "city", "state", "postal_code"])
ADDRESS_POOL["full"] = (ADDRESS_POOL["street"] + ", " + ADDRESS_POOL["city"] + ", "
                        + ADDRESS_POOL["state"] + " " + ADDRESS_POOL["postal_code"])

# Words for long-text filler (neutral field-notes vocabulary)
_WORDS = (
    "site visited during the morning survey under clear skies with light wind from the north crew "
    "recorded conditions along the transect and noted water levels near the usual range several "
    "samples were collected and labeled before returning to the vehicle access trail remained open "
    "vegetation appeared typical for the season and no unusual observations were made equipment was "
    "checked and calibrated prior to sampling data sheets were reviewed for completeness follow up "
    "visit recommended later in the season weather changed slightly in the afternoon minor erosion "
    "observed at the bank photos taken at each plot marker flagging replaced where missing"
).split()


# ──────────────────────────────────────────────────────────────────────────────
# Patterns
# ──────────────────────────────────────────────────────────────────────────────

_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE_RE = re.compile(r"(?<![\w-])(?:\+?1[\s.-]?)?(?:\(\d{3}\)\s?|\d{3}[\s.-])\d{3}[\s.-]\d{4}(?![\w-])")
_URL_RE = re.compile(r"(?:\b(?:https?|ftp)://|\bwww\.)[^\s<>\"']+", re.I)
_UNC_RE = re.compile(r"\\\\[\w.$-]+(?:\\[^\\\s<>:\"|?*]+)+")
_WINPATH_RE = re.compile(r"\b[A-Za-z]:\\(?:[^\\\s<>:\"|?*]+\\?)*")
_POSIXPATH_RE = re.compile(r"(?<![\w/:.])/(?:[\w.-]+/)+[\w.-]*")
_IP_CANDIDATE_RE = re.compile(r"(?<![\w.:])(?:\d{1,3}(?:\.\d{1,3}){3}|[0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{0,4}){2,7})(?![\w.:])")
_DOMAIN_USER_RE = re.compile(r"(?<![\w\\])[A-Za-z][\w.-]{0,14}\\[A-Za-z][\w.-]*")
_STREET_RE = re.compile(r"^\d+\s+\S.*\b(st|street|ave|avenue|rd|road|dr|drive|ln|lane|blvd|boulevard|way|ct|court|"
                        r"pl|place|hwy|highway|pkwy|parkway|cir|circle|ter|terrace)\b", re.I)


def _is_ip(text) -> bool:
    try:
        ipaddress.ip_address(str(text).strip())
        return True
    except ValueError:
        return False


# ──────────────────────────────────────────────────────────────────────────────
# Helpers
# ──────────────────────────────────────────────────────────────────────────────

def _tokens(name: str) -> list[str]:
    """Words in a field name: 'parkCentroidLatitude' -> ['park', 'centroid', 'latitude']."""
    return [t.lower() for t in re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+", str(name))]


def _blank(series: pd.Series) -> pd.Series:
    """True where a value is missing or a blank string."""
    missing = series.isna()
    if pd.api.types.is_object_dtype(series) or pd.api.types.is_string_dtype(series):
        missing |= series.astype(str).str.strip().eq("")
    return missing


def _value_rng(seed, *parts) -> np.random.Generator:
    """A generator seeded from *seed* and *parts*, so a value always gets the same replacement."""
    digest = hashlib.sha256(repr((seed,) + parts).encode("utf-8")).digest()
    return np.random.default_rng(int.from_bytes(digest[:8], "little"))


def _share(series: pd.Series, test) -> float:
    """Share of non-blank values for which test(value) is true."""
    values = series[~_blank(series)]
    if values.empty:
        return 0.0
    return float(values.map(lambda v: bool(test(v))).mean())


def _column_decimals(series: pd.Series) -> int:
    values = series.dropna()
    if values.empty:
        return 0
    return min(max(_decimals(v) for v in values), 10)


class _Mapper:
    """Consistent value -> replacement mapping; make(value, n) builds the n-th replacement."""

    def __init__(self, make):
        self.make = make
        self.map: dict = {}

    def __call__(self, value):
        if value not in self.map:
            self.map[value] = self.make(value, len(self.map))
        return self.map[value]


# ──────────────────────────────────────────────────────────────────────────────
# Role detection
# ──────────────────────────────────────────────────────────────────────────────

_PERSON_TOKENS = {"observer", "observers", "collector", "collectors", "submitter", "surveyor", "surveyors",
                  "technician", "recorder", "person", "contact"}
_USER_TOKENS = {"username", "user", "login", "userid", "account"}
_RANK_TOKENS = {"kingdom": "Kingdom", "phylum": "Phylum", "division": "Phylum", "class": "Class",
                "order": "Order", "family": "Family", "genus": "Genus", "species": "Species",
                "subspecies": "Subspecies"}
_TAXON_NAME_FIELDS = {"scientificname", "sciname", "verbatimidentification", "verbatimreportedname",
                      "verbatimscientificname", "taxon", "taxonname", "acceptedname", "latinname", "binomial"}


def _is_latin_word(value) -> bool:
    return bool(re.fullmatch(r"[A-Z][a-z]+(?:\s*\(.*\))?", str(value).strip()))


def detect_roles(df: pd.DataFrame, roles: dict | None = None) -> dict:
    """
    Role of every field (see the module docstring). *roles* overrides the
    detected role of the fields it names.
    """
    roles = dict(roles or {})
    unknown = set(roles) - set(df.columns)
    if unknown:
        raise ValueError(f"roles names field(s) not in the data: {sorted(unknown)}")
    detected = {}
    for col in df.columns:
        if col in roles:
            continue
        s = df[col]
        t = _tokens(col)
        tset = set(t)
        joined = "".join(t)
        is_text = pd.api.types.is_object_dtype(s) or pd.api.types.is_string_dtype(s)

        role = None
        # Contact details, web and system values, people
        if "email" in tset or ("e" in tset and "mail" in tset):
            role = "email"
        elif tset & {"phone", "telephone", "fax", "mobile", "tel"}:
            role = "phone"
        elif "ip" in tset:
            role = "ip_address"
        elif tset & {"url", "link", "website", "href", "uri"}:
            role = "url"
        elif ("address" in tset and not tset & {"mac"}) or "street" in tset:
            role = "address"
        elif tset & {"city", "town"}:
            role = "city"
        elif tset & {"zip", "zipcode", "postal", "postcode"}:
            role = "postal_code"
        elif tset & {"path", "folder", "directory", "dir", "filepath", "filename", "file"}:
            role = "file_path"
        elif tset & _USER_TOKENS or (t[-1:] == ["by"] and t[:-1] and t[0] in {"created", "modified", "edited",
                                                                                   "entered", "updated", "changed"}):
            role = "username"
        elif tset & _PERSON_TOKENS or t[-2:] in (["first", "name"], ["last", "name"], ["full", "name"]) \
                or t[-2:] in (["recorded", "by"], ["identified", "by"]) or "surname" in tset:
            role = "person_name"
        elif "tsn" in tset or joined in ("taxonid", "taxoncode"):
            role = "taxon_id"
        elif joined in _TAXON_NAME_FIELDS or t[-2:] in (["scientific", "name"], ["sci", "name"]):
            role = "taxon_name"
        elif t[-2:] in (["common", "name"], ["vernacular", "name"]) or joined in ("common", "commonnames"):
            role = "common_name"
        elif t and t[-1] in _RANK_TOKENS and is_text:
            role = f"taxon:{_RANK_TOKENS[t[-1]]}"

        if role is None and is_text:
            # Value patterns
            if _share(s, lambda v: _EMAIL_RE.fullmatch(str(v).strip())) >= 0.8:
                role = "email"
            elif _share(s, lambda v: _URL_RE.fullmatch(str(v).strip())) >= 0.8:
                role = "url"
            elif _share(s, _is_ip) >= 0.8:
                role = "ip_address"
            elif _share(s, lambda v: _PHONE_RE.fullmatch(str(v).strip())) >= 0.8:
                role = "phone"
            elif _share(s, lambda v: _UNC_RE.fullmatch(str(v).strip()) or _WINPATH_RE.fullmatch(str(v).strip())
                        or _POSIXPATH_RE.fullmatch(str(v).strip())) >= 0.8:
                role = "file_path"
            elif _share(s, lambda v: _DOMAIN_USER_RE.fullmatch(str(v).strip())) >= 0.8:
                role = "username"
            elif _share(s, lambda v: _STREET_RE.match(str(v).strip())) >= 0.8:
                role = "address"
            elif _share(s, lambda v: str(v).strip().upper().startswith("POINT")
                        and not math.isnan(_parse_wkt_point(v)[0])) >= 0.8:
                role = "wkt_point"
        detected[col] = role

    # Geography: lat/lon and UTM pairs, matched on the rest of the name
    def _pairs(first_tokens, second_tokens, first_role, second_role, need=None):
        firsts = {}
        for col in df.columns:
            t = _tokens(col)
            if t and t[-1] in first_tokens and (need is None or need(t)) and detected.get(col) is None:
                firsts[tuple(t[:-1])] = col
        for col in df.columns:
            t = _tokens(col)
            if t and t[-1] in second_tokens and (need is None or need(t)) and tuple(t[:-1]) in firsts \
                    and detected.get(col) is None:
                first = firsts[tuple(t[:-1])]
                if pd.api.types.is_numeric_dtype(df[first]) and pd.api.types.is_numeric_dtype(df[col]):
                    detected[first], detected[col] = first_role, second_role

    _pairs({"latitude", "lat"}, {"longitude", "lon", "lng", "long"}, "latitude", "longitude")
    _pairs({"x"}, {"y"}, "utm_x", "utm_y", need=lambda t: "utm" in t)
    _pairs({"easting"}, {"northing"}, "utm_x", "utm_y")

    # Taxonomic rank fields are only kept when the values look like taxa;
    # class and order (e.g. sizeClass, sortOrder) also need another taxonomy field
    for col, role in list(detected.items()):
        if role and role.startswith("taxon:"):
            rank = role.split(":", 1)[1]
            if rank in ("Species", "Subspecies"):
                ok = _share(df[col], lambda v: re.fullmatch(r"[A-Za-z][a-z.-]*(?:\s+[a-z.-]+){0,2}", str(v).strip())) >= 0.8
            else:
                ok = _share(df[col], lambda v: _is_latin_word(v) or ":" in str(v)) >= 0.8
            others = sum(1 for c, r in detected.items() if c != col and r and (r.startswith("taxon") or r == "common_name"))
            if not ok or (rank in ("Class", "Order", "Phylum") and not others):
                detected[col] = None

    for col, role in detected.items():
        if role is not None:
            continue
        s = df[col]
        t = set(_tokens(col))
        non_blank = s[~_blank(s)]
        n, nunique = len(non_blank), non_blank.nunique()
        ratio = nunique / n if n else 0
        if pd.api.types.is_datetime64_any_dtype(s):
            role = "datetime"
        elif pd.api.types.is_bool_dtype(s) or isinstance(s.dtype, pd.CategoricalDtype):
            role = "categorical"
        elif pd.api.types.is_numeric_dtype(s):
            role = "integer_id" if (pd.api.types.is_integer_dtype(s) and nunique == n and n > 1
                                    and t & {"id", "key", "number", "num"}) else "numeric"
        else:
            text = non_blank.astype(str)
            if n and (text.str.len().mean() >= 50 or text.str.split().str.len().mean() >= 8):
                role = "long_text"
            elif t & {"id", "code", "number", "num", "no", "key", "accession"} and (ratio > 0.5 or nunique > 20) \
                    and not t & {"state", "county", "park", "unit", "country", "region", "network"}:
                role = "identifier"
            elif ratio <= 0.5 or (nunique <= 20 and ratio < 0.8):
                role = "categorical"
            else:
                role = "identifier"
        detected[col] = role

    detected.update(roles)
    return {col: detected[col] for col in df.columns}


# ──────────────────────────────────────────────────────────────────────────────
# Numeric
# ──────────────────────────────────────────────────────────────────────────────

def _synthesize_numeric(values: np.ndarray, decimals: int, is_int: bool, rng) -> np.ndarray:
    """
    New values shaped like *values* (smoothed bootstrap), adjusted so min,
    max, and median match exactly and mean and SD (ddof=1) match as closely
    as the rounding allows. Returned in random order.
    """
    n = len(values)
    if n <= 3 or values.min() == values.max():
        return rng.permutation(values)
    s = np.sort(values.astype(float))
    lo_v, hi_v, med = s[0], s[-1], float(np.median(s))
    mu, sd = s.mean(), s.std(ddof=1)
    iqr = np.subtract(*np.percentile(s, [75, 25]))
    spread = min(sd, iqr / 1.34) if iqr > 0 else sd
    bandwidth = 0.9 * spread * n ** -0.2

    x = np.sort(np.clip(rng.choice(s, n) + rng.normal(0, bandwidth, n), lo_v, hi_v))
    x[0], x[-1] = lo_v, hi_v
    k = n // 2
    if n % 2:
        x[k] = med
        fixed = [0, k, n - 1]
        lower, upper = np.arange(1, k), np.arange(k + 1, n - 1)
        lower_cap, upper_floor = med, med
    else:
        half_gap = (s[k] - s[k - 1]) / 2
        x[k - 1], x[k] = med - half_gap, med + half_gap
        fixed = [0, k - 1, k, n - 1]
        lower, upper = np.arange(1, k - 1), np.arange(k + 1, n - 1)
        lower_cap, upper_floor = med - half_gap, med + half_gap
    interior = np.concatenate([lower, upper])

    target_sum = mu * n
    target_sq = sd ** 2 * (n - 1) + n * mu ** 2
    if len(interior) >= 2:
        for _ in range(500):
            fixed_vals = x[fixed]
            need_sum = target_sum - fixed_vals.sum()
            need_sq = target_sq - (fixed_vals ** 2).sum()
            m = need_sum / len(interior)
            var = max(need_sq / len(interior) - m ** 2, 0.0)
            y = x[interior]
            cur_var = y.var()
            y = m + (y - y.mean()) * (math.sqrt(var / cur_var) if cur_var > 0 else 0.0)
            x[interior] = y
            x[lower] = np.clip(x[lower], lo_v, lower_cap)
            x[upper] = np.clip(x[upper], upper_floor, hi_v)
            if abs(x.sum() - target_sum) < 1e-9 * max(1.0, abs(target_sum)) and \
                    abs((x ** 2).sum() - target_sq) < 1e-9 * max(1.0, target_sq):
                break

    x = np.round(x, 0 if is_int else decimals)
    # Nudge interior values one unit at a time to bring the total closer to the target
    unit = 1.0 if is_int else 10.0 ** -decimals
    diff = round((round(target_sum / unit) * unit - x.sum()) / unit)
    lower_set = set(lower.tolist())
    for idx in rng.permutation(interior):
        if diff == 0:
            break
        step = unit if diff > 0 else -unit
        cap = lower_cap if idx in lower_set else hi_v
        floor = lo_v if idx in lower_set else upper_floor
        if floor <= x[idx] + step <= cap:
            x[idx] = round(x[idx] + step, 0 if is_int else decimals)
            diff -= 1 if diff > 0 else -1
    return rng.permutation(x)


# ──────────────────────────────────────────────────────────────────────────────
# Text-like replacements
# ──────────────────────────────────────────────────────────────────────────────

def _mask_code(value: str, rng) -> str:
    """Letters -> random letters (same case), digits -> random digits; punctuation kept."""
    out = []
    for ch in str(value):
        if ch.isdigit():
            out.append(str(rng.integers(0, 10)))
        elif ch.isalpha() and ch.isascii():
            letter = chr(rng.integers(0, 26) + ord("a"))
            out.append(letter.upper() if ch.isupper() else letter)
        else:
            out.append(ch)
    return "".join(out)


def _filler_text(length: int, rng) -> str:
    """Neutral filler text within about 10% of *length* characters."""
    if length <= 0:
        return ""
    words, sentence = [], []
    while sum(len(w) + 1 for w in words) < length + 20:
        sentence.append(_WORDS[rng.integers(0, len(_WORDS))])
        if len(sentence) >= rng.integers(6, 15):
            sentence[0] = sentence[0].capitalize()
            sentence[-1] += "."
            words += sentence
            sentence = []
    text = " ".join(words + sentence)
    cut = text.rfind(" ", 0, length + 1)
    text = text[:cut] if cut >= 0.9 * length else text[:length]
    text = text.rstrip(" .,")
    return (text[:1].upper() + text[1:] + ".") if text else "X"


def _fit_digits(template: str, digits: str) -> str:
    """Put *digits* into the digit positions of *template* (keeps its formatting)."""
    count = sum(c.isdigit() for c in template)
    if count == 11 and re.sub(r"\D", "", template).startswith("1"):
        digits = "1" + digits
    elif count < len(digits):
        digits = digits[-count:]
    elif count > len(digits):
        return None
    it = iter(digits)
    return "".join(next(it) if c.isdigit() else c for c in template)


class _Replacers:
    """Consistent replacements for contact, web, and system values, shared across fields."""

    def __init__(self, seed):
        self.seed = seed
        order = _value_rng(seed, "pool-order")
        self.emails = list(order.permutation(EMAIL_POOL))
        self.phones = list(order.permutation(PHONE_POOL))
        self.addresses = order.permutation(len(ADDRESS_POOL))
        self.email = _Mapper(self._make_email)
        self.phone = _Mapper(self._make_phone)
        self.url = _Mapper(lambda v, n: f"https://www.example.com/page/{n + 1}")
        self.ip = _Mapper(self._make_ip)
        self.path = _Mapper(self._make_path)
        self.username = _Mapper(lambda v, n: (f"TESTDOMAIN\\testuser{n + 1}" if "\\" in str(v) else f"testuser{n + 1}"))
        self.person = _Mapper(lambda v, n: f"Test Person {n + 1}")
        self.address_row = _Mapper(lambda v, n: n)

    def _make_email(self, value, n):
        if n < len(self.emails):
            return self.emails[n]
        local, domain = self.emails[n % len(self.emails)].split("@")
        return f"{local}{n + 1}@{domain}"

    def _make_phone(self, value, n):
        digits = self.phones[n] if n < len(self.phones) else f"{self.phones[n % len(self.phones)][:3]}5550{n % 100:03d}"
        fitted = _fit_digits(str(value), digits)
        return fitted if fitted else f"({digits[:3]}) {digits[3:6]}-{digits[6:]}"

    def _make_ip(self, value, n):
        if ":" in str(value):
            return f"2001:db8::{n + 1:x}"
        blocks = ["192.0.2", "198.51.100", "203.0.113"]
        return f"{blocks[(n // 254) % 3]}.{n % 254 + 1}"

    def _make_path(self, value, n):
        text = str(value).strip().rstrip("\\/")
        name = re.split(r"[\\/]", text)[-1]
        ext = name.rsplit(".", 1)[1] if "." in name and not name.startswith(".") else None
        leaf = f"file{n + 1}.{ext}" if ext else f"Folder{n + 1}"
        if text.startswith("\\\\"):
            return f"\\\\testserver\\share\\{leaf}"
        if re.match(r"^[A-Za-z]:", text):
            return f"C:\\TestFolder\\SubFolder\\{leaf}"
        if text.startswith("/"):
            return f"/test/folder/{leaf}"
        return leaf

    def address(self, key, part):
        """*part* ('street', 'city', 'state', 'postal_code', 'full') of the address for *key*."""
        n = self.address_row(key)
        row = ADDRESS_POOL.iloc[self.addresses[n % len(ADDRESS_POOL)]]
        value = row[part]
        if n >= len(ADDRESS_POOL) and part in ("street", "full"):
            value = value.replace(row["street"], f"{n + 1} {row['street'].split(' ', 1)[1]}", 1)
        return value

    def scrub(self, text):
        """Replace URLs, emails, phone numbers, paths, IPs, and DOMAIN\\user names embedded in *text*."""
        if not isinstance(text, str) or not text:
            return text
        text = _URL_RE.sub(lambda m: self.url(m.group(0)), text)
        text = _EMAIL_RE.sub(lambda m: self.email(m.group(0)), text)
        text = _PHONE_RE.sub(lambda m: self.phone(m.group(0)), text)
        text = _UNC_RE.sub(lambda m: self.path(m.group(0)), text)
        text = _WINPATH_RE.sub(lambda m: self.path(m.group(0)), text)
        text = _POSIXPATH_RE.sub(lambda m: self.path(m.group(0)) if not m.group(0).startswith("/page/") else m.group(0), text)
        text = _IP_CANDIDATE_RE.sub(lambda m: self.ip(m.group(0)) if _is_ip(m.group(0)) else m.group(0), text)
        text = _DOMAIN_USER_RE.sub(lambda m: self.username(m.group(0)), text)
        return text


# ──────────────────────────────────────────────────────────────────────────────
# Taxonomy
# ──────────────────────────────────────────────────────────────────────────────

_QUALIFIERS = re.compile(r"\b(sp|spp|cf|aff|ssp|subsp|var|f|nr|complex|group|gr)\.?(?=\s|$)", re.I)


def _clean_taxon(value) -> str:
    text = re.sub(r"\(.*?\)", " ", str(value))
    text = text.split(":")[-1]                       # "Arthropoda: ...: Bovicola" -> "Bovicola"
    return " ".join(text.split())


def _looks_common(value, tsns_lookup) -> bool:
    """True for a common name in a scientific-name field ('Rocky Mountain Elk', 'Deer, mule')."""
    text = _clean_taxon(value)
    if not text or (tsns_lookup is not None and text.lower() in tsns_lookup):
        return False
    words = _QUALIFIERS.sub(" ", text).split()
    return ("," in str(value) or bool(re.search(r"\d", text)) or text[0].islower()
            or sum(w[0].isupper() for w in words) >= 2)


def _guess_rank(value, tsns_lookup) -> str | None:
    """Pool rank of a taxon name: from tsns.parquet if given, else from its form."""
    text = _clean_taxon(value)
    if not text:
        return None
    if tsns_lookup is not None:
        hit = tsns_lookup.get(text.lower())
        if hit is not None:
            return _RANK_ALIASES.get(str(hit[0]).lower())
    words = _QUALIFIERS.sub(" ", text).split()
    if not words:
        return None
    if len(words) >= 3 and words[1].islower() and words[2].islower():
        return "Subspecies"
    if len(words) >= 2 and words[1].islower():
        return "Species"
    w = words[0].lower()
    if w.endswith(("idae", "aceae", "inae", "oideae", "ini", "oidea")):
        return "Family"
    if w.endswith(("ales", "iformes", "ptera", "poda")):
        return "Order"
    if w.endswith(("opsida", "phyceae")) or w in ("insecta", "aves", "mammalia", "reptilia", "amphibia",
                                                  "actinopterygii", "bivalvia", "gastropoda", "malacostraca",
                                                  "arachnida", "clitellata", "oligochaeta", "polychaeta"):
        return "Class"
    if w.endswith("phyta") or w in ("chordata", "arthropoda", "mollusca", "annelida", "nematoda", "cnidaria",
                                    "platyhelminthes", "porifera", "echinodermata", "bryozoa"):
        return "Phylum"
    if w in ("animalia", "plantae", "fungi", "bacteria", "protozoa", "chromista", "archaea"):
        return "Kingdom"
    return "Genus"


_ANIMAL_NAMES = {"insecta", "aves", "mammalia", "reptilia", "amphibia", "actinopterygii", "bivalvia", "gastropoda",
                 "malacostraca", "arachnida", "clitellata", "oligochaeta", "polychaeta", "ostracoda", "amphipoda",
                 "isopoda", "decapoda", "chordata", "arthropoda", "mollusca", "annelida", "nematoda", "cnidaria",
                 "platyhelminthes", "porifera", "echinodermata", "bryozoa", "animalia", "holothuroidea",
                 "echinoidea", "asteroidea", "anthozoa", "hydrozoa", "actiniaria", "crustacea", "copepoda"}
_PLANT_NAMES = {"plantae", "tracheophyta", "magnoliopsida", "liliopsida", "pinopsida", "polypodiopsida",
                "bryophyta", "chlorophyta"}


def _guess_kingdom(name: str) -> str | None:
    """'Animalia' or 'Plantae' when a higher-rank name's form gives it away, else None."""
    w = _clean_taxon(name).split()[0].lower() if _clean_taxon(name) else ""
    if w in _ANIMAL_NAMES or w.endswith(("idae", "inae", "oidea", "iformes", "ptera", "poda", "ini")):
        return "Animalia"
    if w in _PLANT_NAMES or w.endswith(("aceae", "oideae", "ales", "opsida", "phyta")):
        return "Plantae"
    return None


def _taxon_value(entry, rank, epithet_only=False):
    """*entry*'s name at *rank*; falls back to the species for entries with no subspecies."""
    value = entry["Subspecies"] if rank == "Subspecies" and entry["Subspecies"] else entry[rank] \
        if rank != "Subspecies" else entry["Species"]
    if epithet_only and rank in ("Species", "Subspecies") and isinstance(value, str):
        return value.split()[-1]
    return value


def _replace_taxonomy(df, out, roles, tsns_lookup, seed, rng, notes):
    """Fill the taxonomy fields of *out*; returns the endangered species added."""
    taxon_cols = [c for c, r in roles.items() if r.startswith("taxon:") or r in ("taxon_name", "common_name")]
    if not taxon_cols:
        return []

    def prefix(col):
        t = _tokens(col)
        role = roles[col]
        if role.startswith("taxon:"):
            return tuple(t[:-1])
        if role == "common_name":
            return tuple(t[:-2]) if t[-1] == "name" else tuple(t[:-1])
        return ()

    groups = defaultdict(list)
    for col in taxon_cols:
        groups[prefix(col)].append(col)
    for p, cols in groups.items():
        if p and not any(roles[c].startswith("taxon:") or roles[c] == "taxon_name" for c in cols):
            groups[()].extend(cols)
            groups[p] = []

    source_names = set()
    for col in taxon_cols:
        if roles[col] != "common_name":
            source_names |= {_clean_taxon(v).lower() for v in df[col].dropna().unique()}

    epithet_only = {}
    for col in taxon_cols:
        if roles[col] in ("taxon:Species", "taxon:Subspecies"):
            epithet_only[col] = _share(df[col], lambda v: len(str(v).split()) == 1) >= 0.8

    # Anchor (rank, name, kingdom hint) of every record in every group
    anchors = {}
    level = {r: i for i, r in enumerate(RANKS)}
    value_rank = {}
    for p, cols in groups.items():
        if not cols:
            continue
        kingdom_col = next((c for c in cols if roles[c] == "taxon:Kingdom"), None)
        row_anchor = []
        for idx in df.index:
            best, best_level = None, -1.0
            for col in cols:
                value = df.at[idx, col]
                if roles[col] == "common_name" or pd.isna(value) or not str(value).strip():
                    continue
                if roles[col] == "taxon_name":
                    if value not in value_rank:
                        value_rank[value] = "common" if _looks_common(value, tsns_lookup) \
                            else _guess_rank(value, tsns_lookup)
                    rank = value_rank[value]
                else:
                    rank = roles[col].split(":", 1)[1]
                if not rank:
                    continue
                # A common name stands in for a species, but a scientific name in the same record wins
                anchor_rank, this_level = ("Species", level["Species"] - 0.5) if rank == "common" \
                    else (rank, float(level[rank]))
                if this_level > best_level:
                    name = _clean_taxon(value)
                    if rank in ("Species", "Subspecies") and roles[col] != "taxon_name" and epithet_only.get(col):
                        genus_col = next((c for c in cols if roles[c] == "taxon:Genus"), None)
                        genus = df.at[idx, genus_col] if genus_col else ""
                        name = f"{genus} {name}".strip()
                    best, best_level = (anchor_rank, name), this_level
            if best is None:
                row_anchor.append(None)
                continue
            kingdom = str(df.at[idx, kingdom_col]) if kingdom_col and pd.notna(df.at[idx, kingdom_col]) else None
            if kingdom is None and tsns_lookup is not None:
                hit = tsns_lookup.get(best[1].lower())
                kingdom = hit[1] if hit is not None else None
            if kingdom is None:
                kingdom = _guess_kingdom(best[1])
            row_anchor.append((best[0], best[1].lower(), kingdom))
        anchors[p] = row_anchor

    # Names whose kingdom is still unknown take the most common known kingdom
    known = pd.Series([a[2] for rows in anchors.values() for a in rows if a and a[2] in ("Animalia", "Plantae")])
    if not known.empty:
        majority = known.mode().iloc[0]
        anchors = {p: [(a[0], a[1], a[2] or majority) if a else a for a in rows] for p, rows in anchors.items()}

    # Choose a pool entry for every distinct anchor
    distinct = sorted({a for rows in anchors.values() for a in rows if a is not None},
                      key=lambda a: (level[a[0]], a[1]))
    pool = TAXA_POOL[~TAXA_POOL["Species"].str.lower().isin(source_names)].reset_index(drop=True)
    endangered = pool.index[pool["endangered"]].tolist()
    ordinary = pool.index[~pool["endangered"]].tolist()
    species_level = [a for a in distinct if a[0] in ("Species", "Subspecies")] or distinct
    n_endangered = min(len(endangered), len(species_level), max(1, round(0.1 * len(species_level))))
    chosen_endangered = {species_level[i] for i in rng.choice(len(species_level), n_endangered, replace=False)}
    endangered_queue = list(rng.permutation(endangered))
    ordinary_queue = []

    def eligible(indices, anchor, strict=False):
        """Entries in *indices* that suit *anchor* (rank and kingdom); strict=False relaxes when none do."""
        rank, _, kingdom = anchor
        out_idx = list(indices)
        if kingdom in ("Animalia", "Plantae"):        # kingdom matters more than an exact rank
            same = [i for i in out_idx if pool.at[i, "Kingdom"] == kingdom]
            out_idx = same if (same or strict) else out_idx
        if rank == "Subspecies":                       # else a species stands in for the subspecies
            with_sub = [i for i in out_idx if pool.at[i, "Subspecies"]]
            out_idx = with_sub if (with_sub or strict) else out_idx
        return out_idx if (out_idx or strict) else list(indices)

    assignment = {}
    used_endangered = []
    for anchor in distinct:
        # Some entries are listed only as a subspecies (e.g. Florida panther), so
        # a species-level name gets an entry listed as a species
        listed = [i for i in endangered_queue if anchor[0] != "Species" or not pool.at[i, "Subspecies"]]
        if anchor in chosen_endangered and listed:
            pick = eligible(listed, anchor)[0]
            endangered_queue.remove(pick)
            used_endangered.append(_taxon_value(pool.loc[pick], anchor[0]))
        else:
            # Reshuffle the pool when the queue has nothing suitable left, so entries
            # are reused only after every suitable one has been used
            if not eligible(ordinary_queue, anchor, strict=True):
                ordinary_queue += list(rng.permutation(ordinary))
            pick = eligible(ordinary_queue, anchor)[0]
            ordinary_queue.remove(pick)
        assignment[anchor] = pool.loc[pick]

    for p, cols in groups.items():
        if not cols:
            continue
        for col in cols:
            values = []
            for pos, idx in enumerate(df.index):
                source = df.at[idx, col]
                anchor = anchors[p][pos]
                if pd.isna(source) or not str(source).strip() or anchor is None:
                    values.append(source)     # missing, or not a taxon name (e.g. "unknown")
                    continue
                entry = assignment[anchor]
                if roles[col] == "common_name":
                    values.append(entry["commonName"])
                elif roles[col] == "taxon_name":
                    rank = value_rank.get(source) or anchor[0]
                    values.append(entry["commonName"] if rank == "common" else _taxon_value(entry, rank))
                else:
                    rank = roles[col].split(":", 1)[1]
                    values.append(_taxon_value(entry, rank, epithet_only.get(col, False)))
            out[col] = pd.Series(values, index=df.index, dtype=object)
    if used_endangered:
        notes.append(("(endangered taxa)", "; ".join(used_endangered)))
    return used_endangered


# ──────────────────────────────────────────────────────────────────────────────
# Dates
# ──────────────────────────────────────────────────────────────────────────────

# Share of records in which one date field must be on or before another for
# the ordering to be kept (real data often has a few out-of-order records)
DATE_ORDER_THRESHOLD = 0.95


def _replace_dates(df, out, cols, rng, notes):
    if not cols:
        return
    present = {c: df[c].notna() for c in cols}
    edges = {}   # (a, b) -> (share of records with a <= b, strict: a < b in every record)
    for a in cols:
        for b in cols:
            if a == b:
                continue
            both = present[a] & present[b]
            if not both.any():
                continue
            gaps = df.loc[both, b] - df.loc[both, a]
            share = float((gaps >= pd.Timedelta(0)).mean())
            if share >= DATE_ORDER_THRESHOLD:
                edges[(a, b)] = (share, bool((gaps > pd.Timedelta(0)).all()))
    # Fields that are usually equal qualify both ways: keep the better-supported
    # direction (the earlier field first on a tie)
    for (a, b) in list(edges):
        if (a, b) in edges and (b, a) in edges:
            weaker = (b, a) if (edges[(a, b)][0], -cols.index(a)) >= (edges[(b, a)][0], -cols.index(b)) else (a, b)
            del edges[weaker]
    preds = {c: [a for (a, b) in edges if b == c] for c in cols}
    # Topological order (column order breaks ties)
    order, remaining = [], list(cols)
    while remaining:
        ready = [c for c in remaining if all(p in order for p in preds[c])]
        if not ready:                    # cycle (shouldn't happen); fall back to column order
            ready = remaining[:1]
        order.append(ready[0])
        remaining.remove(ready[0])

    def has_time(series):
        values = series.dropna()
        return bool((values != values.dt.normalize()).any())

    for col in order:
        src = df[col]
        mask = present[col]
        n = int(mask.sum())
        if n == 0:
            out[col] = src
            continue
        timed = has_time(src)
        unit = pd.Timedelta(seconds=1) if timed else pd.Timedelta(days=1)
        lo, hi = src.min(), src.max()
        shuffled = pd.Series(rng.permutation(src[mask].to_numpy()), index=src.index[mask])
        # Jitter by up to 15 days, or a quarter of the field's range if that's shorter,
        # reflecting off the source min/max so values don't pile up at the ends
        reach = min(pd.Timedelta(days=15), (hi - lo) / 4)
        if timed:
            secs = int(reach.total_seconds())
            jitter = pd.to_timedelta(rng.integers(-secs, secs + 1, n), unit="s")
        else:
            days = int(reach / pd.Timedelta(days=1))
            jitter = pd.to_timedelta(rng.integers(-days, days + 1, n), unit="D")
        values = shuffled + jitter
        values = values.where(values <= hi, hi - (values - hi))
        values = values.where(values >= lo, lo + (lo - values)).clip(lo, hi)

        ps = [p for p in preds[col] if p in out.columns]
        if ps:
            def median_gap(p):
                both = present[p] & mask
                return (df.loc[both, col] - df.loc[both, p]).median()
            anchor = min(ps, key=median_gap)
            both_idx = df.index[present[anchor] & mask]
            gaps = (df.loc[both_idx, col] - df.loc[both_idx, anchor]).to_numpy()
            values.loc[both_idx] = out.loc[both_idx, anchor] + pd.to_timedelta(rng.choice(gaps, len(both_idx)))
            # The gaps carry the source's exceptions; orderings that always hold are enforced
            for p in [p for p in ps if edges[(p, col)][0] == 1.0]:
                p_idx = df.index[mask & out[p].notna()]
                floor = out.loc[p_idx, p] + (unit if edges[(p, col)][1] else pd.Timedelta(0))
                need = values.loc[p_idx] < floor
                values.loc[floor.index[need]] = floor[need]
        result = pd.Series(pd.NaT, index=src.index, dtype=src.dtype)
        result.loc[values.index] = values
        if not timed:
            result = result.dt.normalize()
        out[col] = result
    for (a, b), (share, strict) in edges.items():
        notes.append(("(date order)", f"{a} {'<' if strict else '<='} {b} in {share:.1%} of source records"))


# ──────────────────────────────────────────────────────────────────────────────
# Geography
# ──────────────────────────────────────────────────────────────────────────────

_EARTH_RADIUS_M = 6_371_008.8
# Latitude/longitude distances use a spherical earth, which can differ from the
# true (ellipsoidal) distance by up to about 0.5%, so moves are kept within
# 995 m on the sphere to stay within 1 km on the ground
_SPHERE_LIMIT_M = 995.0


def _disk_offset(rng, radius=1000.0):
    """(distance, azimuth) of a uniform random point within *radius* meters."""
    return radius * math.sqrt(rng.random()), rng.uniform(0, 360)


def _destination(lat, lon, azimuth, distance):
    """(lat, lon) *distance* meters from (lat, lon) along *azimuth* degrees (spherical earth)."""
    phi1, lam1, theta = math.radians(lat), math.radians(lon), math.radians(azimuth)
    delta = distance / _EARTH_RADIUS_M
    phi2 = math.asin(math.sin(phi1) * math.cos(delta) + math.cos(phi1) * math.sin(delta) * math.cos(theta))
    lam2 = lam1 + math.atan2(math.sin(theta) * math.sin(delta) * math.cos(phi1),
                             math.cos(delta) - math.sin(phi1) * math.sin(phi2))
    return math.degrees(phi2), (math.degrees(lam2) + 540) % 360 - 180


def _distance(lat1, lon1, lat2, lon2):
    """Great-circle distance in meters (haversine, spherical earth)."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin((phi2 - phi1) / 2) ** 2
         + math.cos(phi1) * math.cos(phi2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 2 * _EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))


def _move_latlon(lat, lon, decimals, rng):
    for _ in range(50):
        dist, az = _disk_offset(rng, _SPHERE_LIMIT_M)
        new_lat, new_lon = _destination(lat, lon, az, dist)
        new_lat, new_lon = round(new_lat, decimals), round(new_lon, decimals)
        if _distance(lat, lon, new_lat, new_lon) <= _SPHERE_LIMIT_M:
            return new_lat, new_lon
    return round(lat, decimals), round(lon, decimals)


def _replace_points(df, out, roles, seed):
    def partner(col, mine, other):
        t = _tokens(col)
        for c, r in roles.items():
            if r == other and _tokens(c)[:-1] == t[:-1]:
                return c
        return None

    for lat_col in [c for c, r in roles.items() if r == "latitude"]:
        lon_col = partner(lat_col, "latitude", "longitude")
        dec = max(_column_decimals(df[lat_col]), _column_decimals(df[lon_col])) if lon_col else _column_decimals(df[lat_col])
        lats, lons = df[lat_col].copy().astype(float), (df[lon_col].copy().astype(float) if lon_col else None)
        for idx in df.index:
            lat = df.at[idx, lat_col]
            lon = df.at[idx, lon_col] if lon_col else np.nan
            if pd.isna(lat) and pd.isna(lon):
                continue
            rng = _value_rng(seed, "point", float(lat) if pd.notna(lat) else None, float(lon) if pd.notna(lon) else None)
            if pd.notna(lat) and pd.notna(lon):
                new_lat, new_lon = _move_latlon(float(lat), float(lon), dec, rng)
                lats[idx], lons[idx] = new_lat, new_lon
            elif pd.notna(lat):
                lats[idx] = round(float(lat) + rng.uniform(-1, 1) * 1000 / 111_320, dec)
            else:
                lons[idx] = round(float(lon) + rng.uniform(-1, 1) * 1000 / 111_320 * 0.5, dec)
        out[lat_col] = lats.astype(df[lat_col].dtype)
        if lon_col:
            out[lon_col] = lons.astype(df[lon_col].dtype)
    for lon_col in [c for c, r in roles.items() if r == "longitude" and c not in out.columns]:
        dec = _column_decimals(df[lon_col])
        out[lon_col] = df[lon_col].map(lambda v: v if pd.isna(v) else round(
            float(v) + _value_rng(seed, "lon", float(v)).uniform(-1, 1) * 1000 / 111_320 * 0.5, dec))

    for x_col in [c for c, r in roles.items() if r == "utm_x"]:
        y_col = partner(x_col, "utm_x", "utm_y")
        dec = max(_column_decimals(df[x_col]), _column_decimals(df[y_col]) if y_col else 0)
        xs = df[x_col].copy().astype(float)
        ys = df[y_col].copy().astype(float) if y_col else None
        for idx in df.index:
            x = df.at[idx, x_col]
            y = df.at[idx, y_col] if y_col else np.nan
            if pd.isna(x) and pd.isna(y):
                continue
            rng = _value_rng(seed, "utm", float(x) if pd.notna(x) else None, float(y) if pd.notna(y) else None)
            for _ in range(50):
                dist, az = _disk_offset(rng)
                dx, dy = dist * math.sin(math.radians(az)), dist * math.cos(math.radians(az))
                nx = round(float(x) + dx, dec) if pd.notna(x) else np.nan
                ny = round(float(y) + dy, dec) if pd.notna(y) else np.nan
                if math.hypot((nx - x) if pd.notna(x) else 0, (ny - y) if pd.notna(y) else 0) <= 1000:
                    break
            xs[idx] = nx
            if y_col:
                ys[idx] = ny
        out[x_col] = xs.round(dec).astype(df[x_col].dtype)
        if y_col:
            out[y_col] = ys.round(dec).astype(df[y_col].dtype)
    for y_col in [c for c, r in roles.items() if r == "utm_y" and c not in out.columns]:
        dec = _column_decimals(df[y_col])
        out[y_col] = df[y_col].map(lambda v: v if pd.isna(v) else round(
            float(v) + _value_rng(seed, "utmy", float(v)).uniform(-1000, 1000), dec)).astype(df[y_col].dtype)

    for col in [c for c, r in roles.items() if r == "wkt_point"]:
        def move(value):
            lon, lat, ok = _parse_wkt_point(value)
            if not ok or math.isnan(lon):
                return value
            numbers = re.findall(r"-?\d+(?:\.\d+)?", str(value))
            dec = max((_decimals(n) for n in numbers[:2]), default=6)
            new_lat, new_lon = _move_latlon(lat, lon, dec, _value_rng(seed, "point", lat, lon))
            return f"POINT ({new_lon:.{dec}f} {new_lat:.{dec}f})"
        out[col] = df[col].map(lambda v: v if _blank(pd.Series([v])).iloc[0] else move(v))


# ──────────────────────────────────────────────────────────────────────────────
# Main entry point
# ──────────────────────────────────────────────────────────────────────────────

def make_dummy_dataset(df: pd.DataFrame, roles: dict | None = None, tsns_path: str | None = None,
                       seed: int | None = None):
    """
    Build a dummy copy of *df*.

    Args:
        df: Source data (typed: numeric, datetime, and text fields).
        roles: Optional {field: role} overrides (see the module docstring).
        tsns_path: Optional tsns.parquet (ITIS names, from section 3), used to
            tell the rank of taxon names more accurately.
        seed: Seed for reproducible output; with the same seed, an
            identifier, contact, or point gets the same replacement in every
            file.

    Returns:
        (dummy DataFrame, comparison DataFrame). The comparison has one row
        per field (role, data types, missing counts, distinct counts, and
        summary statistics before and after) plus notes on the dataset's
        missing totals, date orderings, and endangered taxa added.
    """
    if seed is None:
        seed = int(np.random.default_rng().integers(2 ** 32))
    rng = np.random.default_rng(seed)
    roles = detect_roles(df, roles)
    tsns_lookup = None
    if tsns_path:
        tsns = pd.read_parquet(tsns_path, columns=["testName", "taxonRank", "kingdom"])
        tsns = tsns.drop_duplicates("testName")
        tsns_lookup = dict(zip(tsns["testName"].str.lower(), zip(tsns["taxonRank"], tsns["kingdom"])))

    replacers = _Replacers(seed)
    out = pd.DataFrame(index=df.index)
    notes = []

    _replace_taxonomy(df, out, roles, tsns_lookup, seed, rng, notes)
    _replace_dates(df, out, [c for c, r in roles.items() if r == "datetime"], rng, notes)
    _replace_points(df, out, roles, seed)

    # Address fields that belong together share one pool address per record
    address_cols = [c for c, r in roles.items() if r in ("address", "city", "postal_code")]
    state_cols = [c for c in df.columns if roles[c] in ("categorical", "state") and
                  set(_tokens(c)) & {"state"} and address_cols]
    for c in state_cols:
        roles[c] = "state"
    address_group = address_cols + state_cols
    if address_group:
        keys = df[address_group].astype(str).agg("|".join, axis=1)
        for col in address_group:
            role = roles[col]
            src = df[col]
            if role == "address":
                part = "full" if _share(src, lambda v: "," in str(v)) >= 0.5 else "street"
            else:
                part = {"city": "city", "postal_code": "postal_code", "state": "state"}[role]
            values = []
            for idx in df.index:
                v = src[idx]
                if _blank(pd.Series([v])).iloc[0]:
                    values.append(v)
                    continue
                new = replacers.address(keys[idx], part)
                if part == "postal_code":
                    new = _fit_digits(str(v), new + "0000") if len(re.sub(r"\D", "", str(v))) == 9 else new
                values.append(new)
            out[col] = pd.Series(values, index=df.index, dtype=object)

    simple = {
        "email": replacers.email, "phone": replacers.phone, "url": replacers.url, "ip_address": replacers.ip,
        "file_path": replacers.path, "username": replacers.username, "person_name": replacers.person,
    }
    for col in df.columns:
        if col in out.columns:
            continue
        role = roles[col]
        src = df[col]
        blank = _blank(src)
        if role in simple:
            fn = simple[role]
            out[col] = src.where(blank, src.map(lambda v: fn(v) if pd.notna(v) else v))
        elif role == "keep":
            out[col] = src.map(replacers.scrub) if (pd.api.types.is_object_dtype(src) or pd.api.types.is_string_dtype(src)) else src
        elif role == "numeric":
            values = src[~src.isna()].to_numpy(dtype=float)
            is_int = pd.api.types.is_integer_dtype(src)
            synth = _synthesize_numeric(values, _column_decimals(src), is_int, rng) if len(values) else values
            result = src.copy().astype(float)
            result[~src.isna()] = synth
            out[col] = result.round(0).astype(src.dtype) if is_int else result.astype(src.dtype)
        elif role in ("integer_id", "identifier", "taxon_id"):
            mapping, used = {}, set()
            integer = pd.api.types.is_integer_dtype(src)
            source_values = set(src[~blank].unique())     # no real value may appear as a replacement
            for v in src[~blank].unique():
                for attempt in range(100):
                    value_rng = _value_rng(seed, "id", str(v), attempt)
                    if integer:
                        digits = len(str(abs(int(v))))
                        new = int(value_rng.integers(10 ** (digits - 1) if digits > 1 else 0, 10 ** digits))
                        new = -new if int(v) < 0 else new
                    else:
                        new = _mask_code(v, value_rng)
                    if new not in source_values and new not in used:
                        break
                else:   # too few codes of this length: widen
                    new = (max(used) + 1) if integer else f"{new}{len(used)}"
                used.add(new)
                mapping[v] = new
            mapped = src.map(lambda v: mapping.get(v, v))
            out[col] = mapped.astype(src.dtype) if integer else mapped.map(replacers.scrub)
        elif role == "categorical":
            values = src[~blank]
            freq = values.value_counts(normalize=True)
            if values.empty:
                out[col] = src
                continue
            cats = list(freq.index)
            # Every category once, the rest drawn by the source frequencies
            p = freq.to_numpy(dtype=float)
            extra = rng.choice(len(cats), len(values) - len(cats), p=p / p.sum())
            draw = cats + [cats[i] for i in extra]
            draw = [draw[i] for i in rng.permutation(len(draw))]
            result = src.copy().astype(object)
            result[~blank] = draw
            scrubbed = result.map(replacers.scrub) if not pd.api.types.is_bool_dtype(src) else result
            if pd.api.types.is_bool_dtype(src) or isinstance(src.dtype, pd.CategoricalDtype):
                out[col] = scrubbed.astype(src.dtype)
            else:
                out[col] = scrubbed
        elif role == "long_text":
            out[col] = src.map(lambda v: v if pd.isna(v) or not str(v).strip()
                               else _filler_text(len(str(v)), _value_rng(seed, "text", str(v), rng.integers(1 << 30))))
        elif role == "datetime":
            out[col] = src
        else:
            raise ValueError(f"Unknown role {role!r} for field '{col}'")

    for col in out.columns:
        if roles[col] in ("common_name",):
            out[col] = out[col].map(replacers.scrub)

    out = out[list(df.columns)]
    for col in df.columns:
        if str(out[col].dtype) != str(df[col].dtype):
            try:
                out[col] = out[col].astype(df[col].dtype)
            except (TypeError, ValueError):
                pass

    comparison = _compare(df, out, roles, notes)
    return out, comparison


def _compare(df, out, roles, notes):
    rows = []
    for col in df.columns:
        src, new = df[col], out[col]
        row = {
            "field": col, "role": roles[col],
            "dtype_source": str(src.dtype), "dtype_dummy": str(new.dtype),
            "missing_source": int(_blank(src).sum()), "missing_dummy": int(_blank(new).sum()),
            "distinct_source": int(src[~_blank(src)].nunique()), "distinct_dummy": int(new[~_blank(new)].nunique()),
        }
        if pd.api.types.is_numeric_dtype(src) and not pd.api.types.is_bool_dtype(src):
            for stat in ("min", "max", "mean", "median", "std"):
                row[f"{stat}_source"] = getattr(src, stat)()
                row[f"{stat}_dummy"] = getattr(pd.to_numeric(new, errors="coerce"), stat)()
        note = ""
        if roles[col] == "categorical" and row["distinct_dummy"] < row["distinct_source"]:
            note = "categories merged when embedded URLs/paths/emails were replaced"
        row["notes"] = note
        rows.append(row)
    rows.append({"field": "(dataset)", "missing_source": int(sum(r["missing_source"] for r in rows)),
                 "missing_dummy": int(sum(r["missing_dummy"] for r in rows))})
    for field, text in notes:
        rows.append({"field": field, "notes": text})
    return pd.DataFrame(rows)


# ──────────────────────────────────────────────────────────────────────────────
# Files and CLI
# ──────────────────────────────────────────────────────────────────────────────

def read_dataset(path) -> pd.DataFrame:
    """Read a csv, parquet, or Excel file; csv and Excel values are typed with infer_types()."""
    path = Path(path)
    ext = path.suffix.lower()
    if ext == ".parquet":
        return pd.read_parquet(path)
    if ext == ".csv":
        df = pd.read_csv(path, dtype=str)
    elif ext in (".xlsx", ".xls"):
        df = pd.read_excel(path, dtype=str)
    else:
        raise ValueError(f"Unsupported file type '{ext}'; use .csv, .parquet, or .xlsx")
    return infer_types(df)


def write_dataset(df: pd.DataFrame, path) -> None:
    path = Path(path)
    ext = path.suffix.lower()
    if ext == ".parquet":
        df.to_parquet(path, index=False)
    elif ext in (".xlsx", ".xls"):
        df.to_excel(path, index=False)
    else:
        df.to_csv(path, index=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Create a dummy copy of a dataset for sharing or testing.")
    parser.add_argument("--input", required=True, help="Source csv, parquet, or xlsx file.")
    parser.add_argument("--output", help="Output file (default: <input>_dummy.<ext> next to the input).")
    parser.add_argument("--seed", type=int, help="Seed for reproducible output.")
    parser.add_argument("--tsns", help="Optional tsns.parquet, to tell taxon ranks more accurately.")
    parser.add_argument("--role", action="append", default=[], metavar="FIELD=ROLE",
                        help="Override a field's role, e.g. --role siteCode=identifier (repeatable).")
    args = parser.parse_args(argv)

    source = Path(args.input)
    output = Path(args.output) if args.output else source.with_name(f"{source.stem}_dummy{source.suffix}")
    roles = {}
    for item in args.role:
        field, _, role = item.partition("=")
        if not role:
            parser.error(f"--role needs FIELD=ROLE (got {item!r})")
        roles[field] = role

    df = read_dataset(source)
    dummy, comparison = make_dummy_dataset(df, roles=roles, tsns_path=args.tsns, seed=args.seed)
    write_dataset(dummy, output)
    comparison_path = output.with_name(f"{output.stem}_comparison.csv")
    comparison.to_csv(comparison_path, index=False)
    print(f"Wrote {output} ({len(dummy):,} rows, {len(dummy.columns)} fields)")
    print(f"Wrote {comparison_path}")
    return dummy, comparison


if __name__ == "__main__":
    main()
