# Hardware release record

**Status: unrun.** Copy this checklist for each installation. Record the tester, date, Ostiary revision, Pi OS release, Zigbee2MQTT and Mosquitto versions, device models/firmware, sensor freshness thresholds, UPS model/load, incident IDs and measured times. Keep the record private if it identifies the household. Fill in observed values and a pass/fail for each test. A software test result cannot substitute for these measurements.

## 1. Commission the siren on an isolated bench

1. Use only the HEIMAN HS2WD-E matching the installed converter, with a known power source and a way to silence it manually at the bench. Use a short test duration and hearing protection. Keep Ostiary's `siren.bench_verified` false. Use a local commissioning client with temporary broker permission limited to `zigbee2mqtt/hall_siren/set`.
2. Publish a non-retained `{"warning":{"mode":"emergency","duration":5}}` to that topic. Confirm the siren actually starts. Exercise `{"warning":{"mode":"stop","duration":0}}` and verify immediate silence. Repeat the five-second warning and start a stopwatch when it sounds.
3. While it is sounding, disconnect **power to the coordinator**. Leave the siren itself powered. Record when the warning ceases and the stopwatch's resolution. It must stop by the commanded duration, within the measurement resolution, while disconnected. If it continues, stop the test at the hardware, record a failure, and keep the gate closed.
4. Remove the temporary publishing permission. Only after a pass, enable `siren.bench_verified` for this unit and proceed to the Ostiary-controlled test below. A failed subsequent test revokes commissioning approval.

## 2. Check one incident end to end

1. Bring the coordinator online. Exercise the front contact and verify fresh closed state. Arm away, exit through the door, close it and wait for exit delay completion. Open it to start entry delay, let the deadline pass, and record the incident ID, trigger time and absolute siren cutoff.
2. Pull coordinator power while the siren is sounding. Keep the Pi, broker and siren powered. Confirm the sound ends by the original cutoff. After that deadline restore coordinator power. Wait for the coordinator to report online and actuate a sensor to confirm the link works. The siren must remain silent and `ostiary status` must still show the triggered incident.
3. Acknowledge the push over the tailnet. Confirm the incident remains triggered. Disarm with the protected physical switch and verify the audit source. Repeat with reconnection **before** cutoff and measure time to silence against the original cutoff. Repeat with early disarm and confirm the siren stops promptly. Disable the siren setting if any test fails.
4. Check an open zone prevents arming and is named in the refusal. Bypass only that zone, disarm, then attempt to arm again with it open. The refusal must return. Disconnect a sensor and confirm a stale/unknown condition prevents arming without a bypass.

## 3. Disconnect the WAN

1. Start disarmed with contact closed, CLI working, and LAN, coordinator and local broker available. Disconnect the router's WAN uplink while leaving the local LAN and PoE running. Verify an off-site destination is unreachable.
2. Arm locally, wait through the exit delay, then trigger the contact. Check the siren behavior, incident status and audit entry. Use the GPIO key switch to disarm with the phone offline. An administrator must also be able to disarm via the Unix-socket CLI with Mosquitto stopped; restore the broker afterwards.
3. If the ntfy destination is unreachable, restore the uplink and confirm the push carries the original incident ID/time, identifies its recovered state when sent late, and cannot disarm. A locally reachable ntfy instance can accept the publication even if off-site phones receive it later; distinguish publication from delivery to each handset.

## 4. Remove mains and measure runtime

1. Verify the Pi, router, switch/PoE injector, coordinator and siren supply are backed up; note any separate siren battery and its charge. Charge the UPS, record the load and start time. Unplug the UPS **input** and any separate mains feeds for components with their own battery backup.
2. While on battery, send a real door event, arm, trigger, exercise the siren and disarm locally. Confirm the router, coordinator and broker remain reachable and the clock is correct. Verify GPIO locally. Record observed runtime to low-battery/shutdown threshold and whether the Pi shut down cleanly. An early stop only establishes a lower bound on runtime.
3. Restore mains and inspect startup/audit entries, sensor readiness and UPS recharge. Investigate any component that lost power before the recorded runtime before using the system for a household.

## 5. Recover a committed incident with a pending alert

1. Use a test installation and backed-up storage. Make the ntfy destination temporarily unavailable while leaving Ostiary and MQTT running. Trigger an alarm. Confirm the incident exists in the local state and the notification is still pending.
2. Interrupt Pi power on this test setup before delivery (bypass the UPS for this test only). Wait past the original siren cutoff, restore power, and restore ntfy. Record wall-clock accuracy at boot and whether the Pi synchronized time offline.
3. Confirm the alarm is triggered, the siren remains silent, and the pending alert for that incident reaches the primary contact. Record any duplicate with its dedupe key. Verify the audit log survived, and check escalation or timely acknowledgement for the same incident. Disarm locally. Repeat a restart during entry delay and verify the original deadline still applies.

| Check | Result | Measured values, evidence and reviewer |
|---|---|---|
| Siren standalone stop and disconnected cutoff | Pending | |
| Incident, reconnect before/after cutoff and disarm | Pending | |
| Bypass expiry, stale state and fresh reporting intervals | Pending | |
| WAN outage and local disarm | Pending | |
| Mains outage and UPS runtime | Pending | |
| Power loss with pending alert | Pending | |
