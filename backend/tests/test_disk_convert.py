"""Disk conversion on a Proxmox node: request validation, checks against Proxmox, the remote
command, the program that runs on the node, jobs, access control and auditing.

Nothing leaves the machine: Proxmox is the FakePVE of pve_route_harness and SSH is replaced
by a local shell running the same command line in a temporary folder. qemu-img is a small
stand-in; the tests marked `real_qemu` use the real one when it is installed (or named in
DEPL0Y_TEST_QEMU_IMG).
"""
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from datetime import timedelta
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.core.database import SessionLocal
from app.core.security import get_password_hash
from app.core.timeutil import utcnow
from app.models.database import ApiKey, AuditLog, User, UserHostPermission, UserRole
from app.services import disk_convert as dc
from app.services import vm_import_service as vis
from tests.pve_route_harness import ADMIN, MINE, OPER, OTHER, VIEWER, PVEError, env  # noqa: F401

URL = "/api/v1/vm-import/convert-disk"
MARK = "x;touch pwned"          # harmless: shows up as a file if a shell ever interprets it
HOSTILE = [MARK, "x$(touch pwned)", "x`touch pwned`", "x|touch pwned", "x&touch pwned", "x\ntouch pwned",
           "x' touch 'pwned", 'x"y', "x y", "x>pwned", "-oProxyCommand=x", "--help", "x\x00y", "x\\y", "x*", "é"]


def body(**changes):
    return {"proxmox_host_id": MINE, "node": "pve1", "source_volid": "local:import/web.vmdk",
            "target_storage": "local", "target_format": "qcow2", **changes}


# ── request validation ────────────────────────────────────────────────────

@pytest.mark.parametrize("volid,content,fmt", [
    ("local:import/web.vmdk", "import", "vmdk"), ("nfs-1:import/a.b_c+d=e.qcow2", "import", "qcow2"),
    ("local:iso/disk.img", "iso", "raw"), ("local:iso/disk.vhd", "iso", "vpc"), ("nas:import/w.VHDX", "import", "vhdx"),
    ("local:100/vm-100-disk-0.raw", "images", "raw"), ("local:999999999/vm-999999999-disk-1.qcow2", "images", "qcow2"),
])
def test_supported_sources(volid, content, fmt):
    source = dc.SourceVolume.parse(dc.ConvertDiskRequest(**body(source_volid=volid)).source_volid)
    assert (source.volid, source.content, source.format) == (volid, content, fmt)


@pytest.mark.parametrize("field,value", [
    *[("source_volid", f"local:import/{h}.vmdk") for h in HOSTILE], *[("source_volid", f"{h}:import/a.vmdk") for h in HOSTILE],
    *[("source_volid", v) for v in (
        "", "local", "local:", "local:a.vmdk", "import/a.vmdk", ":import/a.vmdk", "local:/etc/shadow.raw",
        "/etc/shadow", "local:import//a.vmdk", "local:import/../a.vmdk", "local:../import/a.vmdk", "local:import/a..raw",
        "local:import/.hidden.raw", "local:import/x/a.raw", "local:import/a.vmdk/", "local:import/a:b.raw",
        "local:100/base-100-disk-0.raw/101/vm-101-disk-0.qcow2", "local:1/a.raw", "local:0100/a.raw",
        "local:backup/a.vma.zst", "local:snippets/a.raw", "local:import/a.ova", "local:import/a", "local:import/.raw",
        "local-lvm:vm-100-disk-0", "local:import/" + "a" * 400 + ".raw")],
    *[("target_storage", h) for h in HOSTILE], ("target_storage", ""), ("target_storage", "a"), ("target_storage", "../x"),
    ("target_storage", "a..b"), ("target_storage", "s" * 101),
    *[("node", h) for h in HOSTILE], ("node", ""), ("node", "../pve"), ("node", "n" * 64),
    *[("target_format", v) for v in ("vmdk", "", "QCOW2", "raw ", "qcow2 -o x", MARK, None, 1)],
    *[("target_filename", h) for h in HOSTILE], *[("target_filename", f"{h}.qcow2") for h in HOSTILE],
    *[("target_filename", v) for v in (
        "", ".", "..", ".qcow2", "/etc/x.qcow2", "../x.qcow2", "a/b.qcow2", "a..qcow2", "x.raw", "x", "con.qcow2",
        "vm-100-disk-9.qcow2", "base-100-disk-0.qcow2", "a" * 200 + ".qcow2")],
    ("proxmox_host_id", 0), ("proxmox_host_id", "1;x"),
])
def test_malformed_requests_are_refused(field, value):
    with pytest.raises(ValidationError):
        dc.ConvertDiskRequest(**body(**{field: value}))


