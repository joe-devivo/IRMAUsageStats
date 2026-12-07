
library(EMLassemblyline)

my_metadata <- EMLassemblyline::make_eml(path = working_folder,
                                         dataset.title = package_title,
                                         data.table = data_files,
                                         data.table.name = data_names,
                                         data.table.description = data_descriptions,
                                         data.table.url = data_urls,
                                         temporal.coverage = c(startdate, enddate),
                                         maintenance.description = data_type,
                                         package.id = metadata_id,
                                         return.obj = TRUE,
                                         write.file = FALSE)
