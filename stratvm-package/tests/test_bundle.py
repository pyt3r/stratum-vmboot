import io
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest
import stratvm
from helpers import fail, ok
from stratvm.assets import bootstrap_sh, guest_assets
from stratvm.errors import StratvmError
from stratvm.guest.komodo import NetnsTransport, netns_prefix
from stratvm.guest.launch import launch, self_command
from stratvm.host import bundle as bundle_module
from stratvm.host.bundle import (
    build_bundle,
    forget_install,
    host_bundle,
    install_script,
    installed,
    record_install,
)
from stratvm.run import Result, Runner


def members(bundle):
    with tarfile.open(fileobj=io.BytesIO(bundle.data)) as archive:
        return {item.name: (item, archive.extractfile(item).read()) for item in archive}


def unpack(bundle, dest):
    with tarfile.open(fileobj=io.BytesIO(bundle.data)) as archive:
        archive.extractall(dest, filter="data")
    return dest


class Netns:
    def __init__(self, pid="321", reply="200\nhello"):
        self.pid, self.reply, self.calls = pid, reply, []

    def run(self, args, *, input=None, **_kwargs):
        self.calls.append((list(args), input))
        if args[:2] == ["docker", "inspect"]:
            return Result(0, self.pid + "\n", "")
        return Result(0, self.reply, "")


def test_bundle_holds_the_package_metadata_and_scripts():
    bundle = build_bundle(version="0.1.20261230000000")

    found = members(bundle)

    assert "lib/stratvm/cli.py" in found
    assert "lib/stratvm/assets/guest/docker-admin/compose.yaml" in found
    metadata = found["lib/stratvm-0.1.20261230000000.dist-info/METADATA"][1].decode()
    assert "Name: stratvm\nVersion: 0.1.20261230000000\n" in metadata
    assert found["launcher"][0].mode == 0o755
    assert found["client"][0].mode == 0o755
    assert {"entry.py", "stratvm-guest.socket", "stratvm-guest@.service"} <= set(found)
    assert not any("__pycache__" in name or name.endswith(".pyc") for name in found)
    assert all(item.mtime == 0 and item.uid == 0 for item, _data in found.values())


def test_bundle_is_deterministic_and_follows_the_source(tmp_path):
    package = tmp_path / "stratvm"
    shutil.copytree(os.path.dirname(stratvm.__file__), package)
    first = build_bundle(package, "1.0")
    (package / "__pycache__").mkdir(exist_ok=True)
    (package / "__pycache__" / "x.pyc").write_bytes(b"x")
    (package / ".DS_Store").write_bytes(b"x")
    os.utime(package / "cli.py", (1, 1))
    (package / "cli.py").chmod(0o600)

    assert build_bundle(package, "1.0") == first

    assert build_bundle(package, "1.1").digest != first.digest
    (package / "cli.py").write_text((package / "cli.py").read_text() + "\n")
    assert build_bundle(package, "1.0").digest != first.digest


def test_unpacked_bundle_runs_in_isolated_mode(tmp_path):
    root = unpack(build_bundle(version="9.8.7"), tmp_path / "copy")
    code = (
        f"import sys; sys.path.insert(0, {str(root / 'lib')!r}); "
        "import stratvm; print(stratvm.__version__, stratvm.__file__)"
    )

    out = subprocess.run(
        [sys.executable, "-I", "-c", code], capture_output=True, text=True, check=True
    ).stdout

    assert out.startswith("9.8.7 ") and str(root.resolve()) in out


def test_unpacked_entry_explains_a_missing_bootstrap_env(tmp_path):
    root = unpack(build_bundle(version="9.8.7"), tmp_path / "copy")

    entry = subprocess.run(
        [sys.executable, "-I", str(root / "entry.py")], capture_output=True, text=True
    )

    assert entry.returncode == 1 and "bootstrap.env" in entry.stderr


def test_launcher_clears_the_environment():
    text = members(host_bundle())["launcher"][1].decode()

    assert "exec env -i" in text
    assert "/usr/bin/python3 -I" in text


def test_launch_prepares_the_guest(tmp_path, monkeypatch):
    work, overlay = tmp_path / "work", tmp_path / "overlay"
    work.mkdir()
    overlay.mkdir()
    (overlay / "images").write_text("extra:1\n")
    env = tmp_path / "bootstrap.env"
    env.write_text(f"STRATVM_WORK={work}\nSTRATVM_OVERLAY={overlay}\nGHCR_USER=example\n")
    monkeypatch.setattr(os, "environ", {})
    monkeypatch.chdir(tmp_path)
    seen = []

    def main(argv):
        seen.append((argv, os.getcwd(), os.environ["GHCR_USER"]))
        return 7

    assert launch(["guest", "pull-images"], env, main=main) == 7

    assert seen == [(["guest", "pull-images"], str(work.resolve()), "example")]
    assert (work / "images").read_text() == "extra:1\n"


