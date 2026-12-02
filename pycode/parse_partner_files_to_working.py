# -*- coding: utf-8 -*-
"""Incrementally route partner files from ORIGINAL_FILES to WORKING_FILES.

For each logical district file, selection precedence is:
    1. EDITED working copy
    2. REJECTED working copy
    3. Original source file

A logical file is matched by its normalized base name WITHOUT its extension.
Therefore an original CSV and an edited XLSX with the same base name are one
lifecycle, and the edited XLSX supersedes the original CSV.

Only .csv and .xlsx files are evaluated.
"""
from __future__ import annotations

from datetime import date
from pathlib import Path
import re
import shutil
from typing import Optional

from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
import pandas as pd

try:
    from pycode.settings import *
except ModuleNotFoundError:
    from settings import *


REJECTED_PREFIX = "REJECTED_"
EDITED_PREFIX = "EDITED_"
SUPPORTED_SUFFIXES = {".csv", ".xlsx"}
METADATA_COLUMNS = ("filenameFromDistrict", "agency_code")
LOG_COLUMNS = [
    "original_file",
    "date_received",
    "working_date",
    "non_blank_records",
    "PASSED",
    "STATUS",
    "notes",
    "notes2",
]
LEGACY_DATE_COLUMN = "date_ingested"

# Accept EDITED_, edited --, ReJeCtEd___, etc.
STATUS_TOKEN_PATTERN = re.compile(
    r"^\s*(?P<status>REJECTED|EDITED)(?P<delimiter>[^A-Za-z0-9]+)",
    re.IGNORECASE,
)


def ensure_dirs(*folders: Path) -> None:
    for folder in folders:
        folder.mkdir(parents=True, exist_ok=True)


def is_supported_file(path: Path) -> bool:
    return (
        path.is_file()
        and not path.name.startswith(".")
        and not path.name.startswith("~$")
        and path.suffix.lower() in SUPPORTED_SUFFIXES
    )


def read_excel(path: Path) -> pd.DataFrame:
    return pd.read_excel(path, dtype=str, sheet_name=0, engine="openpyxl")


def read_csv(path: Path) -> pd.DataFrame:
    for encoding in ("utf-8-sig", "utf-8", "cp1252"):
        try:
            return pd.read_csv(path, dtype=str, encoding=encoding)
        except UnicodeDecodeError:
            continue
    return pd.read_csv(path, dtype=str, encoding_errors="replace")


def read_file(path: Path) -> pd.DataFrame:
    suffix = path.suffix.lower()
    if suffix == ".csv":
        return read_csv(path)
    if suffix == ".xlsx":
        return read_excel(path)
    raise ValueError(f"Unsupported file type: {path.name}")


def write_file(df: pd.DataFrame, path: Path) -> Path:
    """Clean nulls/illegal XML characters and write CSV or Excel."""
    if path.suffix.lower() not in SUPPORTED_SUFFIXES:
        raise ValueError(f"Unsupported output file type: {path.name}")

    df = df.copy().astype(object)
    missing_placeholders = {"", "-", "--", "NA", "<NA>", "N/A", "NULL", "NONE"}

    cleaned_columns = []
    for column in df.columns:
        cleaned_columns.append(ILLEGAL_CHARACTERS_RE.sub("", str(column)))
    df.columns = cleaned_columns

    def clean_cell(value):
        if pd.isna(value):
            return ""
        if isinstance(value, str):
            if value.strip().upper() in missing_placeholders:
                return ""
            return ILLEGAL_CHARACTERS_RE.sub("", value)
        return value

    mapper = getattr(df, "map", None)
    df = mapper(clean_cell) if mapper is not None else df.applymap(clean_cell)

    if path.suffix.lower() == ".csv":
        df.to_csv(path, index=False)
    else:
        df.to_excel(path, index=False, engine="openpyxl", na_rep="")
    return path


def extract_agency_code(filename: str) -> Optional[str]:
    match = re.search(
        r"(?:^|[ _-])(\d+)(?=\.(?:xlsx|csv)$)",
        filename,
        re.IGNORECASE,
    )
    return match.group(1) if match else None


