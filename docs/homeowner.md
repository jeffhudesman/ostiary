# Living with Ostiary

Print the [one-page entry station card (PDF)](household-card.pdf). Fill in your entry delay and whom to call, then place it near the keypad. Keep your PIN off the card. Before relying on the alarm, practice leaving and returning with every person who uses that entrance.

## Everyday use

- **Before arming**, check Home and Away on the disarmed display. An active hallway motion sensor can prevent Away arming while Home is ready. If a door is open, close it. If its state is unknown, open and close it while disarmed and check the display again.
- **Leaving:** close the doors and windows, press the keypad's Away (−) key, leave during the countdown and close the entry door. Confirm the station reached Armed Away. A refusal names a door that is open or a sensor whose position is unknown. Close or test it and try again.
- **Staying home:** press Home (+) and wait for Armed Home. Entry contacts still protect the perimeter; interior motion is ignored in Home mode.
- **While armed**, check the keypad for bypassed zones. It names each zone left unprotected for this arming cycle. Disarming clears those bypasses.
- **Returning:** enter the household PIN, then press Enter before the entry countdown ends. Check for Disarmed. Backspace corrects a digit; the decimal key clears the entry. Entry tones give the countdown locally even when phones are offline.
- **Alarm sounding:** consider personal safety first. A contact's Acknowledge button records that someone has seen this incident. Local disarm ends the incident. The keypad shows the zone and what triggered the alarm, even after the siren times out.
- **Keypad unavailable:** an authorized operator at the Pi can use `ostiary disarm`. This works without the broker or internet. Tailnet SSH is an alternative when connected. If the Pi itself fails, its keypad and CLI are unavailable; follow the recovery procedure below. Only the installed siren's tested hardware timer can end an already-running warning independently.

## What happened?

After you disarm a triggered alarm, the keypad shows the cause for 15 seconds, then returns to the Home and Away readiness display. For example, “Kitchen window opened” means the contact detected an opening. “Kitchen window stopped reporting” means Ostiary lost its reading and that zone was configured to trigger an alarm when its state became unknown.

If you missed the message, an authorized operator can run `ostiary history`. It shows the latest 20 household alarm events from oldest to newest, with dates and local times. To focus on the last few, use `ostiary history --limit 5`.

When you upgrade an existing installation, earlier events have shorter descriptions, such as “Entry countdown started.” New events include the door or sensor name when available.

## When the system needs attention

Run `ostiary doctor` from an authorized operator login. Read the named device and the suggested action. After each repair run it again and check `ostiary status`. Use the installed local command (normally `/opt/ostiary/.venv/bin/ostiary`) if it is missing from your shell path.

| What you see | What to do |
|---|---|
| Door open | Close it firmly. Check magnet alignment and open/close it once while watching the status. |
| State unknown or device silent | Exercise that device. For motion, enter and leave the area, then wait for it to clear. Check its battery and mounting. If several devices go silent together, check the coordinator and switch power first. |
| Broker or coordinator offline | Check Pi/UPS power, Ethernet, and the PoE switch. An operator can check `systemctl status mosquitto zigbee2mqtt ostiary`. Keep using local disarm if needed. |
| Battery low | With the system disarmed, replace one sensor's battery at a time using the type and polarity on its label. Alert contacts if opening a cover can trip 24-hour tamper. Close the cover and exercise the device. Some battery percentages update at the next report. |
| Siren disabled | Check the commissioning record for the installed model. Complete its isolated cutoff test before enabling output. |
| Keypad offline or PIN missing | Check USB power, cable, OLED and buzzer. Once the station is back, set the PIN from an authorized login and test an actual entry. |
| CLI cannot connect | First try the door station. Ask the operator to check power and `systemctl status ostiary`. After an account change, log in again to pick up membership of the authorized operator group. |

A bypass leaves the named zone unprotected for this one arming cycle. If the cause is understood and the household accepts this, an operator can run `ostiary arm away --bypass ZONE_ID`. Repair the zone before the next outing. Keep the normal 24-hour tamper protection in mind when opening equipment during maintenance.

## Monthly household drill and after changes

1. Tell both alarm contacts the drill time. Disarm. Run `ostiary walk start`, then `ostiary walk status`. For each named zone, perform the requested activation and clearing action, including waiting for motion to clear. Check the displayed result. Use `ostiary walk stop` to finish early. Tamper/24-hour zones stay live; test those separately in a planned alarm drill.
2. Run `ostiary contacts start`. Have each intended recipient acknowledge their own **test** message from their normal phone with notifications enabled and its screen initially locked. Run `ostiary contacts status`. A queued message or a receipt from ntfy alone leaves phone delivery unconfirmed. Repeat the test after changing phones, topics, tokens or tailnet access. Schedule a separate planned incident to prove the timed escalation.
3. Practice Home, Away, refusal with one door open, entry tones, and PIN disarm with phones put away. Teach everyone who to contact when a fault remains. Mark failed hardware checks in the record and repeat them after repair.
4. To change a PIN, keep an operator login available, disarm, then run `ostiary set-pin` and enter 4–8 digits at the hidden prompt. Use the longest practical PIN. Rehearse the new PIN with the door station before leaving. After repeated incorrect entries, wait for the keypad lockout to end or have the authorized operator disarm. Replace a shared PIN when a household member leaves or it may have been observed.

