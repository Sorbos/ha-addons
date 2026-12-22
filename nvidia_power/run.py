"""Nvidia power saving add-on.

Home Assistant OS has no Nvidia driver, so a laptop's Nvidia chip stays powered
even though nothing uses it. Linux can still cut its power (D3cold) when runtime
power management is set to "auto" for the chip and the PCIe port above it.

This add-on:
  * creates the helper switch input_boolean.nvidia_power_saving in Home Assistant,
  * sets power/control to "auto" (switch on) or "on" (switch off) for the chip,
  * publishes sensor.nvidia_gpu_power with the chip's real power state.
"""

import asyncio
import json
import logging
import os
import subprocess
from pathlib import Path

import aiohttp

SYSFS = Path(os.environ.get("SYSFS_ROOT", "/sys"))
PCI_DEVICES = SYSFS / "bus/pci/devices"
NVIDIA_VENDOR = "0x10de"

def load_token() -> str:
    """The Supervisor's API token.

    s6-overlay resets the environment of the main process, so the token may only
    be available in its container_environment folder.
    """
    for name in ("SUPERVISOR_TOKEN", "HASSIO_TOKEN"):
        if os.environ.get(name):
            return os.environ[name].strip()
        for folder in ("/run/s6/container_environment", "/var/run/s6/container_environment"):
            try:
                value = Path(folder, name).read_text().strip()
            except OSError:
                continue
            if value:
                return value
    return ""


TOKEN = load_token()


def load_allow() -> bool:
    try:
        return bool(json.loads(Path("/data/options.json").read_text()).get("allow_power_saving"))
    except (OSError, ValueError):
        return False


ALLOW = load_allow()
API = "http://supervisor/core/api"
WS_URL = "ws://supervisor/core/websocket"

SWITCH_NAME = "Nvidia power saving"
SENSOR_ID = "sensor.nvidia_gpu_power"
POLL_SECONDS = 30

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("nvidia_power")


# ---------------------------------------------------------------- sysfs ----

def read(path: Path) -> str | None:
    try:
        return path.read_text().strip()
    except OSError:
        return None


def write(path: Path, value: str) -> bool:
    try:
        path.write_text(value)
        return True
    except OSError as err:
        log.error("Could not write %s to %s: %s", value, path, err)
        return False


def nvidia_functions() -> list[Path]:
    """All PCI functions of Nvidia chips (graphics and, if present, audio)."""
    if not PCI_DEVICES.is_dir():
        return []
    return sorted(
        dev for dev in PCI_DEVICES.iterdir() if read(dev / "vendor") == NVIDIA_VENDOR
    )


def graphics_function(funcs: list[Path]) -> Path | None:
    for dev in funcs:
        if (read(dev / "class") or "").startswith("0x03"):
            return dev
    return funcs[0] if funcs else None


def parent_port(dev: Path) -> Path | None:
    """The PCIe port above the chip; it must suspend too for power to be cut."""
    parent = dev.resolve().parent
    if (parent / "power/control").exists():
        return parent
    return None


def control_files() -> list[Path]:
    funcs = nvidia_functions()
    files = [dev / "power/control" for dev in funcs]
    port = parent_port(funcs[0]) if funcs else None
    if port:
        files.append(port / "power/control")
    return files


def writable(files: list[Path]) -> bool:
    return bool(files) and all(os.access(f, os.W_OK) for f in files)


def run_mount(*args: str) -> bool:
    result = subprocess.run(["mount", *args], capture_output=True, text=True)
    if result.returncode != 0:
        log.info("mount %s failed: %s", " ".join(args), result.stderr.strip())
    return result.returncode == 0


def ensure_write_access() -> bool:
    """Docker mounts /sys read-only; with SYS_ADMIN we can make it writable."""
    global SYSFS, PCI_DEVICES
    if not nvidia_functions():
        return False
    if writable(control_files()):
        return True
    if run_mount("-o", "remount,rw", str(SYSFS)) and writable(control_files()):
        return True
    # Fall back to a fresh read-write sysfs mount of our own.
    alt = Path("/run/sysfs-rw")
    alt.mkdir(parents=True, exist_ok=True)
    if run_mount("-t", "sysfs", "sysfs", str(alt)):
        original = SYSFS, PCI_DEVICES
        SYSFS, PCI_DEVICES = alt, alt / "bus/pci/devices"
        if nvidia_functions() and writable(control_files()):
            return True
        SYSFS, PCI_DEVICES = original
        subprocess.run(["umount", str(alt)], capture_output=True)
    return False