def lifecycle_statuses(filename: str) -> tuple[str, ...]:
    remaining = str(filename)
    statuses = []
    while True:
        match = STATUS_TOKEN_PATTERN.match(remaining)
        if not match:
            break
        statuses.append(match.group("status").upper())
        remaining = remaining[match.end():]
    return tuple(statuses)


def original_filename(filename: str) -> str:
    """Remove all leading EDITED/REJECTED tokens but retain the extension."""
    remaining = str(filename)
    while True:
        match = STATUS_TOKEN_PATTERN.match(remaining)
        if not match:
            return remaining
        remaining = remaining[match.end():]


def has_status(filename: str, status: str) -> bool:
    return status.rstrip("_ -").upper() in lifecycle_statuses(filename)


def is_edited_lifecycle(filename: str) -> bool:
    return has_status(filename, "EDITED")


def rejected_filename(filename: str) -> str:
    base = original_filename(filename)
    return (
        REJECTED_PREFIX + EDITED_PREFIX + base
        if is_edited_lifecycle(filename)
        else REJECTED_PREFIX + base
    )


def edited_filename(filename: str) -> str:
    return EDITED_PREFIX + original_filename(filename)


def logical_file_key(filename: str) -> str:
    """Match lifecycle versions independent of prefix, case, and extension."""
    unprefixed = original_filename(filename)
    return Path(unprefixed).stem.strip().casefold()


def source_columns(df: pd.DataFrame) -> list:
    metadata = {column.casefold() for column in METADATA_COLUMNS}
    return [
        column for column in df.columns
        if str(column).casefold() not in metadata
    ]


def source_only(df: pd.DataFrame) -> pd.DataFrame:
    return df.loc[:, source_columns(df)].copy()


def partner_column_count(df: pd.DataFrame) -> int:
    return len(source_columns(df))


def nonblank_record_count(df: pd.DataFrame) -> int:
    cleaned = source_only(df).replace(r"^\s*$", pd.NA, regex=True)
    return int(cleaned.dropna(how="all").shape[0])


def add_metadata(df: pd.DataFrame, district_filename: str) -> pd.DataFrame:
    output = source_only(df)
    output["filenameFromDistrict"] = district_filename
    output["agency_code"] = pd.Series(
        extract_agency_code(district_filename),
        index=output.index,
        dtype="string",
    )
    return output


def same_path(left: Path, right: Path) -> bool:
    return str(left.resolve()).casefold() == str(right.resolve()).casefold()


def remove_conflict(target: Path, current: Optional[Path] = None) -> None:
    for item in target.parent.iterdir():
        if not item.is_file():
            continue
        if current is not None and same_path(item, current):
            continue
        if item.name.casefold() == target.name.casefold():
            item.unlink()


def rename_working(source: Path, new_name: str) -> Path:
    target = source.with_name(new_name)
    if source.name == target.name:
        return source
    remove_conflict(target, current=source)
    if same_path(source, target):
        temporary = source.with_name("__tmp_case_change__" + source.name)
        counter = 0
        while temporary.exists():
            counter += 1
            temporary = source.with_name(
                f"__tmp_case_change__{counter}_{source.name}"
            )
        source.replace(temporary)
        try:
            temporary.replace(target)
        except Exception:
            if temporary.exists() and not source.exists():
                temporary.replace(source)
            raise
    else:
        source.replace(target)
    return target


def remove_other_versions(identity_filename: str, keep: Path) -> None:
    key = logical_file_key(identity_filename)
    for item in WORKING_FILES.iterdir():
        if not is_supported_file(item) or same_path(item, keep):
            continue
        if logical_file_key(item.name) == key:
            item.unlink()
            print(f"REMOVED SUPERSEDED VERSION: {item.name}")


def is_missing(value) -> bool:
    return pd.isna(value) or (
        isinstance(value, str) and not value.strip()
    )