def test_default_file_name():
    assert dc.ConvertDiskRequest(**body()).filename == "web.qcow2"
    assert dc.ConvertDiskRequest(**body(target_format="raw")).filename == "web.raw"
    assert dc.ConvertDiskRequest(**body(target_filename="a.b.qcow2")).filename == "a.b.qcow2"
    assert dc.ConvertDiskRequest(**body(source_volid="local:100/vm-100-disk-0.vmdk")).filename == \
        "converted-vm-100-disk-0.qcow2"


# ── fixtures: a simulated host and node ───────────────────────────────────

QEMU_STUB = r'''#!@PYTHON@
"""Stand-in for qemu-img. An image is a JSON file, so tests decide what `info` says."""
import json, os, sys, time
cmd, args = sys.argv[1], sys.argv[2:]
fmt = args[args.index("-f") + 1]
src = args[-1] if cmd != "convert" else args[-2]
image = json.load(open(src))
if image["format"] != fmt:
    sys.exit("qemu-img: Could not open: wrong format; secret detail")
if cmd == "info":
    if image.get("locked"):
        sys.exit('qemu-img: Failed to get shared "write" lock')
    info = {"virtual-size": image.get("size", 4096), "format": fmt, **image.get("info", {})}
    if fmt == "vmdk":
        info.setdefault("format-specific", {"data": {"extents": [{"filename": src}]}})
    print(json.dumps(info))
elif cmd == "measure":
    print(json.dumps({"required": image.get("required", 4096)}))
else:
    assert os.path.realpath(src) != os.path.realpath(args[-1])
    with open(args[-1], "w") as out:
        out.write("partial")
        out.flush()
        print("    (12.34/100%)", end="\r", flush=True)
        time.sleep(image.get("sleep", 0))
        if image.get("fail"):
            sys.exit("qemu-img: error while writing: secret detail")
        out.seek(0)
        out.write("converted to " + args[args.index("-O") + 1])
    print("    (100.00/100%)")
'''
PVESM_STUB = r'''#!@PYTHON@
import sys
root, (verb, volid) = "@ROOT@", sys.argv[1:]
storage, _, rest = volid.partition(":")
folder, _, name = rest.partition("/")
sub = {"import": "import", "iso": "template/iso"}.get(folder, "images/" + folder)
print("%s/%s/%s/%s" % (root, storage, sub, name))
'''


@pytest.fixture
def node(env, monkeypatch, tmp_path):  # noqa: F811
    """`node.root` is the node's storage area; `node.commands` the command lines it was sent."""
    root = tmp_path / "node"
    for d in ("local/import", "local/template/iso", "local/images/100", "nas/images"):
        (root / d).mkdir(parents=True)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, text in (("qemu-img", QEMU_STUB), ("pvesm", PVESM_STUB)):
        (bin_dir / name).write_text(text.replace("@PYTHON@", sys.executable).replace("@ROOT@", str(root)))
        (bin_dir / name).chmod(0o755)
    script, source = tmp_path / "remote.py", dc._SCRIPT.read_text()

    def install(qemu_img):
        script.write_text(source
                          .replace('"/usr/bin/qemu-img"', repr(str(qemu_img)))
                          .replace('"/usr/sbin/pvesm"', repr(str(bin_dir / "pvesm"))))
    install(bin_dir / "qemu-img")
    monkeypatch.setattr(dc, "_SCRIPT", script)
    monkeypatch.setattr(dc, "_jobs", {})
    monkeypatch.setattr(dc, "_starts", {})

    commands, real_popen = [], subprocess.Popen

    def popen(argv, **kw):
        if argv[0] != "fake-ssh":
            return real_popen(argv, **kw)
        assert len(argv) == 2
        commands.append(argv[1])
        return real_popen(["/bin/sh", "-c", argv[1].replace("/usr/bin/python3", shlex.quote(sys.executable), 1)],
                          cwd=tmp_path, **kw)
    monkeypatch.setattr(dc.subprocess, "Popen", popen)
    routes = []
    monkeypatch.setattr(dc, "_ssh_argv", lambda address, jump: routes.append((address, jump)) or ["fake-ssh"])
    from app.services import host_ssh, proxmox
    monkeypatch.setattr(host_ssh, "ssh_address", lambda host: "192.0.2.1")
    monkeypatch.setattr(proxmox, "ProxmoxService", lambda host: SimpleNamespace(proxmox=env.pve))

    pve = env.pve
    pve.reply("GET", "nodes", [{"node": "pve1", "status": "online"}, {"node": "pve2", "status": "online"},
                               {"node": "pve3", "status": "offline"}])
    pve.reply("GET", "cluster/status", [{"type": "cluster", "name": "c"},
                                        {"type": "node", "name": "pve1", "ip": "192.0.2.1", "local": 1},
                                        {"type": "node", "name": "pve2", "ip": "192.0.2.2"}])
    storages = {
        "local": {"type": "dir", "content": "iso,import,images"},
        "nas": {"type": "nfs", "content": "images"},
        "local-lvm": {"type": "lvmthin", "content": "images,rootdir"},
        "backup": {"type": "dir", "content": "backup"},
        "off": {"type": "dir", "content": "import", "enabled": 0},
        "down": {"type": "nfs", "content": "import", "active": 0},
    }
    for name, s in storages.items():
        pve.reply("GET", f"storage/{name}", {"storage": name, "path": str(root / name)})
        pve.reply("GET", "access/permissions", lambda kw: {kw["path"]: {
            "Datastore.AllocateTemplate": 1, "Datastore.AllocateSpace": 1}})
    for n in ("pve1", "pve2"):
        pve.reply("GET", f"nodes/{n}/storage", [{"storage": k, "enabled": 1, "active": 1, **v}
                                                for k, v in storages.items()])

        def content(kw):
            folder = {"import": "import", "iso": "template/iso", "images": "images/100"}[kw["content"]]
            prefix = "100" if kw["content"] == "images" else kw["content"]
            return [{"volid": f"local:{prefix}/{f}"} for f in os.listdir(root / "local" / folder)
                    if f.endswith((".vmdk", ".qcow2", ".raw", ".img"))]
        pve.reply("GET", f"nodes/{n}/storage/local/content", content)

    def image(path, fmt, **attrs):
        (root / path).write_text(json.dumps({"format": fmt, **attrs}))
        return root / path
    image("local/import/web.vmdk", "vmdk")
    return SimpleNamespace(root=root, image=image, commands=commands, routes=routes, pve=pve, install=install,
                           client=env.client, cwd=tmp_path, storages=storages)


