vmboot
======

vmboot turns one inventory file into a small lab of Vagrant VMs. Each guest is Debian with Docker. vmboot joins it to your Tailscale tailnet and keeps its containers current.

On the machine that owns a VM, ``vmboot host`` wraps Vagrant. Inside the guest, ``vmboot guest`` runs Docker Compose. An admin VM with `Komodo <https://komo.do>`_ and a private registry VM are optional.

The guests are amd64. They run at full speed on an Intel or AMD host, and slowly under emulation elsewhere.


.. badges

.. list-table::
    :stub-columns: 1
    :widths: 10 90

    * - tests
      - |build| |coverage|
    * - package
      - |version| |platform|
    * - image
      - |dockerhub| |ghcr|
    * - boxes
      - |basebox| |agentbox|

.. |build| image:: https://github.com/pyt3r/stratum-vmboot/actions/workflows/ci.yml/badge.svg
    :alt: Build
    :target: `GitHub Actions`_

.. |coverage| image:: https://img.shields.io/endpoint?url=https://pyt3r.github.io/stratum-vmboot/coverage.json
    :alt: Coverage
    :target: `GitHub Actions`_

.. |version| image:: https://img.shields.io/pypi/v/vmboot
    :alt: Version
    :target: `PyPI`_

.. |platform| image:: https://img.shields.io/pypi/pyversions/vmboot
    :alt: Python
    :target: `PyPI`_

.. |dockerhub| image:: https://img.shields.io/docker/v/pyt3r/vmboot?label=docker%20hub
    :alt: Docker Hub
    :target: `Docker Hub`_

.. |ghcr| image:: https://img.shields.io/badge/ghcr.io-pyt3r%2Fstratum--vmboot%2Fvmboot-blue
    :alt: GHCR
    :target: `GHCR`_

.. |basebox| image:: https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fpyt3r.github.io%2Fstratum-vmboot%2Fboxes%2Fstratum%2Fbase.json&query=%24.versions%5B0%5D.version&label=stratum%2Fbase
    :alt: stratum/base
    :target: `base catalog`_

.. |agentbox| image:: https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fpyt3r.github.io%2Fstratum-vmboot%2Fboxes%2Fstratum%2Fagent.json&query=%24.versions%5B0%5D.version&label=stratum%2Fagent
    :alt: stratum/agent
    :target: `agent catalog`_

.. end badges

.. links

.. _GitHub Actions: https://github.com/pyt3r/stratum-vmboot/actions
.. _PyPI: https://pypi.org/project/vmboot/
.. _Docker Hub: https://hub.docker.com/r/pyt3r/vmboot
.. _GHCR: https://github.com/pyt3r/stratum-vmboot/pkgs/container/stratum-vmboot%2Fvmboot
.. _base catalog: https://pyt3r.github.io/stratum-vmboot/boxes/stratum/base.json
.. _agent catalog: https://pyt3r.github.io/stratum-vmboot/boxes/stratum/agent.json

.. end links


Requirements
------------

- `Vagrant <https://developer.hashicorp.com/vagrant/install>`_
- Python 3.12 or newer
- A Tailscale account
- macOS: ``brew install qemu`` and ``vagrant plugin install vagrant-qemu --plugin-version 0.8.0``
- Linux: ``sudo apt-get install -y qemu-system-x86 libvirt-daemon-system libvirt-clients``, membership in the ``libvirt`` group, and ``vagrant plugin install vagrant-libvirt --plugin-version 0.12.2``

Quick start
-----------

.. code-block:: bash

    pip install vmboot
    mkdir my-lab && cd my-lab
    vmboot init

``vmboot init`` asks for the tailnet, host platform, VM name, and whether this lab has a Komodo core. It writes ``vm/inventory.toml``. The same fields are flags: ``--tailnet``, ``--platform``, ``--vm``, ``--core`` or ``--no-core``, and ``--yes`` to skip the prompts. ``vmboot host init`` is the same command. ``ghcr_user`` is the GitHub username for a GHCR login. The starter pulls public images, so that placeholder can stay until you add ``secrets/ghcr-token`` for a private image.

The starter guest joins the tailnet as ``vmboot-dev`` and uses the tag ``tag:vmboot-dev``. In the Tailscale admin console, create an OAuth client that can write auth keys for that tag. Save the client secret in ``secrets/vms/dev/tailscale.env``:

.. code-block:: bash

    mkdir -p secrets/vms/dev
    printf 'TS_AUTHKEY=tskey-client-...\n' > secrets/vms/dev/tailscale.env

Then create the VM:

.. code-block:: bash

    vmboot create dev

``vmboot apply`` renders the lab, then creates a missing local VM or updates a running one. Show Vagrant state with ``vmboot view``, or open a shell in the guest with ``vmboot open dev``. The guest is also on the tailnet as ``vmboot-dev``. ``vmboot host`` remains an alias for these commands.

A GitHub token in ``secrets/ghcr-token`` is only needed when the inventory names a private GHCR image. Public images, including ``pyt3r/vmboot:latest``, pull without that file.

The inventory, secret layout, and command list are in `vmboot-package/README.rst <vmboot-package/README.rst>`_.

Worked labs live in `stratum-examples <https://github.com/pyt3r/stratum-examples>`_. The first one boots a personal notes server on one VM.

Everyday commands
-----------------

+------------------------------------------------+--------------------------------------------------------------+
| Command                                        | What it does                                                 |
+================================================+==============================================================+
| ``vmboot init``                                | Write a one-VM starter inventory                             |
+------------------------------------------------+--------------------------------------------------------------+
| ``vmboot apply``                               | Render, then create missing local VMs or update running ones |
+------------------------------------------------+--------------------------------------------------------------+
| ``vmboot create <vm>``                         | Create the VM, install Docker, and join the tailnet          |
+------------------------------------------------+--------------------------------------------------------------+
| ``vmboot update <vm>``                         | Sync files and bring the guest stack up to date              |
+------------------------------------------------+--------------------------------------------------------------+
| ``vmboot start <vm>`` / ``stop`` / ``restart`` | Power the VM                                                 |
+------------------------------------------------+--------------------------------------------------------------+
| ``vmboot delete <vm>``                         | Destroy the VM                                               |
+------------------------------------------------+--------------------------------------------------------------+
| ``vmboot open <vm>``                           | SSH into the guest                                           |
+------------------------------------------------+--------------------------------------------------------------+
| ``vmboot view``                                | Show Vagrant state for VMs on this machine                   |
+------------------------------------------------+--------------------------------------------------------------+

Published artifacts
-------------------

+-------------------+---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------+
| Published as      | Where                                                                                                                                                                                                                                                                     |
+===================+===========================================================================================================================================================================================================================================================================+
| Command line tool | ``vmboot`` on PyPI                                                                                                                                                                                                                                                        |
+-------------------+---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------+
| Guest image       | ``pyt3r/vmboot`` on Docker Hub. ``latest`` is the newest release and ``main`` is the development build                                                                                                                                                                    |
+-------------------+---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------+
| Vagrant boxes     | ``stratum/base`` and ``stratum/agent``, versioned ``MAJOR.MINOR.<UTC stamp>``. Catalogs: ``https://pyt3r.github.io/stratum-vmboot/boxes/stratum/base.json`` and ``https://pyt3r.github.io/stratum-vmboot/boxes/stratum/agent.json``. Box files are GitHub release assets. |
+-------------------+---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------+

Use the boxes on their own
--------------------------

``stratum/base`` is Debian 13 with Docker and vmboot. ``stratum/agent`` adds the guest images, already pulled. These boxes are not on Vagrant Cloud. Open the `base catalog <https://pyt3r.github.io/stratum-vmboot/boxes/stratum/base.json>`_ or `agent catalog <https://pyt3r.github.io/stratum-vmboot/boxes/stratum/agent.json>`_ to see every published version, or open a `GitHub release <https://github.com/pyt3r/stratum-vmboot/releases>`_ to download the ``.box`` file.

.. code-block:: ruby

    Vagrant.configure("2") do |config|
      config.vm.box = "stratum/agent"
      config.vm.box_url = "https://pyt3r.github.io/stratum-vmboot/boxes/stratum/agent.json"
    end

The boxes carry Vagrant's standard insecure key, which Vagrant replaces on first boot. Each VM creates its own SSH host keys and machine ID.

License
-------

`MIT <LICENSE>`_