def apply(saving: bool) -> None:
    funcs = nvidia_functions()
    if not funcs:
        log.warning("No Nvidia chip found, nothing to do")
        return
    value = "auto" if saving else "on"
    for dev in funcs:
        if write(dev / "power/control", value):
            log.info("%s power/control -> %s", dev.name, value)
    if saving:
        # Let the port above the chip power down as well (needed for D3cold).
        port = parent_port(funcs[0])
        if port and read(port / "power/control") != "auto":
            if write(port / "power/control", "auto"):
                log.info("port %s power/control -> auto", port.name)


def status() -> tuple[str, dict]:
    funcs = nvidia_functions()
    gpu = graphics_function(funcs)
    if gpu is None:
        return "not found", {}
    power_state = read(gpu / "power_state") or "unknown"
    state = {"D3cold": "off", "D3hot": "sleeping", "D0": "on"}.get(power_state, power_state)
    attrs = {
        "pci_address": gpu.name,
        "power_state": power_state,
        "runtime_status": read(gpu / "power/runtime_status"),
        "control": read(gpu / "power/control"),
    }
    port = parent_port(gpu)
    if port:
        attrs["port"] = port.name
        attrs["port_power_state"] = read(port / "power_state")
        attrs["port_control"] = read(port / "power/control")
    return state, attrs


# ------------------------------------------------------- Home Assistant ----

