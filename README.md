# Elegoo Cloud Bridge

An OrcaSlicer plugin for the **Elegoo Centauri Carbon 2**. It shows the printer in OrcaSlicer's own **Device** tab and
sends files to print through Elegoo's cloud, with **LAN Only mode off** and **without ElegooSlicer**.

- **Elegoo's own interface.** The Device tab shows the printer page that already ships with OrcaSlicer: status, camera,
  temperatures, motion, fans, CANVAS, files and print history. Normally that page only works in LAN Only mode.
- **OrcaSlicer's own buttons.** *Upload* and *Upload and Print* work as they do with any other network printer, and the
  progress is shown in the Device tab.
- **It checks the filament before printing.** If the material and colour of every filament in the file match a CANVAS
  slot, the print starts. If there is any doubt, it asks which slot to use.
- **One-step setup.** Running the plugin once points your printer preset at it.

## Requirements

- Windows and OrcaSlicer 2.5.4 or later.
- A Centauri Carbon 2 that is connected to the internet, with LAN Only mode off, and added to your account in the Elegoo
  Matrix phone app.

### What has been tested

| | |
| --- | --- |
| On a real printer (Centauri Carbon 2 with CANVAS, firmware 02.02.00.03, OrcaSlicer 2.5.4) | Sign-in, status, camera, CANVAS, file list, uploading a file |
| Only against the simulated printer in `tests/` | *Upload and Print*, choosing filament slots, file thumbnails |

Other Elegoo printers have not been tried.

## Install

1. Download this repository (**Code → Download ZIP**) and unzip it.
2. Double-click `build.cmd`. It uses the Python that comes with OrcaSlicer, so there is nothing else to install. It
   downloads Agora's messaging SDK, checks its hash and creates `dist\elegoocloudbridge-0.1.0-py3-none-any.whl`.
3. In OrcaSlicer, open **Plugins**, choose **Install local plugin** and pick that `.whl` file.
4. Activate the plugin and accept the permissions it asks for: `matrix.elegoo.com`, `account.elegoo.com`, `127.0.0.1`
   and threads.
5. Select your Centauri Carbon 2 preset, go back to **Plugins** and run **Elegoo Cloud Bridge**. It sets the preset's
   host to *OctoPrint* at `http://127.0.0.1:47890` and clears the LAN access code. Save the preset.
6. Open the **Device** tab and sign in to your Elegoo account.

OrcaSlicer asks for one more permission, for the server where Elegoo stores uploaded files. Accept it, or uploads will be
blocked.

**To update**, install the new `.whl` over the old one and choose *Overwrite*. You stay signed in, but OrcaSlicer asks for
the permissions again.

**To go back to LAN mode**, set the host type, IP address and access code in the preset again.

## Use

- **Device tab:** control the printer as you would from ElegooSlicer. The **Elegoo Cloud** button in the corner has the
  plugin's settings: which printer to use, bed levelling, time-lapse, build plate, whether to always ask before printing,
  and sign out.
- **Upload:** sends the sliced file to the printer without starting it.
- **Upload and Print:** sends it, checks that the printer is idle, matches the filaments and starts the print.

## How it works

OrcaSlicer already contains Elegoo's printer page and knows how to upload to an OctoPrint server. Neither can talk to
Elegoo's cloud. The plugin runs a small server on your computer that looks like a printer in LAN mode to the page and like
OctoPrint to OrcaSlicer, and translates both to the cloud.

```
 OrcaSlicer                        Plugin (127.0.0.1:47890)               Elegoo's cloud

 Device tab ──── MQTT ───────────▶ pretends to be the printer ──HTTPS──▶ files, history, thumbnails
 (Elegoo's page)                          │
                                          ▼
 Upload buttons ─ OctoPrint API ─▶ upload and print jobs ──────HTTPS──▶ storage ──▶ the printer downloads the file
                                          │
                                          ▼
 hidden panel ◀── WebSocket ────── command channel
      └───────────────────────── Agora RTM ─────────────────────────────▶ commands and status ◀──▶ printer

 Device tab ◀──────────────────── Agora RTC ───────────────────────────── camera
```

### The Device tab

The page that ships with OrcaSlicer (`resources/web/elegoolink`) is built for LAN mode: it opens an MQTT connection to the
printer's IP address. The plugin serves that same file and changes four things in it on the way: the MQTT address, the
HTTP address, the switch for its built-in cloud camera, and the name of the object it uses to talk to the slicer. Nothing
from Elegoo is copied into this repository. If a future version of the page does not have exactly those pieces, the plugin
says so instead of showing a broken page.

