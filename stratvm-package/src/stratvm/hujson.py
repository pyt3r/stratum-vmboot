"""Edit a Tailscale HuJSON policy without rewriting comments."""

import json

from stratvm.errors import StratvmError


def add_tag(policy, tag, provision_tag, token_tags, like):
    """Return policy HuJSON with tag owned by the provisioning tag."""
    try:
        parsed = json.loads(strip_hujson(policy))
    except json.JSONDecodeError as error:
        raise StratvmError("policy file is not valid HuJSON") from error
    if not isinstance(parsed, dict):
        raise StratvmError("policy file is not a JSON object")
    owners = _owners(parsed, tag, provision_tag, token_tags, like)
    text = _ensure_owner_entry(policy, tag, owners)
    if like:
        text = _add_beside(text, like, tag)
    return text


def strip_hujson(text):
    return _strip_trailing_commas(_strip_comments(text))


def _owners(parsed, tag, provision_tag, token_tags, like):
    tag_owners = _tag_owners(parsed)
    merged = []
    sources = [tag_owners.get(tag) or []]
    if like:
        if like not in tag_owners:
            raise StratvmError(f"--like {like} is not in tagOwners")
        sources.append(tag_owners[like])
    elif provision_tag in tag_owners:
        sources.append(tag_owners[provision_tag])
    sources.append(token_tags)
    for source in sources:
        for owner in source:
            if owner not in merged:
                merged.append(owner)
    if provision_tag not in merged:
        raise StratvmError(f"token is not tagged {provision_tag}; it has {token_tags}")
    return merged


def _tag_owners(parsed):
    if "tagOwners" not in parsed:
        return {}
    tag_owners = parsed["tagOwners"]
    if not isinstance(tag_owners, dict):
        raise StratvmError("tagOwners is not an object")
    return tag_owners


def _ensure_owner_entry(text, tag, owners):
    parsed = json.loads(strip_hujson(text))
    if "tagOwners" not in parsed:
        value = f"{{\n    {json.dumps(tag)}: {json.dumps(owners)}\n  }}"
        return _insert_property(text, _root_brace(text), "tagOwners", value)
    tag_owners = _tag_owners(parsed)
    brace = _object_brace(text, "tagOwners")
    existing = tag_owners.get(tag)
    rendered = json.dumps(owners)
    if existing is None:
        return _insert_property(text, brace, tag, rendered)
    if list(existing) == owners:
        return text
    return _replace_property_value(text, brace, tag, rendered)


def _add_beside(text, like, tag):
    parsed = json.loads(strip_hujson(text))
    for section in ("grants", "acls"):
        rules = parsed.get(section)
        if not isinstance(rules, list):
            continue
        if [_beside_rule(rule, like, tag) for rule in rules] == rules:
            continue
        start, end = _array_span(text, section)
        text = text[:start] + _insert_beside_text(text[start:end], like, tag) + text[end:]
    return text


def _insert_beside_text(region, like, tag):
    inserts = []
    index = 0
    length = len(region)
    while index < length:
        index = _skip_noise(region, index)
        if index >= length:
            break
        if region[index] != '"':
            index += 1
            continue
        content, end = _parse_string(region, index)
        after = _skip_noise(region, end)
        if after < length and region[after] == ":":
            index = end
            continue
        if _previous_structural(region, index) not in "[,":
            index = end
            continue
        extra = _beside_name(content, like, tag)
        if extra and _next_string(region, after) != extra:
            inserts.append((end, f", {json.dumps(extra)}"))
        index = end
    if not inserts:
        return region
    chunks = []
    prev = 0
    for pos, chunk in inserts:
        chunks.append(region[prev:pos])
        chunks.append(chunk)
        prev = pos
    chunks.append(region[prev:])
    return "".join(chunks)


def _beside_name(content, like, tag):
    if content == like:
        return tag
    if content.startswith(like + ":"):
        return tag + content[len(like) :]
    return None


