#!/usr/bin/env python3
"""
unifi_diagram.py

Generate network diagrams from UniFi Dream Machine / Dream Router API.

Two authentication methods are supported (set in .env):
  1. API Key  – UNIFI_API_KEY=...  (preferred, available in Network App 7.4+)
  2. Local Credentials – UNIFI_USERNAME=... + UNIFI_PASSWORD=...
     (use this for UniFi Network 10.2+ where only "Local Credentials" is shown)

Usage:
    python unifi_diagram.py                    # both formats, all diagrams
    python unifi_diagram.py --format mermaid   # .mmd files only
    python unifi_diagram.py --format plantuml  # .puml files only
    python unifi_diagram.py --topology-only
    python unifi_diagram.py --no-clients
    python unifi_diagram.py --out ./my-diagrams
    python unifi_diagram.py --dump-json        # also save raw API responses

Output files (in --out directory):
    topology.mmd / topology.puml   Device infrastructure + uplink topology
    vlans.mmd    / vlans.puml      VLAN / network overview
    full.mmd     / full.puml       Topology + clients grouped by network/VLAN
"""

import os
import sys
import re
import json
import argparse
import pathlib

import requests
from urllib3.exceptions import InsecureRequestWarning

# Suppress SSL warnings for self-signed/self-hosted UDM certificates
requests.packages.urllib3.disable_warnings(InsecureRequestWarning)


# ── Configuration ─────────────────────────────────────────────────────────────

def load_env(env_path: pathlib.Path) -> None:
    """Minimal .env parser – no external dependencies required."""
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        val = val.strip().strip("\"'")
        os.environ.setdefault(key.strip(), val)


def get_config() -> dict:
    load_env(pathlib.Path(__file__).parent / ".env")
    host     = os.environ.get("UNIFI_HOST",     "").rstrip("/")
    site     = os.environ.get("UNIFI_SITE",     "default")
    api_key  = os.environ.get("UNIFI_API_KEY",  "")
    username = os.environ.get("UNIFI_USERNAME", "")
    password = os.environ.get("UNIFI_PASSWORD", "")

    if not host:
        sys.exit(
            "ERROR: UNIFI_HOST must be set.\n"
            "Copy .env.example to .env and fill in your values."
        )
    if not api_key and not (username and password):
        sys.exit(
            "ERROR: Set either UNIFI_API_KEY or both UNIFI_USERNAME + UNIFI_PASSWORD.\n"
            "For UniFi Network 10.2+: use UNIFI_USERNAME and UNIFI_PASSWORD\n"
            "  (the credentials you use to log into the UniFi web UI locally)."
        )
    return {
        "host":     host,
        "site":     site,
        "api_key":  api_key,
        "username": username,
        "password": password,
    }


# ── UniFi API Client ──────────────────────────────────────────────────────────

class UniFiClient:
    """Thin wrapper around the UniFi Dream Machine /proxy/network API.

    Supports two auth methods:
      - api_key:  sends X-API-KEY header (Network App 7.4+)
      - username/password: cookie session via /api/auth/login (UDM local login)
    """

    def __init__(
        self,
        host: str,
        site: str = "default",
        api_key: str = "",
        username: str = "",
        password: str = "",
    ) -> None:
        self.host    = host
        self.base    = f"{host}/proxy/network/api/s/{site}"
        self.session = requests.Session()
        self.session.verify = False  # UDM uses self-signed certs by default
        self.session.headers.update({"Accept": "application/json"})

        if api_key:
            self._auth_method = "apikey"
            self.session.headers["X-API-KEY"] = api_key
        else:
            self._auth_method = "credentials"
            self._login(username, password)

    def _login(self, username: str, password: str) -> None:
        """Authenticate with local credentials and store the session cookie."""
        url = f"{self.host}/api/auth/login"
        try:
            resp = self.session.post(
                url,
                json={"username": username, "password": password},
                timeout=20,
            )
        except requests.exceptions.ConnectionError:
            sys.exit(f"ERROR: Cannot connect to {url}\nCheck UNIFI_HOST in .env")

        if resp.status_code == 401:
            sys.exit("ERROR: Login failed – check UNIFI_USERNAME and UNIFI_PASSWORD")
        if not resp.ok:
            sys.exit(f"ERROR: Login returned HTTP {resp.status_code}")

        # Store CSRF token for future requests (required by UDM)
        csrf = resp.headers.get("X-CSRF-Token") or resp.cookies.get("csrf_token", "")
        if csrf:
            self.session.headers["X-CSRF-Token"] = csrf

        print("  ✓  Authenticated via Local Credentials")

    def _get(self, path: str) -> list | dict:
        url = f"{self.base}/{path}"
        try:
            resp = self.session.get(url, timeout=20)
            resp.raise_for_status()
        except requests.exceptions.ConnectionError:
            sys.exit(f"ERROR: Cannot connect to {url}\nCheck UNIFI_HOST in .env")
        except requests.exceptions.HTTPError as exc:
            status = exc.response.status_code
            if status == 401:
                if self._auth_method == "apikey":
                    sys.exit("ERROR: Unauthorized – check your UNIFI_API_KEY")
                else:
                    sys.exit("ERROR: Unauthorized – session expired or credentials wrong")
            if status == 403:
                sys.exit("ERROR: Forbidden – account may lack permissions")
            sys.exit(f"ERROR: HTTP {status} for {url}")
        body = resp.json()
        return body.get("data", body)

    def devices(self)       -> list: return self._get("stat/device")
    def clients(self)       -> list: return self._get("stat/sta")
    def networks(self)      -> list: return self._get("rest/networkconf")
    def portprofiles(self)  -> list: return self._get("rest/portconf")
    def sysinfo(self)  -> dict:
        result = self._get("stat/sysinfo")
        return result[0] if isinstance(result, list) and result else {}


