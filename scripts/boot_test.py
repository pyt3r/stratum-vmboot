#!/usr/bin/env python3
"""Boot a box file twice and check that the two VMs share no identity.

Usage: .venv/bin/python scripts/boot_test.py <base|agent> <version> <box file>
"""

import json
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

from stratvm.host.boxes import file_catalog

NAMES = ("one", "two")
VAGRANTFILE = """
Vagrant.configure("2") do |config|
  config.vm.box = "{name}"
  config.vm.box_url = "{url}"
  config.vm.box_version = "{version}"
  config.vm.synced_folder ".", "/vagrant", disabled: true
  config.vm.provider "libvirt" do |lv|
    lv.cpus = 2
    lv.memory = 1024
  end
  config.vm.provider "qemu" do |qe|
    qe.arch = "x86_64"
    qe.memory = "1024M"
    qe.ssh_auto_correct = true
  end
  config.vm.define "one"
  config.vm.define "two"
end
"""
FACTS = r"""
set -eu
echo "machine $(cat /etc/machine-id)"
for f in /etc/ssh/ssh_host_*_key.pub; do echo "host $(cut -d" " -f2 "$f")"; done
grep -E "^(ssh|ecdsa)-" /home/vagrant/.ssh/authorized_keys | while read -r _ key _; do
  echo "user $key"
done
for f in /opt/*ghcr-token /root/.docker/config.json; do
  if [ -e "$f" ]; then echo "secret $f"; fi
done
for _ in $(seq 1 30); do docker info >/dev/null 2>&1 && break; sleep 1; done
version="$(docker version --format "{{.Server.Version}}" || true)"
echo "docker $version"
version="$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])' || true)"
echo "python $version"
docker images --format "image {{.Repository}}" || true
"""


def parse_facts(text):
    kinds = ("machine", "host", "user", "secret", "image", "docker", "python")
    facts = {kind: set() for kind in kinds}
    for line in text.splitlines():
        kind, _, value = line.strip().partition(" ")
        if kind in facts and value:
            facts[kind].add(value)
    return facts


def problems(role, one, two):
    found = []
    for kind, label in (
        ("machine", "machine ID"),
        ("host", "SSH host key"),
        ("user", "authorized key"),
    ):
        if not one[kind] or not two[kind]:
            found.append(f"A VM has no {label}.")
        if one[kind] & two[kind]:
            found.append(f"The VMs share the same {label}.")
    for facts in (one, two):
        found.extend(f"The box ships {path}." for path in sorted(facts["secret"]))
    if not one["docker"]:
        found.append("The box has no running Docker.")
    python = next(iter(one["python"]), "")
    if not python:
        found.append("The box has no Python.")
    elif tuple(int(part) for part in python.split(".")) < (3, 12):
        found.append(f"The box has Python {python}. stratvm needs 3.12 or newer.")
    images = one["image"]
    if role == "agent":
        if not any(name.endswith("/komodo-periphery") for name in images):
            found.append("The agent box has no Periphery image.")
        for name in sorted(images):
            if name.split("/")[-1] in {"mongo", "komodo-core", "registry"}:
                found.append(f"The agent box ships {name}.")
    return found


def private_files(box):
    with tarfile.open(box) as archive:
        return [name for name in archive.getnames() if "private_key" in name]


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 3 or args[0] not in {"base", "agent"}:
        print(__doc__, file=sys.stderr)
        return 2
    role, version, box = args
    found = [f"The box file contains {name}." for name in private_files(box)]
    name = f"stratvm/{role}"
    with tempfile.TemporaryDirectory(prefix="boot-test-") as tmp:
        catalog = Path(tmp).resolve() / "catalog.json"
        catalog.write_text(json.dumps(file_catalog(name, version, box)))
        text = VAGRANTFILE.format(name=name, url=catalog.as_uri(), version=version)
        (Path(tmp) / "Vagrantfile").write_text(text)
        try:
            for vm in NAMES:
                subprocess.run(["vagrant", "up", vm], cwd=tmp, check=True)
            facts = []
            for vm in NAMES:
                result = subprocess.run(
                    ["vagrant", "ssh", vm, "--no-tty", "-c", "sudo bash -s"],
                    cwd=tmp,
                    input=FACTS,
                    text=True,
                    capture_output=True,
                    check=False,
                )
                if result.returncode != 0:
                    found.append(f"Could not read VM {vm}: {result.stderr.strip()}")
                facts.append(parse_facts(result.stdout))
        finally:
            subprocess.run(["vagrant", "destroy", "-f"], cwd=tmp, check=False)
    found.extend(problems(role, *facts))
    for facts_one in facts:
        print(json.dumps({key: sorted(value) for key, value in facts_one.items()}, indent=2))
    for item in found:
        print(f"FAIL {name}: {item}", file=sys.stderr)
    if not found:
        print(f"{name} {version} passed.")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