def finish(node, job_id, headers=OPER, seconds=20):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        job = node.client.get(f"{URL}/{job_id}", headers=headers).json()
        if job["status"] not in ("queued", "converting") and _audits("disk_convert_finish", job_id):
            return job
        time.sleep(0.02)
    raise AssertionError(f"still running: {job}")


def convert(node, /, headers=OPER, **changes):
    r = node.client.post(URL, json=body(**changes), headers=headers)
    assert r.status_code == 202, r.text
    return finish(node, r.json()["job_id"], headers)


def files(folder):
    return sorted(os.listdir(folder))


def _audits(action, job_id=None):
    db = SessionLocal()
    try:
        rows = db.query(AuditLog).filter(AuditLog.action == action).all()
        return [r for r in rows if job_id is None or (r.details or {}).get("job_id") == job_id]
    finally:
        db.close()


# ── conversions through the API ───────────────────────────────────────────

@pytest.mark.parametrize("source,path,fmt", [
    ("local:import/a.vmdk", "local/import/a.vmdk", "vmdk"), ("local:import/a.qcow2", "local/import/a.qcow2", "qcow2"),
    ("local:iso/a.img", "local/template/iso/a.img", "raw"), ("local:iso/a.vhd", "local/template/iso/a.vhd", "vpc"),
    ("local:import/a.vhdx", "local/import/a.vhdx", "vhdx"), ("local:100/vm-100-disk-0.raw", "local/images/100/vm-100-disk-0.raw", "raw"),
])
@pytest.mark.parametrize("target", ["qcow2", "raw"])
def test_conversion(node, source, path, fmt, target):
    before = node.image(path, fmt).read_bytes()
    job = convert(node, source_volid=source, target_format=target, target_filename=f"out.{target}")
    assert (job["status"], job["progress"], job["target_volid"]) == ("completed", 100, f"local:import/out.{target}")
    assert (node.root / f"local/import/out.{target}").read_text() == f"converted to {target}"
    assert (node.root / path).read_bytes() == before
    assert not [f for f in files(node.root / "local/import") if f.endswith(".partial")]


def test_selected_storage_and_node_are_used(node):
    job = convert(node, node="pve2", target_storage="nas")
    assert job["status"] == "completed" and job["target_volid"] is None and "nas" in job["note"]
    assert files(node.root / "nas/images") == ["web.qcow2"] and node.routes == [("192.0.2.2", "192.0.2.1")]


def test_custom_content_folder_is_honoured(node):
    node.pve.reply("GET", "storage/nas", {"path": str(node.root / "nas"), "content-dirs": "images=vmdisks,iso=x"})
    assert convert(node, target_storage="nas")["status"] == "completed"
    assert files(node.root / "nas/vmdisks") == ["web.qcow2"]


