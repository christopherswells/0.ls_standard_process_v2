# -*- coding: utf-8 -*-
"""Incrementally route partner CSV/XLSX files into a flat working folder.

Scan originals recursively. Within the same logical filename, prefer an edited
working copy, then a rejected working copy, then the original. If a previously
logged original is no longer present, log its withdrawal and remove its working
copies before processing new submissions. Different names are separate submissions.
Run one instance at a time, after replacement files have finished copying.
"""
from __future__ import annotations

import argparse
from datetime import date
from pathlib import Path
import os
import re
import shutil
import stat
from tempfile import NamedTemporaryFile

from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
import pandas as pd

try:
    from pycode.settings import DATA_LOG, DATA_TEMPLATE, ORIGINAL_FILES, WORKING_FILES
except ModuleNotFoundError as exc:
    if exc.name not in {"pycode", "pycode.settings"}:
        raise
    from settings import DATA_LOG, DATA_TEMPLATE, ORIGINAL_FILES, WORKING_FILES


SUPPORTED_SUFFIXES = {".csv", ".xlsx"}
METADATA_COLUMNS = {"filenamefromdistrict", "agency_code"}
REMOVED = "REMOVED_FROM_ORIGINALS"
WORKING_ONLY = "(working only)"
ROUTED_STATUSES = {
    "WORKING", "EDITED_WORKING", "REJECTED_UNREADABLE",
    "REJECTED_WORKING_FOLDER", REMOVED,
}
LOG_COLUMNS = [
    "original_file", "date_received", "working_date", "non_blank_records",
    "PASSED", "STATUS", "notes", "notes2", "source_relative_path",
    "removed_date", "status_before_removal", "passed_before_removal",
]
STATUS_PREFIX = re.compile(r"^\s*(REJECTED|EDITED)[^A-Za-z0-9]+", re.IGNORECASE)
AGENCY_CODE = re.compile(r"(?:^|[ _-])(\d+)$")
MISSING_PLACEHOLDERS = {"", "-", "--", "NA", "<NA>", "N/A", "NULL", "NONE"}


def clean_name(filename: str) -> tuple[str, set[str]]:
    statuses = set()
    while match := STATUS_PREFIX.match(filename):
        statuses.add(match.group(1).upper())
        filename = filename[match.end():]
    return filename, statuses


def logical_key(filename: str) -> str:
    return Path(clean_name(filename)[0]).stem.strip().casefold()


def candidate_name(name: str) -> bool:
    return not name.startswith((".", "~$")) and Path(name).suffix.lower() in SUPPORTED_SUFFIXES


def regular_candidate(path: Path) -> bool:
    return candidate_name(path.name) and stat.S_ISREG(path.lstat().st_mode)


def newest(paths: list[Path]) -> Path:
    return min(paths, key=lambda p: (-p.stat().st_mtime_ns, p.name.casefold(), p.name))


def scan_originals(root: Path) -> dict[str, Path]:
    """Return a complete inventory or raise; never reconcile a partial scan."""
    def fail(error: OSError) -> None:
        raise error

    grouped: dict[str, list[Path]] = {}
    for folder, dirs, names in os.walk(root, followlinks=False, onerror=fail):
        parent = Path(folder)
        dirs[:] = sorted(d for d in dirs if not d.startswith((".", "~$")))
        for dirname in dirs:
            if (parent / dirname).is_symlink():
                raise ValueError(f"Linked original directory cannot be inventoried: {parent / dirname}")
        for name in names:
            if not candidate_name(name):
                continue
            path = parent / name
            if path.is_symlink():
                raise ValueError(f"Linked original file cannot be inventoried: {path}")
            if regular_candidate(path):
                grouped.setdefault(logical_key(name), []).append(path)

    # Downstream files still share one flat working folder. Fail instead of
    # overwriting or silently skipping two submissions with the same base name.
    for paths in grouped.values():
        if len({p.parent for p in paths}) > 1:
            names = ", ".join(str(p.relative_to(root)) for p in sorted(paths))
            raise ValueError(f"Duplicate base name in different original folders: {names}")
    return {key: newest(paths) for key, paths in grouped.items()}


def scan_working(root: Path, excluded: set[Path]) -> dict[str, list[Path]]:
    grouped: dict[str, list[Path]] = {}
    for path in root.iterdir():
        if path not in excluded and regular_candidate(path):
            grouped.setdefault(logical_key(path.name), []).append(path)
    return grouped


