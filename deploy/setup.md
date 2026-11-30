# Set up and commission a household

Use the Pi console or a trusted local operator session. Prepare Mosquitto, Zigbee2MQTT, ntfy and Tailscale as described in the [installation guide](README.md).

## Enroll and name the sensors

1. Put the contact on the front door and place the motion sensor in its final position. Pair one device at a time. In Zigbee2MQTT, briefly enable permit-join for that device, operate its pairing control as specified for its model, and check that the expected model and IEEE address appear. Close joining immediately afterward.
2. Assign stable Zigbee2MQTT friendly names, such as `front_door` and `hall_motion`. Exercise each device while observing its reports. The front door reports `contact: false` when open and `true` when closed. The motion sensor reports `occupancy: true`, then `false` after its occupancy timeout. Record the longest observed state reporting interval during normal use, including quiet periods. A battery update alone does not confirm the door is closed. See the [device profiles](device-profiles.md).
3. From a writable directory, run `ostiary setup --output household.yaml`. Enter the paired device name, a stable zone ID, and the short label the family uses for that location, for example **Kitchen door**. An entry zone has an entry countdown. An instant zone triggers when opened while armed. Interior sensors are active in Away mode. A 24-hour tamper zone can trigger even while disarmed. Enter the observed reporting interval and margin in seconds.
4. Enter the two ntfy topics and the HTTPS acknowledgement URL ending in `/ack` from Tailscale Serve. Each recipient should subscribe to their own topic. If the entry station is installed, provision its input device, display and buzzer, then enable the keypad in the wizard. [Keypad installation](keypad.md)
5. Review the YAML and choose **yes** to save. For updates, run `ostiary setup --from-config /etc/ostiary/config.yaml --output household-revised.yaml`. The wizard requires a fresh output filename. It preserves validated settings in the source config, including custom broker and database settings. Store credentials in the separate service-owned mode-0600 env file.
6. Install the reviewed file as `/etc/ostiary/config.yaml`, readable by the service account. Preserve the prior configuration before replacing an installed file. Update the broker ACL for the exact device names, restart the service, and run `ostiary status`. If using the keypad, enroll the household PIN with `ostiary set-pin`.

## Check the installed system

With the alarm disarmed, run `ostiary commission`. Start the live sensor walk and a delivery test to the two contacts. Open and close each door and leave each motion sensor's field of view until it clears. Watch for the matching household label to advance from activation to clear and then passed. Leave 24-hour and tamper inputs undisturbed. They require their own planned physical check.

Have each recipient tap **Confirm test** on their own notification from a phone connected to the tailnet. **Queued** points to the ntfy server, connectivity or publish credentials. **Accepted by ntfy** means to check the device subscription, notification permissions and the return route. An installer pressing Enter cannot confirm a recipient. If a phone cannot confirm before expiry, correct the issue and start a new test.

The progress display follows live reports for up to 90 seconds per invocation. Run `ostiary commission` again to resume a pending check, or to repeat one after expiry. When one check is still pending, decline to restart any successful check you want to retain. Leaving the display does not arm the house. A walk test expires after ten minutes.

Record the installed kit and observations using `ostiary commission-record show` and `ostiary commission-record set CHECK pass --evidence 'your observations'`. Start with `kit` to identify the hardware baseline. Record failures and pending checks using those result names. Complete the [physical acceptance checks](../tests/physical/README.md), including siren cutoff with the coordinator disconnected, UPS runtime and real phone-free disarm. The sensor walk and two contact confirmations cover only their respective checks.
