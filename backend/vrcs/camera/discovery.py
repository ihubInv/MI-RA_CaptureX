"""Rig network setup: the workstation's adapters, and finding Blackmagic cameras on the switch.

* ``interfaces()``   the PC's physical network adapters with their IPv4 address (Windows: PowerShell).
* ``set_static_ip``  give one adapter a static IPv4 address. Needs administrator rights, so on
                     Windows it asks through the normal UAC prompt on the server's screen.
* ``scan``           every host of the subnet that answers on port 80 is asked for
                     ``/control/api/v1/system/product``; the ones that answer like a Blackmagic
                     camera are returned with their MAC address (from the ARP table).
* ``probe``          the same check for one address typed in by the user.

The MAC address is what identifies a camera body: Blackmagic cameras all report Camera ID 1 unless
someone set it, and IPs can be changed, but the MAC stays with the body.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import re
import subprocess
import sys
from typing import Any, Dict, List, Optional

import httpx

log = logging.getLogger(__name__)

API = "/control/api/v1"
MAX_HOSTS = 1024  # a /22 at most; bigger networks are refused (use the rig's own /24)
BLACKMAGIC_OUI = ("7c:2e:0d",)  # Blackmagic Design MAC prefix, used only as a hint


class SetupError(Exception):
    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


# ---------------------------------------------------------------- adapters
_PS_ADAPTERS = r"""
$out = @()
Get-NetAdapter | Where-Object { $_.HardwareInterface } | ForEach-Object {
  $ad = $_
  $ip = Get-NetIPAddress -InterfaceIndex $ad.ifIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        Where-Object { $_.IPAddress -notlike '169.254.*' } | Select-Object -First 1
  $out += [pscustomobject]@{
    alias = $ad.Name; description = $ad.InterfaceDescription; status = "$($ad.Status)";
    speed = "$($ad.LinkSpeed)"; mac = $ad.MacAddress; ip = $ip.IPAddress; prefix = $ip.PrefixLength;
    origin = "$($ip.PrefixOrigin)"
  }
}
ConvertTo-Json -InputObject @($out) -Compress
"""


def _run_ps(script: str, timeout: float = 20.0) -> str:
    r = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True, text=True, timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if r.returncode != 0:
        raise SetupError("POWERSHELL_FAILED", (r.stderr or r.stdout).strip()[:500], 500)
    return r.stdout


def prefix_to_mask(prefix: int) -> str:
    return str(ipaddress.IPv4Network(f"0.0.0.0/{int(prefix)}").netmask)


def mask_to_prefix(mask: str) -> int:
    try:
        return ipaddress.IPv4Network(f"0.0.0.0/{mask}").prefixlen
    except ValueError as e:
        raise SetupError("BAD_MASK", f"{mask} is not a subnet mask") from e


def interfaces() -> List[Dict[str, Any]]:
    """Physical adapters: alias, description, status (Up/Disconnected), speed, mac, ip, prefix, mask, static."""
    if sys.platform != "win32":
        raise SetupError("NOT_SUPPORTED", "reading adapters is implemented for Windows only", 501)
    raw = json.loads(_run_ps(_PS_ADAPTERS) or "[]")
    out = []
    for a in raw if isinstance(raw, list) else [raw]:
        prefix = a.get("prefix")
        out.append({
            "alias": a.get("alias"), "description": a.get("description"), "status": a.get("status"),
            "speed": a.get("speed"), "mac": (a.get("mac") or "").replace("-", ":").lower(),
            "ip": a.get("ip"), "prefix": prefix, "mask": prefix_to_mask(prefix) if prefix else None,
            "static": a.get("origin") == "Manual",
        })
    return out


def _is_admin() -> bool:
    try:
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        return False


def set_static_ip(alias: str, ip: str, mask: str) -> Dict[str, Any]:
    """Give adapter ``alias`` the static address ip/mask (no gateway: the rig switch is a closed network).

    Not elevated: Windows shows a UAC prompt on the server's screen and this waits for it (up to 2 min).
    """
    if sys.platform != "win32":
        raise SetupError("NOT_SUPPORTED", "setting the IP is implemented for Windows only", 501)
    try:
        addr = ipaddress.IPv4Address(ip)
    except ValueError as e:
        raise SetupError("BAD_IP", f"{ip} is not an IPv4 address") from e
    prefix = mask_to_prefix(mask)
    net = ipaddress.IPv4Network(f"{ip}/{prefix}", strict=False)
    if addr in (net.network_address, net.broadcast_address) or addr.is_loopback or addr.is_multicast:
        raise SetupError("BAD_IP", f"{ip} cannot be used as a host address in {net}")
    known = {a["alias"]: a for a in interfaces()}
    if alias not in known:  # only a name read from the system reaches the command line
        raise SetupError("UNKNOWN_ADAPTER", f"no network adapter called {alias!r}", 404)
    mask_s = prefix_to_mask(prefix)
    args = f'interface ipv4 set address name="{alias}" source=static address={addr} mask={mask_s}'
    if _is_admin():
        r = subprocess.run(["netsh"] + ["interface", "ipv4", "set", "address", f"name={alias}", "source=static",
                                         f"address={addr}", f"mask={mask_s}"],
                           capture_output=True, text=True, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if r.returncode != 0:
            raise SetupError("NETSH_FAILED", (r.stdout + r.stderr).strip()[:500], 500)
    else:
        ps_args = args.replace("'", "''")
        script = (
            "try { $p = Start-Process -FilePath netsh -ArgumentList '" + ps_args + "' -Verb RunAs -WindowStyle Hidden -Wait -PassThru; "
            "exit $p.ExitCode } catch { Write-Output 'DECLINED'; exit 1223 }"
        )
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                           capture_output=True, text=True, timeout=150, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if r.returncode == 1223 or "DECLINED" in r.stdout:
            raise SetupError("ELEVATION_DECLINED", "Windows asked for administrator permission and it was not given. "
                             "Click Yes on the prompt on the server's screen.", 403)
        if r.returncode != 0:
            raise SetupError("NETSH_FAILED", f"netsh exited with code {r.returncode}", 500)
    now = {a["alias"]: a for a in interfaces()}.get(alias, {})
    return {"adapter": now, "applied": now.get("ip") == str(addr)}


# ---------------------------------------------------------------- cameras
def _norm_mac(mac: str) -> str:
    return mac.replace("-", ":").lower()


def arp_table() -> Dict[str, str]:
    """ip -> mac from the OS neighbour cache (filled by the scan's own connections)."""
    try:
        cmd = ["arp", "-a"] if sys.platform == "win32" else ["ip", "neigh"]
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=10,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except Exception:  # noqa: BLE001
        return {}
    table = {}
    for m in re.finditer(r"(\d+\.\d+\.\d+\.\d+)\s+(?:dev \S+ lladdr )?([0-9a-fA-F]{2}(?:[-:][0-9a-fA-F]{2}){5})", out):
        mac = _norm_mac(m.group(2))
        if mac != "ff:ff:ff:ff:ff:ff":
            table[m.group(1)] = mac
    return table


async def _port_open(ip: str, port: int, timeout: float) -> bool:
    try:
        _r, w = await asyncio.wait_for(asyncio.open_connection(ip, port), timeout)
    except (OSError, asyncio.TimeoutError):
        return False
    w.close()
    try:
        await w.wait_closed()
    except OSError:
        pass
    return True


async def _identify(client: httpx.AsyncClient, ip: str, base: Optional[str] = None) -> Optional[Dict[str, Any]]:
    base = base or f"http://{ip}{API}"
    try:
        r = await client.get(f"{base}/system/product")
        if r.status_code != 200:
            return None
        prod = r.json()
    except (httpx.HTTPError, ValueError):
        return None
    if not isinstance(prod, dict) or not (prod.get("productName") or prod.get("deviceName")):
        return None
    info: Dict[str, Any] = {
        "ip": ip, "product": prod.get("productName") or prod.get("deviceName"),
        "device_name": prod.get("deviceName"), "software": prod.get("softwareVersion"),
        "camera_number": None, "recording": None,
    }
    try:
        r = await client.get(f"{base}/camera/id")
        if r.status_code == 200:
            info["camera_number"] = r.json().get("id")
    except (httpx.HTTPError, ValueError):
        pass
    try:
        r = await client.get(f"{base}/transports/0/record")
        if r.status_code == 200:
            info["recording"] = bool(r.json().get("recording"))
    except (httpx.HTTPError, ValueError):
        pass
    return info


def hosts_of(network: str) -> List[str]:
    try:
        net = ipaddress.IPv4Network(network, strict=False)
    except ValueError as e:
        raise SetupError("BAD_NETWORK", f"{network} is not an IPv4 network (e.g. 192.168.50.0/24)") from e
    if net.num_addresses > MAX_HOSTS + 2:
        raise SetupError("NETWORK_TOO_BIG", f"{net} has {net.num_addresses} addresses; scan at most a /22")
    return [str(h) for h in net.hosts()]


async def scan(network: str, exclude: Optional[List[str]] = None, timeout: float = 0.8, concurrency: int = 128) -> Dict[str, Any]:
    """Find cameras in ``network``. Returns {"network", "scanned", "answered", "cameras": [...]}."""
    hosts = [h for h in hosts_of(network) if h not in set(exclude or [])]
    sem = asyncio.Semaphore(concurrency)

    async def tcp(h: str) -> Optional[str]:
        async with sem:
            return h if await _port_open(h, 80, timeout) else None

    open_hosts = [h for h in await asyncio.gather(*(tcp(h) for h in hosts)) if h]
    async with httpx.AsyncClient(timeout=2.5) as client:
        found = [x for x in await asyncio.gather(*(_identify(client, h) for h in open_hosts)) if x]
    arp = arp_table()
    for c in found:
        c["mac"] = arp.get(c["ip"])
        c["blackmagic_mac"] = bool(c["mac"] and c["mac"].startswith(BLACKMAGIC_OUI))
    found.sort(key=lambda c: ipaddress.IPv4Address(c["ip"]))
    return {"network": str(ipaddress.IPv4Network(network, strict=False)), "scanned": len(hosts),
            "answered": len(open_hosts), "cameras": found}


async def probe(ip: str, timeout: float = 3.0, base: Optional[str] = None) -> Dict[str, Any]:
    """Check one address. Raises SetupError when nothing, or not a camera, answers there."""
    try:
        ipaddress.IPv4Address(ip)
    except ValueError as e:
        raise SetupError("BAD_IP", f"{ip} is not an IPv4 address") from e
    if base is None and not await _port_open(ip, 80, timeout):
        raise SetupError("NO_ANSWER", f"nothing answers at {ip}. Check the cable, the switch and the camera's IP settings.", 404)
    async with httpx.AsyncClient(timeout=timeout) as client:
        info = await _identify(client, ip, base)
    if info is None:
        raise SetupError("NOT_A_CAMERA", f"{ip} answers but is not a Blackmagic camera with the REST API on "
                         "(turn on Settings > Setup > Web media manager / REST API on the camera).", 404)
    info["mac"] = arp_table().get(ip)
    info["blackmagic_mac"] = bool(info["mac"] and info["mac"].startswith(BLACKMAGIC_OUI))
    return info


def local_request(host: Optional[str]) -> bool:
    """True when the request comes from the server machine itself."""
    if not host:
        return False
    if host in ("localhost",):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


__all__ = [
    "SetupError", "interfaces", "set_static_ip", "scan", "probe", "arp_table", "hosts_of",
    "prefix_to_mask", "mask_to_prefix", "local_request",
]