def _previous_structural(text, index):
    index -= 1
    while index >= 0:
        char = text[index]
        if char in " \t\r\n":
            index -= 1
            continue
        if char == "/" and index > 0 and text[index - 1] == "/":
            index -= 2
            while index >= 0 and text[index] != "\n":
                index -= 1
            continue
        if char == "/" and index > 0 and text[index - 1] == "*":
            index -= 2
            while index > 0 and not (text[index] == "*" and text[index - 1] == "/"):
                index -= 1
            index -= 2
            continue
        return char
    return ""


def _next_string(text, index):
    if index < len(text) and text[index] == ",":
        index = _skip_noise(text, index + 1)
    if index < len(text) and text[index] == '"':
        content, _end = _parse_string(text, index)
        return content
    return None


def _beside_rule(rule, like, tag):
    if not isinstance(rule, dict):
        return rule
    updated = dict(rule)
    for key in ("src", "dst", "users", "ports"):
        if key in updated:
            updated[key] = _beside_value(updated[key], like, tag)
    return updated


def _beside_value(value, like, tag):
    if isinstance(value, str):
        return value
    if not isinstance(value, list):
        return value
    out = list(value)
    for item in value:
        if not isinstance(item, str):
            continue
        extra = None
        if item == like:
            extra = tag
        elif item.startswith(like + ":"):
            extra = tag + item[len(like) :]
        if extra and extra not in out:
            out.append(extra)
    return out


def _insert_property(text, brace, key, json_value):
    close, pairs = _parse_object(text, brace)
    line = f"{json.dumps(key)}: {json_value}"
    indent = _property_indent(text, pairs, brace)
    if not pairs:
        close_indent = _line_indent(text, close)
        return text[: brace + 1] + f"\n{indent}{line}\n{close_indent}" + text[close:]
    last_end = pairs[-1][2]
    after = _skip_noise(text, last_end)
    if after < len(text) and text[after] == ",":
        return text[: after + 1] + f"\n{indent}{line}," + text[after + 1 :]
    return text[:last_end] + "," + f"\n{indent}{line}" + text[last_end:]


def _replace_property_value(text, brace, key, json_value):
    _close, pairs = _parse_object(text, brace)
    for name, start, end in pairs:
        if name == key:
            return text[:start] + json_value + text[end:]
    raise StratvmError(f"did not find {key} while updating tagOwners")


def _array_span(text, key):
    root = _root_brace(text)
    _close, pairs = _parse_object(text, root)
    for name, start, end in pairs:
        if name == key:
            return start, end
    raise StratvmError(f"policy has no {key} array")


def _root_brace(text):
    index = _skip_noise(text, 0)
    if index >= len(text) or text[index] != "{":
        raise StratvmError("policy file does not start with an object")
    return index


def _object_brace(text, key):
    root = _root_brace(text)
    _close, pairs = _parse_object(text, root)
    for name, start, _end in pairs:
        if name == key:
            if text[_skip_noise(text, start)] != "{":
                raise StratvmError(f"{key} is not an object")
            return _skip_noise(text, start)
    raise StratvmError(f"policy has no {key} object")


def _property_indent(text, pairs, brace):
    if pairs:
        line_start = text.rfind("\n", 0, pairs[-1][1])
        if line_start != -1:
            raw = text[line_start + 1 : pairs[-1][1]]
            return raw[: len(raw) - len(raw.lstrip(" \t"))]
    line_start = text.rfind("\n", 0, brace)
    base = ""
    if line_start != -1:
        raw = text[line_start + 1 : brace]
        base = raw[: len(raw) - len(raw.lstrip(" \t"))]
    return base + "  "


def _line_indent(text, index):
    line_start = text.rfind("\n", 0, index)
    if line_start == -1:
        return ""
    raw = text[line_start + 1 : index]
    return raw[: len(raw) - len(raw.lstrip(" \t"))]