def read_file(path: Path) -> pd.DataFrame:
    if path.suffix.lower() == ".xlsx":
        return pd.read_excel(path, dtype=str, sheet_name=0, engine="openpyxl")
    if path.suffix.lower() == ".csv":
        for encoding in ("utf-8-sig", "utf-8", "cp1252"):
            try:
                return pd.read_csv(path, dtype=str, encoding=encoding)
            except UnicodeDecodeError:
                continue
        return pd.read_csv(path, dtype=str, encoding_errors="replace")
    raise ValueError(f"Unsupported file type: {path.name}")


def source_only(df: pd.DataFrame) -> pd.DataFrame:
    return df.loc[:, [str(c).casefold() not in METADATA_COLUMNS for c in df.columns]].copy()


def nonblank_records(df: pd.DataFrame) -> int:
    return int(df.replace(r"^\s*$", pd.NA, regex=True).dropna(how="all").shape[0])


def find_agency_code(filename: str, original: Path | None, root: Path) -> str | None:
    # The filename wins; otherwise use the nearest containing folder with a code.
    folder_parts = original.relative_to(root).parts[:-1] if original is not None else ()
    for name in (Path(filename).stem, *reversed(folder_parts)):
        if match := AGENCY_CODE.search(name):
            return match.group(1)
    return None


def prepare_output(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy().astype(object)
    df.columns = [ILLEGAL_CHARACTERS_RE.sub("", str(c)) for c in df.columns]

    def clean(value):
        if pd.isna(value):
            return ""
        if isinstance(value, str):
            if value.strip().upper() in MISSING_PLACEHOLDERS:
                return ""
            return ILLEGAL_CHARACTERS_RE.sub("", value)
        return value

    mapper = getattr(df, "map", None)
    return mapper(clean) if mapper is not None else df.applymap(clean)


def atomic_write(target: Path, writer, old_copy: Path | None = None) -> None:
    """Write in the destination folder; replace only after a successful write."""
    with NamedTemporaryFile(dir=target.parent, prefix=".routing_", suffix=target.suffix,
                            delete=False) as handle:
        temp = Path(handle.name)
    try:
        writer(temp)
        # On a case-insensitive filesystem, use the existing spelling for the
        # atomic write, then normalize the name without deleting the new output.
        if old_copy is not None and old_copy.name != target.name and old_copy == target:
            temp.replace(old_copy)
            old_copy.rename(target)
        else:
            temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)


def write_routed(df: pd.DataFrame, target: Path, old_copy: Path | None) -> None:
    df = prepare_output(df)
    if target.suffix.lower() == ".csv":
        atomic_write(target, lambda path: df.to_csv(path, index=False), old_copy)
    else:
        atomic_write(target, lambda path: df.to_excel(
            path, index=False, engine="openpyxl", na_rep=""), old_copy)


def missing(value) -> bool:
    return bool(pd.isna(value)) or (isinstance(value, str) and not value.strip())


def load_log(path: Path) -> pd.DataFrame:
    log = (pd.read_excel(path, dtype="string", engine="openpyxl")
           if path.exists() else pd.DataFrame(columns=LOG_COLUMNS))
    for col in LOG_COLUMNS:
        if col not in log:
            log[col] = pd.NA
    if "date_ingested" in log:
        blank = log["date_received"].map(missing)
        log.loc[blank, "date_received"] = log.loc[blank, "date_ingested"]
    return log[LOG_COLUMNS + [col for col in log.columns if col not in LOG_COLUMNS]]


def save_log(log: pd.DataFrame, path: Path) -> None:
    atomic_write(path, lambda temp: log.to_excel(temp, index=False, engine="openpyxl", na_rep=""))


def index_log(log: pd.DataFrame) -> dict[str, list[int]]:
    rows: dict[str, list[int]] = {}
    for idx, name in log["original_file"].items():
        if not missing(name) and (key := logical_key(str(name))):
            rows.setdefault(key, []).append(idx)
    return rows