def test_response_has_no_command_path_or_output(node):
    r = node.client.post(URL, json=body(), headers=OPER)
    text = r.text + json.dumps(finish(node, r.json()["job_id"]))
    for leak in (str(node.root), "qemu-img", "python3", "192.0.2.", "command", "stderr"):
        assert leak not in text


# ── refused before anything runs on the node ──────────────────────────────

@pytest.mark.parametrize("changes,status", [
    ({"target_format": "vmdk"}, 422), ({"target_format": MARK}, 422), ({"source_volid": MARK}, 422),
    ({"target_storage": MARK}, 422), ({"node": MARK}, 422), ({"target_filename": "../x.qcow2"}, 422),
    ({"target_storage": "nope"}, 400), ({"source_volid": "nope:import/a.vmdk"}, 400), ({"node": "pve9"}, 400),
    ({"node": "pve3"}, 409), ({"target_storage": "off"}, 409), ({"target_storage": "down"}, 409),
    ({"target_storage": "local-lvm"}, 400), ({"target_storage": "backup"}, 400),
    ({"source_volid": "backup:import/a.vmdk"}, 400), ({"source_volid": "local:import/missing.vmdk"}, 404),
    ({"source_volid": "local:100/web.vmdk"}, 404), ({"target_filename": "taken.qcow2"}, 409),
    ({"proxmox_host_id": OTHER}, 403), ({"proxmox_host_id": 99}, 403),
])
def test_refused_requests_never_reach_the_node(node, changes, status):
    node.image("local/import/taken.qcow2", "qcow2")
    r = node.client.post(URL, json=body(**changes), headers=OPER)
    assert r.status_code == status, r.text
    assert node.commands == [] and node.routes == [] and dc._jobs == {}
    entry, = _audits("disk_convert_rejected")
    assert entry.user_id == 2 and entry.success is False
    assert MARK not in json.dumps(entry.details) and "../" not in json.dumps(entry.details)
    assert MARK not in r.text


def test_block_storage_refusal_explains_the_alternative(node):
    r = node.client.post(URL, json=body(target_storage="local-lvm"), headers=OPER)
    assert "block volumes" in r.json()["detail"]


@pytest.mark.parametrize("target,privilege", [("local", "Datastore.AllocateTemplate"), ("nas", "Datastore.AllocateSpace")])
def test_proxmox_account_needs_write_permission(node, target, privilege):
    node.pve.reply("GET", "access/permissions", lambda kw: {kw["path"]: {"Datastore.Audit": 1}})
    r = node.client.post(URL, json=body(target_storage=target), headers=OPER)
    assert r.status_code == 403 and privilege in r.json()["detail"] and node.commands == []


@pytest.mark.parametrize("path", ["nodes", "cluster/status", "storage/local", "nodes/pve1/storage", "access/permissions",
                                  "nodes/pve1/storage/local/content"])
def test_failed_proxmox_check_refuses(node, path):
    node.pve.reply("GET", path, PVEError("boom"))
    r = node.client.post(URL, json=body(), headers=OPER)
    assert r.status_code == 502 and node.commands == []


@pytest.mark.parametrize("config", [{}, {"path": "/"}, {"path": "relative"}])
def test_storage_without_a_usable_folder_is_refused(node, config):
    node.pve.reply("GET", "storage/local", config)
    assert node.client.post(URL, json=body(), headers=OPER).status_code == 502 and node.commands == []


def test_feature_can_be_switched_off(node, monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "DISK_CONVERSION_ENABLED", False)
    for headers in (OPER, ADMIN):
        r = node.client.post(URL, json=body(), headers=headers)
        assert r.status_code == 503 and "switched off" in r.json()["detail"]
    assert node.commands == [] and node.pve.calls == []


# ── access control ────────────────────────────────────────────────────────

def _api_key(user_id, **attrs):
    key = f"dk_{user_id}" + "k" * 40
    db = SessionLocal()
    db.add(ApiKey(user_id=user_id, name="k", key_prefix=key[:8], key_hash=get_password_hash(key), is_active=True,
                  **attrs))
    db.commit()
    db.close()
    return {"X-API-Key": key}


def test_login_and_role_are_required(node):
    assert node.client.post(URL, json=body()).status_code == 401
    assert node.client.post(URL, json=body(), headers=VIEWER).status_code == 403
    assert node.client.post(URL, json=body(), headers=_api_key(3)).status_code == 403
    assert node.commands == []


def test_api_keys_have_their_users_limits(node):
    key = _api_key(2)
    assert convert(node, headers=key)["status"] == "completed"
    assert node.client.post(URL, json=body(proxmox_host_id=OTHER), headers=key).status_code == 403
    details = _audits("disk_convert_finish")[0].details
    assert details["auth"] == "api_key" and details["api_key_id"]


