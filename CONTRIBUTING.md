# Contributing

You need [uv](https://docs.astral.sh/uv/). From the repository root:

```bash
make sync    # .venv for code and tests, .venv-ide with Jupyter
make test
make lint
make fmt
make build
```

`PKG=vmboot-package` limits `test` to that directory. The distribution and the import are both named `vmboot`. The source is in `vmboot-package/src/vmboot/` and imports come from an editable install, so do not set `PYTHONPATH`.

Open a pull request against `master`. CI runs ruff, pytest under coverage, and a build of the guest image.

## Build a box

A box build needs Vagrant and either provider, but no registry VM. The parent box is attached to the `debian-trixie64-13.20260519.1` release.

```bash
scripts/download_parent.sh boxes
scripts/build_boxes.sh 0.0.20261223120000 pyt3r/vmboot:0.0.20261223120000 boxes/debian-trixie64-13.20260519.1-libvirt-amd64.box boxes
.venv/bin/python scripts/boot_test.py agent 0.0.20261223120000 boxes/stratum-agent-0.0.20261223120000.box
```

Vagrant keeps an installed box, so rebuild under a new version, or run `vagrant box remove stratum/base --box-version 0.0.20261223120000` first.

## Releases

Every push to `master` publishes a development image and runs the Release workflow. Set MAJOR.MINOR in `vmboot-package/pyproject.toml` with patch `0` before that merge. Release publishes PyPI, the images, and both boxes as `MAJOR.MINOR.<UTC stamp>` and creates the matching tag. A manual run from another branch builds and boot-tests everything and publishes nothing.
