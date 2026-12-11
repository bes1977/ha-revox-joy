"""Media Player für Revox Joy."""
from __future__ import annotations

from datetime import timedelta

from homeassistant.components.media_player import (
    BrowseMedia,
    MediaClass,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import RevoxJoyConfigEntry
from .const import DOMAIN, MANUFACTURER
from .revox import SID_DAB, RevoxJoy, norm_name

SCAN_INTERVAL = timedelta(seconds=30)
PARALLEL_UPDATES = 1

FEATURES = (
    MediaPlayerEntityFeature.TURN_ON
    | MediaPlayerEntityFeature.TURN_OFF
    | MediaPlayerEntityFeature.VOLUME_SET
    | MediaPlayerEntityFeature.VOLUME_STEP
    | MediaPlayerEntityFeature.VOLUME_MUTE
    | MediaPlayerEntityFeature.SELECT_SOURCE
    | MediaPlayerEntityFeature.BROWSE_MEDIA
    | MediaPlayerEntityFeature.PLAY_MEDIA
)
# Sender vor/zurück (DAB+ über die Senderliste, sonst über die Quelle)
SKIP = MediaPlayerEntityFeature.NEXT_TRACK | MediaPlayerEntityFeature.PREVIOUS_TRACK
# Wiedergabe steuern, nur bei Quellen mit Titeln (USB, Musik-Server, Online)
TRANSPORT = (
    MediaPlayerEntityFeature.PLAY
    | MediaPlayerEntityFeature.PAUSE
    | MediaPlayerEntityFeature.STOP
)
ROOT = "revox"
# Diese Quellen sind Menüs der App, keine echten Eingänge
HIDDEN = {1, 2, 3}
# Im Medienbrowser ausblenden (Queue)
HIDDEN_BROWSE = {2}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: RevoxJoyConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    async_add_entities([RevoxJoyPlayer(entry.runtime_data, entry)], update_before_add=False)


class RevoxJoyPlayer(MediaPlayerEntity):
    _attr_has_entity_name = True
    _attr_name = None
    _attr_icon = "mdi:amplifier"

    def __init__(self, client: RevoxJoy, entry: RevoxJoyConfigEntry) -> None:
        self.c = client
        ident = client.mac or entry.entry_id
        self._attr_unique_id = f"revox_joy_{ident}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, ident)},
            connections={(CONNECTION_NETWORK_MAC, client.mac)} if client.mac else set(),
            manufacturer=MANUFACTURER,
            model="Joy",
            name=client.name or "Revox Joy",
        )

    async def async_update(self) -> None:
        await self.c.update()
        if self.c.source_id == SID_DAB and not self.c.logos_tried and not self.c.standby:
            await self.c.load_logos()
            self.c.image = self.c.logos.get(norm_name(self.c.station or ""))

    @property
    def available(self) -> bool:
        return self.c.available

    @property
    def supported_features(self) -> MediaPlayerEntityFeature:
        feats = FEATURES
        sid = self.c.source_id
        if self.c.standby or sid is None:
            return feats
        if sid == SID_DAB:
            return feats | SKIP
        if not self.c.is_physical(sid):
            return feats | SKIP | TRANSPORT
        return feats

    @property
    def state(self):
        if self.c.standby is None:
            return None
        if self.c.standby:
            return MediaPlayerState.OFF
        return MediaPlayerState.PLAYING if self.c.title or self.c.station else MediaPlayerState.ON

    @property
    def volume_level(self):
        if self.c.volume is None:
            return None
        return self.c.volume / (self.c.volume_max or 40)

    @property
    def is_volume_muted(self):
        return self.c.muted

    @property
    def source_list(self):
        return [n for i, n in sorted(self.c.sources.items()) if i not in HIDDEN]

    @property
    def source(self):
        return self.c.sources.get(self.c.source_id)

    def _split(self):
        t = self.c.title or ""
        if t.isupper():
            t = t.title()
        if " - " in t:
            a, b = t.split(" - ", 1)
            return a.strip(), b.strip()
        return None, t or None

    @property
    def media_title(self):
        return self._split()[1]

    @property
    def media_artist(self):
        return self._split()[0]

    @property
    def media_image_url(self):
        return self.c.image

    @property
    def media_content_type(self):
        return "music"

    @property
    def media_channel(self):
        return self.c.station

    @property
    def extra_state_attributes(self):
        return {"volume_raw": self.c.volume, "source_id": self.c.source_id}

    async def async_turn_on(self) -> None:
        await self.c.turn_on()

    async def async_turn_off(self) -> None:
        await self.c.turn_off()

    async def async_set_volume_level(self, volume: float) -> None:
        await self.c.set_volume(round(volume * (self.c.volume_max or 40)))

    async def async_volume_up(self) -> None:
        if self.c.volume is not None:
            await self.c.set_volume(self.c.volume + 1)

    async def async_volume_down(self) -> None:
        if self.c.volume is not None:
            await self.c.set_volume(self.c.volume - 1)

    async def async_mute_volume(self, mute: bool) -> None:
        await self.c.set_mute(mute)

    async def async_media_next_track(self) -> None:
        if self.c.source_id == SID_DAB:
            await self.c.dab_step(1)
        else:
            await self.c.transport("Next")

    async def async_media_previous_track(self) -> None:
        if self.c.source_id == SID_DAB:
            await self.c.dab_step(-1)
        else:
            await self.c.transport("Previous")

    async def async_media_play(self) -> None:
        await self.c.transport("Play")

    async def async_media_pause(self) -> None:
        await self.c.transport("Pause")

    async def async_media_stop(self) -> None:
        await self.c.transport("Stop")

    async def async_select_source(self, source: str) -> None:
        for sid, name in self.c.sources.items():
            if name == source:
                await self.c.select_source(sid)
                return

    # ---------- Medienbrowser ----------
    @staticmethod
    def _parse_id(content_id: str) -> tuple[int, list[int]]:
        parts = [int(p) for p in content_id.split("/") if p != ""]
        return parts[0], parts[1:]

    async def async_browse_media(self, media_content_type=None, media_content_id=None):
        if not media_content_id or media_content_id == ROOT:
            children = []
            for sid, name in sorted(self.c.sources.items()):
                if sid in HIDDEN_BROWSE:
                    continue
                phys = self.c.is_physical(sid) and sid != SID_DAB
                children.append(
                    BrowseMedia(
                        title=name,
                        media_class=MediaClass.CHANNEL if phys else MediaClass.DIRECTORY,
                        media_content_id=str(sid),
                        media_content_type="revox_source",
                        can_play=phys,
                        can_expand=not phys,
                    )
                )
            return BrowseMedia(
                title=self.c.name or "Revox Joy",
                media_class=MediaClass.DIRECTORY,
                media_content_id=ROOT,
                media_content_type="revox_root",
                can_play=False,
                can_expand=True,
                children=children,
                children_media_class=MediaClass.DIRECTORY,
            )

        sid, path = self._parse_id(media_content_id)
        if sid == SID_DAB:  # DAB+: eigene Senderliste
            names = await self.c.dab_browse()
            return BrowseMedia(
                title="DAB+",
                media_class=MediaClass.DIRECTORY,
                media_content_id=str(SID_DAB),
                media_content_type="revox_item",
                can_play=False,
                can_expand=True,
                children=[
                    BrowseMedia(
                        title=n.rstrip("+ ").strip() or n,
                        media_class=MediaClass.CHANNEL,
                        media_content_id=f"{SID_DAB}/{i}",
                        media_content_type="revox_item",
                        can_play=True,
                        can_expand=False,
                    )
                    for i, n in enumerate(names, 1)
                ],
            )
        title, rows = await self.c.browse(sid, path)
        children = []
        for row in rows:
            idx = row.get("index")
            if idx is None:
                continue
            info = row.get("additionalInfo") or {}
            meta = row.get("metadata") or {}
            itype = info.get("itype", "")
            playable = row.get("play") == 1 or itype in ("radio", "stream", "track")
            expandable = row.get("browse") == 1 and itype not in ("radio", "stream", "track")
            children.append(
                BrowseMedia(
                    title=row.get("text") or f"#{idx}",
                    media_class=(
                        MediaClass.CHANNEL if itype in ("radio", "stream")
                        else MediaClass.TRACK if playable and not expandable
                        else MediaClass.DIRECTORY
                    ),
                    media_content_id=f"{media_content_id}/{idx}",
                    media_content_type="revox_item",
                    can_play=playable,
                    can_expand=expandable,
                    thumbnail=meta.get("albumart_url"),
                )
            )
        return BrowseMedia(
            title=title or self.c.sources.get(sid, "Revox"),
            media_class=MediaClass.DIRECTORY,
            media_content_id=media_content_id,
            media_content_type="revox_item",
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def async_play_media(self, media_type, media_id, **kwargs) -> None:
        try:
            sid, path = self._parse_id(media_id)
        except ValueError as err:
            raise HomeAssistantError(f"Ungültige Revox-ID: {media_id}") from err
        await self.c.play(sid, path)
