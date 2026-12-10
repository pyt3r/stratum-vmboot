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

**Update VM registry-macbook then admin-macbook** runs those two updates in that order and stops if the registry update fails. **Update VM registry-macbook** first, so the registry is up. **Package & Push Python (all)** uploads the wheels. **Package & Push Images (all)** then builds the images. **Package & Push Python then Images (all)** runs those two in that order and stops if Python fails. Run Python first: `vmboot` installs the newest `vmboot-package` wheel already on the registry, and `hello` installs the newest `stratum-package` wheel.

`[[python]]` and `[[images]]` in `vm/inventory.toml` name what those commands build. One publish run stamps every artifact `<MAJOR>.<MINOR>.<YYYYMMDDHHMMSS>` UTC, for example `0.1.20261129211800`. People set MAJOR.MINOR in `pyproject.toml` with patch `0`. The stamp is written into a copy under `build/stage/<package>/`, and the checkout's `pyproject.toml` stays as it is. `vmboot stage <package> [--stamp S]` writes that copy and prints the version. It does not need a VM. Wheels go to `/srv/stratum-packages/<package>/`. `publish python` keeps the newest 10 versions of each package in `/srv/stratum-packages/<package>/` and deletes older ones. Images are pushed as that version and as `:latest`. `publish image` then keeps the newest 10 stamped tags of each image. It always keeps `:latest` and any tag it does not recognize. When it deletes tags, it garbage-collects the registry and restarts it. `vmboot` is built from `vmboot-package/Dockerfile.registry`. `hello` is built from `web/hello`. Each image sets `PACKAGE_VERSION` to the newest wheel of its package on the registry and `AZURE_INDEX_URL` to the lab index. The image tag is this run's stamp, which does not have to match that wheel. The GitHub Actions `vmboot` image is still built from the staged `vmboot-package` source. A version already on the registry is published again. `publish image` needs a local Docker engine. Start OrbStack when `docker info` fails. With no name, `publish python` and `publish image` build every inventory entry.

`vmboot host release <vm>` starts the admin and registry VMs when they are stopped, publishes every Python package and image, mirrors `debian/trixie64` and packages `stratum/base` when those catalogs have no stamped version, packages `stratum/agent` when that guest boots it, updates that box when it is already installed on this machine, and creates the VM. Admin and the registry boot the Debian box, so a release of those guests packages no role box. The box gets the same stamp as the wheels. `vmboot host refresh <vm>` starts the same two guests, publishes `stratum-package` and the images that depend on it, and tells Komodo to redeploy stacks on that guest so it pulls `:latest`. Refresh fails when that VM has not been created.

`vmboot host restart <vm>` stops the guest, starts it, and restarts Periphery, then waits until that container reports Up. `vmboot host restart --group <host>` stops in reverse order and starts in forward order. `vmboot host pull-images <vm>` and `vmboot host update-containers <vm>` run `vmboot guest pull-images` and `vmboot guest update-containers` in the guest. The guest lists images from the admin compose file, each stack under `/etc/komodo/stacks`, and the overlay `images` file, and adds `VMBOOT_IMAGE` unless `VMBOOT_SOURCE` is `mount`. It logs in to GHCR when the source is `ghcr`. `pull-images` only pulls. `update-containers` pulls, then recreates a running service or stack when the container's image id differs from the local image for its tag. `tailscale`, `periphery`, `komodo`, and `mongo` are held back for `vmboot host update`. A stack that is not running is left stopped.