HEADERS = {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"}


_last_logged: dict[str, object] = {}


def log_once(key: str, level: int, msg: str, *args) -> None:
    """Log a message only when it differs from the last one with the same key."""
    text = msg % args if args else msg
    if _last_logged.get(key) != text:
        _last_logged[key] = text
        log.log(level, text)


def clear_log(key: str, msg: str | None = None) -> None:
    if _last_logged.pop(key, None) is not None and msg:
        log.info(msg)


async def publish_status(session: aiohttp.ClientSession) -> None:
    state, attrs = status()
    log_once(
        "chip", logging.INFO, "Nvidia chip: %s (power_state=%s, control=%s, port %s=%s)",
        state, attrs.get("power_state"), attrs.get("control"),
        attrs.get("port"), attrs.get("port_power_state"),
    )
    if not TOKEN:
        return
    attrs.update(
        friendly_name="Nvidia chip power",
        icon="mdi:expansion-card-variant" if state == "on" else "mdi:expansion-card",
    )
    try:
        async with session.post(
            f"{API}/states/{SENSOR_ID}", headers=HEADERS, data=json.dumps({"state": state, "attributes": attrs})
        ) as resp:
            if resp.status >= 300:
                log_once("status", logging.WARNING, "Status update to Home Assistant failed: HTTP %s", resp.status)
            else:
                clear_log("status", "Status updates to Home Assistant work again")
    except aiohttp.ClientError as err:
        log_once("status", logging.WARNING, "Status update to Home Assistant failed: %s", err)


async def poll_loop(session: aiohttp.ClientSession) -> None:
    while True:
        await publish_status(session)
        await asyncio.sleep(POLL_SECONDS)


async def turn_off(session: aiohttp.ClientSession, entity_id: str) -> None:
    try:
        async with session.post(f"{API}/services/input_boolean/turn_off", headers=HEADERS,
                                data=json.dumps({"entity_id": entity_id})) as resp:
            if resp.status >= 300:
                log.warning("Could not turn off %s: HTTP %s", entity_id, resp.status)
    except aiohttp.ClientError as err:
        log.warning("Could not turn off %s: %s", entity_id, err)


async def get_state(session: aiohttp.ClientSession, entity_id: str) -> str | None:
    async with session.get(f"{API}/states/{entity_id}", headers=HEADERS) as resp:
        if resp.status != 200:
            return None
        return (await resp.json()).get("state")


class Ws:
    def __init__(self, ws: aiohttp.ClientWebSocketResponse):
        self.ws = ws
        self.next_id = 1

    async def call(self, msg: dict) -> dict:
        msg = {"id": self.next_id, **msg}
        self.next_id += 1
        await self.ws.send_json(msg)
        while True:
            reply = await self.ws.receive_json()
            if reply.get("id") == msg["id"]:
                return reply


async def ensure_switch(ws: Ws) -> str | None:
    """Find or create the helper switch; returns its entity id."""
    reply = await ws.call({"type": "input_boolean/list"})
    for item in reply.get("result") or []:
        if item.get("name") == SWITCH_NAME:
            return f"input_boolean.{item['id']}"
    reply = await ws.call(
        {"type": "input_boolean/create", "name": SWITCH_NAME, "icon": "mdi:expansion-card"}
    )
    if not reply.get("success"):
        log.error(
            "Could not create the switch (%s). Create a Toggle helper named '%s' "
            "in Settings > Devices & services > Helpers instead.",
            reply.get("error"), SWITCH_NAME,
        )
        return None
    log.info("Created switch input_boolean.%s (off). Turn it on to power the chip down.",
             reply["result"]["id"])
    return f"input_boolean.{reply['result']['id']}"


async def switch_loop(session: aiohttp.ClientSession) -> None:
    if not TOKEN:
        log.error(
            "No Supervisor token found, so the add-on can't talk to Home Assistant. "
            "Only the log shows the chip's state. Check that the add-on has "
            "Home Assistant API access."
        )
        return
    while True:
        try:
            async with session.ws_connect(WS_URL, heartbeat=30) as raw:
                await raw.receive_json()  # auth_required
                await raw.send_json({"type": "auth", "access_token": TOKEN})
                auth = await raw.receive_json()
                if auth.get("type") != "auth_ok":
                    raise RuntimeError(f"Home Assistant refused the login ({auth.get('message')})")
                clear_log("ws")
                log.info("Connected to Home Assistant")
                ws = Ws(raw)

                entity_id = await ensure_switch(ws)
                if entity_id is None:
                    await asyncio.sleep(300)
                    continue
                # Never re-apply power saving at startup: if it froze the laptop,
                # restarting must not freeze it again.
                if await get_state(session, entity_id) == "on":
                    log.warning("Switch was on at startup. Turning it off; power saving is "
                                "never re-applied automatically.")
                    await turn_off(session, entity_id)

                await ws.call({"type": "subscribe_events", "event_type": "state_changed"})
                log.info("Watching %s", entity_id)
                async for msg in raw:
                    if msg.type != aiohttp.WSMsgType.TEXT:
                        continue
                    data = msg.json()
                    event = data.get("event", {}).get("data", {})
                    if event.get("entity_id") != entity_id:
                        continue
                    new = (event.get("new_state") or {}).get("state")
                    if new == "on":
                        if not ALLOW:
                            log.error("Power saving is disabled in the add-on's configuration "
                                      "(allow_power_saving: false). Turning the switch back off.")
                            await turn_off(session, entity_id)
                            continue
                        apply(True)
                    elif new == "off":
                        if status()[0] in ("off", "sleeping"):
                            log.error("The chip is powered down. Waking it on this laptop can "
                                      "freeze the system, so it stays down until the next restart.")
                            continue
                        apply(False)
                    else:
                        continue
                    await asyncio.sleep(2)
                    await publish_status(session)
        except (aiohttp.ClientError, RuntimeError, asyncio.TimeoutError, TypeError, ValueError) as err:
            log_once("ws", logging.WARNING, "No connection to Home Assistant (%s). Retrying every 15 s.", err)
        await asyncio.sleep(15)


async def main() -> None:
    log.info("Supervisor token %s", "found" if TOKEN else "MISSING")
    log.info("allow_power_saving: %s", ALLOW)
    funcs = nvidia_functions()
    if funcs:
        log.info("Nvidia functions: %s", ", ".join(f.name for f in funcs))
    else:
        log.warning("No Nvidia chip found under %s", PCI_DEVICES)
    if ensure_write_access():
        log.info("Write access to the chip's power settings: YES (%s)",
                 ", ".join(str(f.parent.parent.name) for f in control_files()))
    else:
        log.error("Write access to the chip's power settings: NO. The switch will not work. "
                  "Check that the add-on is up to date (0.1.2 or later).")
    async with aiohttp.ClientSession() as session:
        await asyncio.gather(poll_loop(session), switch_loop(session))


if __name__ == "__main__":
    asyncio.run(main())
