# vmboot-package

Distribution name `vmboot-package`. Import name `vmboot`. The console script is `vmboot`.

The package is the host and guest side of the Stratum lab. On the machine that owns a VM it wraps Vagrant. Inside a guest it starts Docker Compose and talks to Komodo. The standard library is enough. Nothing in this package is installed from Azure Artifacts.

The guest runs the published image `ghcr.io/pyt3r/stratum-platform/vmboot:<version>`. The version is the `version` in this directory's `pyproject.toml`.

From the workspace root:

```bash
make test PKG=vmboot-package
make lint
```

## Registry and boxes

`registry-macbook` serves Vagrant boxes on the tailnet. Caddy on its Tailscale sidecar lists `/srv/stratum-boxes`. Each box is a directory with `catalog.json` and one `virtualbox.box` per version. The guest image that starts that service is `ghcr.io/pyt3r/stratum-platform/vmboot`, and the tag has to match the version in `pyproject.toml`. Publish that image before creating the registry guest, or set `vmboot_source` to `mount` while the image is still local.

```bash
vmboot host box mirror-base
vmboot host box package base
vmboot host box package uat-macbook
```

Run `mirror-base`, then `package base`, then `package <vm>`; `package` refuses when the parent box is not on the registry. `mirror-base` republishes the pinned `bento/ubuntu-24.04` box at `box_version`. `package base` builds `stratum/base` in `vm/builder`: that box plus `vm/shared/bootstrap.sh`. `package <vm>` builds `stratum/<vm>` from `stratum/base` plus `docker compose pull` for that guest. Admin also pulls the hub profile. The builder is destroyed after `vagrant package`. It does not receive secrets, Tailscale state, or the GHCR token. Layer versions are `YYYY.MMDD.N`, taken from the catalog already on the registry. The parent version recorded in the catalog is `box_version` for the base layer and the newest `stratum/base` version for a VM. Promotion is a manual edit: bump `box_version` for the UAT VM in `vm/inventory.toml`.

Other guests set `box_url` to `<registry_url>/<box>/catalog.json`. A VM can set `box` in `vm/inventory.toml` to boot from `stratum/base` or `stratum/<vm>` instead of the lab box. Leave `box_version` empty to float to the latest catalog version. The registry guest itself keeps the public box name. Deleting `registry-macbook` deletes the boxes on its disk.
