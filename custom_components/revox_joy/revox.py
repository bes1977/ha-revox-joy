"""Minimaler Client für Revox Joy S119/S120 (BridgeCo-Protokoll, TCP 15555).

Protokoll aus Mitschnitt der S232-App rekonstruiert:
XML-Befehle (<command name=... id=...>) und darin getunnelte Binärframes
(TunnelToHost/TunnelFromHost, base64).
Frame: typ(1) ip(4) seq(1) frag(2) 00 00 len(2) crc(2) cmd(2) par(2) daten
  typ 04 = Daten, 05 = Quittung, 01 = erstes Fragment, 03 = Folgefragment
  len = Gesamtlänge - 8, crc = CRC-16/XMODEM über cmd+par+daten
"""
from __future__ import annotations

import asyncio
import base64
import logging
import random
import re
import socket
import xml.etree.ElementTree as ET

_LOG = logging.getLogger(__name__)
PORT = 15555

# Befehle (cmd, par)
CMD_HELLO = (0x0001, 0xFFFF)
CMD_MAC = (0x0003, 0xFFFF)
CMD_STATE = (0x0004, 0xFFFF)        # Antwort 01 = Standby, sonst an
CMD_REGISTER = (0x0006, 0xFFFF)
CMD_POWER = (0x000B, 0xFFFF)        # Daten 01 = ein, 02 = Standby
CMD_CUR_SOURCE = (0x000D, 0xFFFF)   # Antwort: Quellen-ID (2 Byte)
CMD_SOURCES = (0x0014, 0xFFFF)
CMD_NAME = (0x040B, 0x001D)
CMD_VOL_GET = (0x0601, 0x002F)      # Antwort: 00 vol 00 00 00 max
CMD_VOL_SET = (0x0602, 0x002F)      # Daten: 00 vol
CMD_MUTE_GET = (0x0603, 0x002F)
CMD_MUTE_SET = (0x0604, 0x002F)     # Daten: 01 = stumm, 00 = Ton
CMD_SELECT_SOURCE = 0x0101          # par = Quellen-ID
CMD_STATION = 0x018B                # par = aktuelle Quellen-ID
CMD_TITLE = 0x018D
CMD_BROWSE = 0x0203                 # par = Quellen-ID, Daten: handle(2) index(4)
CMD_DAB_INFO = (0x0201, 0x0006)     # Antwort: liste(2) anzahl(4) ...
CMD_DAB_ROWS = (0x0202, 0x0006)     # Daten: liste(2) von(4) bis(4)
SID_DAB = 6


def crc16_xmodem(data: bytes) -> int:
    crc = 0
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def _cstr(b: bytes) -> str:
    return b.split(b"\x00", 1)[0].decode("utf-8", "replace").strip()


def _xml_val(el):
    """<item>/<map>/<array> rekursiv in Python-Werte wandeln."""
    if "int" in el.attrib:
        return int(el.attrib["int"])
    if "string" in el.attrib:
        return el.attrib["string"]
    for child in el:
        if child.tag == "map":
            return {i.attrib.get("name"): _xml_val(i) for i in child}
        if child.tag == "array":
            return [_xml_val(c) if c.tag != "map" else {i.attrib.get("name"): _xml_val(i) for i in c} for c in child]
        if child.tag == "string":
            return child.text or ""
        if child.tag == "base64":
            return base64.b64decode(child.text or "")
    return None


def norm_name(n: str) -> str:
    """Sendernamen vergleichbar machen (DAB vs. Internetradio)."""
    n = n.lower().replace("ü", "ue").replace("ö", "oe").replace("ä", "ae")
    return re.sub(r"[^a-z0-9]", "", n)


def parse_xml_msg(raw: bytes):
    """-> (tag, name, id, dict) oder None."""
    try:
        el = ET.fromstring(raw)
    except ET.ParseError:
        return None
    data = {}
    for child in el:
        if child.tag == "map":
            data = {i.attrib.get("name"): _xml_val(i) for i in child}
    return el.tag, el.attrib.get("name"), el.attrib.get("id"), data


