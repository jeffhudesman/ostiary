# Ostiary

**Beta for supervised testing.** Ostiary has been tested in software. The reference kit still needs an independent installation, a household trial, and physical verification.

Ostiary runs a home intrusion alarm on a Raspberry Pi. A Python daemon reads enrolled Zigbee2MQTT sensors through a local Mosquitto broker, operates a timed siren, and keeps alarm state and pending notifications in SQLite. The wired entry keypad, local CLI and optional protected disarm switch work without a phone. Raspberry Pi deployment requires the physical checks below.

## Try the Raspberry Pi beta

Use the **v0.2.0b1** GitHub prerelease for the trial. Its **Source code (tar.gz)** and **Source code (zip)** archives contain the program, systemd units, broker configuration, example settings and hardware checklists. The Pi guide uses the tar.gz archive on a fresh 64-bit Raspberry Pi OS installation and places the complete kit in `/opt/ostiary`. [Beta release](https://github.com/jeffhudesman/ostiary/releases/tag/v0.2.0b1) · [Install on the Pi](deploy/README.md#install-the-beta-archive)

Have someone who did not build Ostiary follow the guide with a household member. Record which steps they could complete independently, where they needed help, and the real measurements. [First household trial](tests/physical/README.md#first-household-trial)

## For the household

The disarmed entry station shows whether Home and Away are ready and names sensors that need attention. Press **+ for Home** or **− for Away**. The screen counts down, then shows the armed mode or the named zone that prevented arming. Three short tones confirm arming. One long tone means the exit check failed. While armed, the station identifies zones bypassed for this cycle. If an alarm triggers, the screen names the zone and shows why it triggered. The cause stays visible briefly after disarm. To disarm, enter your household PIN and press **Enter**. The optional wired keypad, display and buzzer run locally on the Pi. [Print the one-page household card (PDF)](docs/household-card.pdf) · [Household guide](docs/homeowner.md) · [Entry station hardware and wiring](deploy/keypad.md)

Keypad readiness, bypass reminders, alarm causes, `ostiary history`, and the printable card are available on `main` after the `v0.2.0b1` tag.

An operator can use these commands from the Pi console:

| Command | What it does |
| --- | --- |
| `ostiary setup --output household.yaml` | Guides you through naming the paired sensors and configuring the keypad and contacts, then previews the new file. |
| `ostiary set-pin` | Enrolls or changes the household PIN at a hidden prompt on the trusted operator terminal. |
| `ostiary commission` | Guides a disarmed sensor walk and asks both notification recipients to confirm a test message. |
| `ostiary doctor` | Shows current faults and what to do about each one. |
| `ostiary history` | Shows recent arming, entry, alarm and disarm events in local time. |
| `ostiary commission-record show` | Shows the installed kit's outstanding hardware checks and recorded observations. |

Install the reviewed configuration and start the daemon before running the live checks. For installation, battery or sensor replacement, backups, software updates and Pi recovery, see the [installer walkthrough](deploy/setup.md) and [maintenance instructions](docs/homeowner.md).

## Run the software checks

Use Python 3.11 or later on Linux as an ordinary user. Start Docker to include the integration tests, which launch a temporary authenticated Mosquitto broker on loopback.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[dev,gpio]'
ruff check .
mypy --strict ostiary/core
pytest -ra
```

The end-to-end test operates the installed CLI, arms a contact, interrupts the daemon while the alert destination is unavailable, and checks the recovered incident, retried push, acknowledgement and disarm. For a fast offline run after installing dependencies, use `pytest -m 'not integration'`. CI runs the full suite.

## Install and operate

Follow the [Pi installation guide](deploy/README.md) for accounts, broker ACLs, Zigbee2MQTT, ntfy, the systemd units, GPIO and Tailscale. Start with [config.example.yaml](config.example.yaml). Replace the example freshness windows with measured values, enter the phone-reachable tailnet acknowledgement URL ending in `/ack`, and configure the entry station you installed. GPIO pin numbering is BCM. The daemon reads four plain `NAME=value` lines from its service-owned, mode-0600 `/etc/ostiary/ostiary.env`:

| Name | Value to provision |
| --- | --- |
| `MQTT_PASSWORD` | Local broker password for the alarm service |
| `NTFY_TOKEN` | ntfy publishing token for both contact topics |
| `ACK_HMAC_KEY` | Independent random key for incident acknowledgements |
| `MQTT_HMAC_KEY` | Independent random key for an authorized arm controller |

Generate each signing key separately with `openssl rand -hex 32`. Use literal values in the file. Keep it out of the checkout. The service starts with `ostiaryd --config /etc/ostiary/config.yaml --env-file /etc/ostiary/ostiary.env`. Under systemd, the service creates its database in `/var/lib/ostiary` and serves the operator socket under `/run/ostiary`.

```sh
ostiary status
ostiary arm home
ostiary arm away --bypass workshop_window
ostiary disarm
```

The bypass example assumes an enrolled zone named `workshop_window`. Repeat `--bypass` for each affected zone. Operators connect through a Unix socket restricted by the OS group; the daemon records the calling UID. Remote administrators use the same CLI over Tailscale SSH. A local controller can publish a non-retained, HMAC-signed **arm** request to `ostiary/command` using `ostiary.io.mqtt.sign_arm`, a fresh `uuid4().hex` nonce, and an expiry within 60 seconds. Each nonce is consumed transactionally.

## What happens during an alarm

- **Arming.** Required zones must be closed and fresh. The CLI names open or unknown zones. A named bypass expires on disarm. The exit deadline rechecks all required zones so someone can leave and close the entry door. Arming requires a working broker and coordinator. Interior zones are active in away mode. A 24-hour tamper zone is active even when disarmed and cannot be bypassed.
- **Entry delay.** An entry contact starts one countdown. Subsequent entry and interior events preserve that deadline. An instant or tamper event triggers immediately. Loss of supervision while armed warns once per loss episode; setting `trigger_on_unknown: true` on a zone makes the loss trigger an incident.
- **Cutoff.** An incident stays triggered until disarm. The HEIMAN HS2WD-E command carries the remaining duration to the original cutoff. On reconnect after cutoff the daemon requests stop. The example disables siren commands until commissioning. Commission the keypad or protected key switch for phone-free disarm.
- **Notifications.** Self-hosted ntfy is the default. Its Acknowledge button calls an incident-specific POST over Tailscale. Acknowledgement stops further escalation for that incident while the local alarm continues. Escalation defaults to two minutes. Queued incident alerts show the original event time, incident ID, delivery reference and state at publication. A phone can receive a previously published message later. Using ntfy.sh shares notification content with that provider.
- **Recovery.** A single SQLite transaction writes the alarm snapshot, deadlines, audit and outbox. Delivery retries until ntfy confirms receipt; a crash can produce a duplicate with the same reference. The daemon evaluates overdue timers on startup. Restart or link loss invalidates old positions until a fresh report arrives. A detected backward clock jump invalidates readings, cancels pending arming and ends a pending entry delay conservatively. Supply a reliable clock through power loss.
- **Health.** Device activity drives silent-sensor warnings; a battery-only report does not establish door position. Per-sensor freshness uses the measured reporting interval plus a margin. The daemon also reports low battery, transport loss, recovery and a weekly summary. With WAN down, local sensing, arming, siren commands, GPIO disarm and audit continue while the local power chain is intact.

### Optional presence arming

Presence arming defaults to off. To enable it, set `presence.enabled: true`, list enrolled Zigbee2MQTT **presence** device names under `presence.devices`, and permit their state/availability topics in the broker ACL. The default mode is away. After observed occupancy, every configured sensor must explicitly report fresh vacancy for the configured grace period. An outage or stale report breaks the countdown. The ordinary arming checks still apply. A departure requests arming once. Presence never issues disarm. Verify coverage and actual reporting intervals before enabling this feature.

## Commission the hardware

The reference setup uses a **Raspberry Pi 5 (4 GB)** with official PSU and NVMe or high-endurance SD, a **SMLIGHT SLZB-06M** Ethernet/PoE coordinator, **Aqara door/window** and **Aqara P1 motion** sensors, and one candidate siren, the **HEIMAN HS2WD-E**. A Targus AKP10US keypad with a local OLED and buzzer provides PIN disarm. A protected GPIO switch is an optional fallback. Back up the Pi, coordinator or PoE switch, router and siren supply with the UPS.

The physical release record is pending. Measure each device's reporting interval and run the isolated siren cutoff test before enabling `siren.bench_verified`. Record WAN-disconnect behavior, actual phone delivery and measured UPS runtime on the installed hardware. See the [device profiles](deploy/device-profiles.md), [physical acceptance checklist](tests/physical/README.md), and [security guidance](SECURITY.md).