def _parse_object(text, brace):
    if text[brace] != "{":
        raise StratvmError("expected an object")
    pairs = []
    index = _skip_noise(text, brace + 1)
    if index < len(text) and text[index] == "}":
        return index, pairs
    while index < len(text):
        if text[index] != '"':
            raise StratvmError("expected an object key in the policy file")
        name, index = _parse_string(text, index)
        index = _skip_noise(text, index)
        if index >= len(text) or text[index] != ":":
            raise StratvmError("expected ':' after a policy key")
        index = _skip_noise(text, index + 1)
        start = index
        index = _skip_value(text, index)
        pairs.append((name, start, index))
        index = _skip_noise(text, index)
        if index < len(text) and text[index] == ",":
            index = _skip_noise(text, index + 1)
            if index < len(text) and text[index] == "}":
                return index, pairs
            continue
        if index < len(text) and text[index] == "}":
            return index, pairs
        raise StratvmError("expected ',' or '}' in the policy file")
    raise StratvmError("policy object is missing a closing brace")


def _skip_value(text, index):
    index = _skip_noise(text, index)
    if index >= len(text):
        raise StratvmError("policy value is missing")
    char = text[index]
    if char == '"':
        _value, end = _parse_string(text, index)
        return end
    if char == "{":
        close, _pairs = _parse_object(text, index)
        return close + 1
    if char == "[":
        return _skip_array(text, index)
    while index < len(text) and text[index] not in ",}]":
        index = _skip_noise(text, index)
        if index < len(text) and text[index] in ",}]":
            break
        index += 1
    return index


def _skip_array(text, brace):
    index = _skip_noise(text, brace + 1)
    if index < len(text) and text[index] == "]":
        return index + 1
    while index < len(text):
        index = _skip_value(text, index)
        index = _skip_noise(text, index)
        if index < len(text) and text[index] == ",":
            index = _skip_noise(text, index + 1)
            if index < len(text) and text[index] == "]":
                return index + 1
            continue
        if index < len(text) and text[index] == "]":
            return index + 1
        raise StratvmError("expected ',' or ']' in the policy file")
    raise StratvmError("policy array is missing a closing bracket")


def _parse_string(text, index):
    if text[index] != '"':
        raise StratvmError("expected a string")
    index += 1
    chars = []
    while index < len(text):
        char = text[index]
        if char == "\\":
            chars.append(text[index : index + 2])
            index += 2
            continue
        if char == '"':
            return "".join(chars), index + 1
        chars.append(char)
        index += 1
    raise StratvmError("policy string is missing a closing quote")


def _skip_noise(text, index):
    length = len(text)
    while index < length:
        char = text[index]
        if char in " \t\r\n":
            index += 1
            continue
        if char == "/" and index + 1 < length and text[index + 1] == "/":
            index += 2
            while index < length and text[index] != "\n":
                index += 1
            continue
        if char == "/" and index + 1 < length and text[index + 1] == "*":
            index += 2
            while index + 1 < length and not (text[index] == "*" and text[index + 1] == "/"):
                index += 1
            index = min(index + 2, length)
            continue
        break
    return index


def _strip_comments(text):
    out = []
    index = 0
    length = len(text)
    in_string = False
    escape = False
    while index < length:
        char = text[index]
        if in_string:
            out.append(char)
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == '"':
                in_string = False
            index += 1
            continue
        if char == '"':
            in_string = True
            out.append(char)
            index += 1
            continue
        if char == "/" and index + 1 < length and text[index + 1] == "/":
            index += 2
            while index < length and text[index] != "\n":
                index += 1
            continue
        if char == "/" and index + 1 < length and text[index + 1] == "*":
            index += 2
            while index + 1 < length and not (text[index] == "*" and text[index + 1] == "/"):
                index += 1
            index = min(index + 2, length)
            continue
        out.append(char)
        index += 1
    return "".join(out)


def _strip_trailing_commas(text):
    out = []
    index = 0
    length = len(text)
    in_string = False
    escape = False
    while index < length:
        char = text[index]
        if in_string:
            out.append(char)
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == '"':
                in_string = False
            index += 1
            continue
        if char == '"':
            in_string = True
            out.append(char)
            index += 1
            continue
        if char == ",":
            look = index + 1
            while look < length and text[look] in " \t\r\n":
                look += 1
            if look < length and text[look] in "}]":
                index += 1
                continue
        out.append(char)
        index += 1
    return "".join(out)