def parse_sources(p: bytes, types: dict | None = None) -> dict[int, str]:
    """Quellenliste: Kopf 8 Byte, dann je typ(2) id(2) name\\0 alias\\0."""
    out: dict[int, str] = {}
    i = 8
    while i + 4 <= len(p):
        sid = int.from_bytes(p[i + 2:i + 4], "big")
        if types is not None:
            types[sid] = int.from_bytes(p[i:i + 2], "big")
        i += 4
        j = p.find(b"\x00", i)
        if j < 0:
            break
        name = p[i:j].decode("utf-8", "replace")
        k = p.find(b"\x00", j + 1)
        if k < 0:
            k = len(p)
        alias = p[j + 1:k].decode("utf-8", "replace")
        out[sid] = alias or name
        i = k + 1
    return out


class RevoxJoy:
    """Kurzlebige Sitzungen, damit die S232-App nicht dauerhaft blockiert ist."""

    def __init__(self, host: str) -> None:
        self.host = host
        self._lock = asyncio.Lock()
        self.available = False
        self.standby: bool | None = None
        self.volume: int | None = None
        self.volume_max = 40
        self.muted: bool | None = None
        self.source_id: int | None = None
        self.sources: dict[int, str] = {}
        self.station: str | None = None
        self.title: str | None = None
        self.name: str | None = None
        self.mac: str | None = None
        self.source_types: dict[int, int] = {}
        self.dab_list_id = 1
        self.dab_stations: list[str] = []
        self.last_dab: str | None = None
        self.image: str | None = None
        self.logos: dict[str, str] = {}
        self.logos_tried = False

    # ---------- Sitzung ----------
    async def _open(self):
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(self.host, PORT), timeout=5
        )
        sess = _Session(reader, writer)
        await sess.start()
        return sess

    async def update(self) -> None:
        async with self._lock:
            sess = None
            try:
                sess = await self._open()
                await self._read_all(sess)
                self.available = True
            except (OSError, asyncio.TimeoutError, ConnectionError) as err:
                _LOG.debug("Revox %s nicht erreichbar: %s", self.host, err)
                self.available = False
            finally:
                if sess:
                    await sess.close()

    async def _read_all(self, s: "_Session") -> None:
        if not self.mac:
            r = await s.query(*CMD_MAC)
            if r:
                self.mac = _cstr(r)
        if not self.name:
            r = await s.query(*CMD_NAME)
            if r:
                self.name = _cstr(r)
        if not self.sources:
            r = await s.query(*CMD_SOURCES, timeout=3)
            if r:
                self.sources = parse_sources(r, self.source_types)
        r = await s.query(*CMD_STATE)
        if r:
            self.standby = r[0] == 0x01
        r = await s.query(*CMD_VOL_GET)
        if r and len(r) >= 6:
            self.volume, self.volume_max = r[1], r[5] or 40
        r = await s.query(*CMD_MUTE_GET)
        if r:
            self.muted = r[0] == 1
        if self.standby:
            self.station = self.title = None
            return
        r = await s.query(*CMD_CUR_SOURCE)
        if r and len(r) >= 2:
            self.source_id = int.from_bytes(r[:2], "big")
            r = await s.query(CMD_STATION, self.source_id)
            st = _cstr(r) if r else ""
            self.station = st if st and st.isprintable() and "�" not in st else None
            if self.source_id == SID_DAB and self.station:
                self.last_dab = self.station
            self.image = self.logos.get(norm_name(self.station or ""))
            if self.source_id == 5:  # Online: Cover/Logo und Titel aus GetNowPlaying
                np = await s.xml_query("GetNowPlaying", timeout=3) or {}
                meta = np.get("metadata") or {}
                self.image = meta.get("albumart_url") or self.image
                if meta.get("artist") and not self.station:
                    self.station = meta.get("artist")
                if np.get("title") and not self.title:
                    self.title = np.get("title")
            r = await s.query(CMD_TITLE, self.source_id)
            t = _cstr(r) if r else ""
            ok = t and t.isprintable() and "�" not in t and not t.startswith("No Information")
            self.title = t if ok else None

    async def _do(self, cmd: int, par: int, data: bytes = b"", wait: float = 1.0) -> None:
        async with self._lock:
            sess = await self._open()
            try:
                await sess.send_tunnel(cmd, par, data)
                await asyncio.sleep(wait)
            finally:
                await sess.close()
        await self.update()

    async def turn_on(self) -> None:
        await self._do(*CMD_POWER, b"\x01", wait=3)

    async def turn_off(self) -> None:
        await self._do(*CMD_POWER, b"\x02", wait=2)

    async def set_volume(self, vol: int) -> None:
        vol = max(0, min(self.volume_max, int(vol)))
        await self._do(*CMD_VOL_SET, bytes([0, vol]), wait=0.5)

    async def set_mute(self, mute: bool) -> None:
        await self._do(*CMD_MUTE_SET, b"\x01" if mute else b"\x00", wait=0.5)

    async def transport(self, action: str) -> None:
        """Wiedergabe steuern: Play, Pause, Stop, Next, Previous (XML-Befehle)."""
        async with self._lock:
            s = await self._open()
            try:
                await s._xml(action)
                await asyncio.sleep(1.0)
            finally:
                await s.close()
        await self.update()

    async def dab_step(self, delta: int) -> None:
        """Nächster/vorheriger DAB+-Sender aus der Senderliste."""
        if not self.dab_stations:
            await self.dab_browse()
        if not self.dab_stations:
            return
        n = len(self.dab_stations)
        cur = self.dab_index(self.station or self.last_dab)
        await self.dab_play((cur - 1 + delta) % n + 1)

    # ---------- DAB+ ----------
    @staticmethod
    def parse_dab_rows(p: bytes) -> list[str]:
        """anzahl(4) von(4), dann je typ(2) 01 name\\0 00."""
        n = int.from_bytes(p[0:4], "big")
        i, res = 8, []
        while i < len(p) and len(res) < n:
            i += 3
            j = p.find(b"\x00", i)
            if j < 0:
                break
            res.append(p[i:j].decode("utf-8", "replace"))
            i = j + 2
        return res

    async def _dab_load(self, s: "_Session") -> None:
        info = await s.query(*CMD_DAB_INFO)
        if not info or len(info) < 6:  # Liste erst nach Quellenwahl verfügbar
            await s.send_tunnel(CMD_SELECT_SOURCE, SID_DAB)
            await asyncio.sleep(1.0)
            await s.query(0x000E, 0xFFFF)
            info = await s.query(*CMD_DAB_INFO)
        if not info or len(info) < 6:
            return
        self.dab_list_id = int.from_bytes(info[0:2], "big")
        total = int.from_bytes(info[2:6], "big")
        names: list[str] = []
        start = 1
        while start <= total:
            end = min(start + 24, total)
            r = await s.query(
                *CMD_DAB_ROWS,
                self.dab_list_id.to_bytes(2, "big") + start.to_bytes(4, "big") + end.to_bytes(4, "big"),
                timeout=4,
            )
            if not r:
                break
            names += self.parse_dab_rows(r)
            start = end + 1
        if names:
            self.dab_stations = names

    async def dab_browse(self, refresh: bool = False) -> list[str]:
        if self.dab_stations and not refresh:
            return self.dab_stations
        was_dab = self.source_id == SID_DAB and not self.standby
        prev = self.station
        async with self._lock:
            s = await self._open()
            try:
                await self._dab_load(s)
                # Laden der Liste stoppt die Wiedergabe: laufenden Sender wieder starten
                if was_dab and prev in self.dab_stations:
                    idx = self.dab_stations.index(prev) + 1
                    await s.send_tunnel(
                        CMD_BROWSE, SID_DAB, self.dab_list_id.to_bytes(2, "big") + idx.to_bytes(4, "big")
                    )
                    await asyncio.sleep(1.0)
            finally:
                await s.close()
        return self.dab_stations

    async def dab_play(self, idx: int) -> None:
        async with self._lock:
            s = await self._open()
            try:
                await s.send_tunnel(CMD_SELECT_SOURCE, SID_DAB)
                await asyncio.sleep(1.0)
                if not self.dab_stations:
                    await self._dab_load(s)
                await s.send_tunnel(
                    CMD_BROWSE, SID_DAB, self.dab_list_id.to_bytes(2, "big") + idx.to_bytes(4, "big")
                )
                await asyncio.sleep(1.5)
            finally:
                await s.close()
        await self.update()

    async def load_logos(self) -> None:
        """Senderlogos aus Internetradio-Listen (Lokale Sender, Verlauf, Favoriten) sammeln."""
        self.logos_tried = True
        for path in ([1, 4], [1, 2], [1, 1]):
            try:
                _, rows = await self.browse(5, path)
            except Exception:  # noqa: BLE001
                continue
            for r in rows:
                url = (r.get("metadata") or {}).get("albumart_url")
                if url and r.get("text"):
                    self.logos.setdefault(norm_name(r["text"]), url)

    def dab_index(self, name: str | None) -> int:
        if name and name in self.dab_stations:
            return self.dab_stations.index(name) + 1
        return 1

    # ---------- Browsen ----------
    def is_physical(self, sid: int) -> bool:
        """Kabel-/Funkeingänge (Coax, Opto, Aux, Bluetooth) ohne Liste."""
        return bool(self.source_types.get(sid, 0) & 0x40)

    @staticmethod
    async def _next_list(s: "_Session", timeout: float = 4.0) -> dict | None:
        try:
            lst = await asyncio.wait_for(s.lists.get(), timeout)
        except asyncio.TimeoutError:
            return None
        while True:  # weitere Listen kurz abwarten, letzte gilt
            try:
                lst = await asyncio.wait_for(s.lists.get(), 0.8)
            except asyncio.TimeoutError:
                return lst

    async def _navigate(self, s: "_Session", sid: int, path: list[int]) -> dict | None:
        while not s.lists.empty():
            s.lists.get_nowait()
        await s.send_tunnel(CMD_SELECT_SOURCE, sid)
        lst = await self._next_list(s)
        for idx in path:
            if not lst:
                return None
            await s.send_tunnel(
                CMD_BROWSE, sid, lst["list_handle"].to_bytes(2, "big") + idx.to_bytes(4, "big")
            )
            lst = await self._next_list(s)
        return lst

    @staticmethod
    async def _rows(s: "_Session", lst: dict, limit: int = 100) -> list[dict]:
        cnt = min(int(lst.get("count") or 0), limit)
        if cnt <= 0:
            return []
        rep = await s.xml_query(
            "GetRows",
            f'<item name="list_handle" int="{lst["list_handle"]}" />'
            f'<item name="from" int="1" /><item name="to" int="{cnt}" />',
            timeout=6,
        )
        return (rep or {}).get("rows") or []

    async def browse(self, sid: int, path: list[int]) -> tuple[str, list[dict]]:
        async with self._lock:
            s = await self._open()
            try:
                lst = await self._navigate(s, sid, path)
                if not lst:
                    return self.sources.get(sid, ""), []
                return lst.get("title") or "", await self._rows(s, lst)
            finally:
                await s.close()

    async def play(self, sid: int, path: list[int]) -> None:
        if sid == SID_DAB:
            await self.dab_play(path[-1] if path else self.dab_index(self.station))
            return
        async with self._lock:
            s = await self._open()
            try:
                if not path:
                    await s.send_tunnel(CMD_SELECT_SOURCE, sid)
                    await asyncio.sleep(1.5)
                else:
                    lst = await self._navigate(s, sid, path[:-1])
                    if lst:
                        await s.send_tunnel(
                            CMD_BROWSE, sid,
                            lst["list_handle"].to_bytes(2, "big") + path[-1].to_bytes(4, "big"),
                        )
                        nxt = await self._next_list(s, 3)
                        # Sender: nächste Ebene enthält den Stream (play=1)
                        if nxt and s.view_state != "play":
                            rows = await self._rows(s, nxt, 10)
                            hit = next((r for r in rows if r.get("play") == 1), None)
                            if hit:
                                await s.send_tunnel(
                                    CMD_BROWSE, sid,
                                    nxt["list_handle"].to_bytes(2, "big") + int(hit["index"]).to_bytes(4, "big"),
                                )
                        await asyncio.sleep(1.5)
            finally:
                await s.close()
        await self.update()

    async def select_source(self, sid: int) -> None:
        """Eingang wählen; bei Listenquellen den zuletzt markierten Eintrag spielen."""
        if sid == SID_DAB:
            if not self.dab_stations:
                await self.dab_browse()
            await self.dab_play(self.dab_index(self.last_dab))
            return
        if self.is_physical(sid):
            await self._do(CMD_SELECT_SOURCE, sid, wait=2)
            return
        async with self._lock:
            s = await self._open()
            try:
                lst = await self._navigate(s, sid, [])
                hint = int((lst or {}).get("selection_hint") or 0)
                if lst and hint and s.view_state != "play":
                    await s.send_tunnel(
                        CMD_BROWSE, sid, lst["list_handle"].to_bytes(2, "big") + hint.to_bytes(4, "big")
                    )
                    nxt = await self._next_list(s, 3)
                    if nxt and s.view_state != "play":
                        rows = await self._rows(s, nxt, 10)
                        hit = next((r for r in rows if r.get("play") == 1), None)
                        if hit:
                            await s.send_tunnel(
                                CMD_BROWSE, sid,
                                nxt["list_handle"].to_bytes(2, "big") + int(hit["index"]).to_bytes(4, "big"),
                            )
                    await asyncio.sleep(1.5)
            finally:
                await s.close()
        await self.update()


