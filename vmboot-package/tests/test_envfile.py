from pathlib import Path

from vmboot.envfile import dump, load, merge, normalize_authkey, parse, strip_keys, upsert, write

ROOT = Path(__file__).resolve().parents[2]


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
    write(path, {"A": "1", "B": "2"})
    upsert(path, "A", "3")
    assert load(path) == {"A": "3", "B": "2"}
    assert path.read_text().endswith("\n")


def test_strip_and_merge(tmp_path):
    path = tmp_path / "env"
    write(path, {"A": "1", "B": "2"})
    strip_keys(path, {"B"})
    assert load(path) == {"A": "1"}
    assert merge({"A": "1"}, {"A": "2", "C": "3"}) == {"A": "2", "C": "3"}
    assert dump({}) == ""
