# Nvidia power saving

Home Assistant OS has no Nvidia driver, so on a laptop with Nvidia Optimus
graphics the Nvidia chip stays powered all the time, making heat and fan noise
for nothing. Linux can still cut its power completely (PCI "D3cold") once
runtime power management is allowed for the chip and the PCIe port above it.
Whether that works depends on the laptop's firmware, so this add-on lets you
switch it and shows the result.

## Before you start

The add-on writes to the kernel's `/sys` settings, which add-ons normally only
get read-only, so it asks for the SYS_ADMIN capability to make them writable. Protection mode can stay on.

## What you get

- **`input_boolean.nvidia_power_saving`** ("Nvidia power saving"): created on
  first start, off. Turn it on to let the chip power down; off returns to the
  normal always-on behaviour. The add-on reapplies it on every start.
- **`sensor.nvidia_gpu_power`** ("Nvidia chip power"): `off` (D3cold, power
  cut), `sleeping` (D3hot, low power but still fed), `on` (D0) or `not found`.
  Updated every 30 seconds. Attributes show the raw kernel values.

If the sensor shows `off` a few seconds after you turn the switch on, it
worked. If it stays `on` or `sleeping`, this laptop's firmware doesn't support
cutting the chip's power this way.
