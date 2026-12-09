# -*- coding: utf-8 -*-
"""
Created on Mon Nov 30 11:23:34 2026

@author: Chris.Wells

COMPARE INPUT FILES TO DATA COLLECTION TEMPLATE

Create an Excel inventory of column headers for files in ORIGINAL_FILES.

Files located directly in ORIGINAL_FILES use their original filenames.

CSV and XLSX files located in subfolders are also processed. For a file in a
subfolder, the displayed filename is constructed as:

    folder name\filename agency_code.extension

The agency code is taken from the trailing digits in the folder name.

If the source filename contains "StudentDataFile", any text before
"StudentDataFile" is removed.

Example:

Folder:
    Center Line Public Schools 4701

Source filename:
    Crothers StudentDataFile-2026-12-02-114204.csv

Displayed filename:
    Center Line Public Schools 4701\
    StudentDataFile-2026-12-02-114204 4701.csv
"""

from pathlib import Path
import csv
import os
import re
import sys

import pandas as pd
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter


# -----------------------------------------------------------------------------
# Set the project root to Linking_Studies_Data_Prep_Code.
# Match the existing project convention when this script is saved under pycode/.
# -----------------------------------------------------------------------------
ROOT = Path(__file__).resolve().parents[1]

if str(ROOT) not in sys.path:
    sys.path.append(str(ROOT))

try:
    from pycode.settings import * # noqa: F401,F403
except ImportError:
    # This permits importing the module for tests when the required settings
    # are supplied directly to build_header_inventory().
    pass


OUTPUT_FILENAME = "original_files_column_headers.xlsx"

# File types supported when the files are located directly in ORIGINAL_FILES.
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

# Only these file types are processed inside subfolders.
SUBFOLDER_SUPPORTED_EXTENSIONS = {
    ".csv",
    ".xlsx",
}


def _as_path(value, setting_name):
    """Convert a required setting to a nonblank, resolved Path."""
    if value is None or str(value).strip() == "":
        raise ValueError(f"{setting_name} is not defined or is blank.")

    return Path(
        os.path.expandvars(
            os.path.expanduser(str(value))
        )
    ).resolve()


