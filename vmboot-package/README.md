# vmboot-package

Distribution name `vmboot-package`. Import name `vmboot`. The console script is `vmboot`.

The package is the host and guest side of the Stratum lab. On the machine that owns a VM it wraps Vagrant. Inside a guest it starts Docker Compose and talks to Komodo. The standard library is enough. Nothing in this package is installed from Azure Artifacts.

The guest runs the published image `ghcr.io/pyt3r/stratum-platform/vmboot:latest`.

From the workspace root:

```bash
make test PKG=vmboot-package
make lint
```

## Registry channels

`registry-macbook` serves three channels on the tailnet. Each one is its own container, and path routes on the Tailscale sidecar send traffic to it. `/images/` is an HTML list of the same images, with tags and pull commands. Nothing on the channels asks for a login. The Tailscale ACL is the gate.

| Path | What it serves |
|------|----------------|
| `/` | A landing page with the copy-paste URLs |
| `/boxes/` | Vagrant catalogs from `/srv/stratum-boxes` |
| `/pypi/simple/` | Python packages from `/srv/stratum-packages` |
| `/images/` | Repositories and tags from `/srv/stratum-images`, with pull commands |
| `/v2/` | Docker images from `/srv/stratum-images` |

The host is `https://stratum-registry-macbook.<tailnet>.ts.net`. Docker only accepts a registry at the host root, so an image is named `stratum-registry-macbook.<tailnet>.ts.net/stratum-platform/vmboot:<version>`.

`vmboot_source` chooses where a guest gets this package. `registry` makes every guest except the registry itself pull `vmboot_registry_image`, which is `vmboot:latest` on the lab registry. The registry guest pulls `vmboot_image` from GHCR, which is `vmboot:latest`, because it cannot pull from itself before it is running. `mount` builds the image from the synced `vmboot-package/` tree. `ghcr` pulls `vmboot_image`.

```bash
vmboot host publish python
vmboot host publish python stratum-package
vmboot host publish image
vmboot host publish image hello
vmboot host release uat-macbook
vmboot host refresh uat-macbook
```

**Update VM registry-macbook** first, so the registry is up. **Package & Push Python (all)** uploads the wheels. **Package & Push Images (all)** then builds the images. Run Python first: `hello` installs the newest `stratum-package` wheel already on the registry.

`[[python]]` and `[[images]]` in `vm/inventory.toml` name what those commands build. One publish run stamps every artifact `<MAJOR>.<MINOR>.<YYYYMMDDHHMMSS>` UTC, for example `0.1.20261129211800`. People set MAJOR.MINOR in `pyproject.toml` with patch `0`. The stamp is written into a copy under `build/stage/<package>/`, and the checkout's `pyproject.toml` stays as it is. `vmboot stage <package> [--stamp S]` writes that copy and prints the version. It does not need a VM. Wheels go to `/srv/stratum-packages/<package>/`. `publish python` keeps the newest 10 versions of each package in `/srv/stratum-packages/<package>/` and deletes older ones. Images are pushed as that version and as `:latest`. `publish image` then keeps the newest 10 stamped tags of each image. It always keeps `:latest` and any tag it does not recognize. When it deletes tags, it garbage-collects the registry and restarts it. `vmboot` is built from its staged copy. Its image tag does not have to match the `vmboot-package` wheel. `hello` is built from `web/hello` with `PACKAGE_VERSION` set to the newest `stratum-package` wheel on the registry and `AZURE_INDEX_URL` set to the lab index. The `hello` tag is this run's stamp, which does not have to match that wheel. A version already on the registry is published again. `publish image` needs a local Docker engine. Start OrbStack when `docker info` fails. With no name, `publish python` and `publish image` build every inventory entry.

`vmboot host release <vm>` starts the admin and registry VMs when they are stopped, publishes every Python package and image, mirrors `debian/trixie64` and packages `stratum/base` when those catalogs have no stamped version, packages `stratum/agent` when that guest boots it, updates that box when it is already installed on this machine, and creates the VM. Admin and the registry boot the Debian box, so a release of those guests packages no role box. The box gets the same stamp as the wheels. `vmboot host refresh <vm>` starts the same two guests, publishes `stratum-package` and the images that depend on it, and tells Komodo to redeploy stacks on that guest so it pulls `:latest`. Refresh fails when that VM has not been created.