# ── Port → Network Lookup ─────────────────────────────────────────────────────

def build_port_network_map(
    devices: list,
    networks: list,
) -> dict[tuple[str, int], str]:
    """Return {(device_mac, port_idx): label} describing the network(s) on that port.

    Label format:  "Native: LAN"  or  "Tagged: IoT, Gast"  or both.
    Reads port_table[].native_networkconf_id / tagged_vlan_mgmt /
    excluded_networkconf_ids directly from device data (no extra API call needed).
    Only networks that carry a numeric VLAN ID are shown in the Tagged list to
    keep labels concise (WAN/VPN pseudo-networks are skipped).
    """
    net_by_id   = {n["_id"]: n for n in networks if "_id" in n}
    # IDs of networks that have a proper VLAN tag (skip WAN / VPN pseudo-nets)
    vlan_net_ids = {nid for nid, n in net_by_id.items() if n.get("vlan")}

    result: dict[tuple[str, int], str] = {}

    for dev in devices:
        mac = dev.get("mac")
        if not mac:
            continue
        for p in dev.get("port_table", []):
            pidx = p.get("port_idx")
            if not pidx:
                continue

            native_id = p.get("native_networkconf_id", "")
            excl      = set(p.get("excluded_networkconf_ids", []))
            tvlan     = p.get("tagged_vlan_mgmt", "")

            parts: list[str] = []

            if native_id and native_id in net_by_id:
                parts.append(f"Native: {net_by_id[native_id]['name']}")

            if tvlan in ("all", "auto", "custom"):
                candidates = vlan_net_ids - excl - ({native_id} if native_id else set())
                tagged_names = sorted(
                    net_by_id[i]["name"] for i in candidates if i in net_by_id
                )
                if tagged_names:
                    parts.append(f"Tagged: {', '.join(tagged_names)}")

            if parts:
                result[(mac, pidx)] = " | ".join(parts)

    return result



_TYPE_TO_CAT = {
    "ugw": "gateway", "usg": "gateway", "udm": "gateway", "uxg": "gateway",
    "usw": "switch",  "upoe": "switch",
    "uap": "ap",
}

def device_category(device: dict) -> str:
    t = device.get("type", "").lower()
    if t in _TYPE_TO_CAT:
        return _TYPE_TO_CAT[t]
    # Fallback: try to guess from model name
    model = device.get("model", "").lower()
    if any(x in model for x in ("udm", "usg", "uxg", "ugw")):
        return "gateway"
    if "usw" in model or "upoe" in model:
        return "switch"
    if any(x in model for x in ("uap", "u6", "u7", "u-nano", "nanohd")):
        return "ap"
    return "other"


_ICONS = {
    "gateway": "🌐",
    "switch":  "🔌",
    "ap":      "📡",
    "other":   "📦",
}

# Mermaid shape: open/close brackets per category
_SHAPE = {
    "gateway": ("([", "])"),   # stadium / capsule
    "switch":  ("[(", ")]"),   # cylindrical
    "ap":      ("((", "))"),   # circle
    "other":   ("[",  "]"),    # rectangle
}


