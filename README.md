# Revox Joy for Home Assistant

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/docs/faq/custom_repositories)
[![Validate](https://github.com/bes1977/ha-revox-joy/actions/workflows/validate.yml/badge.svg)](https://github.com/bes1977/ha-revox-joy/actions/workflows/validate.yml)
[![GitHub release](https://img.shields.io/github/v/release/bes1977/ha-revox-joy)](https://github.com/bes1977/ha-revox-joy/releases)

Local control of **Revox Joy S119 / S120** network receivers from Home Assistant.
No cloud and no account: the integration speaks the same TCP protocol (port 15555) that the
Revox S232 app uses.

> Deutsch: siehe [unten](#deutsch).

## Features

| Function | Supported |
| --- | --- |
| Power on / standby | ✅ |
| Volume set / step | ✅ |
| Source selection (DAB+, internet radio, Coax, Optical, Aux, Bluetooth …) | ✅ |
| Now playing: station, title, artist, cover / station logo | ✅ |
| Media browser: DAB+ station list | ✅ |
| Media browser: internet radio and other list sources | ✅ |
| Play a station from automations (`media_player.play_media`) | ✅ |
| Mute / unmute | ✅ |
| Next / previous station (DAB+ station list, other list sources) | ✅ |
| Play / pause / stop (USB, music server, online services) | ✅ experimental |

The integration polls every 30 seconds and only opens a short session each time, so the
official Revox app keeps working in parallel.

## Installation

### HACS (recommended)

[![Open your Home Assistant instance and open this repository in HACS.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=bes1977&repository=ha-revox-joy&category=integration)

Or manually:

1. In Home Assistant open **HACS** → menu (⋮) → **Custom repositories**.
2. Add `https://github.com/bes1977/ha-revox-joy` with type **Integration**.
3. Search for **Revox Joy**, click **Download**, then restart Home Assistant.

### Manual

Copy the folder `custom_components/revox_joy` into the `custom_components` folder of your
Home Assistant configuration and restart Home Assistant.

## Setup

[![Open your Home Assistant instance and start setting up the integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=revox_joy)

**Settings → Devices & services → Add integration → Revox Joy**, then enter the IP address
of the receiver. Give the receiver a fixed IP address (DHCP reservation) in your router.

## Examples

Play the third DAB+ station of the receiver's station list:

```yaml
action: media_player.play_media
target:
  entity_id: media_player.revox_joy
data:
  media_content_type: music
  media_content_id: "6/3"
```

The media content IDs are paths: `<source id>/<list index>/…`. The easiest way to find one is
to open the media browser, play the item and look at the attribute `source_id`, or turn on
debug logging.

Switch to an input:

```yaml
action: media_player.select_source
target:
  entity_id: media_player.revox_joy
data:
  source: DAB+
```

## Requirements and limits

- Tested with a **Revox Joy S120**. The S119 uses the same platform and should work; feedback welcome.
- Home Assistant and the receiver must be in the same network, TCP port 15555 must be reachable.
- Loading the DAB+ station list for the first time briefly interrupts playback; the integration
  restarts the running station afterwards.
- The source IDs 1–3 are menus of the app and are hidden from the source list.
- Play, pause and stop are only offered for sources with tracks (not for DAB+ or the
  cable inputs). They are confirmed by the receiver but not yet tested with every source.

## Troubleshooting

Enable debug logging under **Settings → Devices & services → Revox Joy → ⋮ → Enable debug
logging**, reproduce the problem and attach the log to an
[issue](https://github.com/bes1977/ha-revox-joy/issues).

## Disclaimer

This is a community project and is not affiliated with or endorsed by Revox. The protocol was
reconstructed from network traffic of the official app. Use at your own risk.

## License

[MIT](LICENSE)

---

## Deutsch

Lokale Steuerung der Revox-Joy-Netzwerkreceiver **S119 / S120** in Home Assistant, ohne Cloud
und ohne Konto.

**Installation über HACS:** HACS → ⋮ → *Benutzerdefinierte Repositories* →
`https://github.com/bes1977/ha-revox-joy` als *Integration* hinzufügen → *Revox Joy*
herunterladen → Home Assistant neu starten.

**Einrichtung:** *Einstellungen → Geräte & Dienste → Integration hinzufügen → Revox Joy*,
IP-Adresse eingeben. Dem Receiver im Router eine feste IP-Adresse geben.

Unterstützt werden Ein/Standby, Lautstärke, Stummschalten, Quellenwahl, Sender vor/zurück,
Play/Pause/Stop (experimentell), Anzeige von Sender, Titel und Logo sowie der Medienbrowser
für DAB+ und Internetradio. Fehler bitte als
[Issue](https://github.com/bes1977/ha-revox-joy/issues) melden, am besten mit Debug-Log.
