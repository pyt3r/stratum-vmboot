# stratvm

StratVM lets you run your own private cloud. Host the apps you choose, such as notes, photos, and private LLMs, on spare computers at home, a Linux server you rent, or a mix of both. stratvm is the lifecycle CLI. It turns one inventory file into Debian VMs with Docker, joins them to a Tailscale tailnet, and keeps their containers current. It has no Python dependencies.

```
You: CLI, inventory, browser
 |
 +-- host lifecycle
 |     stratvm
 |       |
 |       v
 |     Host: Vagrant
 |       |
 |       +-- macOS: QEMU ------+
 |       |                     |
 |       +-- Linux: libvirt ---+
 |                             |
 |                             v
 |                       Debian guest
 |                       Docker, Tailscale, guest config
 |                             |
 |                             v
 |                       Apps: Compose, Caddy, optional Komodo
 |
 +-- tailnet access
       Tailscale tailnet --> Debian guest
```

Host commands such as `stratvm create` and `stratvm start` run on the machine that owns the VM and wrap Vagrant. Guest commands such as `stratvm guest update` run inside the VM and manage Docker Compose. You open the app over the Tailscale tailnet.

Guests are amd64 Debian. They run at full speed on Intel or AMD. On Apple Silicon, QEMU emulates that amd64 guest, so boot and app start are slower. The same box still boots. arm64 boxes are not supported.