# ── Mermaid Helpers ───────────────────────────────────────────────────────────

def node_id(mac: str) -> str:
    """Convert MAC address to a valid Mermaid node ID."""
    return "N_" + mac.replace(":", "_")

def client_id(mac: str) -> str:
    return "C_" + mac.replace(":", "_")

def sg_id(name: str) -> str:
    return "SG_" + re.sub(r"[^a-zA-Z0-9]", "_", name)

def mmd_escape(text: str) -> str:
    """Escape characters that would break Mermaid label syntax."""
    return text.replace('"', "'").replace("[", "(").replace("]", ")")

def device_label(device: dict) -> str:
    cat   = device_category(device)
    icon  = _ICONS[cat]
    name  = device.get("name") or device.get("model") or device.get("mac", "Unknown")
    model = device.get("model", "")
    ip    = device.get("ip", "")
    parts = [f"{icon} {name}"]
    if model and model != name:
        parts.append(model)
    if ip:
        parts.append(ip)
    return "<br/>".join(parts)

def client_label(client: dict) -> str:
    is_wired = client.get("is_wired", False)
    icon     = "🖥" if is_wired else "📱"
    hostname = client.get("hostname") or client.get("name") or client.get("mac", "?")
    ip       = client.get("ip", "")
    label    = f"{icon} {hostname}"
    if ip:
        label += f"<br/>{ip}"
    return label


# ── Diagram Builders ──────────────────────────────────────────────────────────

_STYLES = [
    "  classDef gateway fill:#e8590c,stroke:#c94a00,color:#fff,font-weight:bold",
    "  classDef switch  fill:#1971c2,stroke:#1864ab,color:#fff",
    "  classDef ap      fill:#2f9e44,stroke:#276c31,color:#fff",
    "  classDef other   fill:#868e96,stroke:#495057,color:#fff",
    "  classDef client  fill:#f1f3f5,stroke:#adb5bd,color:#212529",
    "  classDef wan     fill:#7950f2,stroke:#6741d9,color:#fff,font-weight:bold",
]

def _collect_uplinks(devices: list, mac_to_dev: dict,
                     port_net_map: dict | None = None) -> list[dict]:
    """Collect all uplink edges as dicts with src/dst/port/net_info/link_type.

    Pairs that form a bidirectional connection (A→B and B→A) are merged into a
    single edge with bidir=True and both src_port / dst_port populated.
    """
    if port_net_map is None:
        port_net_map = {}

    # Build raw edge list
    raw: list[dict] = []
    for dev in devices:
        mac    = dev.get("mac")
        uplink = dev.get("uplink", {})
        ul_mac = uplink.get("uplink_mac")
        if not mac or not ul_mac or ul_mac not in mac_to_dev:
            continue
        port      = uplink.get("port_idx", "")
        link_type = uplink.get("type", "wire")
        # Primary: look up parent's port VLAN config
        net_info  = port_net_map.get((ul_mac, port), "") if port else ""
        # Fallback: parent port has no config → look at child's own uplink port.
        # Gateways (type=udm) rarely expose per-port VLAN data; the child's
        # outbound port carries the real VLAN info.
        if not net_info:
            for pt in dev.get("port_table", []):
                if pt.get("is_uplink") and pt.get("last_connection", {}).get("mac") == ul_mac:
                    net_info = port_net_map.get((mac, pt.get("port_idx")), "")
                    break
        raw.append({
            "src": ul_mac, "dst": mac,
            "port": port, "net_info": net_info,
            "link_type": link_type,
        })

    # Merge bidirectional pairs: (A→B) + (B→A) → one bidir edge
    merged: list[dict] = []
    used: set[int] = set()
    for i, e in enumerate(raw):
        if i in used:
            continue
        # Look for reverse edge
        reverse_idx = None
        for j, f in enumerate(raw):
            if j <= i or j in used:
                continue
            if f["src"] == e["dst"] and f["dst"] == e["src"]:
                reverse_idx = j
                break
        if reverse_idx is not None:
            f = raw[reverse_idx]
            used.add(i)
            used.add(reverse_idx)
            # e: A→B  (e["src"]=A, e["port"] is A's port facing B)
            # f: B→A  (f["src"]=B, f["port"] is B's port facing A)
            merged.append({
                "src": e["src"], "dst": e["dst"],
                "src_port": e["port"],   "src_net": e["net_info"],
                "dst_port": f["port"],   "dst_net": f["net_info"],
                "link_type": e["link_type"],
                "bidir": True,
            })
        else:
            used.add(i)
            merged.append({
                "src": e["src"], "dst": e["dst"],
                "src_port": e["port"],  "src_net": e["net_info"],
                "dst_port": "",         "dst_net": "",
                "link_type": e["link_type"],
                "bidir": False,
            })
    return merged


