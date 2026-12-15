"""Reading both CSVs: whole-file stops and per-row checks (AGENTS.md decisions 15-17, 20; E1-E8).

read_table() returns either a Table or a StopReason. parse_row() turns one raw row into a ParsedRow
whose `problems` list is empty when the row is valid.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from zipfile import ZipFile

from openpyxl import load_workbook

from itc_guard.gstin import gstin_problem
from itc_guard.normalise import (
    ZERO,
    CellError,
    aggregate_precision,
    norm_gstin,
    norm_invoice,
    parse_amount_with_note,
    parse_date,
)

REQUIRED_COLUMNS = ("gstin", "supplier_name", "invoice_no", "invoice_date", "taxable_value", "igst", "cgst", "sgst")
OPTIONAL_COLUMNS = ("cess",)
ALL_COLUMNS = (*REQUIRED_COLUMNS, *OPTIONAL_COLUMNS)
TAX_HEADS = ("igst", "cgst", "sgst", "cess")
MAX_DATA_ROWS = 500
MAX_FILE_BYTES = 2 * 1024 * 1024  # 2 MB (decision 16)
HEADER_SCAN_ROWS = 10  # non-blank records searched for the header below title rows (decision 29)

# Column alias map: canonical names AND GST portal names (decision 17).
# Matched after normalise_header(): case-, space-, and ₹/Rs-insensitive.
HEADER_ALIASES: dict[str, str] = {
    "gstin": "gstin",
    "gstinofsupplier": "gstin",
    "supplier_name": "supplier_name",
    "suppliername": "supplier_name",
    "trade/legalname": "supplier_name",
    "tradelegalname": "supplier_name",
    "invoice_no": "invoice_no",
    "invoiceno": "invoice_no",
    "invoicenumber": "invoice_no",
    "invoice_date": "invoice_date",
    "invoicedate": "invoice_date",
    "taxable_value": "taxable_value",
    "taxablevalue": "taxable_value",
    "igst": "igst",
    "integratedtax": "igst",
    "cgst": "cgst",
    "centraltax": "cgst",
    "sgst": "sgst",
    "state/uttax": "sgst",
    "stateuttax": "sgst",
    "cess": "cess",
}

_HEADER_CURRENCY_PARENS = re.compile(r"\(\s*(?:₹|rs\.?|inr)\s*\)", re.IGNORECASE)
_HEADER_CURRENCY_WORD = re.compile(r"\b(?:rs\.?(?!\w)|inr\b)", re.IGNORECASE)
_HEADER_SPACES = re.compile(r"\s+")


def normalise_header(raw: str) -> str:
    """Normalise a CSV header cell (case-, space-, and ₹/Rs-insensitive) (decision 17)."""
    s = raw.strip().lstrip("\ufeff").lower()
    s = _HEADER_CURRENCY_PARENS.sub("", s)
    s = s.replace("₹", "")
    s = _HEADER_CURRENCY_WORD.sub("", s)
    s = _HEADER_SPACES.sub("", s)
    return s


@dataclass(frozen=True)
class StopReason:
    """A whole-file stop: nothing is reconciled and nothing is written."""

    code: str  # "file_too_large" | "malformed_csv" | "empty_file" | "missing_column" | "too_many_rows"
    file: str  # file name, e.g. "gstr2b.csv"
    message: str

    def to_dict(self) -> dict:
        return {"code": self.code, "file": self.file, "message": self.message}


@dataclass(frozen=True)
class Table:
    name: str  # file name used in every ref (E15)
    rows: list[tuple[int, dict[str, str]]]  # (Excel row number, raw cells of the canonical columns)


@dataclass(frozen=True)
class ParsedRow:
    file: str
    row: int  # Excel row number: header = 1, first data row = 2
    raw: dict[str, str]  # canonical columns, verbatim
    gstin: str
    invoice_no: str
    invoice_date: date | None
    taxable_value: Decimal | None
    igst: Decimal | None
    cgst: Decimal | None
    sgst: Decimal | None
    cess: Decimal | None = ZERO
    problems: tuple[str, ...] = field(default_factory=tuple)
    notes: tuple[str, ...] = field(default_factory=tuple)

    @property
    def ref(self) -> str:
        return f"{self.file}:{self.row}"

    @property
    def valid(self) -> bool:
        return not self.problems

    @property
    def key(self) -> tuple[str, str]:
        return (self.gstin, self.invoice_no)

    @property
    @aggregate_precision()
    def tax(self) -> Decimal:
        """IGST + CGST + SGST + Cess (decisions 2, 17). Only meaningful on a valid row."""
        return self.igst + self.cgst + self.sgst + self.cess

    @property
    def amounts(self) -> tuple[Decimal, Decimal, Decimal, Decimal, Decimal]:
        return (self.taxable_value, self.igst, self.cgst, self.sgst, self.cess)


def _decode(data: bytes) -> str:
    """UTF-8 (BOM ok); if not valid UTF-8, try strict cp1252 before raising (decision 16)."""
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252")


def _has_unclosed_quote(text: str) -> bool:
    """Detect an unterminated quoted field in CSV text so malformed CSVs stop cleanly."""
    in_quotes = False
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == '"':
            if in_quotes and i + 1 < n and text[i + 1] == '"':
                i += 2
                continue
            in_quotes = not in_quotes
        i += 1
    return in_quotes


def _is_blank(record: list[str]) -> bool:
    return all(not cell.strip() for cell in record)


def read_table(path: str | Path) -> Table | StopReason:
    """Read one CSV. Stops, in order (decision 16, E7):
    file > 2 MB -> encoding/malformed CSV -> empty -> missing column -> more than 500 data rows.
    """
    path = Path(path)
    name = path.name

    size = path.stat().st_size
    if size > MAX_FILE_BYTES:
        return StopReason(
            "file_too_large",
            name,
            f"{name} is {size:,} bytes; the limit is {MAX_FILE_BYTES:,} bytes (2 MB)",
        )

    if path.suffix.lower() == ".xlsx":
        return _read_workbook(path)
    raw_bytes = path.read_bytes()
    try:
        text = _decode(raw_bytes)
    except UnicodeDecodeError:
        return StopReason("malformed_csv", name, f"{name} is not valid UTF-8 or Windows-1252 text")

    if "\x00" in text:
        return StopReason("malformed_csv", name, f"{name} contains NUL bytes and is not a valid CSV")
    if _has_unclosed_quote(text):
        return StopReason("malformed_csv", name, f"{name} has an unclosed quote and is not a valid CSV")

    try:
        records = list(csv.reader(io.StringIO(text, newline=""), strict=True))
    except csv.Error as e:
        return StopReason("malformed_csv", name, f"{name} is not a valid CSV: {e}")

    # Excel row number = record index + 1; a quoted cell spanning lines is still one Excel row.
    numbered = [(i + 1, rec) for i, rec in enumerate(records) if not _is_blank(rec)]  # blank rows skipped (E5)
    return _table_from_records(name, numbered)


def _read_workbook(path: Path) -> Table | StopReason:
    # Read stored cell values. Never execute a formula or read cached formula results.
    try:
        with ZipFile(path) as archive:
            if sum(entry.file_size for entry in archive.infolist()) > 32 * 1024**2:
                return StopReason(
                    "workbook_too_large",
                    path.name,
                    "Expanded workbook exceeds 32 MiB; save the first sheet as CSV",
                )
        workbook = load_workbook(path, read_only=True, data_only=False, keep_links=False)
        try:
            sheet = workbook.worksheets[0]
            sheet.reset_dimensions()
            numbered = []
            for number, values in enumerate(sheet.values, 1):
                cells = []
                for value in values:
                    if isinstance(value, datetime) and value.time() == time():
                        value = value.date()
                    if isinstance(value, float):
                        # Convert the workbook's numeric cell to plain decimal text for the common parser.
                        value = format(Decimal(str(value)), "f")
                    cells.append("" if value is None else str(value))
                if not _is_blank(cells):
                    numbered.append((number, cells))
                    if len(numbered) > MAX_DATA_ROWS + HEADER_SCAN_ROWS + 1:
                        break
        finally:
            workbook.close()
    except Exception:
        # openpyxl and the XML/ZIP readers raise several different parser errors.
        return StopReason(
            "malformed_xlsx",
            path.name,
            f"{path.name} is not a readable XLSX workbook; re-save it or supply CSV",
        )
    return _table_from_records(path.name, numbered)


def _header_index(cells: list[str]) -> dict[str, int]:
    index: dict[str, int] = {}
    for i, cell in enumerate(cells):
        canonical = HEADER_ALIASES.get(normalise_header(cell))
        if canonical is not None:
            index.setdefault(canonical, i)  # first matching column wins (E19)
    return index


def _find_header(numbered: list[tuple[int, list[str]]]) -> tuple[dict[str, int], int]:
    """Locate the header among the first HEADER_SCAN_ROWS non-blank records (decision 29).

    Each record is tried alone, then merged with the record below it (the lower cell wins unless blank),
    which reads the GST portal's two-row GSTR-2B header. The first candidate with every required column
    is the header; records above it are title rows and are skipped. Returns the column index and the
    position of the first data record. With no complete header, returns the candidate with the most
    required columns (earliest on a tie) so the stop names what is missing.
    """
    best: tuple[dict[str, int], int] | None = None
    best_count = -1
    for pos in range(min(len(numbered), HEADER_SCAN_ROWS)):
        upper = numbered[pos][1]
        candidates = [(upper, pos + 1)]
        if pos + 1 < min(len(numbered), HEADER_SCAN_ROWS):  # both header rows within the scan window
            lower = numbered[pos + 1][1]
            width = max(len(upper), len(lower))
            merged = [
                (lower[i] if i < len(lower) and lower[i].strip() else (upper[i] if i < len(upper) else ""))
                for i in range(width)
            ]
            candidates.append((merged, pos + 2))
        for cells, start in candidates:
            index = _header_index(cells)
            count = sum(c in index for c in REQUIRED_COLUMNS)
            if count == len(REQUIRED_COLUMNS):
                return index, start
            if count > best_count:
                best, best_count = (index, start), count
    assert best is not None
    return best


def _table_from_records(name: str, numbered: list[tuple[int, list[str]]]) -> Table | StopReason:
    if not numbered:
        return StopReason("empty_file", name, f"{name} has no header")
    index, data_start = _find_header(numbered)
    data = numbered[data_start:]

    missing = [c for c in REQUIRED_COLUMNS if c not in index]
    if missing:
        noun = "column" if len(missing) == 1 else "columns"
        return StopReason("missing_column", name, f"{name} is missing {noun} {', '.join(missing)}")
    if len(data) > MAX_DATA_ROWS:
        return StopReason("too_many_rows", name, f"{name} has {len(data)} data rows; the limit is {MAX_DATA_ROWS}")

    rows = []
    for excel_row, rec in data:
        cells = {}
        for c in ALL_COLUMNS:
            if c in index and index[c] < len(rec):
                cells[c] = rec[index[c]]
            else:
                cells[c] = ""
        rows.append((excel_row, cells))
    return Table(name, rows)


def parse_row(file: str, excel_row: int, raw: dict[str, str]) -> ParsedRow:
    """Normalise one row and list every problem that makes it INVALID_ROW (rule 1, decisions 15, 17, 20, E1-E4).

    Problem texts never quote the cell: CSV content is data, not something to echo into reasons.
    """
    problems: list[str] = []
    currency_repaired = False

    gstin = norm_gstin(raw["gstin"])
    gp = gstin_problem(gstin)
    if gp:
        problems.append(gp)

    invoice_no = norm_invoice(raw["invoice_no"])
    if not raw["invoice_no"].strip():
        problems.append("invoice_no is empty")
    elif Path(file).suffix.lower() == ".xlsx" and (
        raw["invoice_no"].lstrip().startswith("=")
        or raw["invoice_no"].strip() in ("#REF!", "#VALUE!", "#DIV/0!", "#N/A", "#NAME?", "#NUM!", "#NULL!")
    ):
        problems.append("invoice_no contains an Excel formula or error; restore the original identifier as text")
    elif not invoice_no:
        problems.append("invoice_no has no letters or digits")
    elif re.fullmatch(r"[0-9]+(?:\.[0-9]+)?[Ee][+-]?[0-9]+", raw["invoice_no"].strip()):
        problems.append("invoice_no is in scientific notation; restore the original digits as text")

    invoice_date = None
    try:
        invoice_date = parse_date(raw["invoice_date"])
        if invoice_date is None:
            problems.append("invoice_date is empty")
    except CellError as e:
        problems.append(f"invoice_date {e}")

    amounts: dict[str, Decimal | None] = {}
    for col in ("taxable_value", *TAX_HEADS):
        cell_text = raw.get(col, "")
        try:
            value, repaired = parse_amount_with_note("" if col in TAX_HEADS and cell_text.strip() == "-" else cell_text)
            if repaired:
                currency_repaired = True
        except CellError as e:
            problems.append(f"{col} {e}")
            value = None
        else:
            if value is None:
                if col == "taxable_value":
                    problems.append("taxable_value is empty")
                else:
                    value = ZERO  # a blank tax head counts as 0 (E1)
            elif col == "taxable_value" and value == ZERO:
                problems.append("taxable_value is zero (credit/debit notes out of scope)")  # decision 15
        amounts[col] = value

    notes = ("currency symbol repaired",) if currency_repaired else ()
    return ParsedRow(
        file=file,
        row=excel_row,
        raw=dict(raw),
        gstin=gstin,
        invoice_no=invoice_no,
        invoice_date=invoice_date,
        taxable_value=amounts["taxable_value"],
        igst=amounts["igst"],
        cgst=amounts["cgst"],
        sgst=amounts["sgst"],
        cess=amounts["cess"],
        problems=tuple(problems),
        notes=notes,
    )


def parse_table(table: Table) -> list[ParsedRow]:
    return [parse_row(table.name, excel_row, raw) for excel_row, raw in table.rows]
