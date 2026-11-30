# Deploy on a Raspberry Pi

Use a Raspberry Pi 5 (4 GB) running Raspberry Pi OS 64-bit, its official PSU and high-endurance SD or NVMe storage. Provide a battery-backed clock or confirm another reliable time source across cold boots with WAN disconnected. Back up the Zigbee network and keep spare storage for recovery exercises. The reference network uses a SMLIGHT SLZB-06M (Ember adapter) over wired Ethernet. Put the Pi, PoE switch or injector, router, and siren supply on the UPS.

## Accounts and files

Install the distro Mosquitto 2.x service and `mosquitto-clients`. Create separate system users `ostiary` and `zigbee2mqtt`, each with a same-name primary group. Install Ostiary in `/opt/ostiary/.venv` with `/opt/ostiary/.venv/bin/pip install /opt/ostiary` after creating the venv with Python 3.11+. Keep executable directories and the venv administrator-owned. Use the example at the repository root to create `/etc/ostiary/config.yaml`. Give the service read access to the config and place its required secrets in `/etc/ostiary/ostiary.env`, owned by `ostiary`, mode `0600`, in a root-owned directory. Set the config's database and socket paths to `/var/lib/ostiary/ostiary.sqlite3` and `/run/ostiary/control.sock`.

The unit creates private state storage and an `ostiary:ostiary` runtime directory. Add only trusted alarm operators to group `ostiary` to allow CLI control via the Unix socket. A new login is required after changing group membership. Users who can disarm must also be able to reach the socket when WAN and MQTT are offline.

## Broker and Zigbee2MQTT

1. On a **dedicated broker**, install `mosquitto.conf` as `/etc/mosquitto/mosquitto.conf` and `mosquitto.acl` as `/etc/mosquitto/ostiary.acl`. On a shared broker, integrate deliberately; the standalone example defines a listener and broker-wide authentication policy. Keep the ACL administrator-owned and readable by the broker.
2. For a **new** password database, run `sudo mosquitto_passwd -c /etc/mosquitto/ostiary.passwd zigbee2mqtt`, then `sudo mosquitto_passwd /etc/mosquitto/ostiary.passwd ostiary`. The utility prompts without exposing a password on the command line. The `-c` switch replaces an existing database; omit it when a file exists. Use different passwords for each principal. Set owner/group `root:mosquitto` and mode `0640`. Provision `ostiary-controller` only if using signed MQTT arming.
3. Install a known Zigbee2MQTT release under `/opt/zigbee2mqtt` following the upstream Linux installation steps. Check the release's Node and pnpm versions. The sample unit assumes `/usr/bin/node` and a built installation with `index.js`. Use a dedicated data directory `/var/lib/zigbee2mqtt`, owned by `zigbee2mqtt` and mode `0700`. [Zigbee2MQTT installation](https://www.zigbee2mqtt.io/guide/installation/01_linux.html)
4. Stop Zigbee2MQTT before editing its generated `configuration.yaml`. Merge `zigbee2mqtt.example.yaml`, supply the SLZB-06M's LAN address, and place the broker password at key `mqtt_password` in `secret.yaml` in the data directory, owned by `zigbee2mqtt` with mode `0600`. Keep Zigbee network keys and backups private. Restrict the serial-over-LAN interface to the Zigbee2MQTT host on a trusted network. Keep pairing closed outside deliberate device enrollment. [MQTT configuration](https://www.zigbee2mqtt.io/guide/configuration/mqtt.html)
5. Match each enrolled device's IEEE address to a stable friendly name in Zigbee2MQTT and to a configured device in Ostiary. The ACL assumes `front_door`, `hall_motion`, and `hall_siren`. When adding devices, grant the alarm user read access to the specific new state and availability topics. Only the siren needs a `/set` write grant. Enable `last_seen`, availability, and changed-attribute reports as in the example. Confirm reports for the candidate hardware against the device profiles.
6. Copy `ostiary.service` and `zigbee2mqtt.service` to `/etc/systemd/system/`, run `sudo systemctl daemon-reload`, start or restart Mosquitto with the new ACL, then `sudo systemctl enable --now mosquitto zigbee2mqtt ostiary`. Inspect `journalctl -u mosquitto -u zigbee2mqtt -u ostiary -b`. Confirm the broker listens only on `127.0.0.1:1883`, uncredentialed clients are refused, and `/opt/ostiary/.venv/bin/ostiary status` responds under an authorized operator login. Open and close one contact and check that the reported state changes.

## Disarm and notifications

Mount the Pi and GPIO input wiring inside a protected area. Use a normally open momentary key switch wired from the configured BCM GPIO pin to ground; the input uses a pull-up. Install `gpiozero` with the `gpio` project extra and use the Raspberry Pi OS `lgpio` backend. If using the distro's `python3-lgpio`, create the project venv with the distro Python and `--system-site-packages` so the binding is importable. Confirm the service account can read/write its `/dev/gpiochip*` device via group `gpio`, add `SupplementaryGroups=gpio` and `Environment=GPIOZERO_PIN_FACTORY=lgpio` to an `ostiary.service` drop-in under `[Service]`, reload and restart. Check a real press locally before relying on this control.

The default notification URL expects a self-hosted ntfy instance on `127.0.0.1:2586`. For a dedicated instance, set `listen-http: "127.0.0.1:2586"`, `auth-file` to an ntfy-writable private database, and `auth-default-access: "deny-all"` in its server config. Create an ordinary publisher with write-only access to `ostiary-primary` and `ostiary-secondary`, issue its access token for Ostiary's `NTFY_TOKEN`, and grant each recipient read-only access to their topic. A topic name alone grants no access with deny-all. Set the ntfy `base-url` to its HTTPS address reachable from enrolled phones. If co-hosting, it can have a separate tailnet Serve listener, for example `sudo tailscale serve --bg --https=8443 http://127.0.0.1:2586`. Configure each phone with that ntfy server and its own account. Check notification receipt with the app backgrounded and the screen locked: instant iOS delivery from self-hosted ntfy requires upstream APNs forwarding, which is a separate privacy/availability choice. [ntfy configuration](https://docs.ntfy.sh/config/)

Keep the acknowledgement HTTP listener on loopback and publish it to authorized tailnet devices using Tailscale Serve. Run `sudo tailscale serve --bg http://127.0.0.1:8391` for the sample acknowledgement port. Configure the resulting tailnet HTTPS URL as the public acknowledgement base. Use tailnet-only Serve (with public Funnel disabled). Set tailnet access rules for the intended recipients and verify the button on each phone while connected to the tailnet. Confirm the URL through `tailscale serve status`. Tailscale SSH with a local operator account permits remote CLI administration. [Tailscale Serve](https://tailscale.com/kb/1312/serve)

## Hardware acceptance

The profiles in [device-profiles.md](device-profiles.md) identify candidates. Use the [physical release checklist](../tests/physical/README.md) on the actual installation and retain the signed-off record. Leave the siren disabled until the installed unit passes its isolated cutoff test.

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
