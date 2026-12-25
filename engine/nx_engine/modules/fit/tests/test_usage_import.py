"""Import token use and rank it, through the routes. The files are made up (see /fixtures/usage)."""

from __future__ import annotations

import hashlib
import json
import threading
import time
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from nx_engine.contracts.fit import Fit
from nx_engine.contracts.security import AuditFilter, EncryptionMissingError, Security
from nx_engine.core import db, host, registry
from nx_engine.fakes.projects import CLAIMS_PROJECT_ID
from nx_engine.fakes.security import FakeSecurity, FakeWorkspaceFiles
from nx_engine.modules.fit.models import Base, UsageImportRow, UsageMappingRow
from nx_engine.modules.fit.service import FitService
from nx_engine.modules.fit.usage import interpret, reading

URL = "/api/v1/fit/usage"
SAMPLES = Path(__file__).parents[5] / "fixtures" / "usage"
DAYS = SAMPLES / "sample-days.csv"
GERMAN = SAMPLES / "sample-german.csv"
REQUESTS = SAMPLES / "sample-requests.jsonl"
GERMAN_COLUMNS = {
    "day": "Datum",
    "task": "Aufgabe",
    "model": "Modell",
    "requests": "Anfragen",
    "input_tokens": "Eingabe Tokens",
    "output_tokens": "Ausgabe Tokens",
    "spend": "Kosten",
    "currency": "Währung",
}


class Usage:
    """Does what the screen does."""

    def __init__(self, client: TestClient) -> None:
        self.client = client

    def open(self, path: Path) -> dict[str, Any]:
        answer = self.client.post(f"{URL}/files", json={"path": str(path)})
        assert answer.status_code == 201, answer.text
        return dict(answer.json())

    def write(self, path: Path, text: str) -> dict[str, Any]:
        path.write_text(text, encoding="utf-8", newline="")
        return self.open(path)

    def preview(self, file: dict[str, Any], **changes: Any) -> dict[str, Any]:
        body = {"project_id": CLAIMS_PROJECT_ID, "mapping": {**file["mapping"], **changes}}
        answer = self.client.post(f"{URL}/files/{file['id']}/preview", json=body)
        assert answer.status_code == 200, answer.text
        return dict(answer.json())

    def start(self, file: dict[str, Any], *, replace: bool = False, **changes: Any) -> Any:
        body = {
            "file_id": file["id"],
            "project_id": CLAIMS_PROJECT_ID,
            "mapping": {**file["mapping"], **changes},
            "replace": replace,
        }
        return self.client.post(f"{URL}/imports", json=body)

    def run(self, file: dict[str, Any], **changes: Any) -> dict[str, Any]:
        answer = self.start(file, **changes)
        assert answer.status_code == 202, answer.text
        return self.wait(answer.json()["id"])

    def wait(self, import_id: str) -> dict[str, Any]:
        until = time.monotonic() + 60
        while time.monotonic() < until:
            found = self.client.get(f"{URL}/imports/{import_id}").json()
            if found["state"] != "running":
                return dict(found)
            time.sleep(0.01)
        raise AssertionError("the import did not end")

    def ranking(self, **params: Any) -> dict[str, Any]:
        params = {"project_id": CLAIMS_PROJECT_ID, **params}
        answer = self.client.get(f"{URL}/ranking", params=params)
        assert answer.status_code == 200, answer.text
        return dict(answer.json())

    def rows(self, **params: Any) -> dict[str, Any]:
        params = {"project_id": CLAIMS_PROJECT_ID, **params}
        return dict(self.client.get(f"{URL}/rows", params=params).json())


@pytest.fixture
def usage(client: TestClient) -> Usage:
    return Usage(client)


def names(ranking: dict[str, Any]) -> list[str | None]:
    return [item["name"] for item in ranking["items"]]


def needed(preview: dict[str, Any]) -> list[str]:
    return [question["code"] for question in preview["questions"] if question["needed"]]


# --- the acceptance criteria