The page then connects to a minimal MQTT broker inside the plugin, which answers as the printer would. File lists, history
and thumbnails come from the cloud's HTTP API. Everything else is passed on to the printer.

### Commands

Elegoo's cloud does not accept printer commands over HTTP. They travel through Agora RTM, a messaging service with no
Python client. The plugin therefore loads Agora's web SDK in a small OrcaSlicer panel, hides the panel, and exchanges JSON
with it over a local WebSocket. Browsers slow down the timers of hidden pages, which would drop the connection, so the
panel runs its timers in a web worker.

### Sending a file

1. OrcaSlicer uploads the G-code to the plugin through the OctoPrint API.
2. The plugin asks the cloud for a signed address and uploads the file there.
3. It tells the printer to download the file from that address, with its MD5, and follows the download.
4. For *Upload and Print*, it reads which filaments the file uses and what is loaded in CANVAS, pairs them by material and
   colour, waits until the printer is idle and starts the print with that mapping.

### Signing in

The Device tab shows Elegoo's own sign-in page. The plugin takes the place of ElegooSlicer around it and receives the
session when you finish. It renews the session by itself afterwards.

## Limits

- Elegoo allows one connection of this kind per account. Opening ElegooSlicer takes it over; **Use it here** in the Device
  tab takes it back.
- Files and time-lapse videos cannot be downloaded from the printer through the cloud.
- Files over 500 MB are refused.
- Elegoo's page is only available in English and Chinese. The plugin's own messages are in English and Spanish.
- Elegoo does not document this API and can change it at any time.

## Security and privacy

- Elegoo's sign-in page sends your password straight to Elegoo. The plugin only receives the resulting session, and stores
  it encrypted for your Windows user (DPAPI).
- The local server only listens on `127.0.0.1` and rejects requests from other websites.
- The plugin has no telemetry. It talks to Elegoo, to Elegoo's storage and to Agora, which Elegoo uses for commands and
  video.

## Troubleshooting

| Problem | What to do |
| --- | --- |
| "This Elegoo account has no printer" | Add the printer in the Elegoo Matrix app with the same account. |
| "OrcaSlicer blocked the upload" | Accept the permission prompt and send the file again. |
| "Another Elegoo app took over the connection" | Close ElegooSlicer and press **Use it here**. |
| Port 47890 is in use | Close the other OrcaSlicer window or the other plugin that uses it. |
| Anything else | See `bridge.log` in `%APPDATA%\OrcaSlicer\orca_plugins\plugin_data\elegoocloudbridge-0.1.0-py3-none-any`. |

## Development

```
build.cmd                   builds the package in dist\
run_tests.cmd               runs the tests with OrcaSlicer's Python (build first)
python tests/simulate.py    opens the real interface with a simulated printer at http://127.0.0.1:47891
```

OrcaSlicer identifies a local plugin by its file name. A new version number in `pyproject.toml` changes that name, so the
old plugin has to be removed by hand.

| File | What it does |
| --- | --- |
| `__init__.py` | Everything that talks to OrcaSlicer: permissions, hidden panel, preset, notifications |
| `app.py` | Puts the parts together |
| `server.py`, `websocket.py` | Local server: pages, OctoPrint API, WebSockets |
| `pages.py`, `web/` | Adapts Elegoo's pages and adds the plugin's own notices |
| `mqtt.py`, `printer.py` | Answer the page as a printer in LAN mode would |
| `link.py`, `web/transport.*` | Command channel to the printer (Agora RTM) |
| `cloud.py`, `store.py` | Elegoo's HTTP API, session and settings |
| `jobs.py` | Uploading, choosing filament and printing |

## Credits

- The cloud protocol comes from Elegoo's public SDK, [elegoo-link](https://github.com/elegooofficial/elegoo-link)
  (Apache-2.0).
- [orca-elegoo-cc2-cloud](https://github.com/0xpraet0rian/orca-elegoo-cc2-cloud) by 0xpraet0rian solves the same problem
  in a different way, with its own tab and controls, and also has Linux and macOS builds. Its protocol notes were a useful
  reference; no code was taken from it. Both plugins use port 47890, so enable only one at a time.
- Agora's RTM SDK is downloaded by `build.cmd` and is not part of this repository. It has its own license; check it before
  sharing a built package.

## License

[MIT](LICENSE). It covers the code in this repository, not Agora's SDK or Elegoo's pages.

This is an unofficial project, not affiliated with Elegoo, OrcaSlicer or Agora. It can move, heat and start your printer:
use it at your own risk.
