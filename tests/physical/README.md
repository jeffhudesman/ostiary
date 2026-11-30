# Hardware release record

**Status: unrun.** Copy this checklist for each installation. Record the tester, date, Ostiary revision, Pi OS release, Zigbee2MQTT and Mosquitto versions, device models/firmware, sensor freshness thresholds, UPS model/load, incident IDs and measured times. Keep the record private if it identifies the household. Fill in observed values and a pass/fail for each test. A software test result cannot substitute for these measurements.

## First household trial

Recruit one installer who did not develop Ostiary and one resident who will use the entry station. Give the installer the beta release link and [Pi installation guide](../../deploy/README.md#install-the-beta-archive). Start with a fresh Pi and keep an existing alarm or agreed household fallback available during the trial.

| Who | Trial task | What to write in the private trial record |
|---|---|---|
| Installer | Download the tagged source archive, install it and start the services from the guide. Enroll the sensors, keypad and two contacts. | Tag, actual kit and firmware, time to first usable status, any missing step, and every place where the author or an undocumented command was needed. |
| Installer with resident | Run doctor and commission, explain the named doors/zones, then hand the station over. Test door and motion reports, feedback and both recipients' confirmation buttons. | Observed display/tones and report intervals, actual recipient confirmations, unclear prompts, and assistance required. |
| Resident | Using only the household guide, arm Home and Away, deal with an open door, leave, return and disarm with the PIN while the phone is put away. | Which steps the resident completed independently, any unexpected alarm/refusal, and the wording or feedback they needed. Keep the PIN private. |
| Installer with resident | Run the following physical checks under supervision, including siren cutoff, WAN loss, UPS runtime and recovery with a pending alert. | Actual elapsed times, observed state after recovery, and a pass, fail or pending result for each check. Record a partially run test as pending and describe how far it got. |

Use `ostiary commission-record` for private kit observations. Keep a short trial note for timing and usability feedback. Before returning the system to service, review every failed or pending item with the resident. For project feedback, share only the release tag, affected step, expected/observed behavior and whether help was needed. Omit home layout, device identities, credentials and notifications.

## Reference kit under test

| Part | Candidate for this build | Evidence to collect |
|---|---|---|
| Pi and storage | Raspberry Pi 5 4 GB, official 27 W USB-C PSU, official active cooler, official M.2 HAT+ and Raspberry Pi SSD 256 GB, Pi 5 RTC battery | OS image, Pi/RTC clock after offline boot, Ostiary revision and a tested spare boot drive |
| Power and network | APC Back-UPS Pro BR1000MS (120 V/NEMA reference), TP-Link TL-SG1005P PoE switch, household router | UPS load, runtime and low-battery result with the complete network and siren powered. A different mains region requires a rated UPS and a new runtime measurement. |
| Zigbee coordinator | SMLIGHT SLZB-06M using Ethernet/PoE | Firmware, Zigbee2MQTT/converter version and recovery after a real coordinator power cut |
| Entry and motion | Aqara MCCGQ11LM contact and RTCGQ14LM Motion Sensor P1 | Device labels and firmware, contact polarity, occupancy clear delay, quiet-period report intervals and configured margins |
| Entry station | Targus AKP10US USB keypad, Adafruit #326 128×64 OLED, PUI Audio AI-1223-TWT-5V-2-R buzzer with MOSFET driver | USB input identity, feedback visibility/audibility at the entrance, PIN disarm, unplug/reconnect |
| Alarm output | One HEIMAN HS2WD-E smart siren (matching model and rated mains) | Firmware, cutoff measured with coordinator disconnected, behavior on reconnect before/after cutoff |

All model selections above remain pending physical verification. Install the station according to [deploy/keypad.md](../../deploy/keypad.md), then use `ostiary commission-record set kit pass --evidence '...'` to enter the **actual** inventory and firmware before recording checks. Record a substituted component as a different baseline and repeat the affected behavior tests. The stored kit entry starts a new baseline for all checks.

## 1. Commission the siren on an isolated bench

1. Use only the HEIMAN HS2WD-E matching the installed converter, with a known power source and a way to silence it manually at the bench. Use a short test duration and hearing protection. Keep Ostiary's `siren.bench_verified` false. Use a local commissioning client with temporary broker permission limited to `zigbee2mqtt/hall_siren/set`.
2. Publish a non-retained `{"warning":{"mode":"emergency","duration":5}}` to that topic. Confirm the siren actually starts. Exercise `{"warning":{"mode":"stop","duration":0}}` and verify immediate silence. Repeat the five-second warning and start a stopwatch when it sounds.
3. While it is sounding, disconnect **power to the coordinator**. Leave the siren itself powered. Record when the warning ceases and the stopwatch's resolution. It must stop by the commanded duration, within the measurement resolution, while disconnected. If it continues, stop the test at the hardware, record a failure, and keep the gate closed.
4. Remove the temporary publishing permission. Only after a pass, enable `siren.bench_verified` for this unit and proceed to the Ostiary-controlled test below. A failed subsequent test revokes commissioning approval.

## 2. Check one incident end to end

1. Bring the coordinator online. Exercise the front contact and verify fresh closed state. Arm away, exit through the door, close it and wait for exit delay completion. Open it to start entry delay, let the deadline pass, and record the incident ID, trigger time and absolute siren cutoff.
2. Pull coordinator power while the siren is sounding. Keep the Pi, broker and siren powered. Confirm the sound ends by the original cutoff. After that deadline restore coordinator power. Wait for the coordinator to report online and actuate a sensor to confirm the link works. The siren must remain silent and `ostiary status` must still show the triggered incident.
3. Acknowledge the push over the tailnet. Confirm the incident remains triggered. Disarm with the keypad PIN and verify the audit source. Repeat with reconnection **before** cutoff and measure time to silence against the original cutoff. Repeat with early disarm and confirm the siren stops promptly. Disable the siren setting if any test fails.
4. Check an open zone prevents arming and is named in the refusal. Bypass only that zone, disarm, then attempt to arm again with it open. The refusal must return. Disconnect a sensor and confirm a stale/unknown condition prevents arming without a bypass.

## 3. Disconnect the WAN

1. Start disarmed with contact closed, CLI working, and LAN, coordinator and local broker available. Disconnect the router's WAN uplink while leaving the local LAN and PoE running. Verify an off-site destination is unreachable.
2. Arm locally, wait through the exit delay, then trigger the contact. Check the siren behavior, incident status and audit entry. Use the keypad PIN to disarm with the phone offline. If a protected GPIO key switch is also fitted, exercise it. An administrator must also be able to disarm via the Unix-socket CLI with Mosquitto stopped; restore the broker afterwards.
3. If the ntfy destination is unreachable, restore the uplink and confirm the push carries the original incident ID/time, identifies its recovered state when sent late, and cannot disarm. A locally reachable ntfy instance can accept the publication even if off-site phones receive it later; distinguish publication from delivery to each handset.

## 4. Remove mains and measure runtime

1. Verify the Pi, router, switch/PoE injector, coordinator and siren supply are backed up; note any separate siren battery and its charge. Charge the UPS, record the load and start time. Unplug the UPS **input** and any separate mains feeds for components with their own battery backup.
2. While on battery, send a real door event, arm, trigger, exercise the siren and disarm locally. Confirm the router, coordinator and broker remain reachable and the clock is correct. Read the entry station display, hear the countdown and disarm by PIN locally. Record observed runtime to low-battery/shutdown threshold and whether the Pi shut down cleanly. An early stop only establishes a lower bound on runtime.
3. Restore mains and inspect startup/audit entries, sensor readiness and UPS recharge. Investigate any component that lost power before the recorded runtime before using the system for a household.

## 5. Recover a committed incident with a pending alert

1. Use a test installation and backed-up storage. Make the ntfy destination temporarily unavailable while leaving Ostiary and MQTT running. Trigger an alarm. Confirm the incident exists in the local state and the notification is still pending.
2. Interrupt Pi power on this test setup before delivery (bypass the UPS for this test only). Wait past the original siren cutoff, restore power, and restore ntfy. Record wall-clock accuracy at boot and whether the Pi synchronized time offline.
3. Confirm the alarm is triggered, the siren remains silent, and the pending alert for that incident reaches the primary contact. Record any duplicate with its dedupe key. Verify the audit log survived, and check escalation or timely acknowledgement for the same incident. Disarm locally. Repeat a restart during entry delay and verify the original deadline still applies.

## 6. Door station, real reports and phones

1. With the system disarmed, use `ostiary set-pin` at the operator terminal. Turn the phones off. Use the station to arm Home and Away in separate cycles, check exit/entry cues and countdown, and disarm by PIN before the deadline. With a door open, confirm the screen names the blocker. Unplug the USB keypad during a supervised cycle: the alarm must keep its state and the status must report the fault. Check fallback CLI control. Reconnect, verify current state on the display and retry the keypad after service recovery. Record outcomes under `phone-free-disarm`.
2. Run `ostiary walk start` and `ostiary walk status` while disarmed. Open and close each enrolled contact; walk through each motion zone and then leave it long enough to clear. Observe the real device state timestamps and any excluded 24-hour/tamper zones. Run an authorized alarm drill for tamper separately. Record actual times and any unobserved zone under `walk-test`.
3. Observe idle reporting over a representative quiet period, preferably several day/night cycles. Record the longest routine position report interval and margin for each enrolled model, and the gap between any device reports for silence monitoring. If a position is event-only, record that observation and demonstrate the unknown/refusal behavior after the freshness window. Keep the threshold provisional until observed. Capture under `sensor-intervals`.
4. With both recipients available, run `ostiary contacts start` and `ostiary contacts status`. On each phone confirm receipt and use its confirmation action. Then run a supervised incident first with a prompt acknowledgement and then with the first contact silent until escalation. Verify only the second run escalates; an acknowledgement leaves the alarm armed/triggered. Record actual delivery times and recipient confirmation under `contacts`.

Report the remaining checks using `siren-cutoff`, `wan`, `mains`, `ups-runtime`, and `crash-recovery`. Leave failed, partial and unrun checks visible to the household.

| Check | Result | Measured values, evidence and reviewer |
|---|---|---|
| Siren standalone stop and disconnected cutoff | Pending | |
| Incident, reconnect before/after cutoff and disarm | Pending | |
| Bypass expiry, stale state and fresh reporting intervals | Pending | |
| WAN outage and local disarm | Pending | |
| Mains outage and UPS runtime | Pending | |
| Power loss with pending alert | Pending | |
