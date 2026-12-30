# stratvm

StratVM lets you run your own private cloud. Host the apps you choose, such as notes, photos, and private LLMs, on spare computers at home, a Linux server you rent, or a mix of both. stratvm is the lifecycle CLI. It turns one inventory file into Debian VMs with Docker, joins them to a Tailscale tailnet, and keeps their containers current.

A private server usually starts as a one-off VM, OS packages, remote access, Docker, and a rebuild from memory. Describe the environment once, then provision, connect, and deploy through a repeatable workflow.

Worked labs live in [stratvm-examples](https://github.com/pyt3r/stratvm-examples). The first one boots a personal notes server on one VM.

## Architecture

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

Host commands such as `stratvm create` and `stratvm start` run on the machine that owns the VM and wrap Vagrant. Guest commands such as `stratvm guest update` run inside the VM and manage Docker Compose. You open the app over the Tailscale tailnet. `stratvm host create dev` is the same command as `stratvm create dev`. An admin VM with [Komodo](https://komo.do) and a private registry VM are optional.

Guests are amd64 Debian. They run at full speed on Intel or AMD. On Apple Silicon, QEMU emulates that amd64 guest, so boot and app start are slower. The same box still boots. arm64 boxes are not supported.

## Design philosophy

The job is a small local lab: Debian VMs, Docker, Tailscale, and Compose. Inventory is a local file. There is no remote state backend.

One CLI covers host lifecycle and guest config, so a first lab can start from `stratvm setup`, `stratvm init`, and `stratvm create`. Vagrant is the current VM backend. Host commands such as `stratvm create` wrap Vagrant on the machine that owns the VM. Guest commands such as `stratvm guest update` run Compose inside the VM.

Secrets stay in gitignored `secrets/`. Each guest gets its own Tailscale OAuth client, limited to that guest's tag.

Terraform, Ansible, and Nix remain the right tools for cloud fleets, config drift, and package graphs. StratVM is the smaller loop: describe the lab, create it, open the app, tear it down.

| | |
|---|---|
| tests | [![Build](https://github.com/pyt3r/stratvm/actions/workflows/ci.yml/badge.svg)](https://github.com/pyt3r/stratvm/actions) [![Coverage](https://img.shields.io/endpoint?url=https://pyt3r.github.io/stratvm/coverage.json)](https://pyt3r.github.io/stratvm/coverage/) |
| package | [![Version](https://img.shields.io/pypi/v/stratvm?cacheSeconds=3600)](https://pypi.org/project/stratvm/) [![Python](https://img.shields.io/pypi/pyversions/stratvm?cacheSeconds=3600)](https://pypi.org/project/stratvm/) [![Homebrew](https://img.shields.io/badge/dynamic/regex?url=https%3A%2F%2Fraw.githubusercontent.com%2Fpyt3r%2Fhomebrew-tap%2Fmaster%2FFormula%2Fstratvm.rb&search=stratvm-(%3F%3Cversion%3E%5B0-9.%5D%2B).tar.gz&replace=%24%3Cversion%3E&label=homebrew)](https://github.com/pyt3r/homebrew-tap) |
| image | [![Docker Hub](https://img.shields.io/docker/v/pyt3r/stratvm?label=docker%20hub)](https://hub.docker.com/r/pyt3r/stratvm) [![GHCR](https://img.shields.io/badge/ghcr.io-pyt3r%2Fstratvm%2Fstratvm-blue)](https://github.com/pyt3r/stratvm/pkgs/container/stratvm%2Fstratvm) |
| boxes | [![stratvm/base](https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fpyt3r.github.io%2Fstratvm%2Fboxes%2Fstratvm%2Fbase.json&query=%24.versions%5B0%5D.version&label=stratvm%2Fbase)](https://pyt3r.github.io/stratvm/boxes/stratvm/base.json) [![stratvm/agent](https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fpyt3r.github.io%2Fstratvm%2Fboxes%2Fstratvm%2Fagent.json&query=%24.versions%5B0%5D.version&label=stratvm%2Fagent)](https://pyt3r.github.io/stratvm/boxes/stratvm/agent.json) |

## Requirements

- Python 3.12 or newer
- A Tailscale account
- Host tools installed by `stratvm setup`: Vagrant, QEMU, and `vagrant-qemu` 0.8.0 on macOS; Vagrant, QEMU, libvirt, the `libvirt` group, and `vagrant-libvirt` 0.12.2 on Debian or Ubuntu

`stratvm doctor` checks that those tools are ready. `stratvm setup` installs or configures them. On Linux it prints the apt, group, and plugin commands and runs them only after you confirm. Setup does not sign in to Tailscale, and it does not write guest OAuth secrets.

## Compatibility

| Host | What stratvm uses |
|---|---|
| macOS | Vagrant, QEMU, and `vagrant-qemu` 0.8.0 |
| Debian or Ubuntu | Vagrant, QEMU, libvirt, the `libvirt` group, and `vagrant-libvirt` 0.12.2 |
| Guests | Guests are amd64 Debian. They run at full speed on Intel or AMD. On Apple Silicon, QEMU emulates that amd64 guest, so boot and app start are slower. The same box still boots. arm64 boxes are not supported. |

Pull-request CI runs the Python unit tests and a guest-image `--help` check. Box boot tests run in the release workflow, and only when the runner has `/dev/kvm`.

## Quick start

On macOS, install the CLI with Homebrew. `pipx install stratvm` and `uv tool install stratvm` are the Python install paths. On Linux you can also run `bash scripts/install.sh` from this repository. Do not use a global `pip install`. Homebrew asks to trust `pyt3r/tap` the first time. In a non-interactive shell, run `brew trust pyt3r/tap` first.

```bash
brew install pyt3r/tap/stratvm
stratvm setup
stratvm doctor
mkdir my-lab && cd my-lab
stratvm init
```

`stratvm init` asks for the tailnet, VM name, and whether this lab has a Komodo core. It writes `vm/inventory.toml`. The same fields are flags: `--tailnet`, `--vm`, `--core` or `--no-core`, and `--yes` to skip the prompts. `--platform` and `--host` optionally pin the lab to a named host. `stratvm host init` is the same command. The starter pulls public images. For a private GHCR image, add `secrets/ghcr-token` and set `ghcr_user` under `[registry]`.

The starter guest joins the tailnet as `stratvm-dev` and uses the tag `tag:stratvm-dev`. In the Tailscale admin console, create an OAuth client that can write auth keys for that tag. Save the client secret in `secrets/vms/dev/tailscale.env`:

```bash
mkdir -p secrets/vms/dev
printf 'TS_AUTHKEY=tskey-client-...\n' > secrets/vms/dev/tailscale.env
```

Then create the VM:

```bash
stratvm create dev
stratvm status
```

`stratvm apply` renders the lab, then creates a missing local VM or updates a running one. A second `stratvm create dev` refuses if that VM already exists; use `stratvm update dev` or `stratvm apply`. Show the lab with `stratvm status`, or open a shell in the guest with `stratvm open dev`. The guest is also on the tailnet as `stratvm-dev`. `stratvm host` remains an alias for these commands.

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

Auth keys and tokens live in `secrets/`, which is gitignored. Inventory holds names, tags, and non-secret settings, never `TS_AUTHKEY` or `ghcr-token`. Each guest uses its own Tailscale OAuth client, limited to that guest's tag. `stratvm setup` does not write those secrets. `stratvm tailscale-client <vm>` can provision the guest client after the lab exists. `secrets/ghcr-token` is only for private GHCR images. Public images, including `pyt3r/stratvm:latest`, pull without that file.

The secret layout and the full command list are in [stratvm-package/README.md](stratvm-package/README.md).

## Everyday commands

| Command | What it does |
|---|---|
| `stratvm doctor` | Check that this machine can create a VM |
| `stratvm setup` | Install or configure host tools |
| `stratvm setup tailscale` | Install or start Tailscale. Setup does not sign in |
| `stratvm init` | Write a one-VM starter inventory |
| `stratvm validate` | Check the inventory and report problems |
| `stratvm apply` | Render, then create missing local VMs or update running ones |
| `stratvm create <vm>` | Create the VM, install Docker, and join the tailnet |
| `stratvm update <vm>` | Sync files and bring the guest stack up to date |
| `stratvm start <vm>` / `stop` / `restart` | Power the VM |
| `stratvm delete <vm>` | Destroy the VM |
| `stratvm open <vm>` | SSH into the guest |
| `stratvm status` | Show VM state, Tailscale, guest apps, and URLs on this machine |
| `stratvm view` | Show Vagrant state for VMs on this machine |

## Published artifacts

| Published as | Where |
|---|---|
| Command line tool | `stratvm` on PyPI |
| Homebrew | `pyt3r/tap/stratvm` from [pyt3r/homebrew-tap](https://github.com/pyt3r/homebrew-tap). Installs the CLI only. Host tools stay with `stratvm setup` and `stratvm doctor`. |
| Guest image | `pyt3r/stratvm` on Docker Hub. `latest` is the newest release and `main` is the development build |
| Vagrant boxes | `stratvm/base` and `stratvm/agent`, versioned `MAJOR.MINOR.<UTC stamp>`. Catalogs: `https://pyt3r.github.io/stratvm/boxes/stratvm/base.json` and `https://pyt3r.github.io/stratvm/boxes/stratvm/agent.json`. Box files are GitHub release assets. |

## Use the boxes on their own

`stratvm/base` is Debian 13 with Docker and stratvm. `stratvm/agent` adds the guest images, already pulled. These boxes are not on Vagrant Cloud. Open the [base catalog](https://pyt3r.github.io/stratvm/boxes/stratvm/base.json) or [agent catalog](https://pyt3r.github.io/stratvm/boxes/stratvm/agent.json) to see every published version, or open a [GitHub release](https://github.com/pyt3r/stratvm/releases) to download the `.box` file.

```ruby
Vagrant.configure("2") do |config|
  config.vm.box = "stratvm/agent"
  config.vm.box_url = "https://pyt3r.github.io/stratvm/boxes/stratvm/agent.json"
end
```

The boxes carry Vagrant's standard insecure key, which Vagrant replaces on first boot. Each VM creates its own SSH host keys and machine ID.

## License

[MIT](LICENSE)