def reconcile_removed(log, rows, originals, working, today, log_path,
                      *, dry_run=False, confirmed=None) -> None:
    """Save withdrawal history before deleting any corresponding working file."""
    pending = {}
    changed = False
    if confirmed is not None:
        key = logical_key(confirmed)
        if key in originals:
            raise ValueError(f"Not withdrawn: an original still exists for {confirmed}")
        if key not in rows:
            idx = len(log)
            log.loc[idx] = [pd.NA] * len(log.columns)
            log.at[idx, "original_file"] = confirmed
            log.at[idx, "notes"] = "Withdrawal explicitly confirmed; no previous log row found."
            rows[key] = [idx]
    for key, indices in rows.items():
        if key in originals:
            continue
        for idx in indices:
            prior = str(log.at[idx, "STATUS"]).strip().upper()
            source_path = str(log.at[idx, "source_relative_path"])
            explicitly_confirmed = confirmed is not None and logical_key(confirmed) == key
            if not explicitly_confirmed and (prior not in ROUTED_STATUSES or source_path == WORKING_ONLY):
                continue
            if explicitly_confirmed and source_path == WORKING_ONLY:
                log.at[idx, "source_relative_path"] = pd.NA
                changed = True
            pending[key] = str(log.at[idx, "original_file"])
            if prior == REMOVED:
                continue
            log.at[idx, "status_before_removal"] = log.at[idx, "STATUS"]
            log.at[idx, "passed_before_removal"] = log.at[idx, "PASSED"]
            log.at[idx, "removed_date"] = today
            log.at[idx, "PASSED"] = pd.NA
            log.at[idx, "STATUS"] = REMOVED
            changed = True
            print(f"{'WOULD MARK ' if dry_run else ''}{REMOVED}: {pending[key]}")
    if changed and not dry_run:
        save_log(log, log_path)
    for key in pending:
        for path in working.pop(key, []):
            if dry_run:
                print(f"WOULD REMOVE STALE WORKING COPY: {path.name}")
            else:
                path.unlink(missing_ok=True)
                print(f"REMOVED STALE WORKING COPY: {path.name}")


def select_candidate(original: Path | None, copies: list[Path]) -> tuple[Path | None, str]:
    edited, rejected = [], []
    for path in copies:
        _, statuses = clean_name(path.name)
        if "EDITED" in statuses:
            edited.append(path)
        elif "REJECTED" in statuses:
            rejected.append(path)
    if edited:
        return newest(edited), "edited"
    if rejected:
        return newest(rejected), "rejected"
    return original, "original"


def update_log(log, rows, key, output_name, source_path, today, lifecycle,
               status, passed, records=None, note=None) -> None:
    indices = rows.get(key, [])
    if indices:
        idx = next((i for i in indices if str(log.at[i, "STATUS"]) != REMOVED), indices[0])
    else:
        idx = len(log)
        log.loc[idx] = [pd.NA] * len(log.columns)
        rows[key] = [idx]
    restored = str(log.at[idx, "STATUS"]) == REMOVED
    log.at[idx, "original_file"] = output_name
    log.at[idx, "source_relative_path"] = source_path
    log.at[idx, "STATUS"] = status
    log.at[idx, "PASSED"] = "YES" if passed else "NO"
    if lifecycle == "original" and missing(log.at[idx, "date_received"]):
        log.at[idx, "date_received"] = today
    if passed or lifecycle != "original":
        log.at[idx, "working_date"] = today
    elif restored:
        log.at[idx, "working_date"] = pd.NA
    if records is not None:
        log.at[idx, "non_blank_records"] = str(records)
    elif restored:
        log.at[idx, "non_blank_records"] = pd.NA
    if note is not None and missing(log.at[idx, "notes"]):
        log.at[idx, "notes"] = note