def test_the_totals_match_the_file(usage: Usage) -> None:
    file = usage.open(DAYS)
    assert file["mapping"]["currency"] == "USD"  # from the name of the column
    assert needed(usage.preview(file)) == []
    done = usage.run(file)
    report = done["report"]
    assert done["state"] == "done"
    assert (report["lines"], report["counted"], report["skipped"]) == (12, 12, [])
    assert report["requests"] == "1830"
    assert report["input_tokens"] == "9150000"
    assert report["output_tokens"] == "1098000"
    assert report["spend"] == {"USD": "61.5"}
    total = usage.ranking()["total"]
    assert (total["requests"], total["input_tokens"], total["output_tokens"]) == (
        "1830",
        "9150000",
        "1098000",
    )
    assert total["spend"][0]["amount"] == {"amount_micros": "61500000", "currency": "USD"}
    assert total["spend"][0]["from_file"] == total["spend"][0]["amount"]


def test_the_report_counts_skipped_lines_with_their_reasons(usage: Usage, tmp_path: Path) -> None:
    file = usage.write(
        tmp_path / "mixed.csv",
        "date,task,input tokens,output tokens,cost usd\n"
        "2026-11-01,a,100,10,0.5\n"
        "2026-11-32,a,100,10,0.5\n"
        "2026-11-02,a,many,10,0.5\n"
        "\n"
        "2026-11-03,a,-5,10,0.5\n"
        "2026-11-04,a,,,\n"
        "2026-11-05,a,1,1,1,extra\n"
        "2026-11-06,a,100,10,0.5\n"
        ",Total,200,20,1.0\n"
        "2126-11-06,a,100,10,0.5\n",
    )
    preview = usage.preview(file)
    assert sum(each["count"] for each in preview["skipped"]) == 7
    report = usage.run(file)["report"]
    assert (report["lines"], report["counted"]) == (9, 2)
    assert (report["input_tokens"], report["output_tokens"]) == ("200", "20")
    skipped = {each["code"]: each for each in report["skipped"]}
    assert set(skipped) == {
        "date_not_understood",
        "number_not_understood",
        "count_negative",
        "nothing_to_count",
        "too_many_values",
        "no_date",
        "date_out_of_range",
    }
    assert skipped["date_not_understood"]["lines"] == [3]
    assert skipped["date_not_understood"]["examples"] == ["2026-11-32"]
    assert skipped["number_not_understood"]["examples"] == ["many"]
    assert skipped["count_negative"]["lines"] == [6]  # as a text editor counts
    assert all(each["text"] and each["count"] == 1 for each in skipped.values())


def test_the_ranking_can_be_sorted_and_opens_the_rows(usage: Usage, tmp_path: Path) -> None:
    usage.run(
        usage.write(
            tmp_path / "tasks.csv",
            "date,task,agent,model,requests,input_tokens,output_tokens,cost_usd\n"
            "2026-11-01,dear,a1,m1,1,1000,1000,9\n"
            "2026-11-01,large,a1,m2,2,90000,30000,5\n"
            "2026-11-02,large,a2,m2,2,10000,20000,1\n"
            "2026-11-01,wide,a2,m2,5,50000,100,2\n",
        )
    )
    assert names(usage.ranking()) == ["dear", "large", "wide"]
    assert names(usage.ranking(ascending=True)) == ["wide", "large", "dear"]
    assert names(usage.ranking(sort="volume")) == ["large", "wide", "dear"]
    by_ratio = usage.ranking(sort="ratio")
    assert [(i["name"], i["ratio"]) for i in by_ratio["items"]] == [
        ("wide", "500.0"),
        ("large", "2.0"),
        ("dear", "1.0"),
    ]
    assert names(usage.ranking(sort="requests")) == ["wide", "large", "dear"]
    assert names(usage.ranking(group_by="agent")) == ["a1", "a2"]
    assert names(usage.ranking(group_by="model")) == ["m1", "m2"]
    assert names(usage.ranking(first_day="2026-11-02")) == ["large"]

    rows = usage.rows(task="large")["items"]
    assert [(r["day"], r["first_line"], r["input_tokens"]) for r in rows] == [
        ("2026-11-02", 4, "10000"),
        ("2026-11-01", 3, "90000"),
    ]
    assert rows[0]["file_name"] == "tasks.csv"
    assert rows[0]["spend"] == {"amount_micros": "1000000", "currency": "USD"}
    first = usage.rows(limit=3)
    second = usage.rows(limit=3, cursor=first["next_cursor"])
    seen = [row["id"] for row in first["items"] + second["items"]]
    assert (len(seen), len(set(seen)), second["next_cursor"]) == (4, 4, None)


