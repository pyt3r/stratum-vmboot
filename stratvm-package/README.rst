stratvm
=======


StratVM lets you run your own private cloud. Host the apps you choose, such as notes, photos, and private LLMs, on spare computers at home, a Linux server you rent, or a mix of both. stratvm is the lifecycle CLI. It turns one inventory file into Debian VMs with Docker, joins them to a Tailscale tailnet, and keeps their containers current. It has no Python dependencies.

::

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

Host commands such as ``stratvm create`` and ``stratvm start`` run on the machine that owns the VM and wrap Vagrant. Guest commands such as ``stratvm guest update`` run inside the VM and manage Docker Compose. You open the app over the Tailscale tailnet.

Guests are amd64 Debian. They run at full speed on Intel or AMD. On Apple Silicon, QEMU emulates that amd64 guest, so boot and app start are slower. The same box still boots. arm64 boxes are not supported.

This page is the package reference. The `project README <https://github.com/pyt3r/stratvm#quick-start>`_ has the host install steps.

Quick start
-----------


You also need a Tailscale account. ``stratvm setup`` installs Vagrant and the hypervisor tools. ``stratvm doctor`` checks that they are ready.

On macOS, install the CLI with ``brew install pyt3r/tap/stratvm``. ``pipx install stratvm`` and ``uv tool install stratvm`` are the Python install paths.

.. code-block:: bash

    brew install pyt3r/tap/stratvm
    stratvm setup
    stratvm doctor
    mkdir my-lab && cd my-lab
    stratvm init


``stratvm init`` asks for the tailnet, host platform, VM name, and whether this lab has a Komodo core. It writes ``vm/inventory.toml`` with one VM. The same fields are flags, and ``--yes`` skips the prompts. ``stratvm host init`` is the same command. ``ghcr_user`` is only used when the guest logs in to GHCR with ``secrets/ghcr-token``. Create a Tailscale OAuth client that can write auth keys for ``tag:stratvm-dev``, and save its secret in ``secrets/vms/dev/tailscale.env`` as ``TS_AUTHKEY=tskey-client-...``. Then:

.. code-block:: bash

    stratvm create dev
    stratvm status
    stratvm open dev


``stratvm apply`` renders, then creates a missing local VM or updates a running one. ``--group`` limits that to one host. A second ``stratvm create dev`` refuses if that VM already exists; use ``stratvm update dev`` or ``stratvm apply``. ``stratvm host create dev`` is the same command as ``stratvm create dev``.

The guest image is ``pyt3r/stratvm`` on Docker Hub. ``stratvm init`` points a new lab at ``pyt3r/stratvm:latest``. The development build is ``ghcr.io/pyt3r/stratvm/stratvm:latest``.

How a lab is laid out
---------------------


stratvm looks for ``vm/inventory.toml`` in the current directory or a parent. Hostnames, secret files, and generated Vagrant files live in that same tree.

+------------------------------------+--------------------------------------------------------------------------+
| Path                               | Role                                                                     |
+====================================+==========================================================================+
| ``vm/inventory.toml``              | Hosts, VMs, and lab settings                                             |
+------------------------------------+--------------------------------------------------------------------------+
| ``vm/machines/<name>/``            | Generated ``profile.json`` and ``Vagrantfile``                           |
+------------------------------------+--------------------------------------------------------------------------+
| ``vm/guest/``                      | Optional overlay assembled into ``build/guest/`` and synced into each VM |
+------------------------------------+--------------------------------------------------------------------------+
| ``vm/komodo/actions.json``         | Optional lab Komodo actions, merged into the generated actions           |
+------------------------------------+--------------------------------------------------------------------------+
| ``secrets/vms/<vm>/tailscale.env`` | That guest's Tailscale OAuth client secret                               |
+------------------------------------+--------------------------------------------------------------------------+
| ``secrets/ghcr-token``             | Optional GitHub token for private GHCR images                            |
+------------------------------------+--------------------------------------------------------------------------+


``stratvm render`` writes every profile and assembles ``build/guest/`` from the package assets plus the lab overlay. ``stratvm init`` refuses to overwrite an existing inventory. Without ``--tailnet`` it writes the placeholder ``replace-with-tailnet``. The starter sets ``box_url`` to the mirrored Debian parent catalog, so a new lab does not need the closed Vagrant registry.