def test_launch_fails_when_the_overlay_cannot_be_copied(tmp_path):
    work, overlay = tmp_path / "work", tmp_path / "overlay"
    work.mkdir()
    overlay.mkdir()
    (overlay / "images").write_text("extra:1\n")
    env = tmp_path / "bootstrap.env"
    env.write_text(f"STRATVM_WORK={work}\nSTRATVM_OVERLAY={overlay}\n")

    class Broken:
        def run(self, _args):
            return Result(1, "", "no space")

    assert launch([], env, runner=Broken(), main=lambda _argv: 0) == 1


def test_launch_fails_when_bootstrap_env_is_missing(tmp_path):
    assert launch([], tmp_path / "missing", main=lambda _argv: 0) == 1


def test_install_script_enables_the_socket_only_when_asked():
    on = install_script("/tmp/b.tar", "abc", "/opt/lab-generated", socket=True)
    off = install_script("/tmp/b.tar", "abc", "/opt/lab-generated", socket=False)

    assert 'mv -T "$root/.current.new" "$root/current"' in on
    assert "systemctl enable --now stratvm-guest.socket" in on
    assert "enable --now" not in off
    for script in (on, off):
        subprocess.run(["sh", "-n"], input=script, text=True, check=True)


def test_install_record_round_trips_and_clears(tmp_path):
    assert installed(tmp_path) == {"version": "", "digest": ""}

    record_install(tmp_path, host_bundle())

    assert installed(tmp_path) == host_bundle().identity()
    (tmp_path / bundle_module.RECORD).write_text("[]")
    assert installed(tmp_path)["digest"] == ""
    forget_install(tmp_path)
    assert not (tmp_path / bundle_module.RECORD).exists()


def test_bootstrap_and_compose_match_the_native_runtime():
    bootstrap = bootstrap_sh().read_text()
    compose = (guest_assets() / "docker-admin" / "compose.yaml").read_text()

    assert "missing+=(python3)" in bootstrap and "missing+=(openssh-client)" in bootstrap
    assert "Python 3.12 or newer" in bootstrap
    assert "docker pull" not in bootstrap and "/usr/local/bin/stratvm" not in bootstrap
    assert f"{bundle_module.CLIENT}:/usr/local/bin/stratvm:ro" in compose
    assert "/run/stratvm:/run/stratvm" in compose
    assert "/opt:/opt" not in compose and "${STRATVM_WORK}:" not in compose


def test_transport_runs_http_inside_the_container_network():
    runner = Netns()

    assert NetnsTransport(runner, "cid").request("POST", "http://x/", "{}", {}) == "hello"

    assert runner.calls[0][0] == ["docker", "inspect", "--format", "{{.State.Pid}}", "cid"]
    args, sent = runner.calls[1]
    assert args == ["nsenter", "--net=/proc/321/ns/net", *self_command("internal", "http")]
    assert '"url": "http://x/"' in sent


def test_transport_reads_response_headers():
    runner = Netns(reply='404\n{"ETag": "1"}\nbody')

    found = NetnsTransport(runner, "cid").exchange(
        "GET", "http://x/", "", {}, response_headers=True
    )

    assert found == (404, {"etag": "1"}, "body")


def test_stopped_container_has_no_network():
    runner = Netns(pid="0")

    with pytest.raises(StratvmError):
        netns_prefix(runner, "cid")

    assert NetnsTransport(runner, "cid").exchange("GET", "http://x/", "", {}) == (0, {}, "")


def test_transport_refuses_an_empty_container_id():
    with pytest.raises(StratvmError, match="container id is empty"):
        NetnsTransport(Netns(), "").request("GET", "http://x/", "", {})


def test_self_command_starts_the_cli():
    assert Runner().run(self_command("--help")).code == 0


def test_update_installs_the_cli_before_provisioning(lab_root, make_lab):
    seen = {}

    def capture_upload(args, _input, _cwd):
        seen["data"] = Path(args[2]).read_bytes()
        return ok()

    def capture_script(_args, input, _cwd):
        seen["script"] = input
        return ok()

    lab = make_lab({"registry": "running"})
    lab.runner.on("vagrant upload", capture_upload)
    lab.runner.on("sudo sh -s", capture_script)

    assert lab.update("registry") == 0

    assert seen["data"] == host_bundle().data
    assert "/opt/lab-generated/bootstrap.env" in seen["script"]
    assert "systemctl enable --now stratvm-guest.socket" in seen["script"]
    assert lab.runner.index("sudo sh -s") < lab.runner.index("vagrant provision")
    assert installed(lab_root / "vm" / "machines" / "registry") == host_bundle().identity()


def test_failed_cli_install_is_not_recorded(lab_root, make_lab):
    lab = make_lab({"registry": "running"})
    lab.runner.on("sudo sh -s", fail("disk full"))

    with pytest.raises(StratvmError, match="disk full"):
        lab.update("registry")

    assert installed(lab_root / "vm" / "machines" / "registry")["digest"] == ""
