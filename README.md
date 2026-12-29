<div align="center">

# Scanner Bridge

**Turn a ScanSnap iX500 into a driverless network scanner – and make its blue button scan straight to Google Drive.**

[![Container](https://github.com/smallsam/scannerbridge/actions/workflows/container.yml/badge.svg)](https://github.com/smallsam/scannerbridge/actions/workflows/container.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Platforms](https://img.shields.io/badge/platforms-amd64%20%7C%20arm64-informational)

<img src="docs/screenshot.png" alt="The web page: the state of the scanner and Google Drive, the folder and save path, scan settings and the latest scans" width="560">

</div>

The ScanSnap iX500 is still a superb document scanner, but over Wi-Fi it only speaks its maker's own protocol, to its
maker's own software. Scanner Bridge is one small container that sits next to it and gives it two new lives:

| | |
|---|---|
| 🖨️ **A standard network scanner** | Windows, macOS, Linux and Android find it as an **AirScan / eSCL / Mopria** scanner. No ScanSnap software, no driver. |
| ☁️ **A button that files your paper** | Load the feeder, press the button, and a PDF lands in your Google Drive folder. No computer, no phone, and no cloud service in between. |

**Contents:** [Features](#features) · [Before you start](#before-you-start) · [Install](#install) ·
[Scan from a computer or phone](#scan-from-a-computer-or-phone) · [Scan to Google Drive](#scan-to-google-drive) ·
[HTTPS](#https) · [Settings](#settings) · [Security](#security) · [Updates](#updates) ·
[Troubleshooting](#troubleshooting) · [Development](#development)

## Features

**As a network scanner**

- Announces itself over mDNS/Bonjour, so scan apps find it by themselves
- Feeder with one or both sides, color or grayscale, 150, 300 or 600 dpi, JPEG or PDF
- Crops every page to the paper and turns it upright
- Reports whether there is paper in the feeder

**As a scan-to-Drive station**

- Works from the scanner's own button, or from the web page
- **Checks before it scans.** If Google Drive can't take the PDF, the paper doesn't move
- Keeps every PDF until Google confirms that it has all of it, by checksum
- Sees only the one folder you choose and the files it made, not the rest of your Drive
- Folders and names by date, such as `{year}/{month}/Scan {date} {time}.pdf`
- Can leave out blank pages
- After a paper jam, saves the pages it has and marks the PDF as incomplete

**As a container**

- For `amd64` and `arm64` (a Raspberry Pi will do), rebuilt every week with the latest security fixes
- Finds the scanner by itself, and again when its address changes
- HTTPS with a certificate from Let's Encrypt or your own ACME server, your own files, or self-signed
- Runs without root rights, on a read-only file system

## Before you start

You need:

1. **A ScanSnap iX500 that is on your Wi-Fi.** The bridge can't put it there. If yours never was, set up its Wi-Fi once
   with ScanSnap Home over USB. That also gives the scanner the host entry that the bridge goes on to use.
2. **A Linux computer that is always on**, with Docker, in the same network (the same subnet) as the scanner: a
   Raspberry Pi, a NAS, a home server or a virtual machine.

> [!IMPORTANT]
> The iX500 takes one computer at a time. Quit ScanSnap Home everywhere, including its icon in the tray or menu bar, then
> switch the scanner off and on. While the bridge runs, ScanSnap Home can't use the scanner over Wi-Fi.

Only the **iX500** is supported. The iX1500 has a different protocol, for which [ScanSnack](https://github.com/elte0/scansnack)
has a bridge of its own.

## Install

### Docker Compose

```sh
mkdir scannerbridge && cd scannerbridge
curl -O https://raw.githubusercontent.com/smallsam/scannerbridge/main/compose.yaml
curl -o .env https://raw.githubusercontent.com/smallsam/scannerbridge/main/.env.example   # and edit it: at least TZ
docker compose up -d
```

### Docker

```sh
docker run -d --name scannerbridge --network host --restart unless-stopped \
  -e TZ=Europe/Berlin -v scannerbridge:/data \
  ghcr.io/smallsam/scannerbridge:latest
```

Then open `http://<address of that computer>`. When the page says that the scanner is ready, every computer in the network
can scan with it. Google Drive is optional.

**Why the host's network?** The scanner sends its button presses to the address it knows the bridge by, and scan apps find
scanners by multicast. Neither gets through Docker's usual network. A
[macvlan network](https://docs.docker.com/engine/network/drivers/macvlan/) works too, and gives the bridge an address of
its own, for example if ports 80 and 443 are taken. Docker Desktop on Windows and macOS runs containers in a virtual
machine and is not a good home for the bridge.

If the host has a firewall, let these in from your network:

| Port | For |
|---|---|
| TCP 80, 443 | the web page |
| TCP 8090 | scanning from computers and phones (eSCL) |
| UDP 5353 | being found (mDNS) |
| UDP 55265, 53220 | the scanner: its button, and that it was switched on |

## Scan from a computer or phone

The iX500 only has a **feeder**, so choose *Feeder* or *ADF* where an app asks for the source, and load the paper before you
click *Scan*.

| System | Works with | Tested |
|---|---|---|
| [Windows 11](#windows) | built in | ✅ iX500 |
| [Windows 10](#windows) | NAPS2 | not yet |
| [macOS](#macos) | built in | not yet with the iX500; ScanSnack tested the same eSCL server with an iX1500 |
| [Linux](#linux) | sane-airscan | ✅ `scanimage`, with a simulated scanner |
| [Android](#android) | Mopria Scan | not yet |
| [ChromeOS](#chromeos) | built in | not yet |
| [iPhone and iPad](#iphone-and-ipad) | other apps only | not yet |

Reports for the ones that are "not yet" are very welcome as [issues](https://github.com/smallsam/scannerbridge/issues).

### Windows

**Windows 11** has eSCL built in:

1. Open **Settings → Bluetooth & devices → Printers & scanners**, and click **Add device**.
2. Add **ScanSnap iX500**.
3. Scan with the [Windows Scan](https://apps.microsoft.com/detail/9wzdncrfj3pv) app from the Microsoft Store, with *Feeder* as the
   source, or with any program that scans through WIA.

**Windows 10** does not come with eSCL. Use the free [NAPS2](https://www.naps2.com): make a new profile, choose the **ESCL**
driver, and pick the scanner. NAPS2 is also a good choice on Windows 11 for scanning both sides or many pages into one PDF.

### macOS

Nothing to install, as AirScan is built in:

1. Open **Image Capture**. The scanner appears on the left, under *Shared* or by its name.
2. Click **Show Details** to choose resolution, both sides (*Duplex*), format and folder.
3. Click **Scan**.

**Preview** can do it too, with **File → Import from ScanSnap iX500**.

### Linux

[sane-airscan](https://github.com/alexpevzner/sane-airscan) makes eSCL scanners available to every SANE program. Many
distributions have it installed already.

```sh
sudo apt install sane-airscan simple-scan     # Debian, Ubuntu, Mint
sudo dnf install sane-airscan simple-scan     # Fedora
sudo pacman -S sane-airscan simple-scan       # Arch
```

Open **Document Scanner** (simple-scan), and pick the scanner. Or in a terminal:

```sh
scanimage -L
scanimage -d "airscan:e0:ScanSnap iX500" --source "ADF Duplex" --resolution 300 --format=png --batch=page%03d.png
```

If it isn't found, multicast may be blocked. Name it in `/etc/sane.d/airscan.conf` instead:

```ini
[devices]
"ScanSnap iX500" = http://<address of the bridge>:8090/eSCL, eSCL
```

### Android

1. Install [Mopria Scan](https://play.google.com/store/apps/details?id=org.mopria.scan.application) from Google Play.
2. Connect the phone to the same Wi-Fi, and open the app. It lists the scanner.
3. Choose the scanner, then color, resolution and format, and tap **Scan**.

If it isn't listed, add it by the address of the bridge, with port 8090.

### ChromeOS

Open the **Scan** app. It lists eSCL scanners in the same network.

### iPhone and iPad

iOS has no scanning from network scanners of its own. An app from the App Store that supports AirScan or eSCL scanners should
find the bridge. Or don't use the phone at all: press the scanner's button, and open the PDF in the Google Drive app.

## Scan to Google Drive

This needs no computer: **load the paper, press the button, done.** It takes a one-time setup on the web page.

### Why not ScanSnap Cloud?

The iX500 could always send scans to the cloud, by way of the maker's service. The bridge does the same job directly:

| | ScanSnap Cloud | Scanner Bridge |
|---|---|---|
| Who gets your documents | the maker's servers, which pass them on | only Google |
| Who holds the access to your Google account | the maker's servers | only the container in your home |
| What that access covers | what the service asks for | one folder that you pick, and the files the bridge made |
| Google Drive can't be reached | in this author's experience, documents could vanish without a word | **it refuses to scan**, and the page says why |
| The connection drops after the scan | – | the PDF is kept, and sent again until Google has it |
| You need | an account with the service | a Google Cloud project of your own (free) |

### What happens when you press the button

1. The bridge looks whether there is paper in the feeder.
2. It signs in to Google, checks that the folder is there and takes files, and that at least 500 MB are free.
3. It makes the folders of the save path, and has Google **open the upload of that very PDF**.
4. Only now does the paper move. If any step before failed, nothing is scanned, and **Latest scans** on the page says why.
5. It uploads the PDF, and compares Google's checksum with its own. Until they match, the PDF stays on the bridge, which tries
   again every minute, also after a restart.

### Set it up

Google only gives access to apps that it knows, so the bridge needs a Google client of your own. The page has these steps too,
with links:

1. In the [Google Cloud console](https://console.cloud.google.com/projectcreate), make a project.
2. Switch on the [Google Drive API](https://console.cloud.google.com/apis/library/drive.googleapis.com) and the
   [Google Picker API](https://console.cloud.google.com/apis/library/picker.googleapis.com).
3. Set up the [Google Auth Platform](https://console.cloud.google.com/auth/overview). With Google Workspace, choose *Internal*.
   Otherwise choose *External*, and then **Publish app** under *Audience*. While it is in *Testing*, Google ends the access every
   7 days.
4. Under [Clients](https://console.cloud.google.com/auth/clients), make one of the type **Web application**, with the authorized
   redirect URI that the bridge's page shows.
5. Enter the client ID and the secret on the page, and click **Connect Google Drive**. Google asks for your permission, and then for
   the folder.

Without a `DOMAIN`, Google can't lead your browser back to the bridge. In the end, the browser then shows a page on `localhost` that
does not open. That is expected: copy its address into the bridge's page, which tells you where.

### The save path

It is a path inside the folder you chose, ending in the name of the PDF. These are replaced by the time of the scan:

| Write | Get |
|---|---|
| `{date}` `{time}` | `2026-01-31` `14.05.09` |
| `{year}` `{month}` `{day}` | `2026` `01` `31` |
| `{hour}` `{minute}` `{second}` | `14` `05` `09` |

`{year}/{month}/Scan {date} {time}.pdf` gives `2026/01/Scan 2026-01-31 14.05.09.pdf`. Folders that don't exist are made. If the
name is taken by an earlier scan, the new one gets a number.

The bridge can't see folders that you made yourself inside the chosen one. If there is already a `2026` of yours, it makes a second.

## HTTPS

Without a `DOMAIN`, the page is on plain HTTP and only for your network. With one, it is on HTTPS, and Google can lead back to it. The
name has to lead to the bridge **in your network**; it doesn't have to be reachable from the internet, except for `http` with a public
certificate authority. Google only accepts names under a public top-level domain, so `scanner.example.com`, but not `scanner.local`.

| `CERTIFICATE` | What you get |
|---|---|
| `self-signed` (default) | HTTPS right away, with a warning in the browser |
| `dns` | A trusted certificate by a DNS record. **Best at home**, as nothing has to be open to the internet |
| `http` | A trusted certificate by a look at port 80: for a bridge that the authority can reach, or an ACME server in your network |
| `files` | Your own: mount them, and set `TLS_CERT` and `TLS_KEY` to their names in the container. Restart it when they change |

Certificates come from Let's Encrypt, unless `ACME_SERVER` says otherwise, and renew themselves. With `dns` or `http` you agree to the
terms of that authority. For `dns`, set `LEGO_DNS` to one of [lego's many providers](https://go-acme.github.io/lego/dns/), and the
variables on its page there. For Cloudflare, that is this in `.env`:

```sh
DOMAIN=scanner.example.com
CERTIFICATE=dns
ACME_EMAIL=you@example.com
LEGO_DNS=cloudflare
CLOUDFLARE_DNS_API_TOKEN=...
```

## Settings

All are optional environment variables of the container. The rest is on the web page.

| Variable | Default | |
|---|---|---|
| `TZ` | `Etc/UTC` | Your [time zone](https://en.wikipedia.org/wiki/List_of_tz_database_time_zones), for the names of the PDFs |
| `SCANNER_IP` | found by itself | The scanner's address, if it is not found or there are several |
| `SCANNER_PASSWORD` | last four digits of the serial number | The scanner's Wi-Fi password, if you have changed it in ScanSnap Home |
| `DOMAIN` | | The name of the web page, for [HTTPS](#https) |
| `CERTIFICATE` | `self-signed` | `self-signed`, `dns`, `http` or `files` |
| `ACME_SERVER` | Let's Encrypt | The directory of another ACME server |
| `ACME_EMAIL` | | For the ACME account |
| `TLS_CERT`, `TLS_KEY` | | For `CERTIFICATE=files` |
| `LEGO_…` and others | | For `CERTIFICATE=dns` |
| `HTTP_PORT`, `HTTPS_PORT`, `ESCL_PORT` | `80`, `443`, `8090` | If another program has these ports |

Everything the bridge has to remember is in `/data`: its settings, the key to Google Drive, the certificate, and PDFs that wait for their
upload. Keep it in a volume, and treat backups of it as secret.

## Security

- **Who can open the page:** anybody with a private address (`192.168.x.x`, `10.x.x.x`, `172.16–31.x.x`, `fc00::/7`), without a password.
  That includes a VPN with such addresses. Everybody else is refused, until you set a password on the page, which takes HTTPS.
- **Behind another reverse proxy,** the bridge sees that a request was passed on (`X-Forwarded-For`), and asks for the password.
- **Scanning over eSCL** has no password, as the standard doesn't provide for it in practice. Port 8090 answers private addresses only.
- **Don't publish the ports from Docker's bridge network** (`-p 443:443`). Visitors from the internet can then seem to come from a private
  address, and would get in without a password.
- **Google Drive:** the bridge asks for [`drive.file`](https://developers.google.com/workspace/drive/api/guides/api-specific-auth), the
  narrowest access there is. It can't list, read or change your other files. Take the access back at any time in your
  [Google account](https://myaccount.google.com/connections).
- **The container** starts as root to take over its data folder, and then runs as user 10001 that may only open ports below 1024.

## Updates

`latest` is built anew every Monday from the newest Debian, Python, Caddy, lego and library releases. A build is only published if it passes
the tests and starts. To get it:

```sh
docker compose pull && docker compose up -d
```

There are also tags for versions (`1.2.3`, `1.2`) and commits (`sha-…`). Those stay as they are, and don't get later fixes.

## Troubleshooting

`docker logs scannerbridge` says what the bridge is doing.

| Problem | What to do |
|---|---|
| "No ScanSnap iX500 found" | Open the scanner's lid to switch it on, and give it a minute to join the Wi-Fi. If it is in another subnet than the bridge, or there are several, set `SCANNER_IP` |
| "in use by another computer" | Quit ScanSnap Home there, unplug the USB cable, and switch the scanner off and on |
| "this host ID is not paired" | Connect to the scanner over Wi-Fi with ScanSnap Home once, quit it, and switch the scanner off and on. The bridge then takes over |
| "wrong Wi-Fi password" | Set `SCANNER_PASSWORD` |
| The button does nothing | Look at **Latest scans** on the page. If the press isn't there, a firewall may block UDP 55265, or the container isn't on the host's network |
| Computers don't find the scanner | They have to be in the same subnet, without "client isolation" on the Wi-Fi. `http://<address of the bridge>:8090/eSCL/ScannerCapabilities` should show XML |
| "Caddy has stopped" | Another program has port 80 or 443: set `HTTP_PORT` and `HTTPS_PORT` |
| "The bridge is not known by this name" | Open it by its IP address, or set `DOMAIN` to that name |
| Google says "redirect_uri_mismatch" | The redirect URI in the Google client has to be exactly the one on the page |
| "Google Drive access has ended" every week | Publish the app in the Google Cloud console (step 3 above) |

## How it works

```mermaid
flowchart LR
    S["ScanSnap iX500"] <-- "its own protocol, over Wi-Fi" --> B
    subgraph B["Scanner Bridge"]
        direction TB
        E["eSCL server + mDNS"]
        D["Scan to Drive"]
        W["Web page"]
    end
    E <-- "eSCL / AirScan / Mopria" --> C["Windows, macOS, Linux, Android"]
    D -- "HTTPS, drive.file" --> G["Google Drive"]
    W <-- "HTTP(S)" --> Y["Your browser"]
```

## Development

```sh
uvx ruff check .
uv run --no-project --with-requirements requirements.txt --with pytest pytest
docker build -t scannerbridge .
```

The tests need neither a scanner nor Google: both are simulated.

## Thanks and license

Scanner Bridge stands on **[ScanSnack](https://github.com/elte0/scansnack)** by elte0, who worked out the scanner's protocol and wrote the
client and the eSCL server that this project uses. If the bridge is useful to you, give that project a star, too. Thanks also to
[Caddy](https://caddyserver.com) and [lego](https://go-acme.github.io/lego/).

[MIT](LICENSE), the same as ScanSnack. See [THIRD-PARTY.md](THIRD-PARTY.md) for the software in the container.

This is an unofficial project, not affiliated with or endorsed by PFU, Ricoh, Fujitsu, Google, Apple, Microsoft or the Mopria Alliance.
ScanSnap is a trademark of PFU Limited. Other names belong to their owners. It comes without any warranty.