This page is the package reference. The [project README](https://github.com/pyt3r/stratvm#quick-start) has the host install steps.

## Quick start

You also need a Tailscale account. `stratvm setup` installs Vagrant and the hypervisor tools. `stratvm doctor` checks that they are ready.

On macOS, install the CLI with `brew install pyt3r/tap/stratvm`. `pipx install stratvm` and `uv tool install stratvm` are the Python install paths.

```bash
brew install pyt3r/tap/stratvm
stratvm setup
stratvm doctor
mkdir my-lab && cd my-lab
stratvm init
```

`stratvm init` asks for the tailnet, VM name, and whether this lab has a Komodo core. It writes `vm/inventory.toml` with one VM. The same fields are flags, `--platform` and `--host` optionally pin the lab to a named host, and `--yes` skips the prompts. `stratvm host init` is the same command. Create a Tailscale OAuth client that can write auth keys for `tag:stratvm-dev`, and save its secret in `secrets/vms/dev/tailscale.env` as `TS_AUTHKEY=tskey-client-...`. Then:

```bash
stratvm create dev
stratvm status
stratvm open dev
```

`stratvm apply` renders, then creates a missing local VM or updates a running one. `--group` limits that to one host. A second `stratvm create dev` refuses if that VM already exists; use `stratvm update dev` or `stratvm apply`. `stratvm host create dev` is the same command as `stratvm create dev`.

The guest image is `pyt3r/stratvm` on Docker Hub. A new lab uses `pyt3r/stratvm:latest` by default. The development build is `ghcr.io/pyt3r/stratvm/stratvm:latest`.

## How a lab is laid out

stratvm looks for `vm/inventory.toml` in the current directory or a parent. Hostnames, secret files, and generated Vagrant files live in that same tree.

| Path | Role |
|---|---|
| `vm/inventory.toml` | Hosts, VMs, and lab settings |
| `vm/machines/<name>/` | Generated `profile.json` and `Vagrantfile` |
| `vm/guest/` | Optional overlay assembled into `build/guest/` and synced into each VM |
| `vm/komodo/actions.json` | Optional lab Komodo actions, merged into the generated actions |
| `secrets/vms/<vm>/tailscale.env` | That guest's Tailscale OAuth client secret |
| `secrets/ghcr-token` | Optional GitHub token for private GHCR images |

`stratvm render` writes every profile and assembles `build/guest/` from the package assets plus the lab overlay. `stratvm init` refuses to overwrite an existing inventory. Without `--tailnet` it writes the placeholder `replace-with-tailnet`. The default box catalog includes the mirrored Debian parent, so a new lab does not need the closed Vagrant registry.

## Inventory

`vm/inventory.toml` describes the lab. `stratvm init --yes` writes this starter:

```toml
# Tailscale hostname is stratvm-dev. The tag is tag:stratvm-dev.
schema_version = 2

[lab]
title = "stratvm"

[tailscale]
tailnet = "replace-with-tailnet"

[[vms]]
name = "dev"
```

Only `tailscale.tailnet` and each VM's `name` are required. Everything else has a default. With no `[hosts]` section, the lab runs on whichever machine runs the command, so the same file works on macOS and Linux.

Tailscale hostnames are `{name_prefix}-{vm}`. Tags are `tag:{name_prefix}-{role}`, one tag per role. VM names, roles, host names, and `name_prefix` use lowercase letters, digits, and hyphens.

`stratvm validate` checks the file without writing anything or using the network. It exits 1 on errors and 0 when there are only warnings. Version 2 rejects unknown keys and reports every problem at once.

### Inventory reference

| Key | Default | Meaning |
|---|---|---|
| `schema_version` | `1` | `2` selects the schema described here |
| `lab.title` | `"stratvm"` | Name shown by `stratvm status` and Komodo |
| `lab.core_vm` | none | VM that runs Komodo and Dozzle |
| `lab.registry_vm` | none | VM that runs the private registry |
| `tailscale.tailnet` | required | Tailnet name without `.ts.net` |
| `tailscale.name_prefix` | `"stratvm"` | Prefix for hostnames and tags |
| `tailscale.provision_tag` | `"tag:cli-provisioned"` | Tag that owns the guest tags created by `stratvm tailscale-client` |
| `registry.source` | `"public"` | Where `[[images]]` come from: `public` or `registry` |
| `registry.namespace` | `"stratvm"` | Path for images on the private registry |
| `registry.stratvm_source` | `"public"` | Where the guest's stratvm image comes from: `public`, `registry`, or `mount` |
| `registry.stratvm_image` | `"pyt3r/stratvm:latest"` | Public stratvm image for guests |
| `registry.stratvm_registry_image` | none | stratvm image on the private registry. Required for `stratvm_source = "registry"`, and a fallback for `public` |
| `registry.ghcr_domain` | `"ghcr.io"` | Registry for the authenticated login |
| `registry.ghcr_user` | none | Username for that login. Required when a token exists |
| `registry.ghcr_token` | `"secrets/ghcr-token"` | Path to the token file |
| `boxes.default` | `"debian/trixie64"` | Box for VMs that name none, and the parent for box builds |
| `boxes.version` | `"13.20260519.1"` for `debian/trixie64`, otherwise none | Pinned version of the default box. Without one, the box floats to the latest catalog version |
| `boxes.url` | none | Fallback catalog URL for the default box |
| `boxes.catalog` | `"https://pyt3r.github.io/stratvm/boxes"` | Public catalog base URL. `""` turns it off |
| `boxes.namespace` | `"stratvm"` | Namespace of the boxes this lab builds and tracks |
| `guest.slug` | `"stratvm"` | Name used in paths inside the guest |
| `guest.work_dir` | `"/work/<slug>"` | Where guest files live inside the VM |
| `guest.compose_project` | `<slug>` | Compose project. Its network is `<compose_project>_default` |
| `hosts.<name>.platform` | `"auto"` | `darwin` or `linux`. Required when there are several hosts |
| `hosts.<name>.hostname` | none | Machine hostname. Required when two hosts share a platform |
| `hosts.<name>.ssh` | none | SSH destination for commands sent to that host |
| `hosts.<name>.repo` | none | Path of the lab checkout on that host |
| `hosts.<name>.relay` | `ssh` | SSH destination the core VM uses to reach that host |
| `vms.name` | required | Unique VM name |
| `vms.role` | `name` | Label used in the Tailscale tag |
| `vms.host` | the only host | Host that runs the VM. Required when there are several hosts |
| `vms.order` | `10`, `20`, `30` by position | Start order. Lower numbers start first |
| `vms.sync` | `"copy"` | `copy` rsyncs files. `mount` shares them with the guest |
| `vms.cpus` | `2` | Virtual CPUs |
| `vms.memory` | `2048` | Memory in MiB |
| `vms.box` | `boxes.default` | Box for this VM |
| `vms.box_version` | none | Pinned version. Without one, the default box uses `boxes.version` and any other box floats |
| `vms.urls` | derived | Browser URLs. See below |
| `vms.secrets_dir` | `"secrets/vms/<name>"` | Directory of this VM's secrets |
| `vms.release` | `false` | Allows `host release` and `host refresh`. Needs a registry VM on the same host |
| `python.name` | required | Name of a Python package to publish |
| `python.path` | `name` | Directory of that package |
| `images.name` | required | Image name. Guests read its reference from `STRATVM_IMAGE_<NAME>` |
| `images.context` | required | Docker build context |
| `images.package` | required | The `[[python]]` entry this image installs |
| `images.dockerfile` | `"Dockerfile"` | Dockerfile inside the context |
| `images.ghcr` | none | Public image repository. Required when `registry.source` is `public` |
| `images.refresh` | `false` | Include this image in `host refresh` |

### Image sources

The two source settings are independent, and `ghcr` is accepted as another spelling of `public`.

- `registry.source` controls the app images in `[[images]]`. `public` pulls each image's `ghcr` reference. `registry` pulls `<registry host>/<namespace>/<name>:latest` from the private registry, where `stratvm host publish image` pushes it.
- `registry.stratvm_source` controls the image that runs stratvm inside each guest. `public` pulls `stratvm_image`. `registry` pulls `stratvm_registry_image`, except on the registry VM itself, which still pulls `stratvm_image`. `mount` builds the image from a local stratvm checkout.

Either setting needs `lab.registry_vm` when it is `registry`. `host release` and `host refresh` publish locally unless both are `public`.

### VM URLs

`stratvm status` lists URLs for running VMs. They come from `https://<hostname>.<tailnet>.ts.net` and the `handle` and `handle_path` routes in the Caddy file that VM serves. stratvm looks in `vm/machines/<name>/overlay/docker-admin/`, then `vm/guest/docker-admin/`, then the packaged routes. App routes come first. Komodo and Dozzle appear only on the core VM.

Set `urls` on a VM to replace that list. An entry such as `"/notes/"` is expanded to that VM's address, and `urls = []` turns URLs off.

### Komodo and publishing

When `core_vm` is set and no other VM can take stacks, that core VM is listed in `KOMODO_STACK_SERVERS`. Guest update then deploys the listed stacks onto the core VM after Periphery is recreated and Komodo reports that server as Ok. A lab with other app VMs still deploys stacks only onto those guests. Without `secrets/ghcr-token`, the stack config leaves the GHCR registry account empty.

A lab can add Komodo actions in `vm/komodo/actions.json`. `stratvm render` merges that file into `vm/guest/komodo/actions.json`. Lab actions can reuse the generated `run`, `wait`, and `running` scripts. Names that start with `stratvm-`, and names that repeat a generated action or procedure, are rejected. With no lab file, the generated actions stay as they are.

`[[python]]` and `[[images]]` name the packages and images that `host publish`, `release`, and `refresh` build. Set `refresh = true` on the images that `host refresh` rebuilds.

### Legacy inventories

A file with no `schema_version`, or with `1`, uses the original schema and keeps its required keys and defaults. To migrate, add `schema_version = 2` and move these keys. Old keys still load in version 2, and `stratvm validate` reports them as deprecated.

| Legacy key | Version 2 key |
|---|---|
| `lab.tailnet` | `tailscale.tailnet` |
| `lab.name_prefix` | `tailscale.name_prefix` |
| `lab.image_source` | `registry.source` |
| `lab.image_namespace` | `registry.namespace` |
| `lab.stratvm_source` | `registry.stratvm_source` |
| `lab.stratvm_image` | `registry.stratvm_image` |
| `lab.stratvm_registry_image` | `registry.stratvm_registry_image` |
| `lab.ghcr_domain` | `registry.ghcr_domain` |
| `lab.ghcr_user` | `registry.ghcr_user` |
| `lab.ghcr_token` | `registry.ghcr_token` |
| `lab.box` | `boxes.default` |
| `lab.box_version` | `boxes.version` |
| `lab.box_url` | `boxes.url` |
| `lab.public_boxes` | `boxes.catalog` |
| `lab.box_namespace` | `boxes.namespace` |

All other keys keep their names. In the legacy schema `image_source` defaults to `registry`, there is no default catalog, and URLs are not derived. Every machine that reads the file, including the guest image on the core VM, needs a stratvm release that supports version 2.

## Secrets

Auth keys and tokens live in `secrets/`, which is gitignored. Inventory holds names, tags, and non-secret settings, never `TS_AUTHKEY` or `ghcr-token`.

Each guest needs `secrets/vms/<vm>/tailscale.env` with `TS_AUTHKEY=tskey-client-...`. That client can write auth keys for that guest's tag only. `stratvm setup` does not write those secrets.

`stratvm tailscale-client <vm>` adds the guest tag to the tailnet policy and writes that secret. It reads a provisioning client from `secrets/tailscale.env` (`TS_APIKEY`, or `TS_CLIENTID` and `TS_AUTHKEY`). `--dry-run` prints the policy diff and stops.

`secrets/ghcr-token` is only for private GHCR images. Without it, guests pull public images and skip the GHCR login. With it, set `registry.ghcr_user` too, or `create` and `update` stop.

## Compatibility

macOS uses Vagrant, QEMU, and `vagrant-qemu` 0.8.0. Debian or Ubuntu uses Vagrant, QEMU, libvirt, the `libvirt` group, and `vagrant-libvirt` 0.12.2. Guests are amd64 Debian. They run at full speed on Intel or AMD. On Apple Silicon, QEMU emulates that amd64 guest, so boot and app start are slower. The same box still boots. arm64 boxes are not supported.

Pull-request CI runs the Python unit tests and a guest-image `--help` check. Box boot tests run in the release workflow, and only when the runner has `/dev/kvm`.

## Commands

`stratvm doctor` and `stratvm setup` run in any directory. Other host commands run from the lab checkout. Guest commands run inside a VM, usually through `stratvm update` or the matching host wrapper.

| Command | What it does |
|---|---|
| `stratvm doctor` | Check that this machine can create a VM |
| `stratvm setup` | Install or configure host tools. `stratvm setup tailscale` is the Tailscale subset |
| `stratvm init` | Write a one-VM starter inventory |
| `stratvm validate` | Check the inventory and report problems |
| `stratvm apply` | Render, then create missing local VMs or update running ones. `--group` limits it to one host |
| `stratvm create`, `update`, `start`, `stop`, `restart`, `delete <vm>` | Lifecycle for one VM. `--group <host>` runs the same verb on that host's VMs |
| `stratvm open <vm>` | SSH into the guest |
| `stratvm status` | Show VM state, Tailscale, guest apps, and URLs on this machine |
| `stratvm view` | Show Vagrant state on this machine |
| `stratvm render` | Rewrite profiles and assemble the guest tree |
| `stratvm pull-images <vm>` | Pull images in a running guest |
| `stratvm update-containers <vm>` | Pull, then recreate containers whose image id changed |
| `stratvm tailscale-client <vm>` | Provision that guest's Tailscale OAuth client |
| `stratvm guest update --vm <vm>` | Bring the guest stack up: Tailscale, then the role's Compose services |

`stratvm host <command>` is the same as `stratvm <command>` for those host verbs. Lab commands such as `gate`, `hook`, and `internal` stay available and stay out of the short help.

## Boxes

`stratvm host box package <base|agent>` downloads the parent, builds a box with the same path as the public release, and publishes it on the lab's registry VM as `MAJOR.MINOR.<stamp>.dev`. `stratvm host box build <base|agent> --version MAJOR.MINOR.STAMP --output FILE` only writes the file and needs no registry. `mirror-base` and `package base` need a pinned `boxes.version`. The agent also needs `--parent` with the base box file. `--image` picks the stratvm image to pull into the box.

When `boxes.catalog` is set, Vagrant prefers that catalog and falls back to the registry catalog. `stratvm host registry backup` copies the last 3 public box, image, and wheel releases onto the registry and leaves `.dev` builds in place.