Inventory
---------


A one-VM lab needs ``[lab]``, one ``[hosts.<name>]``, and one ``[[vms]]`` block. ``core_vm`` and ``registry_vm`` are optional. Add them when you want an admin guest with Komodo or a private registry.

When ``core_vm`` is set and no other VM can take stacks, that core VM is listed in ``KOMODO_STACK_SERVERS``. Guest update then deploys the listed stacks onto the core VM after Periphery is recreated and Komodo reports that server as Ok. A lab with other app VMs still deploys stacks only onto those guests. Without ``secrets/ghcr-token``, the stack config leaves the GHCR registry account empty.

A lab can add Komodo actions in ``vm/komodo/actions.json``. ``stratvm render`` merges that file into ``vm/guest/komodo/actions.json``. Lab actions can reuse the generated ``run``, ``wait``, and ``running`` scripts. Names that start with ``stratvm-``, and names that repeat a generated action or procedure, are rejected. With no lab file, the generated actions stay as they are.

.. code-block:: toml

    [lab]
    title = "stratvm"
    tailnet = "your-tailnet"
    stratvm_image = "pyt3r/stratvm:latest"
    stratvm_source = "ghcr"
    image_source = "ghcr"
    box = "debian/trixie64"
    box_version = "13.20260519.1"
    box_url = "https://pyt3r.github.io/stratvm/boxes/debian/trixie64.json"
    public_boxes = "https://pyt3r.github.io/stratvm/boxes"
    ghcr_domain = "ghcr.io"
    ghcr_user = "replace-with-github-user"   # used only with secrets/ghcr-token
    name_prefix = "stratvm"

    [hosts.local]
    platform = "darwin"   # or "linux"

    [[vms]]
    name = "dev"
    role = "dev"
    host = "local"
    order = 10
    sync = "copy"         # "mount" shares the lab tree with the guest
    cpus = 2
    memory = 2048


Tailscale hostnames are ``{name_prefix}-{vm}``. Tags are ``{name_prefix}-{role}``, one tag per role. A VM with no ``box_version`` floats to the latest catalog version.

Neutral defaults apply when the inventory omits them: prefix, box namespace, image namespace, and guest slug ``stratvm``, work directory ``/work/stratvm``, and compose project ``stratvm``. A lab that needs other names pins ``title``, ``box_namespace``, ``image_namespace``, ``[guest]``, ``[tailscale]``, and ``refresh = true`` on the images that ``host refresh`` rebuilds.

``[[python]]`` and ``[[images]]`` name the packages and images that ``host publish``, ``release``, and ``refresh`` build. A new lab does not publish packages, so the starter inventory omits ``[[python]]``. The starter inventory sets ``image_source`` and ``stratvm_source`` to ``ghcr``, so a new lab pulls public images. Set both to ``registry`` to publish wheels and images on the lab registry VM.

Secrets
-------


Auth keys and tokens live in ``secrets/``, which is gitignored. Inventory holds names, tags, and non-secret settings, never ``TS_AUTHKEY`` or ``ghcr-token``.

Each guest needs ``secrets/vms/<vm>/tailscale.env`` with ``TS_AUTHKEY=tskey-client-...``. That client can write auth keys for that guest's tag only. ``stratvm setup`` does not write those secrets.

``stratvm tailscale-client <vm>`` adds the guest tag to the tailnet policy and writes that secret. It reads a provisioning client from ``secrets/tailscale.env`` (``TS_APIKEY``, or ``TS_CLIENTID`` and ``TS_AUTHKEY``). ``--dry-run`` prints the policy diff and stops.

``secrets/ghcr-token`` is only for private GHCR images. Without it, guests pull public images and skip the GHCR login.

Compatibility
-------------


macOS uses Vagrant, QEMU, and ``vagrant-qemu`` 0.8.0. Debian or Ubuntu uses Vagrant, QEMU, libvirt, the ``libvirt`` group, and ``vagrant-libvirt`` 0.12.2. Guests are amd64 Debian. They run at full speed on Intel or AMD. On Apple Silicon, QEMU emulates that amd64 guest, so boot and app start are slower. The same box still boots. arm64 boxes are not supported.

