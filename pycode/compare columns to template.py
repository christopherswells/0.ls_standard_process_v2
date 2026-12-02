# -*- coding: utf-8 -*-
"""
Created on Mon Nov 30 11:23:34 2026

@author: Chris.Wells

COMPARE INPUT FILES TO DATA COLLECTION TEMPLATE

read files in 

"""

# -----------------------------------------------------------------------------
# Set the project root to Linking_Studies_Data_Prep_Code.
# using the copilot provided settings here
# -----------------------------------------------------------------------------
# from common.ls_map_count_functions import add_variables_to_sql_template
# from common.ls_map_count_functions import query_snowflake_sqlalchemy
# from pycode.settings import *


# -*- coding: utf-8 -*-
"""Create an Excel inventory of column headers for files in ORIGINAL_FILES.

Required settings (normally imported from pycode.settings):
    ORIGINAL_FILES     Directory containing the source data files.
    DATA_TEMPLATE_LONG Path to the long-template file, or its filename within
                       ORIGINAL_FILES.
    OUTDIR             Directory where the output workbook will be written.

Output columns:
    COLUMN COUNT DIFFERS FROM TEMPLATE
    NUMBER OF COLUMNS
    FILENAME
    COLUMN HEADER 1 ... COLUMN HEADER N

The template is always the first record and is labeled LONG TEMPLATE.
"""

from pathlib import Path
import csv
import os
import sys

import pandas as pd
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter


# Match the existing project convention when this script is saved under pycode/.
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.append(str(ROOT))

try:
    from pycode.settings import *  # noqa: F401,F403
except ImportError:
    # This permits importing the module for tests when the three settings are
    # supplied directly to build_header_inventory().
    pass


OUTPUT_FILENAME = "original_files_column_headers.xlsx"
SUPPORTED_EXTENSIONS = {
    ".csv",
    ".tsv",
    ".txt",
    ".xlsx",
    ".xlsm",
    ".xls",
    ".parquet",
    ".pq",
    ".feather",
}


def _as_path(value, setting_name):
    """Convert a required setting to a nonblank Path."""
    if value is None or str(value).strip() == "":
        raise ValueError(f"{setting_name} is not defined or is blank.")
    return Path(os.path.expandvars(os.path.expanduser(str(value)))).resolve()


def _resolve_template(original_files_dir, template_value):
    """Resolve DATA_TEMPLATE_LONG as an absolute path or folder-relative name."""
    template_path = Path(
        os.path.expandvars(os.path.expanduser(str(template_value)))
    )
    if not template_path.is_absolute():
        template_path = original_files_dir / template_path
    template_path = template_path.resolve()
    if not template_path.is_file():
        raise FileNotFoundError(
            "DATA_TEMPLATE_LONG was not found: " + str(template_path)
        )
    return template_path


def _detect_delimiter(file_path):
    """Detect a delimited text file's separator with safe fallbacks."""
    if file_path.suffix.lower() == ".tsv":
        return "\t"

    with file_path.open("r", encoding="utf-8-sig", errors="replace", newline="") as handle:
        sample = handle.read(65536)

    if not sample:
        return ","

    try:
        return csv.Sniffer().sniff(sample, delimiters=",\t|;").delimiter
    except csv.Error:
        return "\t" if "\t" in sample.splitlines()[0] else ","


def read_column_headers(file_path):
    """Read only column names from one supported source file."""
    file_path = Path(file_path)
    extension = file_path.suffix.lower()

    if extension in {".csv", ".tsv", ".txt"}:
        delimiter = _detect_delimiter(file_path)
        dataframe = pd.read_csv(
            file_path,
            sep=delimiter,
            nrows=0,
            encoding="utf-8-sig",
        )
    elif extension in {".xlsx", ".xlsm", ".xls"}:
        # One record is required per file, so the first worksheet is used.
        dataframe = pd.read_excel(file_path, sheet_name=0, nrows=0)
    elif extension in {".parquet", ".pq"}:
        dataframe = pd.read_parquet(file_path).head(0)
    elif extension == ".feather":
        dataframe = pd.read_feather(file_path).head(0)
    else:
        raise ValueError(f"Unsupported file type: {file_path.name}")

    return [str(column) for column in dataframe.columns]


def _source_files(original_files_dir, template_path, output_path):
    """Return supported files in stable filename order, excluding the template."""
    files = []
    for path in original_files_dir.iterdir():
        if not path.is_file():
            continue
        if path.name.startswith("~$") or path.name.startswith("."):
            continue
        if path.suffix.lower() not in SUPPORTED_EXTENSIONS:
            continue
        resolved = path.resolve()
        if resolved == template_path or resolved == output_path:
            continue
        files.append(resolved)
    return sorted(files, key=lambda path: path.name.casefold())


