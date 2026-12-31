# example10


library(haven)
library(readr)
library(fs)
library(dplyr)

# ============================================================
# 1. DIRECTORY CONFIGURATION
# ============================================================

input_dir <- "/domino/datasets/local/clinical-trial-data/SHP647UC301-FIGARO-UC1/clinical/rawdata/shp647_301"

output_dir <- file.path(input_dir, "csv")

# ============================================================
# 2. DIRECTORY VALIDATION
# ============================================================

if (!dir.exists(input_dir)) {
  stop("Input directory does not exist: ", input_dir)
}

dir_create(output_dir)

# ============================================================
# 3. IDENTIFY SAS FILES
# ============================================================

sas_files <- list.files(
  path = input_dir,
  pattern = "\\.sas7bdat$",
  full.names = TRUE,
  recursive = TRUE,
  ignore.case = TRUE
)

cat("SAS files identified:", length(sas_files), "\n")

if (length(sas_files) == 0) {
  stop("No SAS7BDAT files found in the input directory.")
}

# Prevent overwriting files with duplicate names

output_names <- paste0(
  tolower(path_ext_remove(path_file(sas_files))),
  ".csv"
)

if (anyDuplicated(output_names) > 0) {
  stop("Duplicate output filenames detected. Check subdirectories.")
}

# ============================================================
# 4. SAS TO CSV CONVERSION
# ============================================================

log_conv <- list()

for (i in seq_along(sas_files)) {

  f <- sas_files[i]

  nome_base <- tolower(
    path_ext_remove(path_file(f))
  )

  out_file <- path(
    output_dir,
    paste0(nome_base, ".csv")
  )

  status <- "OK"
  nrows_ <- NA_integer_
  ncols_ <- NA_integer_
  msg_ <- ""

  cat(
    sprintf(
      "[%d/%d] Converting: %s\n",
      i,
      length(sas_files),
      path_file(f)
    )
  )

  tryCatch({

    df <- read_sas(f)

    nrows_ <- nrow(df)
    ncols_ <- ncol(df)

    # Standardize column names
    names(df) <- toupper(names(df))

    # Export to CSV
    write_csv(df, out_file, na = "")

    cat("  Status: OK\n")

  }, error = function(e) {

    status <<- "ERROR"
    msg_ <<- conditionMessage(e)

    cat("  Status: ERROR -", msg_, "\n")

  })

  log_conv[[length(log_conv) + 1]] <- data.frame(
    source_file = path_file(f),
    output_file = path_file(out_file),
    status = status,
    nrows = nrows_,
    ncols = ncols_,
    message = msg_,
    stringsAsFactors = FALSE
  )
}

# ============================================================
# 5. CONVERSION LOG
# ============================================================

log_df <- bind_rows(log_conv)

write_csv(
  log_df,
  path(output_dir, "_conversion_log.csv"),
  na = ""
)

# ============================================================
# 6. CONVERSION SUMMARY
# ============================================================

cat("\n========================================\n")
cat("CONVERSION SUMMARY\n")
cat("========================================\n")

cat("Total SAS files:", length(sas_files), "\n")
cat("Successfully converted:", sum(log_df$status == "OK"), "\n")
cat("Failed conversions:", sum(log_df$status == "ERROR"), "\n")
cat("Output directory:", output_dir, "\n")

cat("========================================\n")

print(log_df, n = Inf)

