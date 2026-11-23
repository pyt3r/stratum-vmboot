"""KEY=VALUE files. The last assignment of a key wins."""

from pathlib import Path


def parse(text):
    values = {}
    for line in text.splitlines():
        body = line.split("#", 1)[0].strip()
        if "=" not in body:
            continue
        key, value = body.split("=", 1)
        key = key.strip()
        if key:
            values[key] = value.strip()
    return values


def load(path):
    path = Path(path)
    if not path.is_file():
        return {}
    return parse(path.read_text())


def dump(values):
    lines = [f"{key}={value}" for key, value in values.items()]
    if not lines:
        return ""
    return "\n".join(lines) + "\n"


def upsert(path, key, value):
    path = Path(path)
    lines = path.read_text().splitlines() if path.is_file() else []
    kept = []
    for line in lines:
        body = line.split("#", 1)[0].strip()
        existing = body.split("=", 1)[0].strip() if "=" in body else ""
        if existing == key:
            continue
        kept.append(line)
    kept.append(f"{key}={value}")
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "\n".join(kept)
    if kept:
        text += "\n"
    path.write_text(text)


def normalize_authkey(value):
    value = value.strip()
    if value.startswith("tskey-client-") and "?" not in value:
        return f"{value}?ephemeral=false"
    return value