@pytest.mark.parametrize("attrs,change", [({"expires_at": utcnow() - timedelta(minutes=1)}, None), ({}, "revoke")])
def test_expired_and_revoked_keys_are_refused(node, attrs, change):
    key = _api_key(2, **attrs)
    if change:
        db = SessionLocal()
        db.query(ApiKey).update({"is_active": False})
        db.commit()
        db.close()
    assert node.client.post(URL, json=body(), headers=key).status_code == 401 and node.commands == []


def test_jobs_are_private_to_their_user(node):
    db = SessionLocal()
    db.add(User(id=4, username="oper2", email="o2@example.com", hashed_password="x", role=UserRole.OPERATOR))
    db.flush()
    db.add(UserHostPermission(user_id=4, host_id=MINE, can_view=True))
    db.commit()
    from tests.auth_headers import BearerHeaders
    other = BearerHeaders("oper2")
    job_id = convert(node)["job_id"]
    assert node.client.get(f"{URL}/{job_id}", headers=other).status_code == 404
    assert node.client.delete(f"{URL}/{job_id}", headers=other).status_code == 404
    assert node.client.get(f"{URL}/{job_id}", headers=ADMIN).status_code == 200
    db.query(UserHostPermission).filter(UserHostPermission.user_id == 2).delete()
    db.commit()
    db.close()
    assert node.client.get(f"{URL}/{job_id}", headers=OPER).status_code == 404   # host access withdrawn


def test_other_import_jobs_are_private_too(node):
    job_id = vis.create_import_job(owner_id=1)
    try:
        base = "/api/v1/vm-import"
        assert node.client.get(f"{base}/{job_id}/progress", headers=OPER).status_code == 404
        assert node.client.delete(f"{base}/{job_id}", headers=OPER).status_code == 404
        assert job_id not in node.client.get(f"{base}/", headers=OPER).text
        assert node.client.get(f"{base}/{job_id}/progress", headers=ADMIN).status_code == 200
    finally:
        vis.delete_import_job(job_id)


# ── failures on the node ──────────────────────────────────────────────────

@pytest.mark.parametrize("attrs,code", [
    ({"locked": True}, "source_in_use"), ({"fail": True}, "convert_failed"), ({"size": 0}, "source_invalid"),
    ({"size": 1 << 60}, "source_invalid"), ({"required": 1 << 60}, "no_space"),
    ({"info": {"backing-filename": "/etc/shadow"}}, "source_external"), ({"info": {"encrypted": True}}, "source_external"),
    ({"info": {"format-specific": {"data": {"data-file": "/etc/shadow"}}}}, "source_external"),
])
def test_unsuitable_or_failing_source(node, attrs, code):
    source = node.image("local/import/a.qcow2", "qcow2", **attrs)
    before = source.read_bytes()
    job = convert(node, source_volid="local:import/a.qcow2", target_filename="out.qcow2")
    assert (job["status"], job["error"]) == ("error", dc.ERRORS[code]) and "secret detail" not in json.dumps(job)
    assert files(node.root / "local/import") == ["a.qcow2", "web.vmdk"] and source.read_bytes() == before
    entry, = _audits("disk_convert_finish")
    assert entry.success is False and entry.details["reason"] == code and entry.duration_ms is not None


@pytest.mark.parametrize("extents", [[], [{"filename": "/etc/shadow"}], [{"filename": "a"}, {"filename": "b"}]])
def test_vmdk_that_points_at_other_files_is_refused(node, extents):
    node.image("local/import/web.vmdk", "vmdk", info={"format-specific": {"data": {"extents": extents}}})
    assert convert(node)["error"] == dc.ERRORS["source_external"]


def test_wrong_file_type_is_refused(node):
    node.image("local/import/web.vmdk", "raw")
    assert convert(node)["error"] == dc.ERRORS["source_invalid"]


def test_symlinks_out_of_the_storage_are_refused(node):
    outside = node.cwd / "outside"
    outside.mkdir()
    (outside / "a.vmdk").write_text(json.dumps({"format": "vmdk"}))
    (node.root / "local/import/link.vmdk").symlink_to(outside / "a.vmdk")
    assert convert(node, source_volid="local:import/link.vmdk")["error"] == dc.ERRORS["source_not_file"]
    # a linked folder, for the source and for the destination
    shutil.rmtree(node.root / "local/images/100")
    (node.root / "local/images/100").symlink_to(outside)
    assert convert(node, source_volid="local:100/a.vmdk")["error"] == dc.ERRORS["source_outside_storage"]
    shutil.rmtree(node.root / "nas/images")
    (node.root / "nas/images").symlink_to(outside)
    assert convert(node, target_storage="nas")["error"] == dc.ERRORS["target_outside_storage"]
    assert files(outside) == ["a.vmdk"]


