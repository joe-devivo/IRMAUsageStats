# 10-15-2026

Added utils/dummy_data_generator.py, which creates a dummy copy of a dataset for sharing or testing without releasing sensitive data. Run it from data_discombobulator.qmd, with `python utils/dummy_data_generator.py --input data/1_source/<file> [--seed N] [--tsns tsns.parquet] [--role FIELD=ROLE]`, or call make_dummy_dataset(df) from Python. The script is self-contained (it imports nothing else, and needs only pandas and numpy, plus pyarrow or fastparquet/openpyxl for parquet/Excel), so it can be distributed on its own.

- **Types and missing data:** every field keeps its data type and its missing values in the same records.
- **Numbers:** new values follow the field's distribution, with the min, max, and median exact and the mean and standard deviation matched to within the source's rounding.
- **Categories:** all categories are kept.
- **Dates:** jittered, keeping any ordering between date fields that holds in at least 95% of records, along with its exceptions.
- **Taxonomy:** taxa are replaced with same-rank, same-kingdom taxa from a built-in list with a full hierarchy, so genus, family, and other rank fields stay consistent. One or more ESA-endangered species not in the source are always added.
- **Locations:** latitude/longitude, UTM, and WKT points move to a random point within 1 km. A repeated point gets one new point, so the original can't be recovered by averaging.
- **Long text:** replaced with filler of the same length.
- **Contact details:** emails, phone numbers, and addresses come from built-in lookup tables of fake values (EMAIL_POOL, PHONE_POOL, ADDRESS_POOL).
- **Other personal and system values:** URLs, IP addresses, folder paths, usernames, and people's names become documentation-reserved or test values. These are also found and replaced inside kept text.
- **Comparison file:** written with the output, showing each field's before and after.

Created as part of the Data Packager Template (utils/dummy_data_generator.py) and split out into this stand-alone project, with data_discombobulator.qmd for running the script and README.md documenting the setup and options. Put the original data file in data/1_source/; the dummy copy and its comparison file are written there too.