def _uplink_lines(devices: list, mac_to_dev: dict, indent: str = "  ",
                  port_net_map: dict | None = None) -> list[str]:
    """Return Mermaid edge definitions for all uplink connections.

    Bidirectional connections (e.g. switch ↔ gateway) are rendered as a single
    line with the port label on each side near the corresponding node.
    Mermaid supports this with the format:
        A -->|"srcLabel"| B -->|"dstLabel"| A   (chained)
    but that draws two arrows. The cleanest approach in Mermaid is:
        A <-->|"label"| B  (bidir, single label in middle)
    We use two separate edge lines but swap direction so they render as one path
    via Mermaid's link-merging for identical node pairs.

    In practice Mermaid does not merge parallel edges, so we use a clean
    <--> arrow with the port info formatted as "Px ↔ Py" in a single label.
    """
    edges = _collect_uplinks(devices, mac_to_dev, port_net_map)
    lines = []
    for e in edges:
        src = node_id(e["src"])
        dst = node_id(e["dst"])
        if e["link_type"] == "wireless":
            lines.append(f"{indent}{src} -. \"WiFi\" .-> {dst}")
            continue
        if e["bidir"]:
            sp, dp = e["src_port"], e["dst_port"]
            net = e["src_net"] or e["dst_net"]
            ports_label = f"P{sp} ↔ P{dp}" if (sp and dp) else (f"P{sp}" if sp else f"P{dp}" if dp else "")
            label_parts = []
            if ports_label:
                label_parts.append(ports_label)
            if net:
                label_parts.append(net)
            label = "<br/>".join(label_parts)
            if label:
                lines.append(f"{indent}{src} <-->|\"{label}\"| {dst}")
            else:
                lines.append(f"{indent}{src} <--> {dst}")
        else:
            port    = e["src_port"]
            net_info = e["src_net"]
            if port and net_info:
                label = f"Port {port}<br/>{net_info}"
            elif port:
                label = f"Port {port}"
            else:
                label = ""
            if label:
                lines.append(f"{indent}{src} -->|\"{label}\"| {dst}")
            else:
                lines.append(f"{indent}{src} --> {dst}")
    return lines


def build_topology(devices: list, port_net_map: dict | None = None) -> str:
    """Diagram 1: Infrastructure devices + WAN + uplink topology."""
    mac_to_dev = {d["mac"]: d for d in devices if "mac" in d}

    lines = ["graph TD", ""]
    lines += _STYLES
    lines.append("")

    # Special WAN / Internet node
    lines.append("  %% WAN")
    lines.append("  WAN{{\"☁️ Internet / WAN\"}}:::wan")
    lines.append("")

    # Device nodes
    lines.append("  %% Network devices")
    for dev in devices:
        mac = dev.get("mac")
        if not mac:
            continue
        nid   = node_id(mac)
        cat   = device_category(dev)
        label = mmd_escape(device_label(dev))
        o, c  = _SHAPE[cat]
        lines.append(f"  {nid}{o}\"{label}\"{c}:::{cat}")

    lines.append("")
    lines.append("  %% Uplinks between devices")
    lines += _uplink_lines(devices, mac_to_dev, port_net_map=port_net_map)

    # Connect gateways to WAN
    lines.append("")
    lines.append("  %% Gateway → WAN")
    for dev in devices:
        if device_category(dev) == "gateway" and dev.get("mac"):
            lines.append(f"  WAN --> {node_id(dev['mac'])}")

    # Ensure lines are visible on dark/black backgrounds
    lines.append("")
    lines.append("linkStyle default stroke:#999,stroke-width:2px")

    return "\n".join(lines)


