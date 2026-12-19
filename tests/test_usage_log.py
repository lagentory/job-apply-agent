def test_read_calls_parses_only_new_lines_and_waits_for_unfinished_ones(tmp_path):
    import json

    from jobagent.llm.usage import read_calls

    log = tmp_path / "calls.jsonl"
    assert read_calls(log) == []
    log.write_text(json.dumps({"n": 1}) + "\n" + "not json\n", encoding="utf-8")
    assert read_calls(log) == [{"n": 1}]
    with log.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"n": 2}) + "\n" + '{"n": 3')  # the last line is still being written
    assert [r["n"] for r in read_calls(log)] == [1, 2]
    with log.open("a", encoding="utf-8") as f:
        f.write("}\n")
    got = read_calls(log)
    assert [r["n"] for r in got] == [1, 2, 3]
    got[0]["n"] = 99  # callers get copies
    assert read_calls(log)[0]["n"] == 1
    log.write_text(json.dumps({"n": 7}) + "\n", encoding="utf-8")  # replaced by a shorter file
    assert read_calls(log) == [{"n": 7}]
