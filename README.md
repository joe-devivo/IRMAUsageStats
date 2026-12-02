# Data Packager Template

This repository template is intended to provide NPS staff with files necessary to create a data package and associated data release report for posting on DataStore.

For an overview of the workflow and how to use the template for your project, please review the [Workflow Overview](documents/Workflow_Overview.md) document.

## Notes:

- This script only works if you have properly set up your data processing environment. All software needed to run the script is available on the company portal. Setup instructions are available [here](documents/Environment_Setup.md). It'll take a bit to get set up but you'll only need to do it once (the same setup will work for any/all data packaging you need to do).

- You must be connected to the NPS VPN, have read-level access, and have configured the connection settings in your .Renviron file in order to query data from IRMA databases. This template contains pre-queried data from the Units and Taxonomy databases needed for routine data processing, so most users should not need this access.

## Contact information

If you have questions about this code repository, contact [Joe DeVivo](mailto:joe_devivo@nps.gov?subject=PUPS%20Data%20Export%20Repository).