def test_directory_as_source_is_refused(node):
    (node.root / "local/import/dir.vmdk").mkdir()
    assert convert(node, source_volid="local:import/dir.vmdk")["error"] == dc.ERRORS["source_not_file"]


@pytest.mark.parametrize("make", [lambda p: p.write_text("keep"), lambda p: p.symlink_to("/nonexistent")])
def test_existing_destination_is_never_replaced(node, make):
    make(node.root / "nas/images/web.qcow2")          # not visible through the Proxmox API
    assert convert(node, target_storage="nas")["error"] == dc.ERRORS["target_exists"]
    target = node.root / "nas/images/web.qcow2"
    assert target.is_symlink() or target.read_text() == "keep"


def _remote_module():
    from app.services import disk_convert_remote
    return disk_convert_remote


@pytest.mark.parametrize("hard_links", [True, False])
def test_publish_does_not_replace_a_file_that_appeared_meanwhile(tmp_path, monkeypatch, hard_links):
    remote = _remote_module()
    if not hard_links:
        monkeypatch.setattr(remote.os, "link", lambda *a, **kw: (_ for _ in ()).throw(PermissionError()))
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        (tmp_path / "t").write_text("new")
        (tmp_path / "taken").write_text("old")
        with pytest.raises(remote.Refused, match="target_exists"):
            remote.publish("t", "taken", fd)
        remote.publish("t", "free", fd)
    finally:
        os.close(fd)
    assert (tmp_path / "taken").read_text() == "old" and (tmp_path / "free").read_text() == "new"


def test_ssh_failure(node, monkeypatch):
    monkeypatch.setattr(dc, "remote_command", lambda *a: "echo secret detail >&2; exit 255")
    job = convert(node)
    assert (job["status"], job["error"]) == ("error", dc.ERRORS["ssh_failed"]) and "secret" not in json.dumps(job)


def test_changed_host_key_stops_the_conversion(node, monkeypatch):
    def changed(address, jump):
        raise RuntimeError("host key changed; secret detail")
    monkeypatch.setattr(dc, "_ssh_argv", changed)
    job = convert(node)
    assert job["status"] == "error" and "secret" not in json.dumps(job) and node.commands == []


def test_timeout_stops_and_cleans_up(node, monkeypatch):
    node.image("local/import/web.vmdk", "vmdk", sleep=30)
    monkeypatch.setattr(dc.remote_command, "__defaults__", (2,))
    assert convert(node)["error"] == dc.ERRORS["timeout"]
    assert files(node.root / "local/import") == ["web.vmdk"]


def _running(node, /, **changes):
    r = node.client.post(URL, json=body(**changes), headers=OPER)
    assert r.status_code == 202, r.text
    job_id = r.json()["job_id"]
    for _ in range(500):
        if node.client.get(f"{URL}/{job_id}", headers=OPER).json()["progress"] >= 12:
            return job_id
        time.sleep(0.02)
    raise AssertionError("conversion did not start")


def test_cancel_stops_and_cleans_up(node):
    node.image("local/import/web.vmdk", "vmdk", sleep=30)
    job_id = _running(node)
    assert any(f.endswith(".partial") for f in files(node.root / "local/import"))
    assert node.client.delete(f"{URL}/{job_id}", headers=OPER).status_code == 202
    job = finish(node, job_id)
    assert job["status"] == "cancelled" and files(node.root / "local/import") == ["web.vmdk"]
    assert node.client.delete(f"{URL}/{job_id}", headers=OPER).status_code == 409


def test_duplicates_and_concurrency_are_limited(node):
    node.image("local/import/web.vmdk", "vmdk", sleep=30)
    jobs = [_running(node)]
    assert node.client.post(URL, json=body(), headers=OPER).status_code == 409
    jobs.append(_running(node, target_filename="b.qcow2"))
    assert node.client.post(URL, json=body(target_filename="c.qcow2"), headers=OPER).status_code == 429
    for job_id in jobs:
        node.client.delete(f"{URL}/{job_id}", headers=OPER)
        finish(node, job_id)


def test_start_rate_is_limited(node):
    codes = [node.client.post(URL, json=body(node="pve9"), headers=OPER).status_code
             for _ in range(dc.STARTS_PER_WINDOW + 1)]
    assert codes == [400] * dc.STARTS_PER_WINDOW + [429]


