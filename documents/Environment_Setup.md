# Environment Setup Guide

This guide walks you through setting up your computer to run the Data Packager Template. You only need to do this once — after it's set up, the same environment will work for any data packaging project you create from this template.

## What you'll install

All required software is available through the **NPS Company Portal**. Search for and install:

- **R**
- **RStudio** (the IDE you'll use to run the `.qmd` script)
- **Miniforge3** (provides Python and the `conda` environment manager)

Install all three before continuing.

------------------------------------------------------------------------

## Step 1: Open your project's repository in RStudio

For this walkthrough, we're assuming your GitHub repository has already been created for you (by an admin or teammate, typically using the **Data Packager Template** in the **NPS Enterprise** organization as the starting point). You just need to get it onto your computer and open it as an RStudio project.

1.  In GitHub, navigate to your repository.

2.  Click the green **Code** button and copy the HTTPS URL.

3.  In RStudio, go to **File \> New Project... \> Version Control \> Git**.

4.  Paste the copied URL into the **Repository URL** field.

5.  Choose (or browse to) the folder on your computer where you want the project to live, then click **Create Project**.

RStudio will clone the repository into that folder and open it as a project. Committing and pushing/pulling (via RStudio's **Git** pane, in the top-right of the IDE) is how you keep your local copy and GitHub in sync — treat it like any other Git repository.

> If you don't yet have a repository and need to create one from the template yourself, see [Creating a repository from the template](#creating-a-repository-from-the-template) at the end of this guide.

------------------------------------------------------------------------

## Step 2: Create the `dpkg` conda environment

The project's Python dependencies are pinned in [`environment.yml`](../environment.yml) at the root of the repository. This file defines a conda environment named `dpkg`.

1.  Open **Miniforge Prompt** from the Start menu (installed alongside Miniforge3).

2.  Navigate to your cloned repository folder:

    ``` bash
    cd path\to\your-repo
    ```

3.  Create the environment from the file:

    ``` bash
    conda env create -f environment.yml
    ```

    This will take a few minutes the first time.

4.  Confirm the environment was created:

    ``` bash
    conda env list
    ```

    You should see `dpkg` in the list.

If `environment.yml` is updated later (new/changed dependencies), update your existing environment instead of recreating it:

``` bash
conda env update -f environment.yml --prune
```

------------------------------------------------------------------------

## Step 3: Point RStudio at the `dpkg` environment

The template uses `reticulate` to run Python from within R. **Do not** set this up by editing your `.Renviron` file (e.g. adding a `RETICULATE_PYTHON` variable) — that file is machine-specific, isn't tracked in Git, and is reserved for other settings (see [database access](#optional-irma-database-access) below). Instead, select the environment manually through RStudio's interpreter picker:

1.  With your project open in RStudio (from Step 1), confirm you're in the right project — the top-right corner of RStudio should show your new repository's name.
2.  Go to **Tools \> Project Options \> Python**.
3.  Click **Select...**.
4.  Choose the **Conda Environments** tab, and select `dpkg` from the list.
5.  Click **Select**, then **Apply**/**OK**.
6.  RStudio will prompt you to restart the R session — allow it to do so.

> **Note:** The repository ships with a `.Rproj` file that may already reference a Python path from another user's machine (it won't exist on yours). Selecting `dpkg` as above overwrites that path *locally* for your machine. This will show up as a modified `.Rproj` file in Git — that's expected and fine; there's no need to avoid or revert it, just don't worry about committing it back if you'd rather leave the file as-is for others.

To confirm it worked, open `Data Packager.qmd`, run the **1.1 Python Environment** chunk, and check that it executes without import errors.

------------------------------------------------------------------------

## Step 4: Install required R packages

Open `Data Packager.qmd` in RStudio and run the **1.2 R Environment** chunk. It loads the R packages the script depends on:

``` r
library(pak)
library(lubridate)
library(svDialogs)
library(readxl)
library(dplyr)
library(tidyr)
library(openxlsx)
library(EMLassemblyline)
library(readr)
library(reticulate)
library(arrow)
library(tidyxl)
```

If any of these aren't installed yet, install `pak` first, then use it to install the rest (it's faster and handles dependencies well):

``` r
install.packages("pak")

pak::pkg_install(c(
  "lubridate", "svDialogs", "readxl", "dplyr", "tidyr",
  "openxlsx", "EMLassemblyline", "readr", "reticulate",
  "arrow", "tidyxl"
))
```

The script also uses the `NPSdataverse` package from GitHub, installed with:

``` r
pak::pkg_install("nationalparkservice/NPSdataverse")
```

------------------------------------------------------------------------

## Optional: IRMA database access {#optional-irma-database-access}

Most users won't need this — the template ships with pre-queried data from the Units and Taxonomy databases needed for routine processing. If your project needs to query IRMA databases directly (and you have read-level access plus the NPS VPN), follow the separate instructions in [`utils/Renviron settings instructions.qmd`](../utils/Renviron%20settings%20instructions.qmd), which walks through the `.Renviron` entries needed for that connection specifically.

------------------------------------------------------------------------

## Verifying everything works

1.  Open your project's `.Rproj` file in RStudio.
2.  Open `Data Packager.qmd`.
3.  Run the **1.1 Python Environment** and **1.2 R Environment** chunks at the top of the file.
4.  Both should run without errors. If they do, your environment is fully set up.

------------------------------------------------------------------------

## Troubleshooting

- **RStudio can't find the `dpkg` conda environment in Step 3:** Confirm Miniforge3 finished installing and that `conda env list` (from Step 2) shows `dpkg`. If it still doesn't appear in RStudio's picker, use **Browse...** in the same dialog and navigate directly to the environment's `python.exe`, typically at: `C:\Users\<your-username>\AppData\Local\miniforge3\envs\dpkg\python.exe`
- **Python chunk fails after switching environments:** Restart the R session (**Session \> Restart R**) so `reticulate` picks up the newly selected interpreter.
- **A package fails to install via `pak`:** Try `install.packages("<package>")` as a fallback, or check that R and RStudio were fully installed (not just downloaded) via the Company Portal.

------------------------------------------------------------------------

## Creating a repository from the template {#creating-a-repository-from-the-template}

If nobody has set up a repository for you yet, here's how to create one from the template yourself:

1.  In GitHub, navigate to the **Data Packager Template** repository in the **NPS Enterprise** organization.
2.  Click **Use this template** \> **Create a new repository**.
3.  Choose the **NPS Enterprise** organization as the owner, and give your new repository a name specific to your project.
4.  Click **Create repository from template**.

Once created, follow [Step 1](#step-1-open-your-projects-repository-in-rstudio) above to clone it into RStudio.