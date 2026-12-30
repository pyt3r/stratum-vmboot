import json

import pytest
from stratvm.errors import StratvmError
from stratvm.hujson import add_tag, strip_hujson

PROVISION = "tag:cli-provisioned"
TOKEN_TAGS = [PROVISION]

POLICY = """{
  "tagOwners": {
    "tag:cli-provisioned": ["autogroup:admin"],
    "tag:lab-admin": ["tag:cli-provisioned"]
    // keep this owner comment
  },
  "grants": [
    {
      "src": ["tag:lab-admin"],
      "dst": ["tag:lab-admin"],
      "ip": ["*"]
    }
  ]
}
"""


def _owners(policy):
    return json.loads(strip_hujson(policy))["tagOwners"]


def test_strip_hujson_keeps_comment_markers_inside_strings():
    text = '{"url": "http://x", "note": "a,}"}'

    assert strip_hujson(text) == text
    assert json.loads(strip_hujson(text)) == {"url": "http://x", "note": "a,}"}


@pytest.mark.parametrize(
    ("source", "parsed"),
    [
        ('{"a": 1,}', {"a": 1}),
        ('{"a": [1,]}', {"a": [1]}),
        ('{"a": 1} // trailing\n', {"a": 1}),
        ('{"a": /* block */ 1}', {"a": 1}),
        ('{"a": 1, /* keep out */ }', {"a": 1}),
        ('{\n  "a": 1, // trailing\n}\n', {"a": 1}),
        ('{"q": "a\\"b"}', {"q": 'a"b'}),
    ],
    ids=[
        "object-trailing-comma",
        "array-trailing-comma",
        "line-comment",
        "block-comment",
        "comment-before-close",
        "newline-trailing-comma",
        "escaped-quote",
    ],
)
def test_strip_hujson_makes_commented_json_parseable(source, parsed):
    assert json.loads(strip_hujson(source)) == parsed


def test_add_tag_keeps_comments_after_the_last_owner():
    updated = add_tag(POLICY, "tag:lab-dev", PROVISION, TOKEN_TAGS, None)

    assert '"tag:lab-dev"' in updated
    assert "// keep this owner comment" in updated
    owners = updated.split('"tagOwners"', 1)[1]
    assert owners.index('"tag:lab-dev"') < owners.index("// keep this owner comment")


def test_add_tag_keeps_a_block_comment():
    policy = """{
  "tagOwners": {
    "tag:cli-provisioned": ["autogroup:admin"]
    /* keep this block */
  }
}
"""

    updated = add_tag(policy, "tag:lab-uat", PROVISION, TOKEN_TAGS, None)

    assert '"tag:lab-uat"' in updated
    assert "/* keep this block */" in updated
    assert _owners(updated)["tag:lab-uat"] == ["autogroup:admin", PROVISION]


def test_add_tag_keeps_a_trailing_comma_on_the_last_owner():
    policy = """{
  "tagOwners": {
    "tag:cli-provisioned": ["autogroup:admin"],
    "tag:lab-admin": ["tag:cli-provisioned"],
  },
  "grants": []
}
"""

    updated = add_tag(policy, "tag:lab-dev", PROVISION, TOKEN_TAGS, None)

    assert _owners(updated)["tag:lab-dev"]
    owners = updated.split('"tagOwners"', 1)[1]
    admin = owners.index('"tag:lab-admin"')
    comma = owners.index(",", admin)
    added = owners.index('"tag:lab-dev"')
    assert comma < added


def test_add_tag_creates_missing_tag_owners():
    policy = '{\n  "grants": []\n}\n'

    updated = add_tag(policy, "tag:lab-uat", PROVISION, TOKEN_TAGS, None)

    parsed = json.loads(strip_hujson(updated))
    assert parsed["grants"] == []
    assert parsed["tagOwners"]["tag:lab-uat"] == [PROVISION]


def test_add_tag_inserts_into_an_empty_tag_owners_object():
    policy = '{\n  "tagOwners": {\n  }\n}\n'

    updated = add_tag(policy, "tag:lab-uat", PROVISION, TOKEN_TAGS, None)

    assert _owners(updated) == {"tag:lab-uat": [PROVISION]}


def test_add_tag_replaces_owners_when_the_tag_already_exists():
    policy = """{
  "tagOwners": {
    "tag:cli-provisioned": ["autogroup:admin"],
    "tag:lab-uat": ["autogroup:admin"]
  }
}
"""

    updated = add_tag(policy, "tag:lab-uat", PROVISION, TOKEN_TAGS, None)

    assert _owners(updated)["tag:lab-uat"] == ["autogroup:admin", PROVISION]


def test_add_tag_leaves_owners_alone_when_they_already_match():
    policy = """{
  "tagOwners": {
    "tag:cli-provisioned": ["autogroup:admin"],
    "tag:lab-uat": ["autogroup:admin", "tag:cli-provisioned"]
  }
}
"""

    updated = add_tag(policy, "tag:lab-uat", PROVISION, TOKEN_TAGS, None)

    assert updated == policy


