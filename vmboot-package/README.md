# vmboot-package

Distribution name `vmboot-package`. Import name `vmboot`. The console script is `vmboot`.

The package is the host and guest side of the Stratum lab. On the machine that owns a VM it wraps Vagrant. Inside a guest it starts Docker Compose and talks to Komodo. The standard library is enough. Nothing in this package is installed from Azure Artifacts.

The guest runs the published image `ghcr.io/pyt3r/stratum-platform/vmboot:<version>`. The version is the `version` in this directory's `pyproject.toml`.

From the workspace root:

```bash
make test PKG=vmboot-package
make lint
```

## Registry channels

`registry-macbook` serves three channels on the tailnet. Each one is its own container, and path routes on the Tailscale sidecar send traffic to it. Nothing on the channels asks for a login. The Tailscale ACL is the gate.

| Path | What it serves |
|------|----------------|
| `/` | A landing page with the copy-paste URLs |
| `/boxes/` | Vagrant catalogs from `/srv/stratum-boxes` |
| `/pypi/simple/` | Python packages from `/srv/stratum-packages` |
| `/v2/` | Docker images from `/srv/stratum-images` |

The host is `https://stratum-registry-macbook.<tailnet>.ts.net`. Docker only accepts a registry at the host root, so an image is named `stratum-registry-macbook.<tailnet>.ts.net/stratum-platform/vmboot:<version>`.

`vmboot_source` chooses where a guest gets this package. `registry` makes every guest except the registry itself pull `vmboot_registry_image`. The registry guest pulls `vmboot_image` from GHCR, because it cannot pull from itself before it is running. `mount` builds the image from the synced `vmboot-package/` tree. `ghcr` pulls `vmboot_image`. The tag has to match the version in `pyproject.toml`.

```bash
vmboot host publish python
vmboot host publish image
```

`publish python` reads that version, builds the wheel, and uploads it over Vagrant SSH. `publish image` needs a local Docker engine (start OrbStack when `docker info` fails), builds `linux/amd64`, and pushes it. Both refuse when that version is already on the registry. The image command prints the `vmboot_registry_image` pin.

```bash
vmboot host box mirror-base
vmboot host box package base
vmboot host box package uat-macbook
```

Run `mirror-base`, then `package base`, then `package <vm>`; `package` refuses when the parent box is not on the registry. `mirror-base` republishes the pinned `bento/ubuntu-24.04` box at `box_version`. `package base` builds `stratum/base` in `vm/builder`: that box plus `vm/shared/bootstrap.sh`. `package <vm>` builds `stratum/<vm>` from `stratum/base` plus `docker compose pull` for that guest. Admin also pulls the hub profile. The builder is destroyed after `vagrant package`. It does not receive secrets, Tailscale state, or the GHCR token. Layer versions are `YYYY.MMDD.N`, taken from the catalog already on the registry. The parent version recorded in the catalog is `box_version` for the base layer and the newest `stratum/base` version for a VM. Promotion is a manual edit: bump `box_version` for the UAT VM in `vm/inventory.toml`.

Other guests set `box_url` to `<boxes_url>/<box>/catalog.json`, and `boxes_url` is `<registry_url>/boxes`. A VM can set `box` in `vm/inventory.toml` to boot from `stratum/base` or `stratum/<vm>` instead of the lab box. Leave `box_version` empty to float to the latest catalog version. The registry guest itself keeps the public box name. Deleting `registry-macbook` deletes the boxes, packages, and images on its disk.