def build_vlan_diagram(networks: list) -> str:
    """Diagram 2: VLAN / network segment overview."""
    lines = ["graph LR", ""]
    lines += _STYLES
    lines.append("  classDef corporate fill:#1971c2,stroke:#1864ab,color:#fff")
    lines.append("  classDef guest     fill:#2f9e44,stroke:#276c31,color:#fff")
    lines.append("")

    for net in networks:
        name    = net.get("name", "Unknown")
        purpose = net.get("purpose", "other").lower()
        vlan    = net.get("vlan", "")
        subnet  = net.get("ip_subnet", "")
        nid     = re.sub(r"[^a-zA-Z0-9]", "_", name)

        parts = [name]
        if vlan:
            parts.append(f"VLAN {vlan}")
        if subnet:
            parts.append(subnet)
        label = mmd_escape("<br/>".join(parts))

        cat = purpose if purpose in ("corporate", "guest") else "other"
        lines.append(f"  {nid}[\"{label}\"]:::{cat}")

    return "\n".join(lines)


def build_full(devices: list, clients: list, networks: list) -> str:
    """Diagram 3: Devices + clients grouped by VLAN/network."""
    mac_to_dev  = {d["mac"]: d for d in devices if "mac" in d}
    net_by_name = {n.get("name", ""): n for n in networks}

    lines = ["graph TD", ""]
    lines += _STYLES
    lines.append("")

    # WAN node
    lines.append("  WAN{{\"☁️ Internet / WAN\"}}:::wan")
    lines.append("")

    # Infrastructure devices
    lines.append("  %% Network devices")
    for dev in devices:
        mac = dev.get("mac")
        if not mac:
            continue
        nid   = node_id(mac)
        cat   = device_category(dev)
        label = mmd_escape(device_label(dev))
        o, c  = _SHAPE[cat]
        lines.append(f"  {nid}{o}\"{label}\"{c}:::{cat}")

    lines.append("")
    lines.append("  %% Uplinks")
    lines += _uplink_lines(devices, mac_to_dev)

    # Gateway → WAN
    lines.append("")
    for dev in devices:
        if device_category(dev) == "gateway" and dev.get("mac"):
            lines.append(f"  WAN --> {node_id(dev['mac'])}")

    # Group clients by network / SSID
    clients_by_net: dict[str, list] = {}
    for cl in clients:
        net = cl.get("network") or cl.get("essid") or "Unknown"
        clients_by_net.setdefault(net, []).append(cl)

    lines.append("")
    lines.append("  %% Clients grouped by network")

    for net_name, net_clients in sorted(clients_by_net.items()):
        vlan_info = net_by_name.get(net_name, {})
        vlan_id   = vlan_info.get("vlan", "")
        sg_label  = f"{net_name} (VLAN {vlan_id})" if vlan_id else net_name

        lines.append(f"  subgraph {sg_id(net_name)}[\"{mmd_escape(sg_label)}\"]")

        # Cap at 50 clients per subgraph to keep diagrams usable
        shown_clients = net_clients[:50]
        if len(net_clients) > 50:
            lines.append(
                f"    NOTE_{sg_id(net_name)}[\"... +{len(net_clients) - 50} more clients\"]:::other"
            )

        for cl in shown_clients:
            cmac  = cl.get("mac", "")
            cid   = client_id(cmac)
            label = mmd_escape(client_label(cl))
            lines.append(f"    {cid}[\"{label}\"]:::client")

        lines.append("  end")

        # Connect each client to its access point or switch
        for cl in shown_clients:
            cmac     = cl.get("mac", "")
            cid      = client_id(cmac)
            is_wired = cl.get("is_wired", False)
            if is_wired:
                sw_mac = cl.get("sw_mac", "")
                port   = cl.get("sw_port", "")
                if sw_mac and sw_mac in mac_to_dev:
                    edge = (
                        f"  {node_id(sw_mac)} -->|\"{mmd_escape(f'Port {port}')}\"| {cid}"
                        if port else
                        f"  {node_id(sw_mac)} --> {cid}"
                    )
                    lines.append(edge)
            else:
                ap_mac = cl.get("ap_mac", "")
                if ap_mac and ap_mac in mac_to_dev:
                    lines.append(f"  {node_id(ap_mac)} -. \"WiFi\" .-> {cid}")

    return "\n".join(lines)


# ── PlantUML Builders ─────────────────────────────────────────────────────────

def _puml_alias(mac: str, prefix: str = "D") -> str:
    return prefix + mac.replace(":", "")

def _puml_escape(text: str) -> str:
    return text.replace('"', "'").replace("\n", "\\n").replace("<br/>", "\\n")

