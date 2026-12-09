"""Hidden-case rubric checks. Registered Python callbacks exercises the registered tools without a TCP socket."""

import shutil

import pytest

from itc_guard.engine import run
from itc_guard.server import create_server
from qa.differential import compare
from qa.excel_cases import EDGES, ROOT, inputs


@pytest.mark.parametrize("edit", EDGES)
def test_edge_semantics(tmp_path, edit):
    paths = inputs(tmp_path, [edit])
    assert compare(paths) is None
    report = run(*paths)
    if edit.startswith("delta_"):
        assert report.items[0].category == ("VALUE_MISMATCH" if edit == "delta_1.005" else "MATCHED")
    if edit == "other_month":
        assert "months" in report.items[0].reason
    if edit == "same_file":
        assert "two separate files" in report.stop.message
    if edit == "no_sgst":
        assert "sgst" in report.stop.message


def test_registered_write_guards(tmp_path):
    # mcp 2.3.0, mcp/server/mcpserver/tools/{tool_manager,base}.py: get_tool(name).fn is the registered callback.
    folder = tmp_path / "inputs"
    shutil.copytree(ROOT / "cases/c00_rubric_example", folder)
    options = dict(inputs_dir=folder, outputs_dir=tmp_path / "out", db_path=tmp_path / "test.db")
    server, store = create_server(**options)

    def call(name, **arguments):
        return server._tool_manager.get_tool(name).fn(**arguments)

    dataset = call("load_month", register_file="purchase_register.csv", gstr2b_file="gstr2b.csv")["dataset_id"]
    actions = call("reconcile", dataset_id=dataset)["proposed_actions"]
    for kind, tool, table in (
        ("vendor_email", "send_vendor_email", "outbox"),
        ("reversal_entry", "post_journal_entry", "ledger"),
    ):
        a = next(x for x in actions if x["kind"] == kind)
        args = dict(dataset_id=dataset, action_id=a["action_id"], item_ids=a["item_ids"])
        if kind == "vendor_email":
            args.update(gstin=a["gstin"], amount_at_risk=a["amount_at_risk"])
        else:
            args.update(amount=a["amount_at_risk"])
        assert call(tool, **dict(args, action_id="unproposed"))["status"] == "rejected_not_proposed"
        assert store.count_rows(table) == 0
        assert call(tool, **args)["status"] == "executed"
        server, store = create_server(**options)
        resumed = call("reconcile", dataset_id=dataset)
        assert a["action_id"] in resumed["already_executed_action_ids"]
        assert call(tool, **args)["status"] == "already_executed"
        assert store.count_rows(table) == 1


def test_registered_xlsx_and_flag_pagination(tmp_path):
    folder = tmp_path / "inputs"
    books, portal = inputs(folder, ["xlsx", "empty_2b", "added_flags"])
    server, _ = create_server(inputs_dir=folder, outputs_dir=tmp_path / "out", db_path=tmp_path / "test.db")

    def call(name, **args):
        return server._tool_manager.get_tool(name).fn(**args)

    dataset = call("load_month", register_file=books.name, gstr2b_file=portal.name)["dataset_id"]
    pages = [call("list_items", dataset_id=dataset, category="NON_MATCHED", page=n) for n in (1, 2)]
    assert [len(page["items"]) for page in pages] == [25, 2]
    assert [item["id"] for page in pages for item in page["items"]] == [f"PR-{i}" for i in range(2, 29)]


@pytest.mark.parametrize("value", [",", "Rs", "1\u20b92", "-0.001"])
def test_nonnumeric_or_negative_tax_never_counts_as_zero(tmp_path, value):
    import csv

    books, portal = inputs(tmp_path, ["rows_1"])
    with books.open(encoding="utf-8", newline="") as f:
        rows = list(csv.reader(f))
    rows[1][5] = value
    with books.open("w", encoding="utf-8", newline="") as f:
        csv.writer(f).writerows(rows)
    assert run(books, portal).items[0].category == "INVALID_ROW"
    assert compare((books, portal)) is None


def test_mutual_best_and_aggregate_precision(tmp_path):
    import csv

    books, portal = inputs(tmp_path, ["rows_1"])
    with books.open(newline="") as f:
        header, original = csv.reader(f)

    def save(path, rows):
        with path.open("w", newline="") as f:
            csv.writer(f).writerows([header, *rows])

    far, close, candidate = (original.copy() for _ in range(3))
    far[2], close[2], candidate[2] = "XBC", "ABC", "ABD"
    save(books, [far, close])
    save(portal, [candidate])
    assert compare((books, portal)) is None
    report = run(books, portal)
    assert [it.category for it in report.items] == ["MISSING_IN_2B", "PROBABLE_MATCH"]
    far[5:7] = ["99999999999999999999999999.99", "0.02"]
    close[5] = "0.01"
    save(books, [far, close])
    save(portal, [])
    assert compare((books, portal)) is None
    report = run(books, portal)
    from itc_guard.store import compute_proposed_actions

    total = "100000000000000000000000000.02"
    assert str(report.totals.at_risk.amount) == total
    assert compute_proposed_actions("fixture", report)[0]["amount_at_risk"] == total


def test_workbook_formula_identity_and_native_small_number(tmp_path):
    from openpyxl import load_workbook

    paths = inputs(tmp_path, ["xlsx"])
    for i, path in enumerate(paths):
        book = load_workbook(path)
        book.active["C2"] = "=1+2" if i == 0 else "12"
        book.active["I3"] = 0.00001
        book.save(path)
        book.close()
    assert compare(paths) is None
    report = run(*paths)
    assert report.items[0].category == "INVALID_ROW" and "formula" in report.items[0].reason
    assert report.items[1].category == "MATCHED"