Pull-request CI runs the Python unit tests and a guest-image ``--help`` check. Box boot tests run in the release workflow, and only when the runner has ``/dev/kvm``.

Commands
--------


``stratvm doctor`` and ``stratvm setup`` run in any directory. Other host commands run from the lab checkout. Guest commands run inside a VM, usually through ``stratvm update`` or the matching host wrapper.

+-----------------------------------------------------------------------------------+--------------------------------------------------------------------------------------------------+
| Command                                                                           | What it does                                                                                     |
+===================================================================================+==================================================================================================+
| ``stratvm doctor``                                                                | Check that this machine can create a VM                                                          |
+-----------------------------------------------------------------------------------+--------------------------------------------------------------------------------------------------+
| ``stratvm setup``                                                                 | Install or configure host tools. ``stratvm setup tailscale`` is the Tailscale subset             |
+-----------------------------------------------------------------------------------+--------------------------------------------------------------------------------------------------+
| ``stratvm init``                                                                  | Write a one-VM starter inventory                                                                 |
+-----------------------------------------------------------------------------------+--------------------------------------------------------------------------------------------------+
| ``stratvm apply``                                                                 | Render, then create missing local VMs or update running ones. ``--group`` limits it to one host  |
+-----------------------------------------------------------------------------------+--------------------------------------------------------------------------------------------------+
| ``stratvm create``, ``update``, ``start``, ``stop``, ``restart``, ``delete <vm>`` | Lifecycle for one VM. ``--group <host>`` runs the same verb on that host's VMs                   |
+-----------------------------------------------------------------------------------+--------------------------------------------------------------------------------------------------+
| ``stratvm open <vm>``                                                             | SSH into the guest                                                                               |
+-----------------------------------------------------------------------------------+--------------------------------------------------------------------------------------------------+
| ``stratvm status``                                                                | Show VM state, Tailscale, and guest apps on this machine                                         |
+-----------------------------------------------------------------------------------+--------------------------------------------------------------------------------------------------+
| ``stratvm view``                                                                  | Show Vagrant state on this machine                                                               |
+-----------------------------------------------------------------------------------+--------------------------------------------------------------------------------------------------+
| ``stratvm render``                                                                | Rewrite profiles and assemble the guest tree                                                     |
+-----------------------------------------------------------------------------------+--------------------------------------------------------------------------------------------------+
| ``stratvm pull-images <vm>``                                                      | Pull images in a running guest                                                                   |
+-----------------------------------------------------------------------------------+--------------------------------------------------------------------------------------------------+
| ``stratvm update-containers <vm>``                                                | Pull, then recreate containers whose image id changed                                            |
+-----------------------------------------------------------------------------------+--------------------------------------------------------------------------------------------------+
| ``stratvm tailscale-client <vm>``                                                 | Provision that guest's Tailscale OAuth client                                                    |
+-----------------------------------------------------------------------------------+--------------------------------------------------------------------------------------------------+
| ``stratvm guest update --vm <vm>``                                                | Bring the guest stack up: Tailscale, then the role's Compose services                            |
+-----------------------------------------------------------------------------------+--------------------------------------------------------------------------------------------------+


``stratvm host <command>`` is the same as ``stratvm <command>`` for those host verbs. Lab commands such as ``gate``, ``hook``, and ``internal`` stay available and stay out of the short help.

Boxes
-----


``stratvm host box package <base|agent>`` downloads the parent, builds a box with the same path as the public release, and publishes it on the lab's registry VM as ``MAJOR.MINOR.<stamp>.dev``. ``stratvm host box build <base|agent> --version MAJOR.MINOR.STAMP --output FILE`` only writes the file and needs no registry. The agent also needs ``--parent`` with the base box file. ``--image`` picks the stratvm image to pull into the box.

When ``public_boxes`` is set, Vagrant prefers that catalog and falls back to the registry catalog. ``stratvm host registry backup`` copies the last 3 public box, image, and wheel releases onto the registry and leaves ``.dev`` builds in place.