_PUML_COLORS = {
    "gateway": "#e8590c",
    "switch":  "#1971c2",
    "ap":      "#2f9e44",
    "other":   "#868e96",
}

def _puml_device_label(device: dict) -> str:
    cat   = device_category(device)
    icon  = _ICONS[cat]
    name  = device.get("name") or device.get("model") or device.get("mac", "Unknown")
    model = device.get("model", "")
    ip    = device.get("ip", "")
    parts = [f"{icon} {name}"]
    if model and model != name:
        parts.append(model)
    if ip:
        parts.append(ip)
    return "\\n".join(parts)


def build_topology_puml(devices: list, port_net_map: dict | None = None) -> str:
    """PlantUML deployment diagram: infrastructure devices + uplinks.
    Uses pure-Java layout (smetana) – no Graphviz required.
    port_net_map: optional {(switch_mac, port_idx): network_label} from build_port_network_map()
    """
    mac_to_dev = {d["mac"]: d for d in devices if "mac" in d}
    if port_net_map is None:
        port_net_map = {}
    mac_to_dev = {d["mac"]: d for d in devices if "mac" in d}

    lines = [
        "@startuml topology",
        "!pragma layout smetana",
        "skinparam defaultFontName Helvetica",
        "skinparam defaultFontSize 11",
        "skinparam nodeSep 40",
        "skinparam rankSep 60",
        "",
        "skinparam cloud {",
        "  BackgroundColor #7950f2",
        "  FontColor white",
        "  BorderColor #6741d9",
        "}",
        "skinparam node {",
        "  FontColor white",
        "  BorderColor #333",
        "}",
        "",
        'cloud "\\u2601 Internet / WAN" as WAN',
        "",
    ]

    for dev in devices:
        mac = dev.get("mac")
        if not mac:
            continue
        alias = _puml_alias(mac)
        label = _puml_device_label(dev)
        cat   = device_category(dev)
        color = _PUML_COLORS[cat]
        lines.append(f'node "{label}" <<{cat}>> as {alias} {color}')

    lines.append("")

    # Build edges – bidirectional pairs become a single <--> line.
    # PlantUML bidir: A <--> B : label
    # For bidir with two different port labels we use note on link syntax:
    #   A <--> B : "P1\\n↕\\nP2"
    # For ports near their box: put src-side port left, dst-side port right.
    edges = _collect_uplinks(devices, mac_to_dev, port_net_map)
    for e in edges:
        src = _puml_alias(e["src"])
        dst = _puml_alias(e["dst"])
        if e["link_type"] == "wireless":
            lines.append(f"{src} ..> {dst} : WiFi")
            continue
        if e["bidir"]:
            # Ports on each side; VLAN info is the same cable so show once
            sp, dp = e["src_port"], e["dst_port"]
            net = e["src_net"] or e["dst_net"]
            ports_label = f"P{sp} ↔ P{dp}" if (sp and dp) else (f"P{sp}" if sp else f"P{dp}" if dp else "")
            label_parts = []
            if ports_label:
                label_parts.append(ports_label)
            if net:
                label_parts.append(net)
            label = "\\n".join(label_parts)
            lines.append(f"{src} <--> {dst} : {label}" if label else f"{src} <--> {dst}")
        else:
            port     = e["src_port"]
            net_info = e["src_net"]
            label_parts = []
            if port:
                label_parts.append(f"Port {port}")
            if net_info:
                label_parts.append(net_info)
            label = "\\n".join(label_parts)
            lines.append(f"{src} --> {dst} : {label}" if label else f"{src} --> {dst}")

    lines.append("")
    for dev in devices:
        if device_category(dev) == "gateway" and dev.get("mac"):
            lines.append(f"WAN --> {_puml_alias(dev['mac'])}")

    lines += ["", "@enduml"]
    return "\n".join(lines)


def build_vlan_diagram_puml(networks: list) -> str:
    """PlantUML nwdiag: VLAN / network segment overview."""
    lines = [
        "@startnwdiag",
        "nwdiag {",
        '  internet [shape = cloud, label = "Internet / WAN"];',
        "",
    ]

    for net in networks:
        name   = net.get("name", "Unknown")
        vlan   = net.get("vlan", "")
        subnet = net.get("ip_subnet", "")
        nid    = re.sub(r"[^a-zA-Z0-9]", "_", name)
        label  = f"VLAN {vlan} - {name}" if vlan else name

        lines.append(f"  network {nid} {{")
        if subnet:
            lines.append(f'    address = "{subnet}";')
        lines.append(f"    // {label}")
        lines.append("  }")

    lines += ["}", "@endnwdiag"]
    return "\n".join(lines)


