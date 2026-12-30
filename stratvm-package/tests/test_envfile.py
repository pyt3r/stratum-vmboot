from stratvm.envfile import dump, load, normalize_authkey, parse, upsert


def test_parse_last_value_wins_and_skips_comments():
    values = parse("A=1\n# A=nope\nA=2\nB = spaced\n")

    assert values == {"A": "2", "B": "spaced"}


def test_normalize_client_secret_is_not_ephemeral():
    assert normalize_authkey("tskey-client-abc") == "tskey-client-abc?ephemeral=false"
    kept = normalize_authkey("tskey-client-abc?ephemeral=false")
    assert kept == "tskey-client-abc?ephemeral=false"
    assert normalize_authkey("tskey-auth-abc") == "tskey-auth-abc"


def test_upsert_replaces_one_key(tmp_path):
    path = tmp_path / "env"
    path.write_text("A=1\nB=2\n")

    upsert(path, "A", "3")

    assert load(path) == {"A": "3", "B": "2"}
    assert path.read_text().endswith("\n")


def test_dump_empty_values_is_an_empty_string():
    assert dump({}) == ""


def test_load_missing_file_is_empty(tmp_path):
    assert load(tmp_path / "missing") == {}
