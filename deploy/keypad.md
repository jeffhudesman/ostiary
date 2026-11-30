# Install the wired door keypad

For the reference panel use a **Targus AKP10US wired USB numeric keypad**, an **Adafruit 128×64 SSD1306 monochrome I²C OLED (#326)**, and a **PUI Audio AI-1223-TWT-5V-2-R active indicator**. Label the plus key **Home**, minus **Away**, Enter **Disarm**, and decimal **Clear**. Mount the display beside the keys. Use a short I²C harness within the panel; locate the Pi and wiring in the secured area. These exact components still require commissioning on the installed Pi.

Power the Pi down before wiring. Pin numbers below are for the Pi 5 40-pin header.

| Component | Connection |
|---|---|
| Targus keypad | Dedicated Pi USB port. Leave that port assigned to this device. |
| SSD1306 OLED | VIN to 3.3 V (pin 1), GND to pin 6, SDA to BCM2 (pin 3), SCL to BCM3 (pin 5). Use I²C mode. Match the panel's address jumper to `0x3C` or `0x3D`. |
| Active buzzer | Connect buzzer + to 5 V (pin 2), buzzer − to drain of an AO3400A logic-level N-MOSFET, source to common ground. Connect BCM18 (pin 12) through a 100 Ω resistor to the gate and a 100 kΩ resistor from gate to ground. Add a flyback diode across the magnetic buzzer with its cathode at +5 V. Use the GPIO only as a logic signal. |

## Prepare the Pi

1. Enable I²C on Raspberry Pi OS with `sudo raspi-config`. Install the distro's `python3-lgpio`, `python3-dev`, `build-essential` and `linux-libc-dev`. Create the project venv using the distro Python with `--system-site-packages` so it can import lgpio, then install the `keypad` extra (e.g. `/opt/ostiary/.venv/bin/pip install '/opt/ostiary[keypad]'` in the administrator-owned venv). If the OLED is wired and powered, confirm its address on bus 1 before setting the YAML.
2. Run `ls -l /dev/input/by-id/*-event-kbd` and identify the dedicated number pad by unplugging/replugging it. Use `udevadm info --name=/dev/input/eventN --query=property` for the resulting event node. Record `ID_VENDOR_ID`, `ID_MODEL_ID` and `ID_PATH`. Create a dedicated system group with `sudo groupadd --system ostiary-keypad` if absent. Add a rule to `/etc/udev/rules.d/72-ostiary-keypad.rules`, replacing all three placeholders with this device's actual values:

   ```udev
   SUBSYSTEM=="input", KERNEL=="event*", ENV{ID_INPUT_KEYBOARD}=="1", ENV{ID_VENDOR_ID}=="VENDOR", ENV{ID_MODEL_ID}=="MODEL", ENV{ID_PATH}=="PORT_PATH", GROUP:="ostiary-keypad", MODE:="0660", SYMLINK+="input/ostiary-keypad"
   ```

   Run `sudo udevadm control --reload-rules`, reconnect that one keypad, and verify `ls -lL /dev/input/ostiary-keypad` reports the selected group. Limit membership to the service account. Use a headless Pi with a dedicated keypad, no graphical session, console autologin or active shell on the local keyboard. The kernel delivers ordinary keyboard events to other consumers whenever the service does not hold its exclusive grab. Use the displayed keypad status before typing a PIN; use Tailscale SSH or a separate protected console for maintenance.
3. Set the systemd drop-in below using `sudo systemctl edit ostiary`. The main unit supplies a writable runtime directory for lgpio. Confirm the Pi OS device permissions grant these groups access to the actual I²C bus and GPIO chip.

   ```ini
   [Service]
   SupplementaryGroups=ostiary-keypad i2c gpio
   Environment=GPIOZERO_PIN_FACTORY=lgpio
   ```

4. Provision the household PIN using the interactive `ostiary set-pin` command. Set the keypad section in `/etc/ostiary/config.yaml`, then reload the service. Pick a separate pin for any optional protected disarm key switch.

   ```yaml
   keypad:
     enabled: true
     device: /dev/input/ostiary-keypad
     i2c_bus: 1
     oled_address: 0x3c
     buzzer_pin: 18
     input_timeout: 15
     reconnect_delay: 3
   ```

## Test with the resident

- Place the system in **Disarmed**. Leave the front door open and press **Away**. Read its name on the OLED. Close it, press **Away**, leave, and confirm the exit countdown and one short beep per second. Three short beeps confirm armed. Repeat with the door left open through the exit deadline; one long tone and the door name indicate arming failed. Test **Home** separately.
- Enter through the delayed door. Confirm the entry countdown and two short beeps per second. Type the household PIN and press **Enter**. Confirm **Disarmed**. No digits should appear on the display. Backspace edits the current entry; decimal clears it. A partial entry clears after the configured inactivity timeout.
- Exercise a wrong PIN and the documented lockout with an authorized operator available. Confirm the zone names fit, long messages rotate through the display, and key labels match the household's normal use.
- While armed, unplug the pad. The panel should report it offline, and the alarm should keep sensing. Reconnect, confirm the keypad returns, and disarm. Also test the authorized console fallback without the internet. Record the installed components, OLED address, and results in the commissioning record.