def build_full_puml(devices: list, clients: list, networks: list) -> str:
    """PlantUML component diagram: devices + clients grouped by network/VLAN.

    Uses @startuml with package blocks instead of nwdiag to avoid label
    rendering bugs in older PlantUML versions. Works with smetana (no Graphviz).
    """
    mac_to_dev  = {d["mac"]: d for d in devices if "mac" in d}
    net_by_name = {n.get("name", ""): n for n in networks}

    def dev_label(dev: dict) -> str:
        cat  = device_category(dev)
        icon = _ICONS[cat]
        name = dev.get("name") or dev.get("model") or dev.get("mac", "?")
        ip   = dev.get("ip", "")
        return f"{icon} {name}\\n{ip}" if ip else f"{icon} {name}"

    def cl_label(cl: dict) -> str:
        icon     = "🖥" if cl.get("is_wired") else "📱"
        hostname = cl.get("hostname") or cl.get("name") or cl.get("mac", "?")
        ip       = cl.get("ip", "")
        return f"{icon} {hostname}\\n{ip}" if ip else f"{icon} {hostname}"

    clients_by_net: dict[str, list] = {}
    for cl in clients:
        net = cl.get("network") or cl.get("essid") or "Unknown"
        clients_by_net.setdefault(net, []).append(cl)

    # Collect all infrastructure device aliases that appear in any network
    used_dev_aliases: set[str] = set()

    lines = [
        "@startuml full",
        "!pragma layout smetana",
        "skinparam defaultFontName Helvetica",
        "skinparam defaultFontSize 10",
        "skinparam packageStyle rectangle",
        "skinparam component {",
        "  BackgroundColor #f1f3f5",
        "  BorderColor #adb5bd",
        "  FontColor #212529",
        "}",
        "",
        'cloud "☁️ Internet / WAN" as WAN #7950f2',
        "",
        "' ── Infrastructure devices ──",
    ]

    # Declare infrastructure devices outside packages so they can span networks
    for dev in devices:
        mac = dev.get("mac")
        if not mac:
            continue
        alias  = _puml_alias(mac)
        label  = dev_label(dev)
        cat    = device_category(dev)
        color  = _PUML_COLORS[cat]
        lines.append(f'component "{label}" as {alias} {color}')
        used_dev_aliases.add(alias)

    lines.append("")

    # One package per network/VLAN containing only the clients
    for net_name, net_clients in sorted(clients_by_net.items()):
        net_info = net_by_name.get(net_name, {})
        vlan     = net_info.get("vlan", "")
        subnet   = net_info.get("ip_subnet", "")
        nid      = re.sub(r"[^a-zA-Z0-9]", "_", net_name)

        title = f"VLAN {vlan} – {net_name}" if vlan else net_name
        if subnet:
            title += f"\\n{subnet}"

        lines.append(f'package "{title}" as PKG_{nid} {{')

        shown = net_clients[:50]
        for cl in shown:
            cmac  = cl.get("mac", "")
            alias = _puml_alias(cmac, "C")
            label = cl_label(cl)
            lines.append(f'  component "{label}" as {alias}')

        if len(net_clients) > 50:
            extra = len(net_clients) - 50
            lines.append(f'  component "+{extra} more..." as MORE_{nid}')

        lines.append("}")
        lines.append("")

    lines.append("' ── Connections ──")

    # Gateway → WAN
    for dev in devices:
        if device_category(dev) == "gateway" and dev.get("mac"):
            lines.append(f"WAN --> {_puml_alias(dev['mac'])}")

    # Device uplinks
    for dev in devices:
        mac    = dev.get("mac")
        uplink = dev.get("uplink", {})
        ul_mac = uplink.get("uplink_mac")
        if not mac or not ul_mac or ul_mac not in mac_to_dev:
            continue
        src       = _puml_alias(ul_mac)
        dst       = _puml_alias(mac)
        link_type = uplink.get("type", "wire")
        port      = uplink.get("port_idx", "")
        if link_type == "wireless":
            lines.append(f"{src} ..> {dst} : WiFi")
        elif port:
            lines.append(f"{src} --> {dst} : Port {port}")
        else:
            lines.append(f"{src} --> {dst}")

    # Client → AP or switch
    for net_clients in clients_by_net.values():
        for cl in net_clients:
            cmac     = cl.get("mac", "")
            calias   = _puml_alias(cmac, "C")
            is_wired = cl.get("is_wired", False)
            if is_wired:
                sw_mac = cl.get("sw_mac", "")
                port   = cl.get("sw_port", "")
                if sw_mac and sw_mac in mac_to_dev:
                    label = f"Port {port}" if port else ""
                    lines.append(
                        f"{_puml_alias(sw_mac)} --> {calias} : {label}".rstrip(" :")
                    )
            else:
                ap_mac = cl.get("ap_mac", "")
                if ap_mac and ap_mac in mac_to_dev:
                    lines.append(f"{_puml_alias(ap_mac)} ..> {calias} : WiFi")

    lines.append("")
    lines.append("@enduml")
    return "\n".join(lines)



