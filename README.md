# UniFi Network Diagram

A Python script that connects to your **UniFi Dream Machine / Dream Router** via API and generates **Mermaid** and **PlantUML** diagrams of your entire network – devices, uplinks, VLANs, and connected clients.

## Output

Three `.mmd` (Mermaid) and/or `.puml` (PlantUML) files are generated in the `diagrams/` folder:

| File | Content |
|---|---|
| `topology.mmd` / `topology.puml` | Infrastructure topology: Gateway, Switches, Access Points, WAN uplink, port + VLAN labels |
| `vlans.mmd` / `vlans.puml` | VLAN / network segment overview with subnets |
| `full.mmd` / `full.puml` | Full diagram: all devices + clients grouped by network/VLAN |

Uplink connections between devices show the **port number** and the **VLAN/network assignment** of that port. Bidirectional links (e.g. Switch ↔ Gateway) are rendered as a single line with arrows on both ends.

### Example Topology

```mermaid
graph TD
  WAN{{"☁️ Internet / WAN"}}:::wan
  N_xx_xx_xx_xx_xx_xx(["🌐 Dream Router<br/>UDR<br/>192.168.1.1"]):::gateway
  N_yy_yy_yy_yy_yy_yy[("🔌 Core Switch<br/>USW-Pro-24<br/>192.168.1.2")]:::switch
  WAN --> N_xx_xx_xx_xx_xx_xx
  N_xx_xx_xx_xx_xx_xx <-->|"P9 ↔ P5<br/>Tagged: IoT, Gast"| N_yy_yy_yy_yy_yy_yy
linkStyle default stroke:#999,stroke-width:2px
```

> **Dark background in Mermaid?** The diagrams include `linkStyle default stroke:#999` so edges are visible on dark themes.

## Requirements

- Python 3.10+
- A UniFi Dream Machine, Dream Router, or any UDM-series device
- Either an **API Key** or a **local admin username + password** (see [Authentication](#authentication-api-key-vs-local-credentials) below)

## Installation

**Step 1 – Download the project**

```bash
git clone https://github.com/dmoo500/unifi-network-diagram
cd unifi-network-diagram
```

**Step 2 – Create a virtual environment**

This keeps the dependencies isolated from your system Python:

```bash
python3 -m venv .venv
```

**Step 3 – Activate the virtual environment**

```bash
source .venv/bin/activate      # macOS / Linux
# .venv\Scripts\activate       # Windows PowerShell
```

You will see `(.venv)` appear at the start of your terminal prompt. The environment stays active for the current terminal session. To leave it run `deactivate`.

> Every time you open a **new terminal**, you must run `source .venv/bin/activate` again before using the script.

**Step 4 – Install dependencies**

```bash
pip install -r requirements.txt
```

## Configuration

**Step 5 – Create your `.env` file**

Copy the example file:

```bash
cp .env.example .env
```

Now open `.env` and fill in your values:

```bash
nano .env        # terminal editor
# or:
open -e .env     # macOS TextEdit
# or:
code .env        # VS Code
```

The file has two sections – fill in **one** of the two authentication methods:

```ini
UNIFI_HOST=https://192.168.1.1
UNIFI_SITE=default

# ── Method 1: API Key (preferred) ─────────────────────────────────────────────
UNIFI_API_KEY=xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx

# ── Method 2: Local Credentials ───────────────────────────────────────────────
# Leave blank if using Method 1 above
UNIFI_USERNAME=
UNIFI_PASSWORD=
```

> Only one method is needed. If `UNIFI_API_KEY` is set it takes priority over username/password.

> `.env` is listed in `.gitignore` and will **not** be committed – your credentials stay local.

## Authentication: API Key vs. Local Credentials

### Method 1 – API Key

Available in **Network App 7.4+**. Location varies by firmware version:

| Version | Path |
|---|---|
| **10.x** (current) | **Settings → Admins & Users** → click your admin → scroll down to **API Keys** |
| **8.x / 9.x** | **Settings → Admins** → click your admin → **API Keys** tab |
| Alternative | **Settings → Control Plane → Integrations → API Keys** |

Set `UNIFI_API_KEY` in `.env` and leave `UNIFI_USERNAME` / `UNIFI_PASSWORD` blank.

### Method 2 – Local Credentials (username + password)

Use this if your controller shows **"Local Credentials"** instead of API Keys (common with UniFi Network 10.2+).

Set `UNIFI_USERNAME` and `UNIFI_PASSWORD` to the credentials you use to log into the UniFi web UI.

> **Important:** this must be a **local admin account**, not a Ubiquiti cloud SSO account. Create one under **Settings → Admins & Users → Add Admin** – disable "Ubiquiti SSO" for that account.
>
> **Minimum permissions:** the account only needs **Network – View Only**. No other roles or permissions are required – the script only reads data, it never changes anything.

Leave `UNIFI_API_KEY` blank when using this method.

## Usage

```bash
# Generate both Mermaid + PlantUML (default)
python unifi_diagram.py

# Only Mermaid (.mmd files)
python unifi_diagram.py --format mermaid

# Only PlantUML (.puml files)
python unifi_diagram.py --format plantuml

# Only the device topology (fastest)
python unifi_diagram.py --topology-only

# Devices + VLANs, but skip client enumeration
python unifi_diagram.py --no-clients

# Custom output directory
python unifi_diagram.py --out ./my-diagrams

# Also save raw API responses as JSON (useful for debugging)
python unifi_diagram.py --dump-json

# Target a specific UniFi site (overrides UNIFI_SITE in .env)
python unifi_diagram.py --site my-site
```

## Viewing the Diagrams

### Mermaid (`.mmd`)

**Option 1 – Online:** Paste into [mermaid.live](https://mermaid.live).

**Option 2 – VS Code:** Install [Markdown Preview Mermaid Support](https://marketplace.visualstudio.com/items?itemName=bierner.markdown-mermaid), wrap content in a Markdown code block:

````markdown
```mermaid
<content of .mmd file>
```
````

Or open the `.mmd` file directly and run **Mermaid Preview: Preview Diagram** from the Command Palette (`Cmd+Shift+P` / `Ctrl+Shift+P`).

**Option 3 – CLI:** Export as PNG/SVG:

```bash
npx @mermaid-js/mermaid-cli -i diagrams/topology.mmd -o topology.png
```

### PlantUML (`.puml`)

**Option 1 – Online:** Paste into [plantuml.com/plantuml](https://www.plantuml.com/plantuml/).

**Option 2 – VS Code:** Install the [PlantUML](https://marketplace.visualstudio.com/items?itemName=jebbs.plantuml) extension. Open any `.puml` file and press `Alt+D` to preview.

**Option 3 – CLI:** Requires Java + `plantuml.jar`:

```bash
# macOS
brew install plantuml
plantuml diagrams/topology.puml        # creates topology.png
plantuml -tsvg diagrams/topology.puml  # creates topology.svg
```

## Notes

- The script disables SSL verification by default since UDM devices use self-signed certificates. Do **not** expose your credentials or run this script over untrusted networks.
- The `full.mmd` / `full.puml` diagram caps at **50 clients per network segment** to keep the diagram readable.
- Clients are connected to their upstream switch port (wired) or access point (wireless) where the API provides this data.
- Port VLAN labels are read directly from each device's `port_table` – no extra API call needed.

## License

MIT