def _create_inventory_dataframe(template_path, source_files):
    """Build the output rows, with the template first."""
    template_headers = read_column_headers(template_path)
    template_count = len(template_headers)

    rows = [
        {
            "COLUMN COUNT DIFFERS FROM TEMPLATE": "",
            "NUMBER OF COLUMNS": template_count,
            "FILENAME": "LONG TEMPLATE",
            "headers": template_headers,
        }
    ]

    for source_file in source_files:
        headers = read_column_headers(source_file)
        column_count = len(headers)
        rows.append(
            {
                "COLUMN COUNT DIFFERS FROM TEMPLATE": (
                    "Y" if column_count != template_count else "N"
                ),
                "NUMBER OF COLUMNS": column_count,
                "FILENAME": source_file.name,
                "headers": headers,
            }
        )

    max_columns = max((len(row["headers"]) for row in rows), default=0)
    output_rows = []
    for row in rows:
        output_row = {
            "COLUMN COUNT DIFFERS FROM TEMPLATE": row[
                "COLUMN COUNT DIFFERS FROM TEMPLATE"
            ],
            "NUMBER OF COLUMNS": row["NUMBER OF COLUMNS"],
            "FILENAME": row["FILENAME"],
        }
        for index in range(max_columns):
            output_row[f"COLUMN HEADER {index + 1}"] = (
                row["headers"][index] if index < len(row["headers"]) else ""
            )
        output_rows.append(output_row)

    return pd.DataFrame(output_rows)


def _format_output_workbook(output_path, dataframe):
    """Apply filters, frozen panes, widths, and mismatch highlighting."""
    with pd.ExcelWriter(output_path, engine="openpyxl") as writer:
        dataframe.to_excel(writer, sheet_name="Column Headers", index=False)
        worksheet = writer.sheets["Column Headers"]
        worksheet.freeze_panes = "D2"
        worksheet.auto_filter.ref = worksheet.dimensions

        header_fill = PatternFill(fill_type="solid", fgColor="1F4E78")
        header_font = Font(color="FFFFFF", bold=True)
        mismatch_fill = PatternFill(fill_type="solid", fgColor="FFC7CE")
        template_fill = PatternFill(fill_type="solid", fgColor="D9EAD3")

        for cell in worksheet[1]:
            cell.fill = header_fill
            cell.font = header_font

        # Template is always row 2 because headers occupy row 1.
        for cell in worksheet[2]:
            cell.fill = template_fill
            cell.font = Font(bold=True)

        for row_number in range(3, worksheet.max_row + 1):
            if worksheet.cell(row=row_number, column=1).value == "Y":
                for cell in worksheet[row_number]:
                    cell.fill = mismatch_fill

        worksheet.column_dimensions["A"].width = 38
        worksheet.column_dimensions["B"].width = 20
        worksheet.column_dimensions["C"].width = 42
        for column_number in range(4, worksheet.max_column + 1):
            letter = get_column_letter(column_number)
            values = [
                worksheet.cell(row=row_number, column=column_number).value
                for row_number in range(1, worksheet.max_row + 1)
            ]
            width = min(max(len(str(value or "")) for value in values) + 2, 45)
            worksheet.column_dimensions[letter].width = max(width, 18)


def build_header_inventory(
    original_files=None,
    data_template_long=None,
    outdir=None,
    output_filename=OUTPUT_FILENAME,
):
    """Create and return the path to the column-header inventory workbook."""
    original_files = (
        globals().get("ORIGINAL_FILES") if original_files is None else original_files
    )
    data_template_long = (
        globals().get("DATA_TEMPLATE_LONG")
        if data_template_long is None
        else data_template_long
    )
    outdir = globals().get("OUTDIR") if outdir is None else outdir

    original_files_dir = _as_path(original_files, "ORIGINAL_FILES")
    if not original_files_dir.is_dir():
        raise NotADirectoryError(
            "ORIGINAL_FILES is not a directory: " + str(original_files_dir)
        )

    template_path = _resolve_template(original_files_dir, data_template_long)
    output_dir = _as_path(outdir, "OUTDIR")
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = (output_dir / output_filename).resolve()

    source_files = _source_files(original_files_dir, template_path, output_path)
    dataframe = _create_inventory_dataframe(template_path, source_files)
    _format_output_workbook(output_path, dataframe)

    print(f"Template: {template_path}")
    print(f"Source files inventoried: {len(source_files)}")
    print(f"Output workbook: {output_path}")
    return output_path


if __name__ == "__main__":
    build_header_inventory()