def test_audit_trail(node):
    job = convert(node)
    start, = _audits("disk_convert_start", job["job_id"])
    end, = _audits("disk_convert_finish", job["job_id"])
    assert start.user_id == end.user_id == 2 and end.resource_id == MINE and end.success and end.duration_ms >= 0
    assert end.timestamp and end.details == {
        "job_id": job["job_id"], "auth": "jwt", "api_key_id": None, "node": "pve1",
        "source_volid": "local:import/web.vmdk", "target_storage": "local", "target_filename": "web.qcow2",
        "format": "qcow2", "status": "completed", "reason": None}


# ── command construction ──────────────────────────────────────────────────

def _plan(**changes):
    source = changes.pop("source", dc.SourceVolume("local", "import", "", "a.vmdk"))
    return dc.ConversionPlan(**{**dict(
        host_id=1, node="pve1", address="192.0.2.1", jump=None, source=source, source_root="/var/lib/vz",
        source_file=None, target_storage="local", target_root="/var/lib/vz", target_dir=None,
        target_volid="local:import/a.qcow2", target_name="a.qcow2", target_format="qcow2"), **changes})


def test_remote_command_is_a_fixed_program_with_separate_arguments():
    argv = shlex.split(dc.remote_command(_plan(), "job-1", 60))
    assert argv[:3] == ["/usr/bin/python3", "-I", "-c"] and argv[3] == dc._SCRIPT.read_text()
    assert argv[4:] == ["--job=job-1", "--timeout=60", "--source-root=/var/lib/vz", "--source-volid=local:import/a.vmdk",
                        "--source-format=vmdk", "--target-root=/var/lib/vz", "--target-volid=local:import/a.qcow2",
                        "--target-name=a.qcow2", "--target-format=qcow2"]


@pytest.mark.parametrize("value", [h for h in HOSTILE if "\x00" not in h])
def test_quoting_holds_even_without_validation(tmp_path, value):
    # Second line of defence: values that validation would refuse still stay single arguments.
    plan = _plan(source=dc.SourceVolume(value, "import", "", value + ".raw"), source_root=value, target_root=value,
                 target_volid=value, target_name=value)
    command = dc.remote_command(plan, "j", 1)
    program = shlex.quote(dc._SCRIPT.read_text())
    probe = command.replace("/usr/bin/python3 -I -c " + program,
                            shlex.join([sys.executable, "-c", "import json,sys; print(json.dumps(sys.argv[1:]))"]))
    assert probe != command
    out = subprocess.run(["/bin/sh", "-c", probe], cwd=tmp_path, capture_output=True, text=True, check=True)
    args = json.loads(out.stdout)
    assert len(args) == 9 and f"--target-name={value}" in args and f"--source-root={value}" in args
    assert os.listdir(tmp_path) == []


def test_ssh_keeps_host_key_checks(monkeypatch):
    from app.services import hazfs, ssh_trust
    monkeypatch.setattr(ssh_trust, "ensure_host_key", lambda *a, **kw: None)
    monkeypatch.setattr(hazfs, "_ssh_port_open", lambda ip: False)
    argv = dc._ssh_argv("192.0.2.2", "192.0.2.1")
    assert argv[0] == "ssh" and argv[-1] == "root@192.0.2.2" and "StrictHostKeyChecking=yes" in argv
    assert "BatchMode=yes" in argv and "ConnectTimeout=10" in argv
    assert any(a.startswith("ProxyCommand=") and "StrictHostKeyChecking=yes" in a for a in argv)
    monkeypatch.setattr(hazfs, "_ssh_port_open", lambda ip: True)
    assert not any(a.startswith("ProxyCommand=") for a in dc._ssh_argv("192.0.2.2", "192.0.2.1"))


# ── the other import commands ─────────────────────────────────────────────

def test_importdisk_command_quotes_and_validates():
    path = "/var/lib/vz/template/iso/import-100-ab.qcow2"
    assert vis.importdisk_command(100, path, "local-lvm") == f"qm importdisk 100 {path} local-lvm"
    for bad in HOSTILE:
        with pytest.raises(ValueError):
            vis.importdisk_command(100, path, bad)
        with pytest.raises(ValueError):
            vis._get_node_ip("192.0.2.1", bad)


def test_hop_command_survives_both_shells(tmp_path):
    inner = shlex.join(["qm", "importdisk", "100", "/x y", "$(touch pwned)"])
    argv = shlex.split(vis.hop_command("pve2", "192.0.2.2", inner))
    assert argv[0] == "ssh" and argv[-2:] == ["root@192.0.2.2", inner] and "StrictHostKeyChecking=yes" in argv
    assert shlex.split(argv[-1])[-1] == "$(touch pwned)"


