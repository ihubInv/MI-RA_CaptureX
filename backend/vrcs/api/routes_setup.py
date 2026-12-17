"""Rig setup: the workstation's static IP on the camera switch, and finding / adding the cameras.

Who may use it: an admin from any computer, or anyone at the server machine itself (requests from
127.0.0.1), so a freshly installed server can be set up before anyone signs in.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from ..camera import discovery
from ..config import load_inventory, save_inventory
from ..db import repository as repo
from .auth import ANONYMOUS, Principal, current_principal
from .state import AppState, get_state

router = APIRouter(tags=["setup"])

CAM_ID = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


class InterfaceBody(BaseModel):
    alias: str
    ip: str
    subnet_mask: str = "255.255.255.0"


class ScanBody(BaseModel):
    network: Optional[str] = None  # e.g. 192.168.50.0/24; default: the workstation's network


class ProbeBody(BaseModel):
    ip: str


class SetupCamera(BaseModel):
    id: str
    ip: str
    mac: Optional[str] = None
    model: Optional[str] = None


class SetupSave(BaseModel):
    workstation_ip: Optional[str] = None
    subnet_mask: Optional[str] = None
    cameras: List[SetupCamera] = Field(default_factory=list)


def _client_host(request: Request) -> Optional[str]:
    return request.client.host if request.client else None


def setup_guard(request: Request, p: Principal = Depends(current_principal)) -> Principal:
    if p is not ANONYMOUS and p.has("admin"):
        return p
    if discovery.local_request(_client_host(request)):
        return p
    if p is ANONYMOUS:
        raise repo.DomainError("LOGIN_REQUIRED", "rig setup from another computer needs an admin sign-in", 401)
    raise repo.DomainError("FORBIDDEN", f"rig setup needs the admin role (you are {p.role})", 403)


def _domain(e: discovery.SetupError) -> repo.DomainError:
    return repo.DomainError(e.code, e.message, e.status)


def _network(st: AppState) -> Dict[str, Any]:
    return dict(st.inventory.network or {})


def _default_cidr(st: AppState) -> str:
    net = _network(st)
    ip, mask = net.get("workstation_ip"), net.get("subnet_mask") or "255.255.255.0"
    if not ip:
        raise repo.DomainError("NO_WORKSTATION_IP", "set the workstation's static IP first (step 1)", 409)
    return str(ipaddress.IPv4Network(f"{ip}/{mask}", strict=False))


def _match(st: AppState, found: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Pair found cameras with the inventory: by MAC first, then by IP; suggest ids for new ones."""
    inv = [c for c in st.inventory.cameras if not c.api_base]
    by_mac = {c.mac.lower(): c for c in inv if c.mac}
    by_ip = {c.ip: c for c in inv}
    used = set()
    for f in found:
        c = by_mac.get((f.get("mac") or "").lower())
        how = "mac" if c else None
        if c is None:
            c = by_ip.get(f["ip"])
            if c is not None and c.mac and f.get("mac") and c.mac.lower() != f["mac"].lower():
                c = None  # same IP, different body: treat as new
            how = "ip" if c else None
        if c is not None and c.id not in used:
            used.add(c.id)
            f.update(known_id=c.id, match=how, ip_changed=c.ip != f["ip"], suggested_id=c.id)
        else:
            f.update(known_id=None, match=None, ip_changed=False, suggested_id=None)
    taken = {c.id for c in st.inventory.cameras} | used
    n = 1
    for f in found:
        if f["suggested_id"] is None:
            while f"CAM_{n:02d}" in taken:
                n += 1
            f["suggested_id"] = f"CAM_{n:02d}"
            taken.add(f["suggested_id"])
    seen_ids = {f["known_id"] for f in found if f["known_id"]}
    missing = [{"id": c.id, "ip": c.ip, "mac": c.mac or None} for c in inv if c.id not in seen_ids]
    return {"cameras": found, "missing": missing}


def _recording(st: AppState) -> List[str]:
    if st.poller is None:
        return []
    return sorted(cid for cid, s in st.poller.last.items() if s.snapshot is not None and s.snapshot.recording)


@router.get("/api/setup/status")
def status(request: Request, st: AppState = Depends(get_state), p: Principal = Depends(current_principal)) -> Dict[str, Any]:
    """Public: is the rig set up, and may this client open rig setup."""
    net = _network(st)
    local = discovery.local_request(_client_host(request))
    real = [c for c in st.inventory.cameras if not c.api_base]
    return {
        "configured": bool(net.get("workstation_ip") and st.inventory.cameras),
        "workstation_ip": net.get("workstation_ip"),
        "subnet_mask": net.get("subnet_mask"),
        "cameras": len(st.inventory.cameras),
        "with_mac": sum(1 for c in real if c.mac),
        "local": local,
        "can_setup": local or (p is not ANONYMOUS and p.has("admin")),
    }


@router.get("/api/setup/interfaces")
async def get_interfaces(st: AppState = Depends(get_state), _p: Principal = Depends(setup_guard)) -> Dict[str, Any]:
    """The PC's physical adapters and which one carries the workstation IP."""
    try:
        ifs = await asyncio.get_running_loop().run_in_executor(None, discovery.interfaces)
    except discovery.SetupError as e:
        raise _domain(e) from e
    want = _network(st).get("workstation_ip")
    for a in ifs:
        a["is_workstation"] = bool(want and a.get("ip") == want)
    return {"interfaces": ifs, "workstation_ip": want, "subnet_mask": _network(st).get("subnet_mask")}