def test_add_tag_like_copies_owners_and_grants_from_another_tag():
    updated = add_tag(POLICY, "tag:lab-uat", PROVISION, TOKEN_TAGS, "tag:lab-admin")

    parsed = json.loads(strip_hujson(updated))
    assert parsed["tagOwners"]["tag:lab-uat"] == [PROVISION]
    assert parsed["grants"][0]["src"] == ["tag:lab-admin", "tag:lab-uat"]
    assert parsed["grants"][0]["dst"] == ["tag:lab-admin", "tag:lab-uat"]
    assert "// keep this owner comment" in updated


def test_add_tag_like_copies_acl_ports_and_keeps_comments():
    policy = """{
  "tagOwners": {
    "tag:cli-provisioned": ["autogroup:admin"],
    "tag:lab-admin": ["autogroup:admin", "tag:cli-provisioned"]
  },
  "acls": [
    // admin ssh
    {"action": "accept", "src": ["tag:lab-admin"], "dst": ["tag:lab-admin:443"]}
  ],
  "grants": [
    {"src": ["tag:lab-admin"], "dst": ["tag:lab-admin:22"], "ip": ["tcp:22"]}
  ]
}
"""

    updated = add_tag(policy, "tag:lab-uat", PROVISION, TOKEN_TAGS, "tag:lab-admin")

    parsed = json.loads(strip_hujson(updated))
    assert parsed["tagOwners"]["tag:lab-uat"] == ["autogroup:admin", PROVISION]
    assert parsed["acls"][0]["src"] == ["tag:lab-admin", "tag:lab-uat"]
    assert parsed["acls"][0]["dst"] == ["tag:lab-admin:443", "tag:lab-uat:443"]
    assert parsed["grants"][0]["dst"] == ["tag:lab-admin:22", "tag:lab-uat:22"]
    assert "// admin ssh" in updated


def test_add_tag_like_copies_a_grant_that_has_a_comment_before_the_tag():
    policy = """{
  "tagOwners": {
    "tag:cli-provisioned": ["autogroup:admin"],
    "tag:lab-admin": ["tag:cli-provisioned"]
  },
  "grants": [
    {"src": [/* from admin */ "tag:lab-admin"], "dst": ["tag:lab-admin"], "ip": ["*"]}
  ]
}
"""

    updated = add_tag(policy, "tag:lab-uat", PROVISION, TOKEN_TAGS, "tag:lab-admin")

    parsed = json.loads(strip_hujson(updated))
    assert parsed["grants"][0]["src"] == ["tag:lab-admin", "tag:lab-uat"]
    assert "/* from admin */" in updated


def test_add_tag_like_does_not_duplicate_a_tag_already_beside():
    policy = """{
  "tagOwners": {
    "tag:cli-provisioned": ["autogroup:admin"],
    "tag:lab-admin": ["tag:cli-provisioned"],
    "tag:lab-uat": ["tag:cli-provisioned"]
  },
  "grants": [
    {"src": ["tag:lab-admin", "tag:lab-uat"], "dst": ["tag:lab-admin", "tag:lab-uat"], "ip": ["*"]}
  ]
}
"""

    updated = add_tag(policy, "tag:lab-uat", PROVISION, TOKEN_TAGS, "tag:lab-admin")

    parsed = json.loads(strip_hujson(updated))
    assert parsed["grants"][0]["src"] == ["tag:lab-admin", "tag:lab-uat"]
    assert parsed["grants"][0]["dst"] == ["tag:lab-admin", "tag:lab-uat"]


@pytest.mark.parametrize(
    ("policy", "like", "token_tags", "match"),
    [
        ("[]", None, TOKEN_TAGS, "policy file is not a JSON object"),
        ("{", None, TOKEN_TAGS, "policy file is not valid HuJSON"),
        ('{"tagOwners": []}', None, TOKEN_TAGS, "tagOwners is not an object"),
        ('{"tagOwners": null}', None, TOKEN_TAGS, "tagOwners is not an object"),
        (
            '{"tagOwners": {"tag:cli-provisioned": ["autogroup:admin"]}}',
            "tag:lab-admin",
            TOKEN_TAGS,
            "--like tag:lab-admin is not in tagOwners",
        ),
        (
            '{"tagOwners": {"tag:cli-provisioned": ["autogroup:admin"]}}',
            None,
            ["tag:other"],
            "token is not tagged tag:cli-provisioned",
        ),
    ],
    ids=[
        "not-object",
        "invalid-hujson",
        "tag-owners-list",
        "tag-owners-null",
        "like-missing",
        "token-untagged",
    ],
)
def test_add_tag_rejects_an_unusable_policy(policy, like, token_tags, match):
    with pytest.raises(StratvmError, match=match):
        add_tag(policy, "tag:lab-uat", PROVISION, token_tags, like)