`vmboot host restart <vm>` stops the guest, starts it, and restarts Periphery, then waits until that container reports Up. `vmboot host restart --group <host>` stops in reverse order and starts in forward order. `vmboot host update-images <vm>` runs the vmboot image pull or build first, then `vmboot guest update-images`. The guest command lists images from the admin compose file, each stack under `/etc/komodo/stacks`, and the overlay `images` file. It pulls each one and recreates a running service or stack when the image id changes. `tailscale`, `periphery`, `komodo`, and `mongo` are held back for `vmboot host update`. A stack that is not running is left stopped.

Komodo Actions on the admin guest relay host commands for every VM except admin. `vmboot guest relay` starts an `ssh` client on the Tailscale container's network, and `vmboot host gate` on the Mac accepts `create`, `delete`, `start`, `stop`, `restart`, `update`, `update-images`, `release`, and `refresh` for one inventory VM other than admin. It refuses admin and any `--group` command. `release` and `refresh` are accepted only for the UAT VM on the registry host. `vmboot host relay-key` creates `secrets/vms/admin-macbook/komodo-relay/` and installs the forced command in `~/.ssh/authorized_keys`. Remote Login has to be on, and the Tailscale ACL has to allow `tag:stratum-admin` to reach the MacBook on tcp:22. **Update VM admin-macbook** copies the key into the guest and syncs the Actions. `vmboot host tasks write` writes `.vscode/tasks.json` and `vm/guest/komodo/actions.json` from the inventory. The tasks cover the host build steps plus admin and the registry. The actions cover every other VM. They share one script, and each action sets `command` and `wait`.

```bash
vmboot host box mirror-base
vmboot host box package base
vmboot host box package agent
```

Run `mirror-base`, then `package base`, then `package agent`. `package` refuses when the parent box is not on the registry. `mirror-base` republishes the pinned `debian/trixie64` box at `box_version`. `package base` builds `stratum/base` in `vm/builder`: that box plus `vm/shared/bootstrap.sh`. `package agent` builds `stratum/agent` from `stratum/base` plus `docker compose pull` of the guest compose file. The builder is destroyed after `vagrant package`. It does not receive secrets, Tailscale state, or the GHCR token. When `box.img` is uncompressed, `qemu-img convert -c` compresses it before the upload. The catalog provider is `libvirt`, and the file is `libvirt.box`. QEMU on macOS and libvirt on Linux both use that file. A `stratum/*` box version is `<MAJOR>.<MINOR>.<YYYYMMDDHHMMSS>` from the root `pyproject.toml` and the run stamp. That catalog keeps only versions of that form. Older `YYYY.MMDD.N` entries are ignored, and the next push drops them. A `stratum/*` push keeps the newest 3 of the remaining versions, plus any version an inventory VM pins with `box_version`, and deletes the other version directories. It also deletes matching files in `build/boxes/`. Files there that are not a current box, such as `stratum-uat-macbook-*` and `bento-*`, stay, and the push names them. The mirrored `debian/trixie64` catalog is left as it is, and that box is not pruned. The parent version recorded in the catalog is `box_version` for the base layer and the newest stamped `stratum/base` version for `stratum/agent`. Dev and UAT guests set `box` to `stratum/agent` and leave `box_version` unset, so they float to the newest catalog version. Admin and the registry stay on the lab box. `release` points an already installed role box at `<boxes_url>/<box>/catalog.json` and then runs `vagrant box update` for the host provider (`qemu` or `libvirt`). Vagrant stores that URL on the first install, so the rewrite is what makes the update fetch the lab catalog.

Other guests set `box_url` to `<boxes_url>/<box>/catalog.json`, and `boxes_url` is `<registry_url>/boxes`. A VM can set `box` in `vm/inventory.toml` to boot from `stratum/base` or `stratum/agent` instead of the lab box. The registry guest itself keeps the public box name. Deleting `registry-macbook` copies `/srv/stratum-boxes`, `/srv/stratum-packages`, and `/srv/stratum-images` to `build/registry/` and then destroys the VM. Creating the registry copies that snapshot back after bootstrap and before the containers start. When `build/registry/` is missing, the stores start empty. `build/` is gitignored, and `make clean` does not remove it.
