# Changelog

## 0.1.2

- Fix: /sys is read-only in add-on containers. The add-on now asks for the SYS_ADMIN capability and remounts /sys read-write (or mounts its own sysfs) at startup.
- Logs at startup whether it can write the chip's power settings.

## 0.1.1

- Fix: the add-on couldn't log in to Home Assistant because the Supervisor token didn't reach it.
- Log the chip's power state even without a Home Assistant connection.
- Repeated warnings are logged once instead of every 15 seconds.

## 0.1.0

- First version: power saving switch and chip power sensor.
