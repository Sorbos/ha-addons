# Changelog

## 0.1.3 (safety release)

- Power saving is off unless `allow_power_saving` is enabled in the configuration.
- Never re-applies power saving at startup; the switch is turned off instead.
- Refuses to wake a powered-down chip (switch off) because that can freeze
  Skylake/Kaby Lake laptops (kernel bug 156341); a restart powers it up instead.
- Known issue: 0.1.2 is suspected of freezing an Asus UX510UWK (GTX 960M).

## 0.1.2

- Fix: /sys is read-only in add-on containers. The add-on now asks for the SYS_ADMIN capability and remounts /sys read-write (or mounts its own sysfs) at startup.
- Logs at startup whether it can write the chip's power settings.

## 0.1.1

- Fix: the add-on couldn't log in to Home Assistant because the Supervisor token didn't reach it.
- Log the chip's power state even without a Home Assistant connection.
- Repeated warnings are logged once instead of every 15 seconds.

## 0.1.0

- First version: power saving switch and chip power sensor.
