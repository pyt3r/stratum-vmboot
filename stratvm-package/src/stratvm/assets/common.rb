# Shared Vagrant configuration. Guest provider settings stay in configure.
# The builder has its own provider block. QEMU is declared first on macOS and
# libvirt is declared first on Linux. Vagrant uses the first usable provider.

require "json"

module Stratvm
  def self.root
    File.expand_path("../..", __dir__)
  end

  def self.profile_path
    File.join(Dir.pwd, "profile.json")
  end

  def self.profile
    path = profile_path
    unless File.file?(path)
      raise "Missing #{path}. Run stratvm host render."
    end
    JSON.parse(File.read(path))
  end

  def self.guest
    profile["guest"] || {}
  end

  def self.work_dir
    guest["work_dir"] || profile["work_dir"] || "/work/stratvm"
  end

  def self.generated_guest
    guest["generated"] || "/opt/stratvm-generated"
  end

  def self.secrets_guest
    guest["secrets"] || "/opt/stratvm-secrets"
  end

  def self.overlay_guest
    guest["overlay"] || "/opt/stratvm-overlay"
  end

  def self.ghcr_token_guest
    guest["ghcr_token"] || "/opt/stratvm-ghcr-token"
  end

  def self.guest_dir
    profile["guest_dir"] || File.join(root, "build", "guest")
  end

  def self.bootstrap_path
    profile["bootstrap_path"] || File.join(__dir__, "bootstrap.sh")
  end

  def self.bootstrap_env(_name = nil)
    data = profile["bootstrap"] || {}
    env = {}
    data.each { |key, value| env[key] = value }
    env
  end

  # nil when there is no usable token. A public image pulls without one.
  def self.ghcr_token_path
    path = profile["ghcr_token"]
    return nil unless path && File.file?(path)

    token = File.read(path).gsub(/\s+/, "")
    return nil if token.empty? || token == "replace-with-github-token"

    path
  end

  def self.configure(config)
    data = profile
    name = data["name"]
    sync = data["sync"].to_sym
    cpus = data["cpus"]
    memory = data["memory"]
    box = data["box"]
    config.vm.box = box
    version = data["box_version"].to_s
    if version.empty?
      config.vm.box_check_update = data["box_check_update"] ? true : false
    else
      config.vm.box_version = version
      config.vm.box_check_update = false
    end
    url = data["box_url"].to_s
    config.vm.box_url = url unless url.empty?
    config.vm.hostname = data["hostname"] || name
    config.vm.synced_folder ".", "/vagrant", disabled: true

    entries = share_entries(data, sync)
    providers(config, cpus: cpus, memory: memory, shares: sync == :mount ? entries : [])
    if sync == :mount
      if Vagrant::Util::Platform.darwin?
        config.vm.provision "mounts",
          type: "shell",
          inline: mount_script(entries),
          run: "always"
      else
        entries.each do |host, guest, _tag|
          config.vm.synced_folder host, guest, type: "9p", accessmode: "mapped"
        end
      end
    else
      entries.each do |host, guest, _tag|
        config.vm.synced_folder host, guest, type: "rsync"
      end
    end

    config.vm.provision "bootstrap",
      type: "shell",
      path: bootstrap_path,
      env: bootstrap_env(name),
      run: "once"
    config.vm.provision "stratvm",
      type: "shell",
      inline: "stratvm guest update --vm #{name}",
      run: "always"
  end

  # Throwaway VM. stratvm sets STRATVM_BUILD_* and then packages the disk.
  # The GHCR token, when there is one, is uploaded for the pull and removed
  # before packaging. The box keeps Vagrant's standard key, which Vagrant
  # replaces on first boot, and it carries no SSH host keys or machine ID.
  # No generated env or overlay.
  def self.builder(config)
    data = profile
    parent = ENV.fetch("STRATVM_BUILD_PARENT")
    parent_url = ENV.fetch("STRATVM_BUILD_PARENT_URL", "")
    parent_version = ENV.fetch("STRATVM_BUILD_PARENT_VERSION", "")
    layer = ENV.fetch("STRATVM_BUILD_LAYER")
    unless %w[base vm].include?(layer)
      raise "STRATVM_BUILD_LAYER must be base or vm"
    end

    config.vm.box = parent
    config.vm.box_url = parent_url unless parent_url.empty?
    config.vm.box_version = parent_version unless parent_version.empty?
    config.vm.box_check_update = false
    config.ssh.insert_key = false
    prefix = data["name_prefix"] || "stratvm"
    config.vm.hostname = "#{prefix}-builder"
    config.vm.synced_folder ".", "/vagrant", disabled: true

    providers(config, cpus: 2, memory: 2048, shares: [])

    source = (data["bootstrap"] || {})["STRATVM_SOURCE"]
    stratvm_src = data["stratvm_src"]
    if layer == "base" && source == "mount"
      config.vm.synced_folder stratvm_src, "/opt/stratvm-src", type: "rsync"
    end

    token_guest = ghcr_token_guest
    token_tmp = "/tmp/#{File.basename(token_guest)}"
    pat = layer == "base" && source == "ghcr" ? ghcr_token_path : nil
    if pat
      config.vm.provision "ghcr-token",
        type: "file",
        source: pat,
        destination: token_tmp
      config.vm.provision "ghcr-token-install",
        type: "shell",
        env: {
          "STRATVM_GHCR_TOKEN" => token_guest,
          "STRATVM_GHCR_TMP" => token_tmp
        },
        inline: <<~'SH'
          set -eu
          install -m 600 -o root -g root "$STRATVM_GHCR_TMP" "$STRATVM_GHCR_TOKEN"
          rm -f "$STRATVM_GHCR_TMP"
        SH
    end

    if layer == "base"
      config.vm.provision "bootstrap",
        type: "shell",
        path: data["bootstrap_path"] || bootstrap_path,
        env: bootstrap_env("builder"),
        run: "once"
    else
      guest_tree = data["guest_dir"] || guest_dir
      work = work_dir
      layout = data["guest"] || {}
      config.vm.synced_folder guest_tree, work, type: "rsync"
      profiles = Array(data["compose_profiles"]).map { |item| "--profile #{item}" }.join(" ")
      config.vm.provision "pull",
        type: "shell",
        env: {
          "TS_HOSTNAME" => "#{prefix}-builder",
          "TS_AUTHKEY" => "placeholder",
          "TS_TAG" => "placeholder",
          "PERIPHERY_CORE_ADDRESS" => "ws://127.0.0.1:9120",
          "STRATVM_WORK" => work,
          "COMPOSE_PROJECT_NAME" => layout["compose_project"] || "stratvm",
          "KOMODO_TITLE" => layout["title"] || data["title"] || "stratvm",
          "STRATVM_WORK" => work,
          "STRATVM_BOXES" => layout["boxes"] || "/srv/stratvm-boxes",
          "STRATVM_PACKAGES" => layout["packages"] || "/srv/stratvm-packages",
          "STRATVM_IMAGES" => layout["images"] || "/srv/stratvm-images"
        },
        inline: <<~SH
          set -eu
          cd "$STRATVM_WORK/docker-admin"
          docker compose #{profiles} pull
        SH
    end

    config.vm.provision "cleanup",
      type: "shell",
      env: { "STRATVM_GHCR_TOKEN" => token_guest },
      inline: <<~'SH'
        set -eu
        apt-get clean
        if command -v docker >/dev/null 2>&1; then
          docker logout ghcr.io >/dev/null 2>&1 || true
        fi
        rm -rf /var/lib/apt/lists/* /root/.docker "$STRATVM_GHCR_TOKEN" /work /opt/stratvm-src
        if [ -d /var/log ]; then
          find /var/log -type f -exec truncate -s 0 {} + || true
        fi
        if command -v docker >/dev/null 2>&1; then
          docker image prune -f || true
        fi
        cat > /etc/systemd/system/stratvm-ssh-host-keys.service <<'UNIT'
        [Unit]
        Description=Create missing SSH host keys
        Before=ssh.service
        ConditionPathExists=!/etc/ssh/ssh_host_ed25519_key

        [Service]
        Type=oneshot
        ExecStart=/usr/bin/ssh-keygen -A

        [Install]
        WantedBy=ssh.service
        UNIT
        systemctl daemon-reload
        systemctl enable stratvm-ssh-host-keys.service
        rm -f /etc/ssh/ssh_host_* /var/lib/dbus/machine-id /var/lib/systemd/random-seed
        truncate -s 0 /etc/machine-id
        sync
        if ! fstrim -av; then
          dd if=/dev/zero of=/zero.fill bs=1M status=none || true
          rm -f /zero.fill
          sync
        fi
      SH
  end

  def self.providers(config, cpus:, memory:, shares:)
    qemu = proc do
      config.vm.provider "qemu" do |qe|
        qemu_provider(qe, cpus, memory, shares)
      end
    end
    libvirt = proc do
      config.vm.provider "libvirt" do |lv|
        libvirt_provider(lv, cpus, memory)
      end
    end
    if Vagrant::Util::Platform.darwin?
      qemu.call
      libvirt.call
    else
      libvirt.call
      qemu.call
    end
  end

  def self.qemu_provider(qe, cpus, memory, shares)
    qe.arch = "x86_64"
    qe.smp = cpus.to_s
    qe.memory = "#{memory}M"
    qe.ssh_auto_correct = true
    qe.extra_drive_args = "discard=unmap"
    return if shares.empty?

    qe.extra_qemu_args = shares.flat_map do |host, _guest, tag|
      [
        "-virtfs",
        "local,path=#{host},mount_tag=#{tag},security_model=mapped,id=#{tag}"
      ]
    end
  end

  def self.libvirt_provider(lv, cpus, memory)
    lv.cpus = cpus
    lv.memory = memory
    # "none" also drops the video device, and the Debian boot loader then resets
    # in a loop on Ubuntu 24.04. VNC listens on this machine only.
    lv.graphics_type = "vnc"
    lv.graphics_ip = "127.0.0.1"
    lv.disk_driver :discard => "unmap"
  end

  def self.share_entries(data, sync)
    entries = [[data["guest_dir"], work_dir, "work"]]
    generated = data["generated_dir"]
    if generated && File.directory?(generated)
      entries << [generated, generated_guest, "generated"]
    end
    secrets = data["secrets_dir"]
    if secrets && File.directory?(secrets)
      entries << [secrets, secrets_guest, "secrets"]
    end
    overlay = data["overlay_dir"]
    if overlay && File.directory?(overlay)
      if sync == :mount
        raise "#{data["name"]} uses a shared folder, so it cannot also overlay files"
      end
      entries << [overlay, overlay_guest, "overlay"]
    end
    source = (data["bootstrap"] || {})["STRATVM_SOURCE"]
    if source == "mount"
      entries << [data["stratvm_src"], "/opt/stratvm-src", "stratvm"]
    end
    entries
  end

  def self.mount_script(entries)
    lines = ["set -eu", "modprobe 9pnet_virtio 2>/dev/null || true"]
    entries.each do |_host, guest, tag|
      quoted = "'" + guest + "'"
      lines << "mkdir -p #{quoted}"
      lines << "if ! mountpoint -q #{quoted}; then"
      lines << "  mount -t 9p -o trans=virtio,version=9p2000.L,msize=104857600 #{tag} #{quoted}"
      lines << "fi"
    end
    lines.join("\n") + "\n"
  end
end