class _Session:
    def __init__(self, reader, writer) -> None:
        self.r, self.w = reader, writer
        sock = writer.get_extra_info("sockname")
        self.ip = socket.inet_aton(sock[0]) if sock else b"\0\0\0\0"
        self.seq = random.randint(0, 255)
        self.xid = 0
        self.buf = b""
        self.pending: dict[tuple[int, int], asyncio.Future] = {}
        self.frag: dict[int, bytearray] = {}
        self.xml_wait: dict[str, asyncio.Future] = {}
        self.lists: asyncio.Queue = asyncio.Queue()
        self.view_state: str | None = None
        self.task = asyncio.create_task(self._reader())

    # ---------- Senden ----------
    async def xml_query(self, name: str, inner: str = "", timeout: float = 3.0) -> dict | None:
        fut = asyncio.get_running_loop().create_future()
        self.xml_wait[str(self.xid + 1)] = fut
        await self._xml(name, inner)
        try:
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            return None

    async def _xml(self, name: str, inner: str = "") -> None:
        self.xid += 1
        if inner:
            msg = f'<command name="{name}" id="{self.xid}" ><map>{inner}</map></command>'
        else:
            msg = f'<command name="{name}" id="{self.xid}" />'
        self.w.write(msg.encode())
        await self.w.drain()

    async def _raw(self, frame: bytes) -> None:
        b64 = base64.b64encode(frame).decode()
        await self._xml("TunnelToHost", f'<item name="data"><base64>{b64}</base64></item>')

    async def send_tunnel(self, cmd: int, par: int, data: bytes = b"") -> None:
        body = cmd.to_bytes(2, "big") + par.to_bytes(2, "big") + data
        self.seq = (self.seq + 1) & 0xFF
        hdr = bytes([0x04]) + self.ip + bytes([self.seq]) + b"\0\0\0\0"
        length = len(hdr) + 2 + 2 + len(body) - 8
        frame = hdr + length.to_bytes(2, "big") + crc16_xmodem(body).to_bytes(2, "big") + body
        await self._raw(frame)

    async def query(self, cmd: int, par: int, data: bytes = b"", timeout: float = 2.0):
        key = (cmd | 0x8000, par)
        fut = asyncio.get_running_loop().create_future()
        self.pending[key] = fut
        await self.send_tunnel(cmd, par, data)
        try:
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            _LOG.debug("Keine Antwort auf %04x/%04x", cmd, par)
            return None
        finally:
            self.pending.pop(key, None)

    async def start(self) -> None:
        await self._xml("SetHeartbeatTimeout", '<item name="timeout" int="20" />')
        await self._xml(
            "RequestAPIVersion",
            '<item name="module" string="NAIM" /><item name="version" string="1" />',
        )
        await self.query(*CMD_HELLO)
        await self.send_tunnel(*CMD_REGISTER, random.randbytes(2))

    async def close(self) -> None:
        try:
            await self._xml("Disconnect")
        except Exception:  # noqa: BLE001
            pass
        self.task.cancel()
        self.w.close()
        try:
            await asyncio.wait_for(self.w.wait_closed(), 2)
        except Exception:  # noqa: BLE001
            pass

    # ---------- Empfangen ----------
    async def _reader(self) -> None:
        try:
            while True:
                chunk = await self.r.read(4096)
                if not chunk:
                    break
                self.buf += chunk
                while True:
                    m = re.search(rb"</(reply|event|command)>|<(reply|event|command)[^>]*/>", self.buf)
                    if not m:
                        break
                    msg, self.buf = self.buf[: m.end()], self.buf[m.end():]
                    await self._handle(msg)
        except asyncio.CancelledError:
            pass
        except Exception as err:  # noqa: BLE001
            _LOG.debug("Lesefehler: %s", err)

    async def _handle(self, msg: bytes) -> None:
        if b'name="TunnelFromHost"' not in msg:
            p = parse_xml_msg(msg)
            if not p:
                return
            tag, name, mid, data = p
            if tag == "reply" and mid in self.xml_wait:
                fut = self.xml_wait.pop(mid)
                if not fut.done():
                    fut.set_result(data)
            if name == "GetActiveList" and tag == "event":
                self.lists.put_nowait(data)
            elif name == "GetViewState":
                self.view_state = data.get("state")
            return
        m = re.search(rb"<base64>(.*?)</base64>", msg, re.S)
        if not m:
            return
        f = base64.b64decode(m.group(1))
        if len(f) < 8:
            return
        typ = f[0]
        if typ == 0x05:
            return
        # quittieren
        ack = bytes([0x05]) + self.ip + f[5:6] + f[6:8]
        await self._raw(ack)
        if typ == 0x01 and len(f) >= 18:      # erstes Fragment
            self.frag[f[5]] = bytearray(f)
            total = int.from_bytes(f[10:12], "big") + 8
            if len(f) >= total:
                self._deliver(bytes(self.frag.pop(f[5])))
        elif typ == 0x03:                     # Folgefragment
            buf = self.frag.get(f[5])
            if buf is None:
                return
            buf += f[8:]
            total = int.from_bytes(buf[10:12], "big") + 8
            if len(buf) >= total:
                self._deliver(bytes(self.frag.pop(f[5])[:total]))
        elif typ == 0x04 and len(f) >= 18:
            self._deliver(f)

    def _deliver(self, f: bytes) -> None:
        cmd = int.from_bytes(f[14:16], "big") & 0xBFFF   # c238 (Fehler) -> 8238
        par = int.from_bytes(f[16:18], "big")
        fut = self.pending.get((cmd, par))
        if fut and not fut.done():
            fut.set_result(f[18:])
