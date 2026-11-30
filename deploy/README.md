# Deploy on a Raspberry Pi

Use a Raspberry Pi 5 (4 GB) running Raspberry Pi OS 64-bit, its official PSU and high-endurance SD or NVMe storage. Provide a battery-backed clock or confirm another reliable time source across cold boots with WAN disconnected. Back up the Zigbee network and keep spare storage for recovery exercises. The reference network uses a SMLIGHT SLZB-06M (Ember adapter) over wired Ethernet. Put the Pi, PoE switch or injector, router, and siren supply on the UPS.

## Install the beta archive

These instructions are for a fresh 64-bit Raspberry Pi OS installation with Python 3.11+ and an ordinary administrator login with sudo. Initial setup needs internet access. For an existing alarm, first follow the [backup and update procedure](../docs/homeowner.md#preserve-the-system-before-an-update-or-failure).

Download the **v0.2.0b1** source archive from the project's GitHub prerelease. The commands below fetch that exact tag and install its keypad dependencies, systemd units and accompanying documentation. The source zip on the same release contains the same files. [Release and source archives](https://github.com/jeffhudesman/ostiary/releases/tag/v0.2.0b1)

```sh
(
  set -eu
  sudo apt-get update
  sudo apt-get install -y ca-certificates curl python3-venv python3-dev \
    build-essential linux-libc-dev python3-lgpio mosquitto mosquitto-clients
  stage=$(mktemp -d)
  curl --fail --location --proto '=https' --output "$stage/ostiary.tar.gz" \
    https://github.com/jeffhudesman/ostiary/archive/refs/tags/v0.2.0b1.tar.gz
  mkdir "$stage/source"
  tar -xzf "$stage/ostiary.tar.gz" --strip-components=1 -C "$stage/source"
  cd "$stage/source"
  test -f deploy/ostiary.service
  test -f tests/physical/README.md
  # mkdir fails if a previous installation exists.
  sudo mkdir -m 0755 /opt/ostiary
  sudo cp -R . /opt/ostiary/
  sudo chown -R root:root /opt/ostiary
  sudo /usr/bin/python3 -m venv --system-site-packages /opt/ostiary/.venv
  sudo /opt/ostiary/.venv/bin/pip install '/opt/ostiary[keypad]'
  /opt/ostiary/.venv/bin/ostiary --version
  /opt/ostiary/.venv/bin/ostiary --help
  sudo install -m 0644 deploy/ostiary.service deploy/zigbee2mqtt.service /etc/systemd/system/
  sudo systemctl daemon-reload
)
```

Check that the command prints `ostiary 0.2.0b1`. For the guide's remaining commands, use `export PATH="/opt/ostiary/.venv/bin:$PATH"` in your operator shell or use the full executable path. All example files are now available under `/opt/ostiary`.

## Accounts and files

Create dedicated system accounts with same-name groups. Give trusted operators membership of `ostiary` for local CLI access. On the new Pi, run the following as the operator who will administer the alarm, then log out and back in for the group membership to take effect:

```sh
sudo adduser --system --group --no-create-home ostiary
sudo adduser --system --group --no-create-home zigbee2mqtt
sudo usermod -aG ostiary "$(id -un)"
sudo install -d -m 0750 -o root -g ostiary /etc/ostiary
```

The unit creates the private database under `/var/lib/ostiary` and the operator socket at `/run/ostiary/control.sock`. Only the administrator should be able to modify installed code, units and the site configuration.

## Broker and Zigbee2MQTT

1. Use the files under `/opt/ostiary/deploy`. On a **dedicated broker**, install `mosquitto.conf` as `/etc/mosquitto/mosquitto.conf` and `mosquitto.acl` as `/etc/mosquitto/ostiary.acl`. On a shared broker, integrate deliberately; the standalone example defines a listener and broker-wide authentication policy. Keep the ACL administrator-owned and readable by the broker.
2. For a **new** password database, run `sudo mosquitto_passwd -c /etc/mosquitto/ostiary.passwd zigbee2mqtt`, then `sudo mosquitto_passwd /etc/mosquitto/ostiary.passwd ostiary`. The utility prompts without exposing a password on the command line. The `-c` switch replaces an existing database; omit it when a file exists. Use different passwords for each principal. Set owner/group `root:mosquitto` and mode `0640`. Provision `ostiary-controller` only if using signed MQTT arming.
3. Install a known Zigbee2MQTT release under `/opt/zigbee2mqtt` following the upstream Linux installation steps. Check the release's Node and pnpm versions. The sample unit assumes `/usr/bin/node` and a built installation with `index.js`. Use a dedicated data directory `/var/lib/zigbee2mqtt`, owned by `zigbee2mqtt` and mode `0700`. [Zigbee2MQTT installation](https://www.zigbee2mqtt.io/guide/installation/01_linux.html)
4. Stop Zigbee2MQTT before editing its generated `configuration.yaml`. Merge `zigbee2mqtt.example.yaml`, supply the SLZB-06M's LAN address, and place the broker password at key `mqtt_password` in `secret.yaml` in the data directory, owned by `zigbee2mqtt` with mode `0600`. Keep Zigbee network keys and backups private. Restrict the serial-over-LAN interface to the Zigbee2MQTT host on a trusted network. Keep pairing closed outside deliberate device enrollment. [MQTT configuration](https://www.zigbee2mqtt.io/guide/configuration/mqtt.html)
5. Match each enrolled device's IEEE address to a stable friendly name in Zigbee2MQTT and to a configured device in Ostiary. The ACL assumes `front_door`, `hall_motion`, and `hall_siren`. When adding devices, grant the alarm user read access to the specific new state and availability topics. Only the siren needs a `/set` write grant. Enable `last_seen`, availability, and changed-attribute reports as in the example. Confirm reports for the candidate hardware against the device profiles.
6. Run `sudo systemctl restart mosquitto` to apply the broker config and ACL, then `sudo systemctl enable --now mosquitto zigbee2mqtt`. Inspect `journalctl -u mosquitto -u zigbee2mqtt -b`. Confirm the broker listens only on `127.0.0.1:1883` and Zigbee2MQTT reports the coordinator online. Pair and exercise the devices before launching the setup wizard.

## Disarm and notifications

For the reference door station, follow the wiring, input-device and systemd drop-in steps in the [keypad guide](keypad.md). Enroll its PIN after starting Ostiary. If adding the optional GPIO key switch, mount the Pi and switch wiring inside a protected area. Use a normally open momentary key switch wired from the configured BCM GPIO pin to ground; the input uses a pull-up. Install `gpiozero` with the `gpio` project extra and use the Raspberry Pi OS `lgpio` backend. If using the distro's `python3-lgpio`, create the project venv with the distro Python and `--system-site-packages` so the binding is importable. Confirm the service account can read/write its `/dev/gpiochip*` device via group `gpio`, add `SupplementaryGroups=gpio` and `Environment=GPIOZERO_PIN_FACTORY=lgpio` to an `ostiary.service` drop-in under `[Service]`, reload and restart. Check a real press locally before relying on this control.

Install the self-hosted [ntfy server](https://docs.ntfy.sh/install/) and [Tailscale for Linux](https://tailscale.com/download/linux), then join the Pi and recipients’ phones to your tailnet. The default notification URL expects an ntfy instance on `127.0.0.1:2586`. For a dedicated instance, set `listen-http: "127.0.0.1:2586"`, `auth-file` to an ntfy-writable private database, and `auth-default-access: "deny-all"` in its server config. Create an ordinary publisher with write-only access to `ostiary-primary` and `ostiary-secondary`, issue its access token for Ostiary's `NTFY_TOKEN`, and grant each recipient read-only access to their topic. A topic name alone grants no access with deny-all. Set the ntfy `base-url` to its HTTPS address reachable from enrolled phones. If co-hosting, it can have a separate tailnet Serve listener, for example `sudo tailscale serve --bg --https=8443 http://127.0.0.1:2586`. Configure each phone with that ntfy server and its own account. Check notification receipt with the app backgrounded and the screen locked: instant iOS delivery from self-hosted ntfy requires upstream APNs forwarding, which is a separate privacy/availability choice. [ntfy configuration](https://docs.ntfy.sh/config/)

Keep the acknowledgement HTTP listener on loopback and publish it to authorized tailnet devices using Tailscale Serve. Run `sudo tailscale serve --bg http://127.0.0.1:8391` for the sample acknowledgement port. Configure the resulting tailnet HTTPS URL as the public acknowledgement base. Use tailnet-only Serve (with public Funnel disabled). Set tailnet access rules for the intended recipients and verify the button on each phone while connected to the tailnet. Confirm the URL through `tailscale serve status`. Tailscale SSH with a local operator account permits remote CLI administration. [Tailscale Serve](https://tailscale.com/kb/1312/serve)

## Configure and start Ostiary

From a private, writable directory in the operator's home, run `/opt/ostiary/.venv/bin/ostiary setup --output household.yaml`. Supply the paired device names, the observed reporting intervals, both notification topics, and the tailnet HTTPS acknowledgement URL ending in `/ack`. Review the generated file and check the broker ACL entries match. The [wizard walkthrough](setup.md) explains each choice.

On this new installation, copy the reviewed config and create a private service-owned file for the credentials:

```sh
sudo install -o root -g ostiary -m 0640 household.yaml /etc/ostiary/config.yaml
sudo test -e /etc/ostiary/ostiary.env || sudo install -o ostiary -g ostiary -m 0600 /dev/null /etc/ostiary/ostiary.env
sudoedit /etc/ostiary/ostiary.env
```

Enter four plain `NAME=value` lines. Use the `ostiary` broker account's password for `MQTT_PASSWORD`, the publisher's ntfy token for `NTFY_TOKEN`, and independently generated random values for `MQTT_HMAC_KEY` and `ACK_HMAC_KEY` (one `openssl rand -hex 32` per key). Then start the service and check your operator login:

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now ostiary
/opt/ostiary/.venv/bin/ostiary status
/opt/ostiary/.venv/bin/ostiary doctor
```

If the socket is unavailable, inspect `systemctl status ostiary` and `journalctl -u ostiary -b`. With the wired keypad installed, enroll the household PIN with `ostiary set-pin`. Open and close a contact and confirm its state changes; run `ostiary commission` for a guided walk and two real contact confirmations.

## Hardware acceptance

Have an installer outside the project complete the [first household trial](../tests/physical/README.md#first-household-trial). The [device profiles](device-profiles.md) identify candidates. Use the [physical release checklist](../tests/physical/README.md) on the actual installation and retain the signed-off record. Leave the siren disabled until the installed unit passes its isolated cutoff test.

## Back up the alarm database

The live database can have committed changes in its WAL file. Use SQLite's online backup API to take a consistent snapshot while Ostiary keeps running. Run this on the Pi, substituting your configured database path if required:

```sh
sudo -u ostiary python3 - <<'PY'
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

os.umask(0o077)
source = Path("/var/lib/ostiary/ostiary.sqlite3")
directory = Path(tempfile.mkdtemp(prefix="backup-", dir=source.parent))
backup = directory / source.name
with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as live:
    with closing(sqlite3.connect(backup)) as copy:
        live.backup(copy)
        if copy.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise SystemExit("Database backup failed its integrity check")
print(backup)
PY
```

Copy the verified snapshot to private, encrypted backup storage on another device. It contains household activity, queued notifications and the PIN verifier. Back up the config, credentials and Zigbee2MQTT pairing data separately with restricted access.

To restore, stop Ostiary, preserve its current database directory (including WAL and SHM files), and place the verified snapshot in a fresh service-owned private directory at the configured path. Set file mode `0600`. Recovery resumes the saved alarm state, deadlines and pending notifications. Plan for siren and contact activity before starting the service. Check the local keypad PIN, current status, sensor walk test and notification delivery before returning the alarm to service.