Starting the registry VM starts any exited `stratum-vps-{tailscale,routes,boxes,pypi,images,catalog}-1` container and waits until `/v2/` and `/pypi/simple/` answer. A missing container tells you to run `vmboot-update-and-wait-registry-macbook`. `vmboot host box-status` prints JSON for every VM on this machine: Vagrant state plus the name and version in `box_meta`. The gate accepts that one token. `vmboot guest artifacts` on admin prints a table of the boxes, images, containers, and wheels the lab builds. `vmboot host artifacts` starts admin and the registry, then runs that report. Each Komodo action runs one command on one server. A run script takes `server` and `command`. A wait script takes `server` and polls until that server reports Ok. Pull Latest Images and Update and Restart Containers run on that VM's Periphery, including admin and the registry. The other verbs run `vmboot guest relay <host> <verb> <vm>` on the admin server. The relay starts an `ssh` client on the Tailscale container's network and looks up `RELAY_SSH_<HOST>` in `vm.env`. `create` and `update` send `KOMODO_ONBOARDING_KEY` with `--key-stdin`. Procedures `vmboot-<verb>-and-wait-*` run that action and then wait. Create and update for a VM on another host are `vmboot-<verb>-sync-and-wait-*`: the action, then `vmboot guest sync-stacks` on admin, then the wait. `vmboot host gate` accepts `create`, `delete`, `start`, `stop`, `restart`, `update`, `release`, and `refresh` for one inventory VM on this machine, other than admin. It refuses another host's VM, admin, container verbs, and any `--group` command. `release` and `refresh` are accepted only for the UAT VM on the registry host. It also accepts `box-status`. Procedures `vmboot-check-*` and `vmboot-apply-*` start the registry, wait for it, then run the report. An apply pulls that VM's images and then updates its containers. `vmboot-pull-images-all` runs every VM's pull action in one parallel stage. `vmboot-update-containers-all` runs that pull procedure, then every VM's update action in a second parallel stage. `vmboot-apply-all` runs `vmboot-update-containers-all` after the registry is up. `vmboot-artifacts-all` and the report stage of `vmboot-check-all` each run every VM in one parallel stage and raise a failure after that stage finishes. If `vmboot-update-containers-all` fails inside `vmboot-apply-all`, the report stage does not run. The tasks include Check Artifacts (all). `vmboot host relay-key` creates `secrets/vms/admin-macbook/komodo-relay/`, records every relay target in `known_hosts`, installs the forced command locally, and installs the same key on each other host that has `repo`. An unreachable host is skipped. Remote Login has to be on, and the Tailscale ACL has to allow `tag:stratum-admin` to reach each relay target on tcp:22. **Update VM admin-macbook** copies the key into the guest and syncs the Actions. `vmboot host tasks write` writes `.vscode/tasks.json` and `vm/guest/komodo/actions.json` from the inventory. The tasks cover the host build steps plus admin and the registry, including Check Artifacts (all). The host-verb actions cover every other VM. `vmboot-artifacts-*` runs on admin.

```bash
vmboot host box mirror-base
vmboot host box package base
vmboot host box package agent
```

Run `mirror-base`, then `package base`, then `package agent`. `package` refuses when the parent box is not on the registry. `mirror-base` republishes the pinned `debian/trixie64` box at `box_version`. `package base` builds `stratum/base` in `vm/builder`: that box plus `vm/shared/bootstrap.sh`. `package agent` builds `stratum/agent` from `stratum/base` plus `docker compose pull` of the guest compose file. The builder is destroyed after `vagrant package`. It does not receive secrets, Tailscale state, or the GHCR token. When `box.img` is uncompressed, `qemu-img convert -c` compresses it before the upload. The catalog provider is `libvirt`, and the file is `libvirt.box`. QEMU on macOS and libvirt on Linux both use that file. A `stratum/*` box version is `<MAJOR>.<MINOR>.<YYYYMMDDHHMMSS>` from the root `pyproject.toml` and the run stamp. That catalog keeps only versions of that form. Older `YYYY.MMDD.N` entries are ignored, and the next push drops them. A `stratum/*` push keeps the newest 3 of the remaining versions, plus any version an inventory VM pins with `box_version`, and deletes the other version directories. It also deletes matching files in `build/boxes/`, and any `.box` file there that is not a current box name, such as `stratum-uat-macbook-*` or `bento-*`. The mirrored `debian/trixie64` catalog is left as it is, and that box is not pruned. The parent version recorded in the catalog is `box_version` for the base layer and the newest stamped `stratum/base` version for `stratum/agent`. Dev and UAT guests set `box` to `stratum/agent` and leave `box_version` unset, so they float to the newest catalog version. Admin and the registry stay on the lab box. `release` and create of an unpinned `stratum/*` box point an already installed box at `<boxes_url>/<box>/catalog.json` and then run `vagrant box update --provider libvirt`. QEMU on macOS installs that same box format, so the provider flag is `libvirt` on both hosts. Vagrant stores that URL on the first install, so the rewrite is what makes the update fetch the lab catalog.

Other guests set `box_url` to `<boxes_url>/<box>/catalog.json`, and `boxes_url` is `<registry_url>/boxes`. A VM can set `box` in `vm/inventory.toml` to boot from `stratum/base` or `stratum/agent` instead of the lab box. The registry guest itself keeps the public box name. Deleting `registry-macbook` copies `/srv/stratum-boxes`, `/srv/stratum-packages`, and `/srv/stratum-images` to `build/registry/` and then destroys the VM. Creating the registry copies that snapshot back after bootstrap and before the containers start. When `build/registry/` is missing, the stores start empty. `build/` is gitignored, and `make clean` does not remove it.