def test_the_same_file_twice_does_not_double_the_numbers(usage: Usage, tmp_path: Path) -> None:
    first = usage.run(usage.open(DAYS))
    before = usage.ranking()

    copy = tmp_path / "Another name.csv"
    copy.write_bytes(DAYS.read_bytes())
    file = usage.open(copy)
    assert usage.preview(file)["already_imported"]["id"] == first["id"]
    refused = usage.start(file)
    assert refused.status_code == 409
    assert refused.json()["code"] == "fit.usage_already_imported"
    assert "sample-days.csv" in refused.json()["detail"]
    assert usage.ranking() == before

    # With other answers it takes the place of the first import.
    columns = {**file["mapping"]["columns"], "task": "agent"}
    again = usage.run(file, replace=True, columns=columns)
    assert again["state"] == "done"
    after = usage.ranking()
    assert after["total"] == before["total"]
    assert names(after) == ["claims-agent", "letters-agent"]
    old = usage.client.get(f"{URL}/imports/{first['id']}").json()
    assert (old["state"], old["other_import"]) == ("replaced", again["id"])


def test_a_large_file_that_is_known_is_noticed_at_the_end(
    usage: Usage, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("nx_engine.modules.fit.usage.service._CHECK_AT_ONCE", 10)
    first = usage.run(usage.open(DAYS))
    before = usage.ranking()
    second = usage.run(usage.open(DAYS))
    assert (second["state"], second["other_import"]) == ("already_imported", first["id"])
    assert usage.ranking() == before


# --- the corner cases


def test_a_file_is_read_as_a_stream(tmp_path: Path) -> None:
    """5 GB must not need 5 GB of memory. The run with a real file of 5 GB is in E06.1.md."""
    line = json.dumps({"day": "2026-11-01", "input": 1, "prompt": "Made-up text. " * 100}) + "\n"
    path = tmp_path / "large.jsonl"
    path.write_text(line * 15_000, encoding="utf-8")
    size = path.stat().st_size
    layout = reading.find_layout(lambda: path.open("rb"), path.name)
    with reading.UsageReader(
        path.open("rb"), layout, only_columns=frozenset({"day", "input"})
    ) as reader:
        found = reader.lines()
        first = next(found)
        assert first.values == {"day": "2026-11-01", "input": 1}
        assert reader.bytes_read < size / 10
        assert sum(1 for _ in found) == 14_999
        assert reader.digest() == hashlib.sha256(path.read_bytes()).hexdigest()
        assert reader.bytes_read == size


def test_groups_are_saved_in_parts(
    usage: Usage, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("nx_engine.modules.fit.usage.grouping._GROUPS_IN_MEMORY", 7)
    lines = "".join(f"2026-11-{1 + n % 28:02d},t{n % 9},{n},1,0.01\n" for n in range(500))
    file = usage.write(
        tmp_path / "many.csv", "date,task,input_tokens,output_tokens,cost_usd\n" + lines
    )
    assert usage.run(file)["report"]["input_tokens"] == str(sum(range(500)))
    ranking = usage.ranking()
    assert ranking["total"]["input_tokens"] == str(sum(range(500)))
    assert ranking["total"]["spend"][0]["amount"]["amount_micros"] == "5000000"
    assert len(ranking["items"]) == 9


def test_an_import_can_be_stopped(
    usage: Usage, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started, go_on = threading.Event(), threading.Event()
    read = interpret.Interpreter.read

    def slow(self: interpret.Interpreter, line: reading.SourceLine) -> Any:
        if threading.current_thread().name == "fit-usage-import":
            started.set()
            go_on.wait(10)
        return read(self, line)

    monkeypatch.setattr(interpret.Interpreter, "read", slow)
    lines = "2026-11-01,a,1,1,1\n" * 5_000
    file = usage.write(
        tmp_path / "long.csv", "date,task,input_tokens,output_tokens,cost_usd\n" + lines
    )
    import_id = usage.start(file).json()["id"]
    assert started.wait(10)
    assert usage.client.post(f"{URL}/imports/{import_id}/cancel").json()["state"] == "running"
    assert usage.ranking()["items"] == []
    go_on.set()
    assert usage.wait(import_id)["state"] == "cancelled"
    assert usage.ranking()["items"] == []


def test_an_import_that_the_app_did_not_finish(usage: Usage, workspace: db.Database) -> None:
    done = usage.run(usage.open(DAYS))
    with db.session() as session:
        row = session.get_one(UsageImportRow, done["id"])
        row.state, row.engine_run = "running", "an engine that was closed"
    assert usage.ranking()["items"] == []
    FitService().usage  # noqa: B018 - the next start of the engine
    after = usage.client.get(f"{URL}/imports/{done['id']}").json()
    assert (after["state"], after["problem"]) == (
        "failed",
        "The app was closed during this import. Nothing was added.",
    )
    assert usage.run(usage.open(DAYS))["state"] == "done"


def test_a_file_without_output_price_or_task(usage: Usage, tmp_path: Path) -> None:
    text = "date,model,input_tokens\n2026-11-01,claude-opus-5-6,1000000\n"
    file = usage.write(tmp_path / "bare.csv", text)
    preview = usage.preview(file)
    assert needed(preview) == []
    assert [q["code"] for q in preview["questions"]] == ["task", "output", "spend"]

    # Without a rule, the values are unknown, and never zero.
    usage.run(file)
    ranking = usage.ranking()
    (item,) = ranking["items"]
    assert (item["name"], item["spend"], item["ratio"]) == (None, [], None)
    assert (item["lines_without_output"], item["lines_without_spend"]) == (1, 1)
    assert [gap["why"] for gap in ranking["gaps"]] == ["no_output"]
    assert usage.rows(task="")["items"][0]["output_tokens"] is None

    # With a rule, they are filled in and labelled.
    file = usage.open(tmp_path / "bare.csv")
    done = usage.run(file, replace=True, task_for_all="Claims", output_percent="25")
    assert any("25%" in text for text in done["report"]["assumptions"])
    (item,) = usage.ranking()["items"]
    assert (item["name"], item["assumed_output_tokens"], item["ratio"]) == (
        "Claims",
        "250000",
        "4.0",
    )
    # 1M × $4 + 0.25M × $20 = $9, and it is an estimate
    (spend,) = item["spend"]
    assert spend["amount"] == spend["estimated"] == {"amount_micros": "9000000", "currency": "USD"}
    assert spend["from_file"]["amount_micros"] == "0"


def test_a_missing_spend_comes_from_the_price_book(usage: Usage, tmp_path: Path) -> None:
    usage.run(
        usage.write(
            tmp_path / "prices.csv",
            "date,task,model,requests,input_tokens,output_tokens\n"
            "2026-12-25,priced,claude-opus-5-6-20261101,1,1000000,100000\n"
            "2026-11-01,older,claude-opus-5-6,1,1000000,100000\n"
            "2026-12-25,no price,our-own-name,1,1000000,100000\n"
            "2026-12-25,no model,,1,1000000,100000\n"
            # Haiku costs more above 100,000 tokens for one prompt
            "2026-12-25,long,claude-haiku-5-5,1,200000,0\n"
            "2026-12-25,long,claude-haiku-5-5,10,200000,0\n",
        )
    )
    ranking = usage.ranking()
    by_name = {item["name"]: item for item in ranking["items"]}
    assert by_name["priced"]["spend"][0]["calculated"]["amount_micros"] == "6000000"
    assert by_name["older"]["spend"][0]["estimated"]["amount_micros"] == "6000000"
    assert by_name["no price"]["spend"] == []
    assert by_name["long"]["spend"][0]["amount"]["amount_micros"] == str(100_000 + 20_000)
    assert names(ranking)[-2:] == ["no model", "no price"]  # unknown comes last
    gaps = {(gap["model"], gap["why"]): gap for gap in ranking["gaps"]}
    assert set(gaps) == {
        ("claude-opus-5-6", "todays_price"),
        ("our-own-name", "no_price"),
        (None, "no_model"),
    }
    assert all(gap["text"] for gap in gaps.values())

    # The user says which price belongs to the unknown name.
    choice = {
        "project_id": CLAIMS_PROJECT_ID,
        "model": "our-own-name",
        "item": "claude-sonnet-5-6",
        "path": "direct:anthropic",
    }
    assert usage.client.put(f"{URL}/prices", json=choice).json() == {"changed": 1}
    by_name = {item["name"]: item for item in usage.ranking()["items"]}
    assert by_name["no price"]["spend"][0]["amount"]["amount_micros"] == "3000000"
    again = usage.client.post(f"{URL}/calculate-again", params={"project_id": CLAIMS_PROJECT_ID})
    assert again.json() == {"changed": 0}
    refused = usage.client.put(f"{URL}/prices", json={**choice, "item": "nothing"})
    assert refused.json()["code"] == "pricing.price_unknown"


def test_dates_and_zones_are_shown_before_the_import(usage: Usage, tmp_path: Path) -> None:
    file = usage.write(
        tmp_path / "dates.csv",
        "time,task,input_tokens,output_tokens,cost_usd\n"
        "03/04/2026 23:30,a,1,1,1\n"
        "2026-04-03T23:30:00-05:00,a,1,1,1\n"
        "1775190600,a,1,1,1\n",
    )
    preview = usage.preview(file)
    assert needed(preview) == ["date_order"]
    assert preview["questions"][0]["examples"] == ["03/04/2026 23:30"]
    refused = usage.start(file)
    assert (refused.status_code, refused.json()["code"]) == (422, "fit.usage_answer_needed")

    preview = usage.preview(file, date_order="day_first", time_zone="Asia/Kolkata")
    assert needed(preview) == []
    shown = [(x["cells"]["day"], x["day"], x["time"], x["zone_assumed"]) for x in preview["lines"]]
    assert shown == [
        ("03/04/2026 23:30", "2026-04-03", "2026-04-03T18:00:00Z", True),
        ("2026-04-03T23:30:00-05:00", "2026-04-04", "2026-04-04T04:30:00Z", False),
        ("1775190600", "2026-04-03", "2026-04-03T04:30:00Z", False),
    ]
    assert usage.client.get(f"{URL}/imports", params={"project_id": CLAIMS_PROJECT_ID}).json() == []


def test_a_decimal_comma_is_found_and_waits_for_a_yes(usage: Usage) -> None:
    file = usage.open(GERMAN)
    file["mapping"] = {"columns": GERMAN_COLUMNS}
    preview = usage.preview(file)
    assert needed(preview) == ["decimal_mark"]
    assert "comma" in preview["questions"][0]["text"]
    assert preview["mapping"]["date_order"] == "day_first"  # 13.11.2026 shows it
    assert usage.start(file).status_code == 422

    answers = {"decimal_mark": "comma", "date_order": "day_first"}
    preview = usage.preview(file, **answers)
    assert preview["lines"][0]["spend"] == "1234.5 EUR"
    assert preview["lines"][0]["input_tokens"] == "1000000"
    assert preview["lines"][0]["task"] == "Beispiel Prüfung"
    report = usage.run(file, **answers)["report"]
    assert report["spend"] == {"EUR": "1276.4"}
    assert (report["input_tokens"], report["output_tokens"]) == ("1234567", "98765")
    assert [(each["code"], each["lines"]) for each in report["skipped"]] == [("no_date", [6])]


def test_prompts_are_never_kept(usage: Usage, workspace: db.Database) -> None:
    file = usage.open(REQUESTS)
    texts = {column["name"]: column for column in file["columns"] if column["is_text"]}
    assert set(texts) == {"messages", "response"}
    assert all(column["examples"] == [] for column in texts.values())
    assert file["mapping"]["columns"]["input_tokens"] == "usage.input_tokens"
    assert file["mapping"]["columns"]["cached_input_tokens"] == "usage.cache_read_input_tokens"
    preview = usage.preview(file, cached_is_extra=True)
    assert "Sample prompt" not in json.dumps(preview) + json.dumps(file)

    as_task = {**file["mapping"]["columns"], "task": "response"}
    refused = usage.start(file, columns=as_task)
    assert refused.json()["code"] == "fit.usage_column_is_text"

    report = usage.run(file, cached_is_extra=True)["report"]
    assert (report["requests"], report["input_tokens"], report["output_tokens"]) == (
        "6",
        "21000",
        "2100",
    )
    assert [(each["code"], each["lines"]) for each in report["skipped"]] == [("not_json", [4])]
    folder = host.workspace().folder
    everything = b"".join(p.read_bytes() for p in folder.rglob("*") if p.is_file())
    assert b"must not keep" not in everything
    # the database itself can be encrypted, or on a server
    with workspace.read_session() as session:
        rows = [
            str(row)
            for table in Base.metadata.sorted_tables
            for row in session.execute(select(table))
        ]
    assert any("sample-requests" in row for row in rows)
    assert not [row for row in rows if "must not keep" in row]
    assert "must not keep" not in json.dumps(
        [e.details for e in registry.get(Security).audit.search(AuditFilter()).entries], default=str
    )


def test_one_task_with_nearly_all_the_spend(usage: Usage, tmp_path: Path) -> None:
    usage.run(
        usage.write(
            tmp_path / "one.csv",
            "date,task,input_tokens,output_tokens,cost_usd\n"
            "2026-11-01,claims,1,1,95\n2026-11-01,rest,1,1,5\n",
        )
    )
    first, second = usage.ranking()["items"]
    assert (first["name"], first["share_percent"]) == ("claims", 95.0)
    assert second["share_percent"] == 5.0


def test_two_currencies_are_kept_apart(usage: Usage, tmp_path: Path) -> None:
    usage.run(
        usage.write(
            tmp_path / "two.csv",
            "date,task,input_tokens,output_tokens,cost,currency\n"
            "2026-11-01,a,1,1,10,USD\n2026-11-01,b,1,1,20,USD\n2026-11-01,a,1,1,500,EUR\n"
            "2026-11-01,a,1,1,500,dollars\n",
        )
    )
    ranking = usage.ranking()
    assert (ranking["currency"], ranking["currencies"]) == ("USD", ["USD", "EUR"])
    assert names(ranking) == ["b", "a"]
    assert [part["amount"] for part in ranking["items"][1]["spend"]] == [
        {"amount_micros": "10000000", "currency": "USD"},
        {"amount_micros": "500000000", "currency": "EUR"},
    ]
    assert names(usage.ranking(currency="EUR")) == ["a", "b"]


def test_two_files_that_share_days_are_pointed_out(usage: Usage, tmp_path: Path) -> None:
    head = "date,task,input_tokens,output_tokens,cost_usd\n"
    november = "2026-11-01,a,1,1,1\n2026-11-02,a,1,1,1\n"
    usage.run(usage.write(tmp_path / "november.csv", head + november))
    both = usage.run(usage.write(tmp_path / "both.csv", head + november + "2026-12-01,a,1,1,1\n"))
    assert both["report"]["shared_days"] == [{"file_name": "november.csv", "days": 2}]

    remove = f"{URL}/imports/{both['id']}/remove"
    assert usage.client.post(remove, json={"reason": "  "}).status_code == 422
    removed = usage.client.post(remove, json={"reason": "Counted twice"})
    assert removed.json()["state"] == "removed"
    assert usage.ranking()["total"]["requests"] == "2"
    assert usage.client.post(remove, json={"reason": "Again"}).status_code == 409
    # The file can be imported again afterwards.
    assert usage.run(usage.open(tmp_path / "both.csv"))["state"] == "done"


def test_saved_columns_fit_the_next_file(usage: Usage, tmp_path: Path) -> None:
    file = usage.open(GERMAN)
    mapping = {"columns": GERMAN_COLUMNS, "decimal_mark": "comma", "date_order": "day_first"}
    body = {
        "file_id": file["id"],
        "project_id": CLAIMS_PROJECT_ID,
        "mapping": mapping,
        "save_as": "Our monthly export",
    }
    usage.wait(usage.client.post(f"{URL}/imports", json=body).json()["id"])
    text = GERMAN.read_text(encoding="cp1252").replace(".11.2026", ".12.2026")
    (tmp_path / "next.csv").write_text(text, encoding="utf-8")
    following = usage.open(tmp_path / "next.csv")
    assert following["mapping_name"] == "Our monthly export"
    assert following["mapping"]["columns"] == GERMAN_COLUMNS
    assert usage.run(following)["report"]["spend"] == {"EUR": "1276.4"}
    (saved,) = usage.client.get(f"{URL}/mappings").json()
    with db.read_session() as session:
        assert session.scalars(select(UsageMappingRow.project_id)).all() == [CLAIMS_PROJECT_ID]
    assert usage.client.delete(f"{URL}/mappings/{saved['id']}").status_code == 204
    assert usage.client.get(f"{URL}/mappings").json() == []


@pytest.mark.parametrize(
    ("content", "code"),
    [
        (b"", "usage_file_empty"),
        (b"date,task,input_tokens\n", "usage_file_empty"),
        (b"PK\x03\x04rest", "usage_is_a_workbook"),
        (b"\x1f\x8bzip", "usage_is_compressed"),
        (b'[{"a": 1}]', "usage_is_one_list"),
        (b'{\n "a": 1\n}\n', "usage_json_not_in_lines"),
        (b"2026-11-01,5,7\n2026-11-02,5,7\n", "usage_no_header"),
        (b"\x00\x01\x02\x03" * 10, "usage_not_text"),
    ],
)
def test_a_file_that_cannot_be_used(
    usage: Usage, tmp_path: Path, content: bytes, code: str
) -> None:
    path = tmp_path / "file.csv"
    path.write_bytes(content)
    answer = usage.client.post(f"{URL}/files", json={"path": str(path)})
    assert answer.json()["code"] == f"fit.{code}"
    assert answer.json()["next_step"]


def test_a_missing_file_and_a_folder(usage: Usage, tmp_path: Path) -> None:
    for path in (tmp_path / "gone.csv", tmp_path):
        answer = usage.client.post(f"{URL}/files", json={"path": str(path)})
        assert answer.json()["code"] == "fit.usage_file_not_readable"
        assert str(tmp_path.parent) not in answer.json()["detail"]


def test_other_encodings_and_tabs(usage: Usage, tmp_path: Path) -> None:
    text = "date\ttask\tinput_tokens\toutput_tokens\r\n2026-11-01\tPrüfung\t5\t6\r\n"
    path = tmp_path / "unicode.txt"
    path.write_bytes(text.encode("utf-16"))
    usage.run(usage.open(path))
    assert names(usage.ranking()) == ["Prüfung"]


def test_a_quotation_mark_that_is_never_closed(
    usage: Usage, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lines = "".join(f"2026-11-01,a,{n},1\n" for n in range(3_000))
    file = usage.write(
        tmp_path / "broken.csv",
        "date,task,input_tokens,output_tokens\n" + lines + '2026-11-01,"a,1,1\n' + lines * 3,
    )
    import csv

    old = csv.field_size_limit(20_000)
    try:
        done = usage.run(file)
    finally:
        csv.field_size_limit(old)
    assert done["state"] == "failed"
    assert "line 3,002" in done["problem"]
    assert usage.ranking()["items"] == []


def test_a_column_that_numbers_the_requests_is_refused(usage: Usage, tmp_path: Path) -> None:
    lines = "".join(f"2026-11-01,request-{n},1,1\n" for n in range(10_050))
    file = usage.write(tmp_path / "ids.csv", "date,task,input_tokens,output_tokens\n" + lines)
    done = usage.run(file)
    assert done["state"] == "failed"
    assert "10,000 different values" in done["problem"]
    assert usage.ranking()["items"] == []


def test_a_browser_sends_the_file_itself(usage: Usage, monkeypatch: pytest.MonkeyPatch) -> None:
    if db.current().file is None:
        # Tests on PostgreSQL run without the key of a team server, so a stand-in keeps the copies.
        kept = FakeWorkspaceFiles()
        monkeypatch.setattr(cast(FitService, registry.get(Fit)).usage, "_kept", lambda: kept)
    copies = host.workspace().folder / "fit-usage-copies"
    answer = usage.client.put(
        f"{URL}/files/content", params={"name": "days.csv"}, content=DAYS.read_bytes()
    )
    assert answer.status_code == 201, answer.text
    [copy] = copies.iterdir()
    assert copy.read_bytes() != DAYS.read_bytes()  # it is encrypted while it waits (DSK-12)
    assert int(answer.json()["size"]) == DAYS.stat().st_size
    assert usage.run(answer.json())["state"] == "done"
    until = time.monotonic() + 5
    while list(copies.iterdir()) and time.monotonic() < until:
        time.sleep(0.01)
    assert list(copies.iterdir()) == []

    again = usage.client.put(
        f"{URL}/files/content", params={"name": "days.csv"}, content=REQUESTS.read_bytes()
    ).json()
    assert usage.client.delete(f"{URL}/files/{again['id']}").status_code == 204
    assert list(copies.iterdir()) == []
    assert (
        usage.client.post(
            f"{URL}/files/{again['id']}/preview",
            json={"project_id": CLAIMS_PROJECT_ID, "mapping": {}},
        ).status_code
        == 404
    )


def test_without_encryption_no_copy_is_kept_and_the_rest_works(
    usage: Usage, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Such as a team server without the file `encryption-key`. No plain copy takes its place."""

    class WithoutEncryption(FakeSecurity):
        files = property(lambda _: refuse())  # type: ignore[assignment]

    def refuse() -> None:
        raise EncryptionMissingError("This workspace was opened without encryption.")

    monkeypatch.setattr(registry.get(Security), "__class__", WithoutEncryption)
    copies = host.workspace().folder / "fit-usage-copies"
    answer = usage.client.put(
        f"{URL}/files/content", params={"name": "days.csv"}, content=DAYS.read_bytes()
    )
    assert (answer.status_code, answer.json()["code"]) == (503, "security.encryption_missing")
    assert list(copies.iterdir()) == []
    assert usage.run(usage.open(DAYS))["state"] == "done"


def test_every_change_is_in_the_activity_log(usage: Usage) -> None:
    done = usage.run(usage.open(DAYS))
    usage.client.post(f"{URL}/imports/{done['id']}/remove", json={"reason": "A test"})
    entries = registry.get(Security).audit.search(AuditFilter()).entries
    actions = [entry.action for entry in entries if entry.action.startswith("fit.")]
    assert sorted(actions) == [
        "fit.usage_import_started",
        "fit.usage_imported",
        "fit.usage_removed",
    ]
