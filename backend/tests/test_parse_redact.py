import pytest

from test_ingest import drain, upload

from app import db, parse, redact
from evals import synthetic
from evals.check_redaction import check, survives


def blocks(*lines, section="header"):
    return [{"id": f"b{i}", "page": 1, "section": section, "text": t} for i, t in enumerate(lines, 1)]


def hidden(*lines, section="header", **options):
    result = redact.redact(blocks(*lines, section=section), **options)
    return "\n".join(b["text"] for b in result.blocks), result


@pytest.fixture(scope="module")
def files():
    return synthetic.build(synthetic.PEOPLE + synthetic.HOLDOUT)


@pytest.mark.parametrize("person", synthetic.PEOPLE + synthetic.HOLDOUT, ids=lambda p: p["id"])
def test_no_known_identity_survives(files, person):
    data, truth = files
    name = next(n for n in data if n.startswith(person["id"]))
    result = check((name, data[name], truth[name]))
    assert result["leaked"] == [] and result["leaks"] == 0
    assert result["lost"] == [], "useful facts were hidden"
    assert result["ocr"] == (person["layout"] == "scan")


@pytest.mark.parametrize("text", [
    "Reach me: asha . verma @ gmail . com", "asha(at)gmail(dot)com", "+91 98765-43210", "(415) 555-0132",
    "https://github.com/asha", "DOB: 1/2/1990", "Marital Status: Married", "Mr. Rao",
])
def test_private_patterns_are_hidden_anywhere(text):
    out, _ = hidden(text, section="experience")
    assert "[" in out and not any(w in out for w in ("asha", "98765", "0132", "1990", "Married", "Mr."))


@pytest.mark.parametrize("text", [
    "Jan 2019 - Mar 2021", "2015 - 2018", "2020.03 - 2023.06", "Built ASP.NET and Node.js apps", "Cut cost by 1,000,000 USD",
    "MS Excel, HIS integration", "Engineer @ Google. Led 5 people", "Cisco Router setup",
])
def test_work_facts_stay(text):
    assert hidden(text, section="experience")[0] == text


def test_school_and_year_switches():
    line = "B.Tech, Anna University, 2018"
    assert hidden(line, section="education")[0] == "B.Tech, [INSTITUTION_1], [YEAR]"
    kept = hidden(line, section="education", mask_institutions=False, mask_graduation_year=False)
    assert kept[0] == line


def test_unknown_header_line_is_hidden_when_no_name_is_found():
    out, _ = hidden("Xq7 Zzyx-Unusual", "Python Developer")
    assert out == "[HEADER]\nPython Developer"


def test_leak_check_sees_values_split_over_lines():
    identity = {"PHONE": ["+91 98765 43210"], "NAME": ["Asha Verma"]}
    assert redact.count_leaks(blocks("call 98765", "43210", "+91 98765", "43210"), identity) == 1
    assert redact.count_leaks(blocks("a s h a . v e r m a"), identity) == 1
    assert redact.count_leaks(blocks("[NAME] built APIs"), identity) == 0


def test_damaged_and_empty_files_give_a_clear_error(files):
    good = next(d for n, d in files[0].items() if n.endswith(".pdf"))
    with pytest.raises(parse.ParseError):
        parse.parse("pdf", good[:300])
    with pytest.raises(parse.ParseError):
        parse.parse("docx", b"PK\x03\x04 not a zip")


def test_blocks_have_ids_pages_and_sections(files):
    name = next(n for n in files[0] if n.startswith("s01"))
    parsed = parse.parse("pdf", files[0][name])
    assert [b.id for b in parsed.blocks] == [f"b{i}" for i in range(1, len(parsed.blocks) + 1)]
    assert {b.page for b in parsed.blocks} == {1}
    assert {"header", "summary", "experience", "education", "skills"} <= {b.section for b in parsed.blocks}


def test_the_measurement_sees_spaced_letters():
    assert survives("Anita", "A N I T A   P A T E L") and not survives("She", "shell")


def test_pipeline_stores_safe_text_and_encrypted_identity(client, jd, files):
    chosen = {n: d for n, d in files[0].items() if n[:3] in ("s01", "s03", "s04")}
    batch = upload(client, jd, {**chosen, "broken.pdf": next(iter(chosen.values()))[:300]})["batch_id"]
    drain()
    progress = client.get(f"/api/batches/{batch}").json()
    assert [i["status"] for i in progress["items"]] == ["completed"] * 3 + ["failed"]
    assert progress["items"][3]["error"] == "This PDF is damaged or password-protected"
    with db.pool.connection() as conn:
        dump = str(conn.execute("SELECT * FROM redacted_documents, parsed_documents").fetchall())
    assert len(dump) > 1000
    for name in chosen:
        assert not [v for v in files[1][name]["pii"] if survives(v, dump)]


def test_a_leak_stops_the_file(client, jd, files, monkeypatch):
    monkeypatch.setattr(redact, "count_leaks", lambda *_: 1)
    name, data = next(iter(files[0].items()))
    batch = upload(client, jd, {name: data})["batch_id"]
    drain()
    item = client.get(f"/api/batches/{batch}").json()["items"][0]
    assert item["status"] == "failed" and item["error"].startswith("Stopped for privacy")