def load_log(path: Path) -> pd.DataFrame:
    log = (
        pd.read_excel(path, dtype="string", engine="openpyxl")
        if path.exists()
        else pd.DataFrame(columns=LOG_COLUMNS)
    )
    if "date_received" not in log.columns:
        log["date_received"] = (
            log[LEGACY_DATE_COLUMN]
            if LEGACY_DATE_COLUMN in log.columns
            else pd.NA
        )
    elif LEGACY_DATE_COLUMN in log.columns:
        blank = (
            log["date_received"].isna()
            | log["date_received"].fillna("").str.strip().eq("")
        )
        log.loc[blank, "date_received"] = log.loc[blank, LEGACY_DATE_COLUMN]

    for column in LOG_COLUMNS:
        if column not in log.columns:
            log[column] = pd.NA

    # Do NOT strip lifecycle prefixes here. The log displays the actual routed
    # filename: original, EDITED_..., or REJECTED_....
    extras = [column for column in log.columns if column not in LOG_COLUMNS]
    return log[LOG_COLUMNS + extras]


def save_log(log: pd.DataFrame, path: Path) -> None:
    temporary = path.with_suffix(".tmp.xlsx")
    log.to_excel(temporary, index=False, engine="openpyxl", na_rep="")
    temporary.replace(path)


def log_mask(log: pd.DataFrame, filename: str) -> pd.Series:
    """Find the lifecycle row independent of prefix and file extension."""
    if log.empty:
        return pd.Series(False, index=log.index, dtype=bool)
    target = logical_file_key(filename)
    names = log["original_file"].astype("string").fillna("")
    return names.map(lambda value: logical_file_key(value) == target)


def already_logged(log: pd.DataFrame, filename: str) -> bool:
    return bool(log_mask(log, filename).any())


def upsert_log(
    log,
    display_filename,
    received_date,
    working_date,
    records,
    passed,
    status,
    note,
    update_received=True,
):
    """Update one lifecycle row and display the actual routed filename."""
    display_filename = str(display_filename)
    record_text = str(records) if not is_missing(records) else pd.NA
    passed_text = passed if not is_missing(passed) else pd.NA
    mask = log_mask(log, display_filename)

    if not mask.any():
        row = {column: pd.NA for column in log.columns}
        row.update(
            {
                "original_file": display_filename,
                "date_received": received_date if update_received else pd.NA,
                "working_date": working_date,
                "non_blank_records": record_text,
                "PASSED": passed_text,
                "STATUS": status,
                "notes": note,
                "notes2": pd.NA,
            }
        )
        return pd.concat([log, pd.DataFrame([row])], ignore_index=True)

    idx = log.index[mask][0]
    log.at[idx, "original_file"] = display_filename
    if (
        update_received
        and not is_missing(received_date)
        and is_missing(log.at[idx, "date_received"])
    ):
        log.at[idx, "date_received"] = received_date
    if not is_missing(working_date):
        log.at[idx, "working_date"] = working_date
    if not is_missing(record_text):
        log.at[idx, "non_blank_records"] = record_text
    if not is_missing(passed_text):
        log.at[idx, "PASSED"] = passed_text
    log.at[idx, "STATUS"] = status
    if not is_missing(note) and is_missing(log.at[idx, "notes"]):
        log.at[idx, "notes"] = note
    return log


def _newest(paths: list[Path]) -> Path:
    return sorted(
        paths,
        key=lambda path: (-path.stat().st_mtime_ns, path.name.casefold()),
    )[0]


def selected_candidates() -> list[tuple[str, Path, str]]:
    """Select one source per logical file using edited > rejected > original."""
    originals: dict[str, list[Path]] = {}
    edited: dict[str, list[Path]] = {}
    rejected: dict[str, list[Path]] = {}

    for path in ORIGINAL_FILES.iterdir():
        if is_supported_file(path):
            originals.setdefault(logical_file_key(path.name), []).append(path)

    for path in WORKING_FILES.iterdir():
        if not is_supported_file(path):
            continue
        key = logical_file_key(path.name)
        statuses = lifecycle_statuses(path.name)
        if "EDITED" in statuses:
            edited.setdefault(key, []).append(path)
        elif "REJECTED" in statuses:
            rejected.setdefault(key, []).append(path)

    selections = []
    for key in sorted(set(originals) | set(edited) | set(rejected)):
        if key in edited:
            selected = _newest(edited[key])
            lifecycle = "edited"
        elif key in rejected:
            selected = _newest(rejected[key])
            lifecycle = "rejected"
        else:
            selected = _newest(originals[key])
            lifecycle = "original"

        # Preserve the district's original submitted filename for metadata when
        # an original exists, even if an XLSX edit supersedes a CSV original.
        district_filename = (
            _newest(originals[key]).name
            if key in originals
            else original_filename(selected.name)
        )
        selections.append((district_filename, selected, lifecycle))
        print(
            f"SELECTED {lifecycle.upper()}: {selected.name} "
            f"for lifecycle {key}"
        )

    return selections