@pytest.mark.parametrize("path,payload", [
    ("/from-url", {"url": "https://example.invalid/a.qcow2", "node": "pve1", "storage": MARK}),
    ("/from-url", {"url": "https://example.invalid/a.qcow2", "node": MARK, "storage": "local"}),
    ("/from-url", {"url": "https://example.invalid/a.qcow2", "node": "pve1", "storage": "local", "disk_bus": "args"}),
    ("/from-ovf", {"node": "pve1", "storage": "local,x=y"}),
    ("/from-ovf", {"node": "pve1", "storage": "local", "disks": [{"volid": "local:0,import-from=/etc/shadow"}]}),
    ("/from-ovf", {"node": "pve1", "storage": "local", "disks": [{"filename": "a,import-from=/etc/shadow"}]}),
    ("/some-job/deploy", {"node_id": 1, "storage": MARK}),
])
def test_other_import_requests_are_validated(node, path, payload):
    r = node.client.post("/api/v1/vm-import" + path, json={"proxmox_host_id": MINE, **payload}, headers=OPER)
    assert r.status_code == 422 and node.pve.writes == []


def test_import_checks_storage_before_creating_the_vm(node, monkeypatch, tmp_path):
    import asyncio
    from app.models.database import ProxmoxNode
    db = SessionLocal()
    db.add(ProxmoxNode(id=1, host_id=MINE, node_name="pve1"))
    db.commit()
    db.close()
    work = tmp_path / "work"
    work.mkdir()
    (work / "d.qcow2").write_bytes(b"x")
    ran = []
    monkeypatch.setattr(vis, "_ssh_run", lambda *a, **kw: ran.append(a))
    job_id = vis.create_import_job(2)
    job = vis.get_import_job(job_id)
    job["import_dir"] = str(work)
    asyncio.run(vis.run_import_job(job_id, {"proxmox_host_id": MINE, "node_id": 1, "storage": "nope"}, None))
    vis.delete_import_job(job_id)
    assert job["status"] == "error" and "not available on node pve1" in job["error"]
    assert ran == [] and node.pve.writes == []


# ── with the real qemu-img ────────────────────────────────────────────────

QEMU_IMG = os.environ.get("DEPL0Y_TEST_QEMU_IMG") or shutil.which("qemu-img")
real_qemu = pytest.mark.skipif(not QEMU_IMG, reason="qemu-img is not installed")


def _qemu(*args):
    return subprocess.run([QEMU_IMG, *map(str, args)], check=True, capture_output=True, text=True).stdout


@real_qemu
@pytest.mark.parametrize("target", ["qcow2", "raw"])
@pytest.mark.parametrize("ext,fmt,options", [
    ("vmdk", "vmdk", ()), ("vmdk", "vmdk", ("-o", "subformat=streamOptimized")), ("qcow2", "qcow2", ()),
    ("raw", "raw", ()), ("vhd", "vpc", ()), ("vhdx", "vhdx", ()),
])
def test_real_conversion_keeps_the_data(node, ext, fmt, options, target):
    node.install(QEMU_IMG)
    data = node.cwd / "data"
    data.write_bytes(os.urandom(1 << 20) + bytes(7 << 20))
    folder = node.root / "local/import"
    _qemu("convert", "-f", "raw", "-O", fmt, *options, data, folder / f"src.{ext}")
    job = convert(node, source_volid=f"local:import/src.{ext}", target_format=target, target_filename=f"out.{target}")
    assert job["status"] == "completed", job
    out = folder / f"out.{target}"
    assert json.loads(_qemu("info", "--output=json", out))["format"] == target
    _qemu("convert", "-f", target, "-O", "raw", out, node.cwd / "back")
    assert (node.cwd / "back").read_bytes()[:8 << 20] == data.read_bytes()


@real_qemu
def test_real_images_that_reference_other_files_are_refused(node):
    node.install(QEMU_IMG)
    folder, secret = node.root / "local/import", node.cwd / "secret"
    secret.write_bytes(b"secret" * 1000 + bytes(1 << 20))
    _qemu("create", "-f", "qcow2", "-b", secret, "-F", "raw", folder / "back.qcow2")
    _qemu("create", "-f", "qcow2", "-o", f"data_file={secret},data_file_raw=on", folder / "data.qcow2", "2M")
    _qemu("convert", "-f", "raw", "-O", "vmdk", "-o", "subformat=monolithicFlat", node.cwd / "secret", folder / "flat.vmdk")
    for name in ("back.qcow2", "data.qcow2", "flat.vmdk"):
        job = convert(node, source_volid=f"local:import/{name}", target_filename="out.qcow2")
        assert job["status"] == "error" and not (folder / "out.qcow2").exists(), (name, job)