def _resolve_template(original_files_dir, template_value):
    """
    Resolve DATA_TEMPLATE_LONG as an absolute path or as a path relative to
    ORIGINAL_FILES.
    """
    if template_value is None or str(template_value).strip() == "":
        raise ValueError("DATA_TEMPLATE_LONG is not defined or is blank.")

    template_path = Path(
        os.path.expandvars(
            os.path.expanduser(str(template_value))
        )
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

    with file_path.open(
        "r",
        encoding="utf-8-sig",
        errors="replace",
        newline="",
    ) as handle:
        sample = handle.read(65536)

    if not sample:
        return ","

    try:
        return csv.Sniffer().sniff(
            sample,
            delimiters=",\t|;",
        ).delimiter
    except csv.Error:
        first_line = sample.splitlines()[0] if sample.splitlines() else ""
        return "\t" if "\t" in first_line else ","


def read_column_headers(file_path):
    """Read only the column names from one supported source file."""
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
        dataframe = pd.read_excel(
            file_path,
            sheet_name=0,
            nrows=0,
        )

    elif extension in {".parquet", ".pq"}:
        dataframe = pd.read_parquet(file_path).head(0)

    elif extension == ".feather":
        dataframe = pd.read_feather(file_path).head(0)

    else:
        raise ValueError(f"Unsupported file type: {file_path.name}")

    return [str(column) for column in dataframe.columns]


def _is_hidden_or_temporary(path, original_files_dir):
    """
    Return True when the file itself, or one of its relative parent folders,
    is hidden or temporary.
    """
    try:
        relative_path = path.relative_to(original_files_dir)
    except ValueError:
        relative_path = path

    for part in relative_path.parts:
        if part.startswith(".") or part.startswith("~$"):
            return True

    return False


def _extract_agency_code(folder_name):
    """
    Extract trailing digits from a folder name.

    Example:
        Center Line Public Schools 4701 -> 4701
    """
    match = re.search(r"(\d+)\s*$", folder_name)

    if match is None:
        return ""

    return match.group(1)


def _normalize_subfolder_filename(file_path):
    """
    Return the filename portion used for a file found in a subfolder.

    If the filename contains StudentDataFile, remove everything before that
    marker so that:

        Crothers StudentDataFile-2026-12-02-114204.csv

    becomes:

        StudentDataFile-2026-12-02-114204.csv
    """
    stem = file_path.stem

    student_data_match = re.search(
        r"StudentDataFile.*$",
        stem,
        flags=re.IGNORECASE,
    )

    if student_data_match is not None:
        stem = student_data_match.group(0)

    return stem


def _filename_from_district(file_path, original_files_dir):
    """
    Create the displayed filename for the inventory.

    Root-level files:
        filename.csv

    Subfolder files:
        folder name\filename agency_code.csv

    Example:
        Center Line Public Schools 4701\
        StudentDataFile-2026-12-02-114204 4701.csv
    """
    file_path = Path(file_path).resolve()
    original_files_dir = Path(original_files_dir).resolve()

    relative_path = file_path.relative_to(original_files_dir)

    # Root-level files retain their original filename.
    if relative_path.parent == Path("."):
        return file_path.name

    # Use the immediate containing folder as the district folder.
    folder_name = file_path.parent.name
    agency_code = _extract_agency_code(folder_name)

    normalized_stem = _normalize_subfolder_filename(file_path)

    # Avoid appending the same agency code more than once.
    if agency_code:
        existing_code_pattern = rf"\s+{re.escape(agency_code)}$"
        normalized_stem = re.sub(
            existing_code_pattern,
            "",
            normalized_stem,
        ).rstrip()

        district_filename = (
            f"{normalized_stem} {agency_code}{file_path.suffix}"
        )
    else:
        district_filename = (
            f"{normalized_stem}{file_path.suffix}"
        )

    # Use a backslash in the displayed value to match the requested format.
    return f"{folder_name}\\{district_filename}"


def _source_files(original_files_dir, template_path, output_path):
    """
    Return source files in a stable order, excluding the template and output.

    Rules:
        1. Files directly in ORIGINAL_FILES may use any extension in
           SUPPORTED_EXTENSIONS.
        2. Files in subfolders must be CSV or XLSX.
        3. Subfolders are searched recursively.
    """
    original_files_dir = Path(original_files_dir).resolve()
    template_path = Path(template_path).resolve()
    output_path = Path(output_path).resolve()

    files = []

    for path in original_files_dir.rglob("*"):
        if not path.is_file():
            continue

        if _is_hidden_or_temporary(path, original_files_dir):
            continue

        resolved_path = path.resolve()

        if resolved_path == template_path:
            continue

        if resolved_path == output_path:
            continue

        extension = resolved_path.suffix.lower()

        is_root_level = resolved_path.parent == original_files_dir

        if is_root_level:
            if extension not in SUPPORTED_EXTENSIONS:
                continue
        else:
            if extension not in SUBFOLDER_SUPPORTED_EXTENSIONS:
                continue

        files.append(resolved_path)

    return sorted(
        files,
        key=lambda path: (
            _filename_from_district(
                path,
                original_files_dir,
            ).casefold(),
            str(path).casefold(),
        ),
    )


def _create_inventory_dataframe(
    template_path,
    source_files,
    original_files_dir,
):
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

        filename_from_district = _filename_from_district(
            source_file,
            original_files_dir,
        )

        rows.append(
            {
                "COLUMN COUNT DIFFERS FROM TEMPLATE": (
                    "Y" if column_count!= template_count else "N"
                ),
                "NUMBER OF COLUMNS": column_count,
                "FILENAME": filename_from_district,
                "headers": headers,
            }
        )

    max_columns = max(
        (len(row["headers"]) for row in rows),
        default=0,
    )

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
                row["headers"][index]
                if index < len(row["headers"])
                else ""
            )

        output_rows.append(output_row)

    return pd.DataFrame(output_rows)


