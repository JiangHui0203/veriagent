"""Ingest heterogeneous tabular files (CSV, TSV, XLSX, Parquet, JSON, DuckDB) into DuckDB."""

from __future__ import annotations

import csv
import re
import shutil
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, Iterable

import duckdb


SUPPORTED_EXTENSIONS = frozenset({".csv", ".tsv", ".xlsx", ".parquet", ".json", ".jsonl", ".duckdb"})


def sanitize_identifier(raw: str, fallback: str = "table") -> str:
    """Normalize an arbitrary file/sheet/column name into a safe lowercase SQL identifier."""
    text = re.sub(r"[^\w]+", "_", (raw or "").strip(), flags=re.UNICODE).strip("_").lower()
    if not text:
        text = fallback
    if text[0].isdigit():
        text = f"t_{text}"
    return text


def _unique_name(base: str, used: set[str]) -> str:
    name = base
    idx = 2
    while name in used:
        name = f"{base}_{idx}"
        idx += 1
    used.add(name)
    return name


def _quote(ident: str) -> str:
    return '"' + ident.replace('"', '""') + '"'


def _normalize_table_columns(con: duckdb.DuckDBPyConnection, table_name: str) -> list[str]:
    """Ensure every column in `table_name` has a clean, unique, lowercase identifier."""
    cols = [
        row[0]
        for row in con.execute(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema = 'main' AND table_name = ?
            ORDER BY ordinal_position
            """,
            [table_name],
        ).fetchall()
    ]
    used: set[str] = set()
    renames: list[tuple[str, str]] = []
    final_cols: list[str] = []
    for idx, col in enumerate(cols):
        clean = _unique_name(sanitize_identifier(col, fallback=f"col_{idx + 1}"), used)
        final_cols.append(clean)
        if clean != col:
            renames.append((col, clean))
    if renames:
        # Two-pass rename avoids case/name collision inside DuckDB.
        temp_names: list[tuple[str, str]] = []
        for idx, (old, new) in enumerate(renames):
            tmp = f"__veri_tmp_col_{idx}__"
            con.execute(f"ALTER TABLE {_quote(table_name)} RENAME COLUMN {_quote(old)} TO {_quote(tmp)}")
            temp_names.append((tmp, new))
        for tmp, new in temp_names:
            con.execute(f"ALTER TABLE {_quote(table_name)} RENAME COLUMN {_quote(tmp)} TO {_quote(new)}")
    return final_cols


def _col_ref_to_index(cell_ref: str) -> int:
    letters = re.match(r"([A-Za-z]+)", cell_ref or "")
    if not letters:
        return 0
    idx = 0
    for ch in letters.group(1).upper():
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


MAX_XLSX_UNCOMPRESSED_BYTES = 250 * 1024 * 1024  # 250 MB decompressed ZIP-bomb ceiling


def _read_zip_member_bounded(zf: zipfile.ZipFile, name: str, remaining: list[int]) -> bytes:
    chunks: list[bytes] = []
    with zf.open(name, "r") as stream:
        while True:
            chunk = stream.read(1024 * 1024)
            if not chunk:
                break
            remaining[0] -= len(chunk)
            if remaining[0] < 0:
                raise ValueError(
                    f"XLSX archive exceeds decompressed size limit ({MAX_XLSX_UNCOMPRESSED_BYTES} bytes)"
                )
            chunks.append(chunk)
    return b"".join(chunks)


def _read_xlsx_sheets_stdlib(path: Path) -> list[tuple[str, list[list[Any]]]]:
    """Pure-Python fallback reader for .xlsx workbooks (no openpyxl required)."""
    ns = {"main": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    rel_ns = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
    sheets: list[tuple[str, list[list[Any]]]] = []

    with zipfile.ZipFile(path, "r") as zf:
        declared_total = sum(info.file_size for info in zf.infolist())
        if declared_total > MAX_XLSX_UNCOMPRESSED_BYTES:
            raise ValueError(
                f"XLSX archive declares {declared_total} uncompressed bytes, "
                f"exceeding limit ({MAX_XLSX_UNCOMPRESSED_BYTES} bytes)"
            )
        remaining = [MAX_XLSX_UNCOMPRESSED_BYTES]

        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            root = ET.fromstring(_read_zip_member_bounded(zf, "xl/sharedStrings.xml", remaining))
            for si in root.findall("main:si", ns):
                parts = [t.text or "" for t in si.findall(".//main:t", ns)]
                shared_strings.append("".join(parts))

        rels_map: dict[str, str] = {}
        if "xl/_rels/workbook.xml.rels" in zf.namelist():
            rels_root = ET.fromstring(_read_zip_member_bounded(zf, "xl/_rels/workbook.xml.rels", remaining))
            for rel in rels_root:
                rid = rel.attrib.get("Id")
                target = rel.attrib.get("Target", "").lstrip("/")
                if rid and target:
                    rels_map[rid] = target if target.startswith("xl/") else f"xl/{target}"

        wb_root = ET.fromstring(_read_zip_member_bounded(zf, "xl/workbook.xml", remaining))
        sheet_elems = wb_root.findall(".//main:sheets/main:sheet", ns)
        for idx, elem in enumerate(sheet_elems, start=1):
            sheet_name = elem.attrib.get("name", f"sheet_{idx}")
            rid = elem.attrib.get(rel_ns)
            target = rels_map.get(rid, f"xl/worksheets/sheet{idx}.xml")
            if target not in zf.namelist():
                continue
            ws_root = ET.fromstring(_read_zip_member_bounded(zf, target, remaining))
            rows: list[list[Any]] = []
            for row_elem in ws_root.findall(".//main:sheetData/main:row", ns):
                row_map: dict[int, Any] = {}
                max_col = -1
                for c_elem in row_elem.findall("main:c", ns):
                    col_idx = _col_ref_to_index(c_elem.attrib.get("r", ""))
                    cell_type = c_elem.attrib.get("t")
                    v_elem = c_elem.find("main:v", ns)
                    is_elem = c_elem.find("main:is", ns)
                    value: Any = None
                    if cell_type == "s" and v_elem is not None and v_elem.text is not None:
                        s_idx = int(v_elem.text)
                        value = shared_strings[s_idx] if 0 <= s_idx < len(shared_strings) else ""
                    elif cell_type == "inlineStr" and is_elem is not None:
                        value = "".join(t.text or "" for t in is_elem.findall(".//main:t", ns))
                    elif cell_type == "b" and v_elem is not None:
                        value = v_elem.text == "1"
                    elif v_elem is not None:
                        value = v_elem.text
                    row_map[col_idx] = value
                    if col_idx > max_col:
                        max_col = col_idx
                if max_col >= 0:
                    row = [row_map.get(i) for i in range(max_col + 1)]
                    if any(cell is not None and str(cell).strip() != "" for cell in row):
                        rows.append(row)
            if rows:
                sheets.append((sheet_name, rows))
    return sheets


def _read_xlsx_sheets(path: Path) -> list[tuple[str, list[list[Any]]]]:
    try:
        import openpyxl  # type: ignore
    except ImportError:
        return _read_xlsx_sheets_stdlib(path)

    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    sheets: list[tuple[str, list[list[Any]]]] = []
    try:
        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            rows = [
                list(row)
                for row in ws.iter_rows(values_only=True)
                if any(cell is not None and str(cell).strip() != "" for cell in row)
            ]
            if rows:
                sheets.append((sheet_name, rows))
    finally:
        wb.close()
    return sheets


def _ingest_rows_via_csv(
    con: duckdb.DuckDBPyConnection,
    table_name: str,
    rows: list[list[Any]],
) -> None:
    if len(rows) < 1:
        raise ValueError(f"Empty sheet for table {table_name!r}")
    header = [str(h) if h is not None and str(h).strip() else f"col_{i + 1}" for i, h in enumerate(rows[0])]
    width = len(header)
    with tempfile.NamedTemporaryFile("w", suffix=".csv", encoding="utf-8", newline="", delete=False) as tmp:
        tmp_path = Path(tmp.name)
        writer = csv.writer(tmp)
        writer.writerow(header)
        for row in rows[1:]:
            padded = list(row[:width]) + [None] * max(0, width - len(row))
            writer.writerow(["" if v is None else v for v in padded])
    try:
        con.execute(
            f"CREATE TABLE {_quote(table_name)} AS SELECT * FROM read_csv_auto(?, header=true)",
            [str(tmp_path)],
        )
    finally:
        tmp_path.unlink(missing_ok=True)


def ingest_files_to_duckdb(
    files: Iterable[Path | str],
    target_db_path: Path,
    *,
    copy_raw_dir: Path | None = None,
    overwrite: bool = True,
) -> dict[str, Any]:
    """Ingest one or more tabular files into a single DuckDB database.

    Returns a summary dictionary with created table names, column lists, row counts, and warnings.
    """
    file_paths = [Path(f).resolve() for f in files]
    if not file_paths:
        raise ValueError("At least one input file is required")
    for path in file_paths:
        if not path.is_file():
            raise FileNotFoundError(f"Input file not found: {path}")
        if path.suffix.lower() not in SUPPORTED_EXTENSIONS:
            raise ValueError(
                f"Unsupported file extension {path.suffix!r}; supported: {sorted(SUPPORTED_EXTENSIONS)}"
            )

    target_db_path = Path(target_db_path).resolve()
    target_db_path.parent.mkdir(parents=True, exist_ok=True)
    if overwrite and target_db_path.exists():
        target_db_path.unlink()

    if copy_raw_dir is not None:
        copy_raw_dir.mkdir(parents=True, exist_ok=True)

    used_tables: set[str] = set()
    ingested_tables: list[dict[str, Any]] = []
    warnings: list[str] = []

    con = duckdb.connect(str(target_db_path))
    try:
        existing = {
            row[0]
            for row in con.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = 'main' AND table_type = 'BASE TABLE'"
            ).fetchall()
        }
        used_tables.update(existing)

        for path in file_paths:
            if copy_raw_dir is not None:
                dest = copy_raw_dir / path.name
                if dest.resolve() != path:
                    shutil.copy2(path, dest)

            ext = path.suffix.lower()
            stem = sanitize_identifier(path.stem, fallback="table")

            if ext in {".csv", ".tsv"}:
                tname = _unique_name(stem, used_tables)
                if ext == ".tsv":
                    con.execute(
                        f"CREATE TABLE {_quote(tname)} AS SELECT * FROM read_csv_auto(?, delim='\t', header=true)",
                        [str(path)],
                    )
                else:
                    con.execute(
                        f"CREATE TABLE {_quote(tname)} AS SELECT * FROM read_csv_auto(?, header=true)",
                        [str(path)],
                    )
                cols = _normalize_table_columns(con, tname)
                row_count = con.execute(f"SELECT COUNT(*) FROM {_quote(tname)}").fetchone()[0]
                ingested_tables.append(
                    {"table": tname, "source_file": path.name, "row_count": row_count, "columns": cols}
                )

            elif ext == ".parquet":
                tname = _unique_name(stem, used_tables)
                con.execute(f"CREATE TABLE {_quote(tname)} AS SELECT * FROM read_parquet(?)", [str(path)])
                cols = _normalize_table_columns(con, tname)
                row_count = con.execute(f"SELECT COUNT(*) FROM {_quote(tname)}").fetchone()[0]
                ingested_tables.append(
                    {"table": tname, "source_file": path.name, "row_count": row_count, "columns": cols}
                )

            elif ext in {".json", ".jsonl"}:
                tname = _unique_name(stem, used_tables)
                con.execute(f"CREATE TABLE {_quote(tname)} AS SELECT * FROM read_json_auto(?)", [str(path)])
                cols = _normalize_table_columns(con, tname)
                row_count = con.execute(f"SELECT COUNT(*) FROM {_quote(tname)}").fetchone()[0]
                ingested_tables.append(
                    {"table": tname, "source_file": path.name, "row_count": row_count, "columns": cols}
                )

            elif ext == ".xlsx":
                sheets = _read_xlsx_sheets(path)
                if not sheets:
                    warnings.append(f"Workbook {path.name!r} has no non-empty sheets.")
                    continue
                for sheet_name, rows in sheets:
                    base = stem if len(sheets) == 1 else f"{stem}_{sanitize_identifier(sheet_name, 'sheet')}"
                    tname = _unique_name(base, used_tables)
                    _ingest_rows_via_csv(con, tname, rows)
                    cols = _normalize_table_columns(con, tname)
                    row_count = con.execute(f"SELECT COUNT(*) FROM {_quote(tname)}").fetchone()[0]
                    ingested_tables.append(
                        {
                            "table": tname,
                            "source_file": f"{path.name}#{sheet_name}",
                            "row_count": row_count,
                            "columns": cols,
                        }
                    )

            elif ext == ".duckdb":
                alias = "_src_db"
                con.execute(f"ATTACH ? AS {alias} (READ_ONLY)", [str(path)])
                try:
                    src_tables = [
                        row[0]
                        for row in con.execute(
                            f"SELECT table_name FROM information_schema.tables "
                            f"WHERE table_catalog = '{alias}' AND table_schema = 'main' AND table_type = 'BASE TABLE'"
                        ).fetchall()
                    ]
                    if not src_tables:
                        warnings.append(f"DuckDB file {path.name!r} has no base tables in schema 'main'.")
                    for src_name in sorted(src_tables):
                        tname = _unique_name(sanitize_identifier(src_name, "table"), used_tables)
                        con.execute(
                            f"CREATE TABLE {_quote(tname)} AS SELECT * FROM {alias}.main.{_quote(src_name)}"
                        )
                        cols = _normalize_table_columns(con, tname)
                        row_count = con.execute(f"SELECT COUNT(*) FROM {_quote(tname)}").fetchone()[0]
                        ingested_tables.append(
                            {
                                "table": tname,
                                "source_file": f"{path.name}:{src_name}",
                                "row_count": row_count,
                                "columns": cols,
                            }
                        )
                finally:
                    con.execute(f"DETACH {alias}")
    finally:
        con.close()

    if not ingested_tables:
        raise ValueError("No tables were ingested from the provided files")

    return {
        "database_path": str(target_db_path),
        "tables": ingested_tables,
        "warnings": warnings,
    }