def process_selected_files(expected: int, log: pd.DataFrame) -> pd.DataFrame:
    today = date.today().isoformat()

    for district_filename, source, lifecycle in selected_candidates():
        if lifecycle == "original" and already_logged(log, source.name):
            print(f"SKIPPED ALREADY PROCESSED: {source.name}")
            continue

        is_rework = lifecycle in {"edited", "rejected"}

        try:
            df = read_file(source)
        except Exception as exc:
            target = WORKING_FILES / rejected_filename(source.name)
            remove_conflict(
                target,
                current=source if source.parent == WORKING_FILES else None,
            )
            if source.parent == WORKING_FILES:
                output = rename_working(source, target.name)
            else:
                shutil.copy2(source, target)
                output = target
            log = upsert_log(
                log,
                output.name,
                today if not is_rework else pd.NA,
                today if is_rework else pd.NA,
                pd.NA,
                "NO",
                "REJECTED_UNREADABLE",
                f"unable_to_read_as_excel_or_csv={type(exc).__name__}",
                update_received=not is_rework,
            )
            print(f"REJECTED UNREADABLE: {source.name} -> {output.name}")
            continue

        received = partner_column_count(df)
        records = nonblank_record_count(df)
        passed = received == expected

        print(
            f"COLUMN CHECK: {source.name}; "
            f"expected={expected}; received={received}"
        )

        if passed:
            if lifecycle == "original":
                target = WORKING_FILES / source.name
                status = "WORKING"
            else:
                # Preserve the edited file's extension, so an edited XLSX remains
                # XLSX even when the district original was CSV.
                target = WORKING_FILES / edited_filename(source.name)
                status = "EDITED_WORKING"

            remove_conflict(
                target,
                current=source if source.parent == WORKING_FILES else None,
            )
            if source.parent == WORKING_FILES and not same_path(source, target):
                source = rename_working(source, target.name)
                target = source

            written = write_file(add_metadata(df, district_filename), target)
            remove_other_versions(source.name, Path(written))
            log = upsert_log(
                log,
                Path(written).name,
                today if not is_rework else pd.NA,
                today,
                records,
                "YES",
                status,
                pd.NA,
                update_received=not is_rework,
            )
            print(f"PASSED: {source.name} -> {Path(written).name}")
            continue

        target = WORKING_FILES / rejected_filename(source.name)
        if source.parent == WORKING_FILES:
            source = rename_working(source, target.name)
            target = source
        else:
            remove_conflict(target)

        written = write_file(source_only(df), target)
        remove_other_versions(source.name, Path(written))
        log = upsert_log(
            log,
            Path(written).name,
            today if not is_rework else pd.NA,
            today if is_rework else pd.NA,
            records,
            "NO",
            "REJECTED_WORKING_FOLDER",
            f"expected_cols={expected}; received_cols={received}",
            update_received=not is_rework,
        )
        print(f"FAILED FIELD CHECK: {source.name} -> {Path(written).name}")

    return log


if __name__ == "__main__":
    ensure_dirs(ORIGINAL_FILES, WORKING_FILES)
    log_df = load_log(DATA_LOG)
    expected_columns = partner_column_count(read_file(DATA_TEMPLATE))
    print(f"Template partner-data column count = {expected_columns}")
    log_df = process_selected_files(expected_columns, log_df)
    save_log(log_df, DATA_LOG)
    print(f"Log saved to: {DATA_LOG}")
    print("Done.")
