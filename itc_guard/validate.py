"""Reading both CSVs: whole-file stops and per-row checks (AGENTS.md input card, rule 1, E1-E8).

read_table() returns either a Table or a StopReason. parse_row() turns one raw row into a ParsedRow
whose `problems` list is empty when the row is valid.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

from itc_guard.gstin import gstin_problem
from itc_guard.normalise import CellError, norm_gstin, norm_invoice, parse_amount, parse_date

REQUIRED_COLUMNS = ("gstin", "supplier_name", "invoice_no", "invoice_date", "taxable_value", "igst", "cgst", "sgst")
TAX_HEADS = ("igst", "cgst", "sgst")
MAX_DATA_ROWS = 500


@dataclass(frozen=True)
class StopReason:
    """A whole-file stop: nothing is reconciled and nothing is written."""

    code: str  # "empty_file" | "missing_column" | "too_many_rows"
    file: str  # file name, e.g. "gstr2b.csv"
    message: str

    def to_dict(self) -> dict:
        return {"code": self.code, "file": self.file, "message": self.message}


@dataclass(frozen=True)
class Table:
    name: str  # file name used in every ref (E15)
    rows: list[tuple[int, dict[str, str]]]  # (Excel row number, raw cells of the required columns)


@dataclass(frozen=True)
class ParsedRow:
    file: str
    row: int  # Excel row number: header = 1, first data row = 2
    raw: dict[str, str]  # the required columns, verbatim
    gstin: str
    invoice_no: str
    invoice_date: date | None
    taxable_value: Decimal | None
    igst: Decimal | None
    cgst: Decimal | None
    sgst: Decimal | None
    problems: tuple[str, ...] = field(default_factory=tuple)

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
    def tax(self) -> Decimal:
        """IGST + CGST + SGST (decision 2). Only meaningful on a valid row."""
        return self.igst + self.cgst + self.sgst

    @property
    def amounts(self) -> tuple[Decimal, Decimal, Decimal, Decimal]:
        return (self.taxable_value, self.igst, self.cgst, self.sgst)


def _decode(data: bytes) -> str:
    """UTF-8 (BOM ignored), falling back to Windows-1252 for files saved by older Excel (E6)."""
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def _is_blank(record: list[str]) -> bool:
    return all(not cell.strip() for cell in record)


def read_table(path: str | Path) -> Table | StopReason:
    """Read one CSV. Stops, in order (E7): empty -> missing column -> more than 500 data rows."""
    path = Path(path)
    name = path.name
    records = list(csv.reader(io.StringIO(_decode(path.read_bytes()), newline="")))

    # Excel row number = record index + 1; a quoted cell spanning lines is still one Excel row.
    numbered = [(i + 1, rec) for i, rec in enumerate(records) if not _is_blank(rec)]  # blank rows skipped (E5)
    if len(numbered) < 2:
        return StopReason("empty_file", name, f"{name} has no data rows")
    header_row, header = numbered[0]
    data = numbered[1:]

    index: dict[str, int] = {}
    for i, cell in enumerate(header):
        index.setdefault(cell.strip().lstrip("﻿").lower(), i)  # case-insensitive, trimmed (E6)
    missing = [c for c in REQUIRED_COLUMNS if c not in index]
    if missing:
        noun = "column" if len(missing) == 1 else "columns"
        return StopReason("missing_column", name, f"{name} is missing {noun} {', '.join(missing)}")
    if len(data) > MAX_DATA_ROWS:
        return StopReason("too_many_rows", name, f"{name} has {len(data)} data rows; the limit is {MAX_DATA_ROWS}")

    rows = []
    for excel_row, rec in data:
        cells = {c: (rec[index[c]] if index[c] < len(rec) else "") for c in REQUIRED_COLUMNS}
        rows.append((excel_row, cells))
    return Table(name, rows)


def parse_row(file: str, excel_row: int, raw: dict[str, str]) -> ParsedRow:
    """Normalise one row and list every problem that makes it INVALID_ROW (rule 1, E1-E4).

    Problem texts never quote the cell: CSV content is data, not something to echo into reasons.
    """
    problems: list[str] = []

    gstin = norm_gstin(raw["gstin"])
    gp = gstin_problem(gstin)
    if gp:
        problems.append(gp)

    invoice_no = norm_invoice(raw["invoice_no"])
    if not raw["invoice_no"].strip():
        problems.append("invoice_no is empty")
    elif not invoice_no:
        problems.append("invoice_no has no letters or digits")

    invoice_date = None
    try:
        invoice_date = parse_date(raw["invoice_date"])
        if invoice_date is None:
            problems.append("invoice_date is empty")
    except CellError as e:
        problems.append(f"invoice_date {e}")

    amounts: dict[str, Decimal | None] = {}
    for col in ("taxable_value", *TAX_HEADS):
        try:
            value = parse_amount(raw[col])
        except CellError as e:
            problems.append(f"{col} {e}")
            value = None
        else:
            if value is None:
                if col == "taxable_value":
                    problems.append("taxable_value is empty")
                else:
                    value = Decimal("0.00")  # a blank tax head counts as 0 (E1)
        amounts[col] = value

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
        problems=tuple(problems),
    )


def parse_table(table: Table) -> list[ParsedRow]:
    return [parse_row(table.name, excel_row, raw) for excel_row, raw in table.rows]
