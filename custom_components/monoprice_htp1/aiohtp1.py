"""The aiohttp Monoprice HTP-1 client library."""

import asyncio
import inspect
import math
from collections.abc import Callable
from contextlib import suppress
from json import dumps, loads
from logging import getLogger
from typing import Any

import aiodns
import aiohttp

from .peak import PeakMonitor

FILTER_TYPE_MAP = {"PeakingEQ": 0, "LowShelf": 1, "HighShelf": 2}
BEQ_SLOT_COUNT = 16  # Total PEQ slots (0-15)
# Limits of a BEQ filter on the unit's PEQ, as the WebUI applies them (restorePEQ*/setPEQQuality).
BEQ_LIMITS = {"freq": (10, 20000), "gain": (-99, 20), "q": (0.1, 10)}


def _num(v):
    """Convert float to int when the value is a whole number (e.g. 10.0 -> 10)."""
    if isinstance(v, float) and v == int(v):
        return int(v)
    return v


class AioHtp1Exception(Exception):
    pass


class ConnectionException(AioHtp1Exception):
    pass


class BeqError(AioHtp1Exception):
    """A BEQ entry was not loaded; the message says why. Nothing was sent to the unit."""


class Htp1:
    RECONNECT_DELAY_INITIAL = 3
    RECONNECT_DELAY_MAX = 60
    MSO_WAIT_TIMEOUT = 3
    WS_HEARTBEAT = 30  # seconds between pings; a silent drop is noticed and reconnected
    CAL_SLOT_COUNT = 6  # the device always keeps 6 calibration slots (/cal/slots/0..5)

    log = getLogger("aiohtp1")

    def __init__(self, host: str, session: aiohttp.ClientSession) -> None:
        self.host = host
        self.session = session

        self._websocket: aiohttp.ClientWebSocketResponse | None = None
        self._receive_task: asyncio.Task | None = None
        self._try_connect_task: asyncio.Task | None = None
       
        self._subscriptions: dict[str, list[Callable]] = {}
        self._state: dict[str, Any] | None = None
        self._state_ready = asyncio.Event()
        self._tx: dict[str, Any] | None = None
        # One transaction at a time; concurrent writers wait instead of failing.
        self._tx_lock = asyncio.Lock()

        self._trying_to_connect = False
        self._ha_stopping = False

        # If True, disable control entities (numbers/selects/buttons) when device is off/standby.
        # Sensors remain available regardless.
        self.lock_controls_when_off: bool = True

        # Text of the last "error ..." message the unit sent to this client.
        self.last_device_error: str | None = None

        self.reset()

        # Peak level / clipping from the meter feed; reads only while a peak entity needs it.
        self.peak = PeakMonitor(self)

    def reset(self):
        self._state = None
        self._tx = None
        self._state_ready.clear()

    @property
    def connected(self):
        return self._state_ready.is_set()

    #
    # CONNECT
    #

    async def connect(self):
        self.reset()
        url = f"ws://{self.host}/ws/controller"
        self.log.debug("connect: %s", url)

        try:
            self._websocket = await self.session.ws_connect(url, heartbeat=self.WS_HEARTBEAT)

        except asyncio.CancelledError:
            self.log.debug("connect cancelled: HA shutdown")
            raise

        except (TimeoutError, aiodns.error.DNSError, aiohttp.ClientError) as err:
            await self._disconnect()
            raise ConnectionException from err

        # Keep a local reference: the receive loop clears self._websocket if the
        # unit drops the socket right away (it does so while it is starting up).
        websocket = self._websocket

        # start receive loop
        self._receive_task = asyncio.create_task(self._receive())

        # request initial state
        try:
            await websocket.send_str("getmso")
            async with asyncio.timeout(self.MSO_WAIT_TIMEOUT):
                await self._state_ready.wait()
        except asyncio.CancelledError:
            raise
        except TimeoutError as err:
            await self._disconnect()
            raise ConnectionException("timeout waiting for initial state") from err
        except (aiohttp.ClientError, OSError, RuntimeError) as err:
            # e.g. ClientConnectionResetError: the socket closed before getmso was sent
            await self._disconnect()
            raise ConnectionException(f"connection closed during setup: {err!r}") from err

        await self._notify("#connection")

    #
    # DISCONNECT
    #

    async def _disconnect(self):
        if self._websocket is not None:
            with suppress(Exception):
                await self._websocket.close()

        if self._receive_task is not None:
            self._receive_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._receive_task
            self._receive_task = None

        self._websocket = None

    #
    # RECONNECT MANAGER
    #

    async def try_connect(self):
        if self._try_connect_task is not None and not self._try_connect_task.done():
            return  # already running
        self._try_connect_task = asyncio.create_task(self._try_connect_loop())

    async def _try_connect_loop(self):
        self._trying_to_connect = True
        delay = self.RECONNECT_DELAY_INITIAL

        try:
            while self._trying_to_connect:
                try:
                    await self.connect()
                    self.log.info("Connection to the HTP-1 at %s restored", self.host)
                    return
                except asyncio.CancelledError:
                    raise
                except ConnectionException as err:
                    self.log.debug("connect failed: %r", err)
                except Exception:
                    # Never let the loop die while the integration is running:
                    # nothing else would start it again.
                    self.log.exception("Unexpected error while reconnecting to the HTP-1; retrying")
                    with suppress(Exception):
                        await self._disconnect()

                # interruptible sleep
                remaining = delay
                while remaining > 0 and self._trying_to_connect:
                    await asyncio.sleep(1)
                    remaining -= 1

                delay = min(delay * 2, self.RECONNECT_DELAY_MAX)

        except asyncio.CancelledError:
            raise
        finally:
            self._trying_to_connect = False
            self._try_connect_task = None

    async def _stop_connect(self):
        self._trying_to_connect = False
        if self._try_connect_task:
            self._try_connect_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._try_connect_task
            self._try_connect_task = None

    #
    # RECEIVE LOOP
    #

    async def _receive(self):
        try:
            while True:
                try:
                    msg = await self._websocket.receive()
                except asyncio.CancelledError:
                    raise
                except Exception as err:
                    self.log.warning("socket error: %s", err)
                    break

                if msg.type in (
                    aiohttp.WSMsgType.CLOSE,
                    aiohttp.WSMsgType.CLOSED,
                    aiohttp.WSMsgType.ERROR,
                ):
                    break

                if msg.type != aiohttp.WSMsgType.TEXT:
                    continue

                data = msg.data
                if " " not in data:
                    continue

                cmd, payload = data.split(" ", 1)
                if cmd == "error":
                    self._handle_device_error(payload)
                    continue
                handler = getattr(self, f"_cmd_{cmd}", None)
                if not handler:
                    continue

                try:
                    await handler(loads(payload))
                except Exception:
                    self.log.exception("handler failed")

        finally:
            was_connected = self._state_ready.is_set()
            # Clear state to avoid exposing stale values after disconnect.
            self._state = None
            self._state_ready.clear()
            self._websocket = None
            self._receive_task = None

            # Schedule reconnect unless HA shutting down.
            if not self._ha_stopping:
                if was_connected:
                    self.log.info("Connection to the HTP-1 at %s lost; reconnecting", self.host)
                await self.try_connect()

            await self._notify("#connection")

    #
    # STOP
    #

    async def stop(self):
        self._ha_stopping = True
        await self.peak.stop()
        await self._stop_connect()
        await self._disconnect()
        self.reset()

    #
    # COMMAND HANDLERS
    #

    def _handle_device_error(self, payload: str) -> None:
        """The unit refused a change of this client ("error <text or JSON>")."""
        text = payload.strip()
        try:
            data = loads(text)
        except ValueError:
            data = None
        if isinstance(data, dict) and data.get("message"):
            text = str(data["message"])
        elif isinstance(data, str):
            text = data
        self.last_device_error = text
        self.log.warning("The HTP-1 refused a change: %s", text)

    async def _cmd_mso(self, payload):
        self._state = payload
        self._state_ready.set()


    async def _cmd_msoupdate(self, payload):
        # Device may send updates before the initial full state snapshot.
        if self._state is None:
            self.log.debug("msoupdate ignored before initial mso snapshot: %r", payload)
            return

        if not isinstance(payload, list):
            payload = [payload]

        for piece in payload:
            try:
                if not isinstance(piece, dict):
                    continue

                op = piece.get("op")
                if op not in ("add", "replace", "remove"):
                    continue

                raw_path = piece.get("path")
                if not isinstance(raw_path, str) or not raw_path.startswith("/"):
                    continue

                parts = [p for p in raw_path[1:].split("/") if p]
                if not parts:
                    continue

                target = self._state
                final = parts.pop()

                # Traverse intermediate nodes safely.
                for node in parts:
                    if isinstance(target, list):
                        node = int(node)
                    target = target[node]

                if op == "remove":
                    if isinstance(target, dict):
                        target.pop(final, None)
                    elif isinstance(target, list):
                        del target[int(final)]
                    await self._notify(raw_path, None)
                    continue

                value = piece.get("value")

                # Apply final assignment, supporting both dict and list targets.
                if isinstance(target, list):
                    idx = int(final)
                    if idx == len(target) and op == "add":
                        target.append(value)
                    elif 0 <= idx < len(target):
                        target[idx] = value
                    else:
                        self.log.debug("msoupdate list index out of range: %s", raw_path)
                        continue
                else:
                    target[final] = value

                await self._notify(raw_path, value)

            except (KeyError, IndexError, ValueError, TypeError):
                self.log.debug("msoupdate apply failed: %r", piece, exc_info=True)

    
    def subscribe(self, subject, callback):
        """Subscribe to a subject. Callback may be sync or async."""
        subs = self._subscriptions.setdefault(subject, [])
        subs.append(callback)

        def unsubscribe():
            try:
                subs.remove(callback)
            except ValueError:
                pass

        return unsubscribe


    async def _notify(self, subject, value=None):
        """Notify subscribers. Supports both sync and async callbacks."""
        for cb in self._subscriptions.get(subject, []):
            try:
                res = cb(value)
                if inspect.isawaitable(res):
                    await res
            except Exception:
                self.log.debug("subscription callback failed for %s", subject, exc_info=True)

        # When a parent path is updated with a dict, also notify child-path subscribers.
        # The device sends e.g. "/videostat" as a whole-object replace, so sensors
        # subscribed to "/videostat/HDRstatus" would otherwise never fire.
        if isinstance(value, dict):
            prefix = subject + "/"
            for sub_path, cbs in list(self._subscriptions.items()):
                if not sub_path.startswith(prefix):
                    continue
                relative = sub_path[len(prefix):]
                child_value = value
                try:
                    for part in relative.split("/"):
                        child_value = child_value[part]
                except (KeyError, TypeError):
                    child_value = None
                for cb in cbs:
                    try:
                        res = cb(child_value)
                        if inspect.isawaitable(res):
                            await res
                    except Exception:
                        self.log.debug("subscription callback failed for %s", sub_path, exc_info=True)

    #
    # TRANSACTION SYSTEM
    #

    async def __aenter__(self):
        await self._tx_lock.acquire()
        self._tx = {}
        return self

    async def __aexit__(self, exc_type, exc, tb):
        self._tx = None
        self._tx_lock.release()


    async def commit(self):
        if not self._tx:
            return False

        if not self._websocket:
            raise AioHtp1Exception("Not connected")

        ops = [{"op": "replace", "path": k, "value": v} for k, v in self._tx.items()]
        payload = dumps(ops, separators=(",", ":"))
        await self._websocket.send_str(f"changemso {payload}")

        self._tx = {}
        return True


    async def send_avcui(self, command: str):
        if not self._websocket:
            raise AioHtp1Exception("Not connected")

        msg = f'avcui "{command}"'
        self.log.debug("send_avcui: %s", msg)

        await self._websocket.send_str(msg)



    #
    # ALL PROPERTY ACCESSORS
    #


    @property
    def serial_number(self):
        """Retrieve the HTP-1 device's serial number."""
        if not self._state:
            return None
        versions = self._state.get("versions")
        if not isinstance(versions, dict):
            return None
        return versions.get("SerialNumber")

    @property
    def unit_name(self):
        """The name the owner gave the unit (/unitname), or None."""
        if not self._state:
            return None
        name = self._state.get("unitname")
        if not isinstance(name, str) or not name.strip():
            return None
        return name.strip()

    @property
    def cal_vph(self):
        if not self._state:
            return None
        cal = self._state.get("cal")
        if not isinstance(cal, dict):
            return None
        return cal.get("vph")

    @property
    def cal_vpl(self):
        if not self._state:
            return None
        cal = self._state.get("cal")
        if not isinstance(cal, dict):
            return None
        return cal.get("vpl")

    @property
    def power_on_vol(self):
        """Retrieve the HTP-1 power-on volume."""
        if self._tx is not None and "/powerOnVol" in self._tx:
            return self._tx["/powerOnVol"]
        if not self._state:
            return None
        return self._state.get("powerOnVol")

    # Paths whose changes can alter the selected calibration slot or its contents.
    CAL_SLOT_PATHS = ("/cal/currentdiracslot", "/cal/slots") + tuple(
        f"/cal/slots/{i}{sub}"
        for i in range(CAL_SLOT_COUNT)
        for sub in ("", "/name", "/valid", "/filterType")
    )

    def _current_cal_slot(self) -> dict | None:
        """Return the selected calibration slot (/cal/slots/<currentdiracslot>)."""
        if not self._state:
            return None

        cal = self._state.get("cal", {})
        if not isinstance(cal, dict):
            return None

        idx = cal.get("currentdiracslot", None)
        try:
            idx = int(idx)
        except (TypeError, ValueError):
            return None

        slots = cal.get("slots", [])
        if not isinstance(slots, list) or idx < 0 or idx >= len(slots):
            return None

        slot = slots[idx]
        return slot if isinstance(slot, dict) else None

    @property
    def cal_current_slot_name(self):
        slot = self._current_cal_slot()
        if slot is None:
            return None
        name = slot.get("name")
        return name or None

    @property
    def cal_current_filter_type(self) -> str | None:
        """Dirac filter type of the selected slot as the device stores it
        ("Dirac Live", "Dirac Live Bass Management", "Dirac Live Bass Control",
        "Dirac Active Room Treatment"), or None when the slot holds no filter.
        A valid slot without a type counts as "Dirac Live", as in the WebUI."""
        slot = self._current_cal_slot()
        if slot is None or not slot.get("valid"):
            return None
        return slot.get("filterType") or "Dirac Live"

    # Paths whose changes can alter a channel's total delay (see total_delay).
    @classmethod
    def total_delay_paths(cls, channel: str) -> tuple[str, ...]:
        return cls.CAL_SLOT_PATHS + (
            "/cal", "/cal/diracactive", "/cal/currentLayout", "/cal/availableFilterLayouts",
        ) + tuple(
            f"/cal/slots/{i}{sub}"
            for i in range(cls.CAL_SLOT_COUNT)
            for sub in ("/checksum", "/channels", f"/channels/{channel}",
                        f"/channels/{channel}/delay", f"/channels/{channel}/caldelay")
        )

    def total_delay(self, channel: str) -> float | None:
        """Dirac delay plus user delay of `channel` in the selected slot, in ms.

        As the WebUI's Calibration page (getTotalDelay/getCalDelay): the Dirac part
        counts as 0 while Dirac is off or the slot has no filter for the current
        speaker layout (useMso.js diracNoFilter)."""
        slot = self._current_cal_slot()
        if slot is None:
            return None
        channels = slot.get("channels")
        chan = channels.get(channel) if isinstance(channels, dict) else None
        if not isinstance(chan, dict):
            return None
        user = chan.get("delay")
        if isinstance(user, bool) or not isinstance(user, (int, float)):
            return None

        cal = self._state.get("cal") or {}
        layouts = cal.get("availableFilterLayouts")
        no_filter = (
            slot.get("valid") is False
            or slot.get("checksum") == 31802
            or not isinstance(layouts, list)
            or cal.get("currentLayout") not in layouts
        )
        dirac = 0
        if cal.get("diracactive") != "off" and not no_filter:
            dirac = chan.get("caldelay")
            if isinstance(dirac, bool) or not isinstance(dirac, (int, float)):
                return None
        return round(dirac + user, 3)

    @property
    def cal_slot_count(self) -> int:
        """Number of slots the unit offers (/cal/num_dirac_slots: 6, or 3 on some units)."""
        cal = (self._state or {}).get("cal")
        slots = cal.get("slots") if isinstance(cal, dict) else None
        if not isinstance(slots, list):
            return 0
        count = cal.get("num_dirac_slots")
        if not isinstance(count, int) or isinstance(count, bool) or count <= 0:
            count = self.CAL_SLOT_COUNT
        return min(count, len(slots), self.CAL_SLOT_COUNT)

    def cal_slot_info(self, index: int) -> tuple[str, str | None]:
        """Name and Dirac filter type (None when empty) of calibration slot `index`."""
        slots = ((self._state or {}).get("cal") or {}).get("slots") or []
        slot = slots[index] if 0 <= index < len(slots) and isinstance(slots[index], dict) else {}
        name = str(slot.get("name") or "").strip() or f"Slot {index + 1}"
        filter_type = (slot.get("filterType") or "Dirac Live") if slot.get("valid") else None
        return name, filter_type

    @property
    def dirac_busy(self) -> bool:
        """True while a slot switch or a filter repair runs; the unit refuses slot changes then."""
        cal = (self._state or {}).get("cal")
        if not isinstance(cal, dict):
            return False
        switch = cal.get("diracSwitch")
        switch = switch if isinstance(switch, dict) else {}
        return bool(
            switch.get("locked")
            or switch.get("state") in ("requested", "running")
            or cal.get("diracRepairControlsLocked")
            or cal.get("diracRepairState") == "running"
        )


    @property
    def cal_current_dirac_slot(self):
        if not self._state:
            return None
        try:
            return int(self._state["cal"]["currentdiracslot"])
        except Exception:
            return None

    @cal_current_dirac_slot.setter
    def cal_current_dirac_slot(self, value):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        v = int(value)
        if v < 0 or v >= self.CAL_SLOT_COUNT:
            raise AioHtp1Exception(f"slot out of range (0-{self.CAL_SLOT_COUNT - 1})")
        self._tx["/cal/currentdiracslot"] = v


    @property
    def loudness_raw(self):
        if not self._state:
            return "off"
        return self._state.get("loudness", "off")

    @property
    def muted(self):
        if self._tx is not None and "/muted" in self._tx:
            return self._tx["/muted"]
        if not self._state:
            return False
        return self._state.get("muted", False)


    @muted.setter
    def muted(self, value):
        """Set the HTP-1 device's muted value."""
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/muted"] = value

    @property
    def volume(self):
        if self._tx is not None and "/volume" in self._tx:
            return self._tx["/volume"]
        if not self._state:
            return None
        return self._state.get("volume")


    @volume.setter
    def volume(self, value):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/volume"] = value

    @property
    def power(self):
        if self._tx is not None and "/powerIsOn" in self._tx:
            return self._tx["/powerIsOn"]
        if not self._state:
            return None
        return self._state.get("powerIsOn")

    @power.setter
    def power(self, value):
        """Set the HTP-1 device's power state."""
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/powerIsOn"] = value

    #
    # AMP TRIGGERS (firmware 2.2.0+: /triggers/N/on, N = 0..3)
    #

    TRIGGER_COUNT = 4

    def trigger_on(self, index: int) -> bool | None:
        """Return the real output state of trigger `index` (0-3).

        None when the device does not publish it (firmware older than 2.2.0)
        or the state is not loaded.
        """
        path = f"/triggers/{index}/on"
        if self._tx is not None and path in self._tx:
            return self._tx[path]
        if not self._state:
            return None
        triggers = self._state.get("triggers")
        if not isinstance(triggers, dict):
            return None
        trigger = triggers.get(str(index))
        if not isinstance(trigger, dict):
            return None
        value = trigger.get("on")
        return None if value is None else bool(value)

    def set_trigger_on(self, index: int, value: bool) -> None:
        """Queue a trigger output change; the device reports the real state back."""
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        if not 0 <= index < self.TRIGGER_COUNT:
            raise AioHtp1Exception(f"invalid trigger index: {index}")
        self._tx[f"/triggers/{index}/on"] = bool(value)


    @property
    def input(self):
        if not self._state:
            return None

        _id = None
        if self._tx is not None and "/input" in self._tx:
            _id = self._tx["/input"]

        if _id is None:
            _id = self._state.get("input")

        try:
            return self._state["inputs"][_id]["label"]
        except Exception:
            return None


    @input.setter
    def input(self, value):
        """Set the HTP-1 device's input."""
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        for _id, info in self._state["inputs"].items():
            if value == info["label"]:
                self._tx["/input"] = _id
                return
        raise AioHtp1Exception(f"input '{value}' not found")


    @property
    def inputs(self):
        if not self._state:
            return []
        try:
            return [
                i["label"]
                for i in self._state["inputs"].values()
                if i.get("visible") and not self._addon_disabled(i.get("addon"))
            ]
        except Exception:
            return []

    def _addon_disabled(self, addon) -> bool:
        """True for an input of an addon that is switched off (the WebUI hides those)."""
        if not addon:
            return False
        svronly = self._state.get("svronly") if self._state else None
        addons = svronly.get("addons") if isinstance(svronly, dict) else None
        info = addons.get(addon) if isinstance(addons, dict) else None
        return isinstance(info, dict) and info.get("enabled") is False


    @property
    def secondary_volume(self):
        if not self._state:
            return None
        try:
            return self._state["secondaryVolume"]
        except Exception:
            return None

    @secondary_volume.setter
    def secondary_volume(self, value):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/secondaryVolume"] = value


    @property
    def secondary_poweron_volume(self):
        if not self._state:
            return None
        try:
            return self._state["secondaryPowerOnVolume"]
        except Exception:
            return None

    @secondary_poweron_volume.setter
    def secondary_poweron_volume(self, value):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/secondaryPowerOnVolume"] = value


    @property
    def secondary_muted(self):
        if self._tx is not None and "/secondaryMuted" in self._tx:
            return self._tx["/secondaryMuted"]
        if not self._state:
            return False
        return self._state.get("secondaryMuted", False)


    @secondary_muted.setter
    def secondary_muted(self, value):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/secondaryMuted"] = value


    @property
    def dialnorm(self):
        if self._tx is not None and "/dialnorm" in self._tx:
            return self._tx["/dialnorm"]
        if not self._state:
            return None
        return self._state.get("dialnorm")

    @dialnorm.setter
    def dialnorm(self, value):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/dialnorm"] = value


    @property
    def dialogenh(self):
        if not self._state:
            return None
        try:
            return self._state["dialogEnh"]
        except Exception:
            return None

    @dialogenh.setter
    def dialogenh(self, value):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/dialogEnh"] = value


    @property
    def dirac_active(self):
        if not self._state:
            return None
        if self._tx is not None and "/cal/diracactive" in self._tx:
            return self._tx["/cal/diracactive"]
        cal = self._state.get("cal")
        if not isinstance(cal, dict):
            return None
        return cal.get("diracactive")

    @dirac_active.setter
    def dirac_active(self, value):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/cal/diracactive"] = value


    @property
    def night_mode(self):
        if not self._state:
            return None
        if self._tx is not None and "/night" in self._tx:
            return self._tx["/night"]
        return self._state.get("night")

    @night_mode.setter
    def night_mode(self, value):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/night"] = value


    @property
    def upmix(self):
        if not self._state:
            return None
        if self._tx is not None and "/upmix/select" in self._tx:
            return self._tx["/upmix/select"]
        upmix = self._state.get("upmix")
        if not isinstance(upmix, dict):
            return None
        return upmix.get("select")


    @upmix.setter
    def upmix(self, value):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/upmix/select"] = value

    @property
    def upmixes(self):
        if not self._state:
            return []
        try:
            return [
                k for k, v in self._state["upmix"].items()
                if k != "select" and v.get("homevis")
            ]
        except Exception:
            return []

    @property
    def loudness_curve(self):
        if not self._state:
            return None
        if self._tx is not None and "/loudnessCurve" in self._tx:
            return self._tx["/loudnessCurve"]
        return self._state.get("loudnessCurve")

    @loudness_curve.setter
    def loudness_curve(self, value):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/loudnessCurve"] = value

    @property
    def lcvc_selected_curve(self):
        if not self._state:
            return None
        if self._tx is not None and "/lcvc/selectedCurve" in self._tx:
            return self._tx["/lcvc/selectedCurve"]
        lcvc = self._state.get("lcvc")
        if not isinstance(lcvc, dict):
            return None
        return lcvc.get("selectedCurve")

    @lcvc_selected_curve.setter
    def lcvc_selected_curve(self, value):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/lcvc/selectedCurve"] = value

    _LCVC_VINTAGE_DEFAULTS = {
        "/lcvc/freq":     20,
        "/lcvc/lsh/freq": 63,
        "/lcvc/lsh/gain": 0.65,
        "/lcvc/lsh/bw":   3.0227,
        "/lcvc/peq/freq": 1000,
        "/lcvc/peq/gain": 0.045,
        "/lcvc/peq/bw":   4.7529,
        "/lcvc/hsh/freq": 12700,
        "/lcvc/hsh/gain": 0.3,
        "/lcvc/hsh/bw":   3.0227,
    }

    def save_lcvc_params(self):
        """Copy /lcvc/* → /lcvc/saved/* in current transaction."""
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        lcvc = self._state.get("lcvc") if self._state else None
        if not isinstance(lcvc, dict):
            return
        self._tx["/lcvc/saved/freq"] = lcvc.get("freq", self._LCVC_VINTAGE_DEFAULTS["/lcvc/freq"])
        for sub in ("lsh", "peq", "hsh"):
            sub_dict = lcvc.get(sub) or {}
            for key in ("freq", "gain", "bw"):
                self._tx[f"/lcvc/saved/{sub}/{key}"] = sub_dict.get(
                    key, self._LCVC_VINTAGE_DEFAULTS[f"/lcvc/{sub}/{key}"]
                )

    def restore_lcvc_saved_params(self):
        """Copy /lcvc/saved/* → /lcvc/* in current transaction."""
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        lcvc = self._state.get("lcvc") if self._state else None
        if not isinstance(lcvc, dict):
            return
        saved = lcvc.get("saved")
        if not isinstance(saved, dict):
            return
        self._tx["/lcvc/freq"] = saved.get("freq", self._LCVC_VINTAGE_DEFAULTS["/lcvc/freq"])
        for sub in ("lsh", "peq", "hsh"):
            sub_dict = saved.get(sub) or {}
            for key in ("freq", "gain", "bw"):
                path = f"/lcvc/{sub}/{key}"
                self._tx[path] = sub_dict.get(key, self._LCVC_VINTAGE_DEFAULTS[path])

    def reset_lcvc_vintage_defaults(self):
        """Set /lcvc/* to vintage defaults in current transaction."""
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx.update(self._LCVC_VINTAGE_DEFAULTS)

    @property
    def bass_level(self):
        if not self._state:
            return None
        try:
            return self._state["eq"]["bass"]["level"]
        except Exception:
            return None

    @bass_level.setter
    def bass_level(self, value):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/eq/bass/level"] = value

    @property
    def bass_frequency(self):
        if not self._state:
            return None
        try:
            return self._state["eq"]["bass"]["freq"]
        except Exception:
            return None

    @bass_frequency.setter
    def bass_frequency(self, value):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/eq/bass/freq"] = value

    @property
    def treble_level(self):
        if not self._state:
            return None
        try:
            return self._state["eq"]["treble"]["level"]
        except Exception:
            return None

    @treble_level.setter
    def treble_level(self, value):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/eq/treble/level"] = value

    @property
    def treble_frequency(self):
        if not self._state:
            return None
        try:
            return self._state["eq"]["treble"]["freq"]
        except Exception:
            return None

    @treble_frequency.setter
    def treble_frequency(self, value):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/eq/treble/freq"] = value

    @property
    def tone_control(self):
        if not self._state:
            return False
        try:
            return self._state["eq"]["tc"]
        except Exception:
            return False

    @tone_control.setter
    def tone_control(self, value: bool):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/eq/tc"] = value

    @property
    def widesynth(self):
        if not self._state:
            return False
        try:
            return self._state["upmix"]["dts"]["ws"]
        except Exception:
            return False

    @widesynth.setter
    def widesynth(self, value: bool):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/upmix/dts/ws"] = value

    @property
    def aurohs(self):
        if not self._state:
            return False
        return self._state["upmix"]["auro"]["highSides"] == "on"           

    @aurohs.setter
    def aurohs(self, value):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/upmix/auro/highSides"] = "on" if value else "off"

    def _auro(self, key: str):
        path = f"/upmix/auro/{key}"
        if self._tx is not None and path in self._tx:
            return self._tx[path]
        try:
            return self._state["upmix"]["auro"][key]
        except (KeyError, TypeError):
            return None

    @property
    def auro_preset(self) -> int | None:
        """AuroMatic preset: 0 Small, 1 Medium, 2 Large, 3 Movie, 4 Speech."""
        return self._auro("preset")

    @auro_preset.setter
    def auro_preset(self, value: int):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/upmix/auro/preset"] = int(value)

    @property
    def auro_strength(self) -> int | None:
        """AuroMatic strength, 1-16 (default 13)."""
        return self._auro("strength")

    @auro_strength.setter
    def auro_strength(self, value):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/upmix/auro/strength"] = int(value)

    @property
    def loudness_cal(self):
        if not self._state:
            return None
        return self._state.get("loudnessCal")

    @loudness_cal.setter
    def loudness_cal(self, value):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/loudnessCal"] = value

    @property
    def loudness_status(self):
        if not self._state:
            return False
        return self._state.get("loudness") == "on"


    @loudness_status.setter
    def loudness_status(self, value):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")

        self._tx["/loudness"] = "on" if value else "off"


    @property
    def lipsync_delay(self):
        if not self._state:
            return None
        try:
            return self._state["cal"]["lipsync"]
        except Exception:
            return None

    @lipsync_delay.setter
    def lipsync_delay(self, value):
        """Set the delay of the active input, as the WebUI does.

        The unit has one live delay (/cal/lipsync); each input keeps its own
        (/inputs/<id>/delay), which Node-RED copies to the live delay when the
        input becomes active. Writing both keeps the change when the input is
        switched and shows it on the input's page of the WebUI.
        """
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/cal/lipsync"] = value
        input_id = self._state.get("input") if self._state else None
        inputs = self._state.get("inputs") if self._state else None
        if (
            isinstance(inputs, dict)
            and isinstance(inputs.get(input_id), dict)
            and "delay" in inputs[input_id]
        ):
            self._tx[f"/inputs/{input_id}/delay"] = value

    @property
    def display_brightness(self):
        if not self._state:
            return None
        try:
            return self._state["hw"]["fpBright"]
        except Exception:
            return None

    @display_brightness.setter
    def display_brightness(self, value):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/hw/fpBright"] = value


    @property
    def video_resolution(self):
        try:
            return self._state["videostat"]["VideoResolution"]
        except Exception:
            return None

    @property
    def video_colorspace(self):
        try:
            return self._state["videostat"]["VideoColorSpace"]
        except Exception:
            return None

    @property
    def video_mode(self):
        try:
            return self._state["videostat"]["VideoMode"]
        except Exception:
            return None

    @property
    def video_bitdepth(self):
        try:
            return self._state["videostat"]["VideoBitDepth"]
        except Exception:
            return None

    @property
    def video_hdrstatus(self):
        try:
            value = self._state["videostat"].get("HDRstatus")
            return value if value else "SDR"
        except Exception:
            return "SDR"

    @property
    def peq_status(self):
        try:
            return self._state["peq"]["peqsw"]
        except Exception:
            return None

    @property
    def sourceprogram(self):
        try:
            return self._state["status"]["DECSourceProgram"]
        except Exception:
            return None

    @property
    def surroundmode(self):
        try:
            return self._state["status"]["SurroundMode"]
        except Exception:
            return None

    @property
    def decsamplerate(self):
        try:
            return self._state["status"]["DECSampleRate"]
        except Exception:
            return None

    @property
    def decprogramformat(self):
        try:
            return self._state["status"]["DECProgramFormat"]
        except Exception:
            return None

    @property
    def enclisteningformat(self):
        try:
            return self._state["status"]["ENCListeningFormat"]
        except Exception:
            return None

    @property
    def currentlayout(self):
        try:
            return self._state["cal"]["currentLayout"]
        except Exception:
            return None


    @property
    def channeltrim_left(self):
        try:
            return self._state["channeltrim"]["channels"]["lf"]
        except Exception:
            return None

    @channeltrim_left.setter
    def channeltrim_left(self, value):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/channeltrim/channels/lf"] = value


    @property
    def channeltrim_right(self):
        try:
            return self._state["channeltrim"]["channels"]["rf"]
        except Exception:
            return None

    @channeltrim_right.setter
    def channeltrim_right(self, value):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/channeltrim/channels/rf"] = value


    @property
    def channeltrim_center(self):
        try:
            return self._state["channeltrim"]["channels"]["c"]
        except Exception:
            return None

    @channeltrim_center.setter
    def channeltrim_center(self, value):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/channeltrim/channels/c"] = value


    @property
    def channeltrim_lfe(self):
        try:
            return self._state["channeltrim"]["channels"]["lfe"]
        except Exception:
            return None

    @channeltrim_lfe.setter
    def channeltrim_lfe(self, value):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/channeltrim/channels/lfe"] = value


    @property
    def channeltrim_rightsurround(self):
        try:
            return self._state["channeltrim"]["channels"]["rs"]
        except Exception:
            return None

    @channeltrim_rightsurround.setter
    def channeltrim_rightsurround(self, value):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/channeltrim/channels/rs"] = value


    @property
    def channeltrim_leftsurround(self):
        try:
            return self._state["channeltrim"]["channels"]["ls"]
        except Exception:
            return None

    @channeltrim_leftsurround.setter
    def channeltrim_leftsurround(self, value):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/channeltrim/channels/ls"] = value


    @property
    def channeltrim_rightback(self):
        try:
            return self._state["channeltrim"]["channels"]["rb"]
        except Exception:
            return None

    @channeltrim_rightback.setter
    def channeltrim_rightback(self, value):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/channeltrim/channels/rb"] = value


    @property
    def channeltrim_leftback(self):
        try:
            return self._state["channeltrim"]["channels"]["lb"]
        except Exception:
            return None

    @channeltrim_leftback.setter
    def channeltrim_leftback(self, value):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/channeltrim/channels/lb"] = value



    @property
    def channeltrim_ltf(self):
        try:
            return self._state["channeltrim"]["channels"]["ltf"]
        except Exception:
            return None

    @channeltrim_ltf.setter
    def channeltrim_ltf(self, value):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/channeltrim/channels/ltf"] = value


    @property
    def channeltrim_rtf(self):
        try:
            return self._state["channeltrim"]["channels"]["rtf"]
        except Exception:
            return None

    @channeltrim_rtf.setter
    def channeltrim_rtf(self, value):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/channeltrim/channels/rtf"] = value


    @property
    def channeltrim_ltm(self):
        try:
            return self._state["channeltrim"]["channels"]["ltm"]
        except Exception:
            return None

    @channeltrim_ltm.setter
    def channeltrim_ltm(self, value):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/channeltrim/channels/ltm"] = value


    @property
    def channeltrim_rtm(self):
        try:
            return self._state["channeltrim"]["channels"]["rtm"]
        except Exception:
            return None

    @channeltrim_rtm.setter
    def channeltrim_rtm(self, value):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/channeltrim/channels/rtm"] = value


    @property
    def channeltrim_ltr(self):
        try:
            return self._state["channeltrim"]["channels"]["ltr"]
        except Exception:
            return None

    @channeltrim_ltr.setter
    def channeltrim_ltr(self, value):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/channeltrim/channels/ltr"] = value


    @property
    def channeltrim_rtr(self):
        try:
            return self._state["channeltrim"]["channels"]["rtr"]
        except Exception:
            return None

    @channeltrim_rtr.setter
    def channeltrim_rtr(self, value):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/channeltrim/channels/rtr"] = value


    @property
    def channeltrim_lw(self):
        try:
            return self._state["channeltrim"]["channels"]["lw"]
        except Exception:
            return None

    @channeltrim_lw.setter
    def channeltrim_lw(self, value):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/channeltrim/channels/lw"] = value


    @property
    def channeltrim_rw(self):
        try:
            return self._state["channeltrim"]["channels"]["rw"]
        except Exception:
            return None

    @channeltrim_rw.setter
    def channeltrim_rw(self, value):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/channeltrim/channels/rw"] = value


    @property
    def channeltrim_lfh(self):
        try:
            return self._state["channeltrim"]["channels"]["lfh"]
        except Exception:
            return None

    @channeltrim_lfh.setter
    def channeltrim_lfh(self, value):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/channeltrim/channels/lfh"] = value


    @property
    def channeltrim_rfh(self):
        try:
            return self._state["channeltrim"]["channels"]["rfh"]
        except Exception:
            return None

    @channeltrim_rfh.setter
    def channeltrim_rfh(self, value):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/channeltrim/channels/rfh"] = value


    @property
    def channeltrim_lhb(self):
        try:
            return self._state["channeltrim"]["channels"]["lhb"]
        except Exception:
            return None

    @channeltrim_lhb.setter
    def channeltrim_lhb(self, value):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/channeltrim/channels/lhb"] = value


    @property
    def channeltrim_rhb(self):
        try:
            return self._state["channeltrim"]["channels"]["rhb"]
        except Exception:
            return None

    @channeltrim_rhb.setter
    def channeltrim_rhb(self, value):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/channeltrim/channels/rhb"] = value

    # ------------------------------------------------------------------
    # Seat Shaker
    # ------------------------------------------------------------------

    @property
    def shaker_mute(self) -> bool:
        try:
            val = self._state["shaker"]["mute"]
            if isinstance(val, str):
                return val.lower() == "on"
            return bool(val)
        except Exception:
            return False

    @shaker_mute.setter
    def shaker_mute(self, value: bool):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/shaker/mute"] = "on" if value else "off"

    @property
    def shaker_trim(self):
        try:
            return self._state["shaker"]["trim"]
        except Exception:
            return None

    @shaker_trim.setter
    def shaker_trim(self, value):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/shaker/trim"] = value

    @property
    def shaker_active_preset(self) -> str | None:
        try:
            val = self._state["shaker"]["activePreset"]
            # false means no preset is active
            if val is False or val is None:
                return None
            return str(int(val))
        except Exception:
            return None

    @shaker_active_preset.setter
    def shaker_active_preset(self, value: str):
        if self._tx is None:
            raise AioHtp1Exception("no transaction in progress")
        self._tx["/shaker/activePreset"] = int(value)

    @property
    def shaker_output(self) -> str | None:
        try:
            return self._state["shaker"]["output"]
        except Exception:
            return None

    # ------------------------------------------------------------------
    # BEQ (Bass EQ) support
    # ------------------------------------------------------------------

    @property
    def beq_active(self) -> str | None:
        """Title of the currently loaded BEQ filter, or None."""
        if not self._state:
            return None
        return self._state.get("peq", {}).get("beqActive")

    async def send_raw_ops(self, ops: list[dict]) -> bool:
        """Send a list of raw JSON-Patch ops via changemso."""
        if not ops:
            return True
        if not self._websocket:
            raise AioHtp1Exception("Not connected")
        payload = dumps(ops, separators=(",", ":"))
        await self._websocket.send_str(f"changemso {payload}")
        return True

    def _get_sub_channels(self) -> list[str]:
        """Return sub channel keys for PEQ/BEQ operations.

        When PEQ location is "pre", only sub1 is used (displayed as LFE
        in the device UI). When "post", all present sub channels are used.
        """
        if not self._state:
            return ["sub1"]
        peq_location = self._state.get("peq", {}).get("location", "post")
        if peq_location == "pre":
            return ["sub1"]
        speakers = self._state.get("speakers", {}).get("groups", {})
        subs = []
        for key, val in speakers.items():
            if key.startswith("sub") and isinstance(val, dict):
                if val.get("present", False):
                    subs.append(key)
        return subs or ["sub1"]

    async def clear_beq(self) -> bool:
        """Clear all BEQ-tagged filters from all PEQ slots on all sub channels.

        Scans all 16 slots and all possible sub channels regardless of current
        speaker config — matches BassEq.vue clearAllExistingBeqFilters() behavior.
        """
        if not self._state:
            return False
        ops: list[dict] = []
        peq = self._state.get("peq", {})
        slots = peq.get("slots", [])
        all_subs = ["sub1", "sub2", "sub3", "sub4", "sub5"]

        for i in range(min(16, len(slots))):
            channels = slots[i].get("channels", {})
            for ch in all_subs:
                ch_data = channels.get(ch, {})
                if ch_data.get("beq"):
                    ops.extend([
                        {"op": "replace", "path": f"/peq/slots/{i}/channels/{ch}/Fc", "value": 100},
                        {"op": "replace", "path": f"/peq/slots/{i}/channels/{ch}/gaindB", "value": 0},
                        {"op": "replace", "path": f"/peq/slots/{i}/channels/{ch}/Q", "value": 1},
                        {"op": "replace", "path": f"/peq/slots/{i}/channels/{ch}/FilterType", "value": 0},
                        {"op": "remove", "path": f"/peq/slots/{i}/channels/{ch}/beq"},
                    ])

        if "beqActive" in peq:
            ops.append({"op": "remove", "path": "/peq/beqActive"})

        if ops:
            return await self.send_raw_ops(ops)
        return True

    def _beq_plan(self, filters: list[dict]) -> dict[str, list[tuple[int, dict]]]:
        """Decide where every filter goes, per subwoofer channel, before anything is sent.

        Follows the WebUI (beq/applyPlan.js): the whole entry or nothing. Raises
        BeqError when BEQ is locked, a filter cannot be used, or the free PEQ bands
        of a channel do not fit all filters. Frequency, gain and Q beyond BEQ_LIMITS
        are limited to them.
        """
        cal = self._state.get("cal") if self._state else None
        cal = cal if isinstance(cal, dict) else {}
        if cal.get("allowBEQ") not in (None, "yes"):
            raise BeqError(
                "BEQ is locked on the HTP-1 by the current PEQ and Dirac settings. "
                "Set the PEQ location to pre to use BEQ."
            )
        if cal.get("caltoolconnected"):
            raise BeqError("BEQ cannot be changed while the Dirac calibration tool is connected.")

        expanded: list[dict] = []
        for filt in filters:
            ftype = filt.get("type")
            if ftype not in FILTER_TYPE_MAP:
                raise BeqError(f"This BEQ entry uses an unsupported filter type ({ftype}).")
            values = {key: filt.get(key) for key in ("freq", "gain", "q")}
            for key, value in values.items():
                if (
                    isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or not math.isfinite(value)
                ):
                    raise BeqError(f"This BEQ entry has an invalid {key} value ({value}).")
                # A value beyond what the PEQ takes is limited, not refused.
                low, high = BEQ_LIMITS[key]
                limited = min(max(value, low), high)
                if limited != value:
                    self.log.info("BEQ %s %s limited to %s", key, value, limited)
                    values[key] = limited
            count = filt.get("count", 1)
            if (
                isinstance(count, bool)
                or not isinstance(count, int)
                or not 1 <= count <= BEQ_SLOT_COUNT
            ):
                raise BeqError(f"This BEQ entry has an unsupported filter count ({count}).")
            expanded.extend([{"type": FILTER_TYPE_MAP[ftype], **values}] * count)
        if not expanded:
            raise BeqError("This BEQ entry has no filters.")

        channels = self._get_sub_channels()
        if not channels:
            raise BeqError("No active subwoofer is available for BEQ.")

        slots = (self._state.get("peq") or {}).get("slots") or []
        plan: dict[str, list[tuple[int, dict]]] = {}
        for ch in channels:
            free = []
            for index, slot in enumerate(slots[:BEQ_SLOT_COUNT]):
                band = (slot.get("channels") or {}).get(ch) if isinstance(slot, dict) else None
                if not isinstance(band, dict) or band.get("bypass"):
                    continue
                # A band holding an earlier BEQ filter is reused; otherwise it must be unused.
                if band.get("beq") or (
                    band.get("gaindB") == 0 and band.get("FilterType") in (0, 1, 2)
                ):
                    free.append(index)
            if len(free) < len(expanded):
                raise BeqError(
                    f"This BEQ entry needs {len(expanded)} free PEQ bands on every active "
                    f"subwoofer; {ch} has {len(free)}. Nothing was changed."
                )
            plan[ch] = list(zip(free, expanded))
        return plan

    async def load_beq(self, title: str, filters: list[dict]) -> bool:
        """Load BEQ filters into free PEQ bands on all active sub channels.

        The plan is made first (see _beq_plan); a BeqError means nothing was sent.
        Then one atomic changemso batch: clear the BEQ-tagged bands, write the new
        filters, set beqActive, enable PEQ.
        """
        if not self._state:
            return False

        plan = self._beq_plan(filters)

        ops: list[dict] = []
        all_subs = ["sub1", "sub2", "sub3", "sub4", "sub5"]

        peq = self._state.get("peq", {})
        slots = peq.get("slots", [])

        # Clear all existing BEQ-tagged entries (all 16 slots, all 5 subs).
        for i in range(min(BEQ_SLOT_COUNT, len(slots))):
            channels = slots[i].get("channels", {})
            for ch in all_subs:
                ch_data = channels.get(ch, {})
                if ch_data.get("beq"):
                    ops.extend([
                        {"op": "replace", "path": f"/peq/slots/{i}/channels/{ch}/Fc", "value": 100},
                        {"op": "replace", "path": f"/peq/slots/{i}/channels/{ch}/gaindB", "value": 0},
                        {"op": "replace", "path": f"/peq/slots/{i}/channels/{ch}/Q", "value": 1},
                        {"op": "replace", "path": f"/peq/slots/{i}/channels/{ch}/FilterType", "value": 0},
                        {"op": "remove", "path": f"/peq/slots/{i}/channels/{ch}/beq"},
                    ])

        if "beqActive" in peq:
            ops.append({"op": "remove", "path": "/peq/beqActive"})

        for ch, bands in plan.items():
            for slot, filt in bands:
                base = f"/peq/slots/{slot}/channels/{ch}"
                ops.extend([
                    {"op": "replace", "path": f"{base}/Fc", "value": _num(filt["freq"])},
                    {"op": "replace", "path": f"{base}/gaindB", "value": _num(filt["gain"])},
                    {"op": "replace", "path": f"{base}/Q", "value": _num(filt["q"])},
                    {"op": "replace", "path": f"{base}/FilterType", "value": filt["type"]},
                    {"op": "add", "path": f"{base}/beq", "value": True},
                ])

        ops.extend([
            {"op": "add", "path": "/peq/beqActive", "value": title},
            {"op": "replace", "path": "/peq/peqsw", "value": True},
        ])

        self.log.info("BEQ sending %d ops for %s", len(ops), title)
        self.log.debug("BEQ ops: %s", dumps(ops, separators=(",", ":")))
        success = await self.send_raw_ops(ops)
        if success:
            self.log.info("BEQ loaded: %s (%d filters)", title, len(filters))
        return success