def process_selected_files(expected, log, rows, originals, working, original_root, working_root,
                           today, excluded, *, dry_run=False) -> None:
    for key in sorted(originals.keys() | working.keys()):
        original = originals.get(key)
        copies = working.get(key, [])
        source, lifecycle = select_candidate(original, copies)
        if source is None:
            continue
        relative = original.relative_to(original_root).as_posix() if original else WORKING_ONLY
        if lifecycle == "original":
            active = [idx for idx in rows.get(key, [])
                      if str(log.at[idx, "STATUS"]).strip().upper() == "WORKING"
                      and any(str(log.at[idx, "original_file"]).casefold() == p.name.casefold()
                              for p in copies)
                      and (missing(log.at[idx, "source_relative_path"])
                           or str(log.at[idx, "source_relative_path"]).casefold() == relative.casefold())]
            if active:
                # Backfill paths for old log entries, without re-reading active originals.
                for idx in active:
                    log.at[idx, "source_relative_path"] = relative
                print(f"SKIPPED ALREADY PROCESSED: {relative}")
                continue

        if original is None:
            print(f"NO MATCHING ORIGINAL (not removed without withdrawal evidence): {source.name}")
        print(f"CHECKING {lifecycle.upper()}: {relative if original is not None else source.name}")
        base, statuses = clean_name(source.name)
        rejected_name = "REJECTED_" + ("EDITED_" if "EDITED" in statuses else "") + base
        district_filename = original.name if original else base
        records, note = None, None
        try:
            data = read_file(source)
        except Exception as exc:
            passed, status = False, "REJECTED_UNREADABLE"
            target = working_root / rejected_name
            note = f"unable_to_read_as_excel_or_csv={type(exc).__name__}"
            print(f"READ FAILED: {source.name}; {type(exc).__name__}: {exc}")
            data = None
        else:
            data = source_only(data)
            received = data.shape[1]
            records = nonblank_records(data)
            passed = received == expected
            print(f"COLUMN CHECK: {source.name}; expected={expected}; received={received}")
            if passed:
                is_original = lifecycle == "original"
                target = working_root / (source.name if is_original else "EDITED_" + base)
                status = "WORKING" if is_original else "EDITED_WORKING"
                data["filenameFromDistrict"] = district_filename
                data["agency_code"] = pd.Series(find_agency_code(district_filename, original, original_root),
                                                index=data.index, dtype="string")
            else:
                target = working_root / rejected_name
                status = "REJECTED_WORKING_FOLDER"
                note = f"expected_cols={expected}; received_cols={received}"

        if target in excluded or target.resolve() in excluded or target.is_symlink():
            raise ValueError(f"Unsafe working destination: {target}")
        old_copy = next((path for path in copies if path == target), None)
        if dry_run:
            print(f"WOULD ROUTE {status}: {source.name} -> {target.name}")
            for path in copies:
                if path != target:
                    print(f"WOULD REMOVE SUPERSEDED VERSION: {path.name}")
            continue
        if data is not None:
            write_routed(data, target, old_copy)
        elif source != target or source.name != target.name:
            atomic_write(target, lambda temp: shutil.copy2(source, temp), old_copy)
        for path in copies:
            if path != target:
                path.unlink(missing_ok=True)
                print(f"REMOVED SUPERSEDED VERSION: {path.name}")
        update_log(log, rows, key, target.name, relative, today, lifecycle,
                   status, passed, records, note)
        print(f"{status}: {source.name} -> {target.name}")


def main(*, dry_run=False, confirmed=None) -> None:
    print("Partner file routing: diagnostic version" + (" (DRY RUN)" if dry_run else ""), flush=True)
    original_root = Path(ORIGINAL_FILES).resolve(strict=True)
    working_root = Path(WORKING_FILES).resolve()
    log_path = Path(DATA_LOG).resolve()
    template = Path(DATA_TEMPLATE).resolve(strict=True)
    if not original_root.is_dir():
        raise NotADirectoryError(original_root)
    if (original_root == working_root or original_root in working_root.parents
            or working_root in original_root.parents):
        raise ValueError("The original and working folders must be separate, non-nested folders.")
    if log_path == template:
        raise ValueError("The data log and template must be different files.")
    if any(original_root in p.parents for p in (log_path, template)):
        raise ValueError("Keep the data log and template outside the original submissions folder.")

    print(f"Originals: {original_root}\nWorking: {working_root}\nLog: {log_path}\nTemplate: {template}")
    originals = scan_originals(original_root)
    print(f"Found {len(originals)} logical original files, including {sum(p.parent != original_root for p in originals.values())} in subfolders.")
    expected = source_only(read_file(template)).shape[1]
    if expected == 0:
        raise ValueError("The template contains no partner-data columns.")
    print(f"Template partner-data column count = {expected}")
    if not dry_run:
        working_root.mkdir(parents=True, exist_ok=True)
        log_path.parent.mkdir(parents=True, exist_ok=True)
    excluded = {log_path, template}
    working = scan_working(working_root, excluded) if working_root.exists() else {}
    log = load_log(log_path)
    rows = index_log(log)
    today = date.today().isoformat()
    reconcile_removed(log, rows, originals, working, today, log_path,
                      dry_run=dry_run, confirmed=confirmed)
    process_selected_files(expected, log, rows, originals, working, original_root,
                           working_root, today, excluded, dry_run=dry_run)
    if dry_run:
        print("Dry run complete. No files or log entries were changed.")
        return
    save_log(log, log_path)
    print(f"Log saved to: {log_path}")
    print("Done.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="Preview actions without writing or deleting.")
    parser.add_argument("--confirm-withdrawn", metavar="FILENAME",
                        help="Confirm one original filename was withdrawn, even if its log row cannot prove it.")
    args = parser.parse_args()
    name = args.confirm_withdrawn
    if name is not None and (not candidate_name(name) or "/" in name or "\\" in name or not logical_key(name)):
        parser.error("--confirm-withdrawn expects a CSV or XLSX filename, without a folder path.")
    main(dry_run=args.dry_run, confirmed=name)