def main() -> None:
    parser = argparse.ArgumentParser(
        description="Generate Mermaid and/or PlantUML diagrams from UniFi Dream Machine API"
    )
    parser.add_argument(
        "--out", default="diagrams", metavar="DIR",
        help="Output directory (default: ./diagrams)"
    )
    parser.add_argument(
        "--format", choices=["mermaid", "plantuml", "both"], default="both",
        help="Output format: mermaid (.mmd), plantuml (.puml), or both (default: both)"
    )
    parser.add_argument(
        "--topology-only", action="store_true",
        help="Only generate the device topology diagram"
    )
    parser.add_argument(
        "--no-clients", action="store_true",
        help="Skip connected clients (only devices + VLANs)"
    )
    parser.add_argument(
        "--dump-json", action="store_true",
        help="Save raw API responses as JSON files alongside diagrams"
    )
    parser.add_argument(
        "--site", default=None, metavar="SITE",
        help="UniFi site name (overrides UNIFI_SITE in .env, default: default)"
    )
    args = parser.parse_args()

    do_mermaid  = args.format in ("mermaid",  "both")
    do_plantuml = args.format in ("plantuml", "both")

    cfg = get_config()
    if args.site:
        cfg["site"] = args.site

    api     = UniFiClient(
        host     = cfg["host"],
        site     = cfg["site"],
        api_key  = cfg["api_key"],
        username = cfg["username"],
        password = cfg["password"],
    )
    out_dir = pathlib.Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    print(f"Connecting to UniFi at {cfg['host']}  (site: {cfg['site']})")

    print("  → Fetching devices …")
    devices = api.devices()
    print(f"     {len(devices)} device(s) found")

    networks: list = []
    clients:  list = []

    print("  → Fetching networks / VLANs …")
    networks = api.networks()
    print(f"     {len(networks)} network(s) found")

    if not args.topology_only and not args.no_clients:
        print("  → Fetching connected clients …")
        clients = api.clients()
        print(f"     {len(clients)} client(s) found")

    if args.dump_json:
        for name, data in [("devices", devices), ("networks", networks), ("clients", clients)]:
            p = out_dir / f"{name}.json"
            p.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
            print(f"     JSON saved: {p}")

    print("\nGenerating diagrams …")

    def write(name: str, mmd_content: str, puml_content: str) -> None:
        if do_mermaid:
            p = out_dir / f"{name}.mmd"
            p.write_text(mmd_content, encoding="utf-8")
            print(f"  ✓  {p}")
        if do_plantuml:
            p = out_dir / f"{name}.puml"
            p.write_text(puml_content, encoding="utf-8")
            print(f"  ✓  {p}")

    port_net_map = build_port_network_map(devices, networks)

    write("topology", build_topology(devices, port_net_map), build_topology_puml(devices, port_net_map))

    if not args.topology_only:
        write("vlans", build_vlan_diagram(networks), build_vlan_diagram_puml(networks))
        write("full",  build_full(devices, clients, networks), build_full_puml(devices, clients, networks))

    print("\nDone!")
    if do_mermaid:
        print("Mermaid (.mmd):   paste into https://mermaid.live  or use VS Code extension 'Markdown Preview Mermaid Support'")
    if do_plantuml:
        print("PlantUML (.puml): paste into https://www.plantuml.com/plantuml/  or use VS Code extension 'PlantUML'")
        print("                  CLI: plantuml diagrams/topology.puml  (requires Java + plantuml.jar)")


if __name__ == "__main__":
    main()
