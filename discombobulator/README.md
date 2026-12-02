# Discombobulator

Discombobulator makes a dummy (synthetic) copy of a dataset. The copy has the same fields, data types, missing values, and summary statistics as the original, but every sensitive value is replaced. Use it to share a dataset's structure for a demo, a test, or help with a problem without releasing the real data.

The work is done by one self-contained Python script, [utils/dummy_data_generator.py](utils/dummy_data_generator.py). You can run it from the Quarto template [data_discombobulator.qmd](data_discombobulator.qmd), from the command line, or from your own Python code.

## Project layout

```
discombobulator/
├── data/
│   └── 1_source/              # put the original data file here; the dummy copy is written here too
├── utils/
│   └── dummy_data_generator.py
├── data_discombobulator.qmd   # step-by-step template for running the script
├── environment.yml            # conda environment (dpkg)
└── Discombobulator.Rproj
```

Everything in `data/1_source/` except `.gitkeep` is ignored by Git, so the original data is never committed.

## Environment setup

You only need to do this once. If you already have the `dpkg` environment from the Data Packager Template, skip to [Quick start](#quick-start).

### Software

Install these from the **NPS Company Portal**:

- **Miniforge3** (Python and the `conda` environment manager). This is all you need to run the script from the command line.
- **R** and **RStudio** (or Positron), to run the `data_discombobulator.qmd` template.

### Create the `dpkg` conda environment

The Python dependencies are pinned in [environment.yml](environment.yml), which defines a conda environment named `dpkg`. The script itself needs only pandas and numpy, plus fastparquet (or pyarrow) for parquet files and openpyxl for Excel files. The other packages in the file match the Data Packager Template, so one environment works for both.

1. Open **Miniforge Prompt** from the Start menu.
2. Go to the project folder: `cd path\to\discombobulator`
3. Create the environment: `conda env create -f environment.yml`
4. Check that `dpkg` is listed: `conda env list`

If `environment.yml` changes later, update the environment with `conda env update -f environment.yml --prune`.

### Point RStudio at the `dpkg` environment (for the .qmd)

1. Open `Discombobulator.Rproj` in RStudio.
2. Go to **Tools > Project Options > Python**, click **Select...**, choose the **Conda Environments** tab, and select `dpkg`.
3. Click **Apply**/**OK** and let RStudio restart the R session.

The template runs Python through `reticulate`, so install it once if you don't have it: `install.packages("reticulate")`.

If RStudio doesn't list `dpkg`, use **Browse...** and pick the environment's `python.exe`, usually `C:\Users\<your-username>\AppData\Local\miniforge3\envs\dpkg\python.exe`.

> `.Renviron` holds IRMA database connection settings carried over from the Data Packager Template. Discombobulator doesn't use them, and the file is ignored by Git.

## Quick start

1. Copy the original data file (`.csv`, `.parquet`, `.xlsx`, or `.xls`) into `data/1_source/`.
2. Run the script in one of these ways:
   - **Quarto template**: open `data_discombobulator.qmd`, set `input_file` in the Settings chunk, and run the chunks in order.
   - **Command line** (Miniforge Prompt, from the project folder):

     ``` bash
     conda activate dpkg
     python utils/dummy_data_generator.py --input data/1_source/site_data.csv --seed 42
     ```

3. Review `data/1_source/<name>_dummy_comparison.csv` and the dummy file itself.
4. Share only the `_dummy` file.

## What the script does

- **Types and missing data**: every field keeps its data type, and its missing values stay in the same records, so per-field and per-dataset missing amounts are identical.
- **Numbers**: new values are drawn from the field's own distribution, then adjusted so the min, max, and median match exactly and the mean and standard deviation match to within the source's rounding.
- **Categories**: every category is kept, and values are resampled by their source frequencies.
- **Dates**: jittered. When one date field is on or before another in at least 95% of records (`DATE_ORDER_THRESHOLD`), the later field is built from the earlier one plus gaps drawn from the source. This keeps the ordering, its exceptions, and how often the dates are equal.
- **Taxonomy**: names are replaced with taxa of the same rank from the built-in `TAXA_POOL` (85 US plants and animals with a full kingdom-to-subspecies hierarchy, 20 of them ESA-endangered). Genus, family, and other rank fields stay consistent within each record, plants stay plants and animals stay animals, and one or more endangered species that aren't in the source are always added. Common names in a scientific-name field get the replacement's common name. Endangered listings change, so check [ECOS](https://ecos.fws.gov) before relying on a status.
- **Locations**: latitude/longitude, UTM x/y, and WKT points move to a random point within 1 km and keep their precision. Every record with the same source point gets the same new point, so averaging can't recover the original.
- **Long text**: replaced with neutral filler text of about the same length (within 10%).
- **Contact details**: replaced from the built-in `EMAIL_POOL`, `PHONE_POOL`, and `ADDRESS_POOL` lookup tables, which hold only fake values, for example `testemail@test.com`, `555-867-5309` and other numbers in the 555-01xx range reserved for fiction, and `111 Sunnyside Drive, Sunnydale, CA 12345`. Phone numbers keep the source's format, and split address fields (street, city, state, zip) stay consistent within a record.
- **URLs, IP addresses, folder paths, usernames, and people's names**: replaced with documentation-reserved or test values: `https://www.example.com/page/N`, `192.0.2.N` / `2001:db8::N`, `C:\TestFolder\SubFolder\fileN.ext` (keeping the path style and file extension), `testuserN` / `TESTDOMAIN\testuserN`, and `Test Person N`.
- **Embedded values**: URLs, emails, phone numbers, paths, IP addresses, and `DOMAIN\user` names inside text that is otherwise kept (categories, identifiers) are also found and replaced.
- **Identifiers** (site codes, sample IDs): letters and digits are replaced and punctuation is kept (`CAHA-01` becomes something like `QZXB-73`). No real value is reused.
- **Reproducible**: the same seed and input give the same output. With the same seed, an identifier, contact, or point gets the same replacement in every file, so related dummy files still join. Use the same seed for all the files of one dataset.

### Field roles

Each field's role is detected from its name and values, and the role decides how the field is replaced. Check the detected roles (the template shows them before generating) and override any that are wrong with `--role FIELD=ROLE` on the command line or `roles={...}` in Python.

| Role | Replacement |
|---|---|
| `numeric` | New values from the source distribution, with matching statistics |
| `integer_id` | Other unique integers |
| `identifier` | Letters and digits replaced, punctuation kept |
| `categorical` | Categories kept, resampled by frequency |
| `datetime` | Jittered, keeping orderings between date fields |
| `long_text` | Filler text of about the same length |
| `latitude`, `longitude`, `utm_x`, `utm_y`, `wkt_point` | Moved up to 1 km |
| `taxon:<Rank>` (e.g. `taxon:Genus`), `taxon_name`, `common_name`, `taxon_id` | Same-rank taxa from `TAXA_POOL` |
| `email`, `phone`, `address`, `city`, `state`, `postal_code` | Fake values from the lookup tables |
| `url`, `ip_address`, `file_path`, `username`, `person_name` | Documentation-reserved or test values |
| `keep` | Copied as is (embedded contact and system values are still replaced) |

### Comparison file

Each run writes `<output>_comparison.csv` next to the dummy file. It lists each field's role, data types, missing and distinct counts, and summary statistics (min, max, mean, median, standard deviation) before and after. It also lists the dataset's missing totals, the date orderings kept, and the endangered taxa added. **Review it, and the dummy file, before sharing.** The comparison file contains statistics from the real data, so don't share it unless that's acceptable.

### Inputs and outputs

Inputs can be `.csv`, `.parquet`, `.xlsx`, or `.xls`. Csv and Excel values are typed from their contents by the script's `infer_types()` as true/false, integer, decimal, date/time, or text. 0/1 fields stay integers, and numbers with a leading zero (zip codes, IDs) stay text. The output is written in the input's format, to `<input>_dummy.<ext>` by default, so it lands in `data/1_source/` next to the original.

### Optional: ITIS names for better taxon ranks

Without help, the script guesses a taxon name's rank and kingdom from its form. For more accurate ranks, pass a `tsns.parquet` file (the ITIS names table from a Data Packager Template project, in `data/<project>/1_source/`) with `--tsns` or `tsns_path`.

## Command line options

``` bash
python utils/dummy_data_generator.py --input data/1_source/data.csv [--output data/1_source/data_dummy.csv] \
    [--seed 42] [--tsns path/to/tsns.parquet] [--role siteCode=identifier --role notes=long_text]
```

| Option | Description |
|---|---|
| `--input` | Source `.csv`, `.parquet`, or `.xlsx` file (required) |
| `--output` | Output file (default `<input>_dummy.<ext>` next to the input) |
| `--seed` | Seed for reproducible output (random if not given) |
| `--tsns` | Optional `tsns.parquet`, for more accurate taxon ranks |
| `--role FIELD=ROLE` | Override a field's role (repeatable) |

## Python usage

``` python
from utils.dummy_data_generator import read_dataset, make_dummy_dataset, write_dataset

df = read_dataset("data/1_source/site_data.csv")
dummy, comparison = make_dummy_dataset(df, seed=42, roles={"notes": "long_text"})
write_dataset(dummy, "data/1_source/site_data_dummy.csv")
comparison.to_csv("data/1_source/site_data_dummy_comparison.csv", index=False)
```

Functions:

- `make_dummy_dataset(df, roles=None, tsns_path=None, seed=None) -> (dummy_df, comparison_df)`
- `detect_roles(df, roles=None) -> dict`: the role of every field.
- `read_dataset(path)`, `write_dataset(df, path)`, `infer_types(df)`, `main(argv=None)`.

The script imports nothing else from this project, so `dummy_data_generator.py` can also be copied and used on its own (Python 3.9+, pandas, numpy).

## Contact information

If you have questions about this code repository, contact [Joe DeVivo](mailto:joe_devivo@nps.gov?subject=Discombobulator%20Repository).