## Replace a sensor

Disarm, notify contacts, and back up configuration and the Zigbee network first. If tamper is configured, plan for a real alert. Label the new physical device with the room and match its hardware model and IEEE address in Zigbee2MQTT during deliberate enrollment. Close pairing afterwards. Retire the old sensor and remove its old name or mapping before reusing a friendly name. Check the broker ACL grants only the replacement's required topics, and record the new identity privately. Use the [setup guide](../deploy/setup.md) to review/edit the config. Keep the replacement zone unknown until a fresh real report arrives. Run the walk drill, observe the replacement model's routine state-report intervals during quiet periods, update its freshness margin and commission the changed kit.

## Preserve the system before an update or failure

An operator should keep a dated encrypted backup off the Pi, and test restoring it onto a spare drive. Include:

- A **consistent SQLite backup** of the alarm state, audit, pending notifications, local PIN verifier, contact tests and commissioning record.
- `/etc/ostiary` including the private 0600 secrets file, the broker config/ACL/password file, service units and drop-ins, Zigbee2MQTT data and coordinator network backup, ntfy configuration/auth data (if hosted here), and a record of the installed software versions. For live services' databases, use their supported backup procedures or stop those services for the copy during planned downtime. Preserve ownership and permissions.
- System installation steps, the intended Tailscale identity/access controls and a way for the administrator to regain access. Keep the backup unlock key separate. Take a backup after enrollment, PIN or contact changes, and before updates.

Ask the operator to run the [online SQLite backup and restore procedure](../deploy/README.md#back-up-the-alarm-database), verify its integrity check succeeded, and transfer a protected copy off the Pi. A plain copy of the running database file can miss recent changes.

For an update, schedule downtime, notify the household, disarm, and record the installed application, OS, Zigbee2MQTT/converter, coordinator and siren firmware versions. Save the backup and the known-running software release/boot drive. Change one layer at a time. After restart run doctor, a walk, a two-contact confirmation, and a phone-free entry/disarm. Recheck the siren cutoff after firmware, coordinator or converter changes. If the update fails, stop the affected services and restore the matched known-running software and pre-update data onto a **fresh** state directory/drive. Keep the failed state for investigation. A database from a newer release can require a newer schema; install the release that created the backup. Restoring an older snapshot also restores its old arm state, PIN, pending messages and records. Review each before reconnecting real outputs.

## If the Pi fails

1. Verify power at the Pi, router, coordinator and PoE switch. Read the UPS front panel. If only the network failed, check the Pi locally. If the Pi is down, use the household's agreed fallback until local alarm operation is restored.
2. Start the spare drive or replacement Pi with the original host offline. Keep Ostiary stopped and keep real outputs and notifications isolated during a restore drill. Restore the matching software, configuration, protected credentials, and Zigbee2MQTT network backup. Restore Zigbee pairing identity through the documented coordinator backup procedure.
3. Restore the checked SQLite backup into an **empty** `/var/lib/ostiary`, owned by `ostiary:ostiary`, directory mode `0700`, database mode `0600`. Do not mix an old database with another database's `-wal` or `-shm` files. Keep the former state directory and all sidecars together for recovery. Ensure the secrets file is service-owned and mode `0600`. Check the system clock before starting.
4. Start the broker, Zigbee2MQTT and Ostiary. Inspect the recovered phase, pending alerts and zones locally. A triggered incident may still be active. Resolve its state with the household, verify tailnet access, restore contact routing, and reconfirm the current PIN if a backup predates its change. Restore hardware output only under supervision. Complete doctor, walk, contacts and physical tests again before leaving the system armed.

## Keep the actual release record

Run `ostiary commission-record show`. The default for every check is **pending**. Start by recording `kit` with the actual installed components, firmware and software releases. That begins a new baseline and resets the displayed checks for that baseline; previous observations remain in the database. Record only what the tester observed, and identify devices by household labels instead of addresses. Never put PINs, tokens or keys in evidence. For example, record an unfinished check with:

```sh
ostiary commission-record set siren-cutoff pending --evidence 'New siren installed; isolated cutoff test still due.'
```

After testing, use `ostiary commission-record set CHECK pass --evidence '...'` or `fail` with the **actual** measurements. Include seconds for the commanded and measured siren cutoff, observation periods and longest intervals for each sensor, minutes and load for the UPS, and what both contacts saw on their own phones. An abbreviated UPS test establishes only a lower bound; keep its runtime check pending until measured to the stated threshold. `complete` means an operator entered a pass for every check in the current kit record. Recording a pass does not enable the siren or change alarm settings. Use the [kit and physical acceptance checklist](../tests/physical/README.md) and [entry station build guide](../deploy/keypad.md).
