#------------------------ METADATA SETTINGS ------------------------------------
# Shared setup for the section 6 R chunks. Everything comes from
# project_metadata.csv, which sections 2 and 6.1 write, so nothing here needs
# editing. get_project_metadata_path() is defined in chunk 1.2.

projectMetadata <- read.csv(get_project_metadata_path(), header = TRUE)

# A project_metadata.csv value, or "" if it isn't set
project_value <- function(field) {
  value <- projectMetadata$value[projectMetadata$field == field]
  if (length(value) == 0 || is.na(value[1])) "" else as.character(value[1])
}
# A comma- or pipe-delimited value as a vector (character(0) if it isn't set)
project_values <- function(field, sep = ",") {
  value <- project_value(field)
  if (value == "") character(0) else trimws(strsplit(value, sep, fixed = TRUE)[[1]])
}

# ---- Files ----
working_folder <- paste0("./", project_value("eml_working_directory"))
data_files     <- list.files(working_folder, pattern = "\\.csv$")
data_urls      <- rep("temporary URL", length(data_files))
metadata_id    <- project_value("data_package_file_prefix")   # + "_metadata.xml" is the metadata file name
filled_metadata_file <- file.path(project_value("project_data_directory"), paste0(metadata_id, "_filled.xlsx"))

# ---- Data package information (section 2) ----
package_title   <- project_value("data_package_title")
data_type       <- project_value("data_type")
producing_units <- project_values("producing_units")
cui_code        <- project_value("cui_code")
int_rights      <- project_value("int_rights")
language        <- project_value("language")

# ---- Coverage (sections 2 and 6.1) ----
park_units <- project_values("contentUnits")
startdate  <- project_value("startDate")
enddate    <- project_value("endDate")

data_taxa_tables <- project_values("taxonomy_tables", sep = "|")
data_taxa_fields <- rep(project_value("taxonomy_field"), length(data_taxa_tables))   # one per table

data_coordinates_table <- project_value("geography_table")
data_latitude          <- project_value("geography_latitude")
data_longitude         <- project_value("geography_longitude")
data_sitename          <- project_value("geography_site")