def _format_output_workbook(output_path, dataframe):
    """Apply filters, frozen panes, widths, and mismatch highlighting."""
    with pd.ExcelWriter(output_path, engine="openpyxl") as writer:
        dataframe.to_excel(
            writer,
            sheet_name="Column Headers",
            index=False,
        )

        worksheet = writer.sheets["Column Headers"]

        worksheet.freeze_panes = "D2"
        worksheet.auto_filter.ref = worksheet.dimensions

        header_fill = PatternFill(
            fill_type="solid",
            fgColor="1F4E78",
        )
        header_font = Font(
            color="FFFFFF",
            bold=True,
        )
        mismatch_fill = PatternFill(
            fill_type="solid",
            fgColor="FFC7CE",
        )
        template_fill = PatternFill(
            fill_type="solid",
            fgColor="D9EAD3",
        )

        for cell in worksheet[1]:
            cell.fill = header_fill
            cell.font = header_font

        # Template is always row 2 because headers occupy row 1.
        for cell in worksheet[2]:
            cell.fill = template_fill
            cell.font = Font(bold=True)

        for row_number in range(3, worksheet.max_row + 1):
            if worksheet.cell(
                row=row_number,
                column=1,
            ).value == "Y":
                for cell in worksheet[row_number]:
                    cell.fill = mismatch_fill

        worksheet.column_dimensions["A"].width = 38
        worksheet.column_dimensions["B"].width = 20
        worksheet.column_dimensions["C"].width = 75

        for column_number in range(4, worksheet.max_column + 1):
            letter = get_column_letter(column_number)

            values = [
                worksheet.cell(
                    row=row_number,
                    column=column_number,
                ).value
                for row_number in range(1, worksheet.max_row + 1)
            ]

            width = min(
                max(len(str(value or "")) for value in values) + 2,
                45,
            )

            worksheet.column_dimensions[letter].width = max(
                width,
                18,
            )


def build_header_inventory(
    original_files=None,
    data_template_long=None,
    outdir=None,
    output_filename=OUTPUT_FILENAME,
):
    """Create and return the path to the column-header inventory workbook."""
    original_files = (
        globals().get("ORIGINAL_FILES")
        if original_files is None
        else original_files
    )

    data_template_long = (
        globals().get("DATA_TEMPLATE_LONG")
        if data_template_long is None
        else data_template_long
    )

    outdir = (
        globals().get("OUTDIR")
        if outdir is None
        else outdir
    )

    original_files_dir = _as_path(
        original_files,
        "ORIGINAL_FILES",
    )

    if not original_files_dir.is_dir():
        raise NotADirectoryError(
            "ORIGINAL_FILES is not a directory: "
            + str(original_files_dir)
        )

    # template_path = _resolve_template(
    #     original_files_dir,
    #     data_template_long,
    # )
    
    template_path = _resolve_template(
        original_files_dir,
        DATA_TEMPLATE,
    )


    output_dir = _as_path(
        outdir,
        "OUTDIR",
    )
    output_dir.mkdir(
        parents=True,
        exist_ok=True,
    )

    output_path = (
        output_dir / output_filename
    ).resolve()

    source_files = _source_files(
        original_files_dir,
        template_path,
        output_path,
    )

    dataframe = _create_inventory_dataframe(
        template_path,
        source_files,
        original_files_dir,
    )

    _format_output_workbook(
        output_path,
        dataframe,
    )

    root_file_count = sum(
        1
        for path in source_files
        if path.parent == original_files_dir
    )

    subfolder_file_count = (
        len(source_files) - root_file_count
    )

    print(f"Template: {template_path}")
    print(f"Root-level source files inventoried: {root_file_count}")
    print(f"Subfolder source files inventoried: {subfolder_file_count}")
    print(f"Total source files inventoried: {len(source_files)}")
    print(f"Output workbook: {output_path}")

    return output_path


if __name__ == "__main__":
    build_header_inventory()