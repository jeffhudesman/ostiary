# Device profiles

Pair one unit at a time. Record the physical label, IEEE address, converter model, firmware, Zigbee2MQTT version, and Ostiary friendly name privately. Capture a complete open-close or motion-clear cycle with `advanced.cache_state: false`. Hardware validation status for all entries below is **pending**.

| Candidate | Name in sample ACL | Report to verify |
|---|---|---|
| Aqara door/window MCCGQ11LM | `front_door` | `contact: true` closed, `false` open. Move the magnet and identify both reports. |
| Aqara Motion Sensor P1 RTCGQ14LM | `hall_motion` | `occupancy: true` on movement, eventually `false` after the device/converter's configured interval. |
| HEIMAN HS2WD-E smart siren | `hall_siren` | IAS warning `mode: emergency` and `mode: stop` with explicit duration in seconds. Check the matched converter model and exposed features before testing. |

Measure normal reporting intervals per model in the installed environment, including nights and genuinely quiet periods. Choose freshness windows from the observed maximum interval for an actual contact or occupancy report plus a documented margin. A battery-only report can establish that a device is alive without establishing its current contact state. If a model reports contact only on change and does not provide periodic state, an idle door may correctly become unknown. Exercise it to refresh, choose a better-supervised device, or explicitly bypass the named zone when the condition is acceptable. Record this behavior before setting silent-sensor thresholds.

The HS2WD-E converter documents the warning duration field, but the duration must also be enforced by the particular unit. Keep `siren.bench_verified: false` until the standalone test passes on that unit. Repeat commissioning after replacing the siren or changing firmware or converter; record the original cutoff and the actual stop time. Other model numbers require their own driver and acceptance review. [HS2WD-E device documentation](https://www.zigbee2mqtt.io/devices/HS2WD-E.html)