@router.post("/api/setup/interface")
async def set_interface(body: InterfaceBody, st: AppState = Depends(get_state), p: Principal = Depends(setup_guard)) -> Dict[str, Any]:
    """Give an adapter the workstation's static IP (UAC prompt on the server) and remember it."""
    loop = asyncio.get_running_loop()
    try:
        res = await loop.run_in_executor(None, discovery.set_static_ip, body.alias, body.ip, body.subnet_mask)
    except discovery.SetupError as e:
        raise _domain(e) from e
    if res["applied"]:
        _save(st, p, [{"id": c.id, "ip": c.ip, "mac": c.mac} for c in st.inventory.cameras],
              {"workstation_ip": body.ip, "subnet_mask": discovery.prefix_to_mask(discovery.mask_to_prefix(body.subnet_mask))},
              action="workstation_ip_set")
        await _restart_poller(st)
    return res


@router.post("/api/setup/scan")
async def scan(body: ScanBody, st: AppState = Depends(get_state), _p: Principal = Depends(setup_guard)) -> Dict[str, Any]:
    """Find every Blackmagic camera on the network (about 2-5 s for a /24)."""
    cidr = body.network or _default_cidr(st)
    exclude = [x for x in [_network(st).get("workstation_ip")] if x]
    try:
        res = await discovery.scan(cidr, exclude=exclude)
    except discovery.SetupError as e:
        raise _domain(e) from e
    return {**res, **_match(st, res["cameras"])}


@router.post("/api/setup/probe")
async def probe(body: ProbeBody, st: AppState = Depends(get_state), _p: Principal = Depends(setup_guard)) -> Dict[str, Any]:
    """Check one IP: is a camera there, which one."""
    sim = next((c for c in st.inventory.cameras if c.api_base and c.ip == body.ip), None)
    try:
        info = await discovery.probe(body.ip.strip(), base=sim.api_base if sim else None)
    except discovery.SetupError as e:
        raise _domain(e) from e
    return _match(st, [info])["cameras"][0]


def _save(st: AppState, p: Principal, cameras: List[Dict[str, Any]], network: Dict[str, Any], action: str) -> Dict[str, Any]:
    backup = save_inventory(cameras, network, st.inventory_file)
    inv = load_inventory(st.inventory_file)
    with st.db.session() as s:
        diff = repo.sync_inventory(s, inv, p.id)
        repo.audit(s, p.id, action, "inventory", "cameras.yaml", None,
                   {"workstation_ip": inv.network.get("workstation_ip"), "cameras": {c.id: c.ip for c in inv.cameras}})
    st.inventory = inv
    return {**diff, "backup": backup.name}


async def _restart_poller(st: AppState) -> None:
    if st.poller_factory is None:
        return
    if st.poller is not None:
        await st.poller.stop()
        st.poller = None
    if st.inventory.cameras:
        st.poller = st.poller_factory(st.inventory.cameras)
        st.poller.start()


@router.put("/api/setup/cameras")
async def save_cameras(body: SetupSave, st: AppState = Depends(get_state), p: Principal = Depends(setup_guard)) -> Dict[str, Any]:
    """Save the camera list (ids, IPs, MACs) to cameras.yaml and start polling the new set."""
    rec = _recording(st)
    if rec:
        raise repo.DomainError("RECORDING", f"stop recording first ({', '.join(rec)})", 409)
    net = _network(st)
    ws = (body.workstation_ip or net.get("workstation_ip") or "").strip()
    mask = (body.subnet_mask or net.get("subnet_mask") or "255.255.255.0").strip()
    if not ws:
        raise repo.DomainError("NO_WORKSTATION_IP", "set the workstation's static IP first (step 1)", 422)
    try:
        lan = ipaddress.IPv4Network(f"{ws}/{discovery.mask_to_prefix(mask)}", strict=False)
    except discovery.SetupError as e:
        raise _domain(e) from e
    except ValueError as e:
        raise repo.DomainError("BAD_IP", f"{ws} is not an IPv4 address", 422) from e
    sims = {c.id: c for c in st.inventory.cameras if c.api_base}
    problems: List[str] = []
    ids, ips = set(), set()
    rows = []
    for c in body.cameras:
        cid, ip = c.id.strip(), c.ip.strip()
        if not CAM_ID.match(cid):
            problems.append(f"{cid or '(empty)'}: camera id may use letters, digits, _ and - only")
        if cid in ids:
            problems.append(f"{cid}: used twice")
        ids.add(cid)
        try:
            a = ipaddress.IPv4Address(ip)
            if cid not in sims and a not in lan:
                problems.append(f"{cid}: {ip} is outside the workstation's network {lan}")
            if ip == ws:
                problems.append(f"{cid}: {ip} is the workstation's own IP")
        except ValueError:
            problems.append(f"{cid}: {ip or '(empty)'} is not an IPv4 address")
        if ip in ips and cid not in sims:
            problems.append(f"{cid}: IP {ip} used twice")
        ips.add(ip)
        rows.append({"id": cid, "ip": ip, "mac": (c.mac or "").lower() or None, "model": c.model})
    if problems:
        raise repo.DomainError("BAD_CAMERA_LIST", "; ".join(problems[:10]), 422, {"problems": problems})
    rows.sort(key=lambda r: r["id"])
    res = _save(st, p, rows, {"workstation_ip": ws, "subnet_mask": str(lan.netmask)}, action="rig_setup_saved")
    await _restart_poller(st)
    removed = sorted(set(c for c in res.get("changed", []) if c not in ids))
    return {"saved": len(rows), "added": res["added"], "changed": [c for c in res["changed"] if c in ids],
            "removed": removed, "backup": res["backup"], "workstation_ip": ws}
