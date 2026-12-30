"""Deploying a cloud image never touches guests, locks or host entries that are not Depl0y's.

2.2.145 and earlier built template VMIDs from a formula (9000 + 100 per node + image ID) and
deleted whatever guest had that VMID, removed Proxmox lock files while tasks were running, and
deleted a registered host when only its name matched a node of another cluster.
"""
import json
import re
import shlex
from types import SimpleNamespace as NS

import pytest

from app.core.database import SessionLocal, engine
from app.core.errors import PublicError
from app.models import ProxmoxHost
from app.models.database import Base
from app.services import deployment as dep
from app.services import execution as ex
from app.services import proxmox as px

IMAGE = NS(id=5, name="Ubuntu 24.04 LTS (Noble)", filename="noble.img", storage_path=None, is_downloaded=True,
           download_url="https://example.com/noble.img", os_type="ubuntu")
NAME = "ubuntu-24.04-lts-noble"
NODE = NS(id=1, node_name="pve1")
HOST = NS(id=1, hostname="192.0.2.1")


class Pve:
    """cluster.resources and per-guest config of a fake cluster; any other call fails."""

    def __init__(self, guests):
        self.guests = guests
        self.cluster = NS(resources=NS(get=lambda type: [
            {"type": "qemu", "vmid": g["vmid"], "node": g.get("node", "pve1"), "name": g["name"], "template": g.get("template", 0)}
            for g in guests]))

    def nodes(self, node):
        return NS(qemu=lambda vmid: NS(config=NS(get=lambda: next(
            {"description": g.get("description", "")} for g in self.guests if g["vmid"] == vmid))))


def find(*guests):
    return dep.DeploymentService._find_template(NS(proxmox=Pve(guests)), NODE, IMAGE)


def test_only_depl0ys_own_template_is_reused():
    marked = {"vmid": 321, "name": NAME, "template": 1, "description": "Depl0y cloud image template 5"}
    assert find(marked) == 321
    assert find({"vmid": 9005, "name": NAME, "template": 1}) == 9005, "made by an older version"
    for other in ({"vmid": 9005, "name": "customer-db"}, {"vmid": 9005, "name": "golden-image", "template": 1},
                  {"vmid": 9005, "name": NAME}, {"vmid": 400, "name": NAME, "template": 1},
                  {**marked, "description": "Depl0y cloud image template 55"}, {**marked, "node": "pve2"}):
        assert find(other) is None, other


@pytest.fixture
def node(monkeypatch, tmp_path):
    """The node's shell: records commands and answers like qm."""
    image = tmp_path / "noble.img"
    image.write_bytes(b"disk")
    monkeypatch.setattr(ex, "cluster_node_ip", lambda *a: "192.0.2.2")
    state = NS(commands=[], uploads=[], fail_on=None, disk=None, info={})

    def run_ssh(address, command, **kw):
        assert isinstance(command, ex.ShellCommand) and kw["timeout"]
        words = shlex.split(shlex.split(command)[-1])           # what the second hop's shell runs
        state.commands.append(words)
        if kw.get("stdin_file"):
            state.uploads.append(kw["stdin_file"].read())
        if state.fail_on and state.fail_on in words:
            raise ex.CommandFailed("ssh", ex.Result(1, "", "secret /root/path"))
        out = ""
        if words[0] == "qemu-img":
            out = json.dumps({"format": "qcow2", "virtual-size": 3 << 30, **state.info})
        if words[0] == "mktemp":
            out = "/var/tmp/depl0y-template.abcDEF1234\n"
        if words[:2] == ["qm", "importdisk"]:
            state.disk = "unused0: local-lvm:vm-321-disk-0"
        if words[:2] == ["qm", "set"]:
            state.disk = "scsi0: local-lvm:vm-321-disk-0,size=3G"
        if words[:2] == ["qm", "config"]:
            out = f"name: {NAME}\n{state.disk or ''}\n"
        return ex.Result(0, out, "")
    monkeypatch.setattr(ex, "run_ssh", run_ssh)
    state.create = lambda **kw: dep.DeploymentService(NS(commit=lambda: None, rollback=lambda: None))._create_cloud_template_automated(
        **{"host": HOST, "node": NODE, "template_vmid": 321, "storage": "local-lvm",
           "cloud_image": NS(**{**vars(IMAGE), "storage_path": str(image)}), **kw})
    return state


def test_template_creation(node):
    node.create()
    done = [" ".join(w[:2]) for w in node.commands]
    assert done == ["qm create", "mktemp -d", "cat >", "qemu-img info", "qm importdisk", "rm -rf", "qm config", "qm set", "qm config", "qm template"]
    assert node.uploads == [b"disk"]
    create = node.commands[0]
    assert create[create.index("--description") + 1] == "Depl0y cloud image template 5"
    assert not any("destroy" in w for w in node.commands)


def test_an_image_that_names_other_files_is_not_imported(node):
    """qm runs as root on the node: a backing file of /etc/shadow would end up in the template."""
    node.info = {"backing-filename": "/etc/shadow"}
    with pytest.raises(PublicError):
        node.create()
    assert not any(w[:2] == ["qm", "importdisk"] for w in node.commands)
    assert node.commands[-1][:3] == ["qm", "destroy", "321"]


def test_a_vmid_in_use_is_left_alone(node):
    node.fail_on = "create"
    with pytest.raises(ex.CommandFailed):
        node.create()
    assert [w[:2] for w in node.commands] == [["qm", "create"]]


def test_a_failed_build_removes_only_what_it_created(node):
    node.fail_on = "importdisk"
    with pytest.raises(ex.CommandFailed) as caught:
        node.create()
    assert node.commands[-1][:3] == ["qm", "destroy", "321"]
    assert ["rm", "-rf", "--", "/var/tmp/depl0y-template.abcDEF1234"] in node.commands
    assert "secret" not in dep._public_reason(caught.value)


@pytest.mark.parametrize("field,value", [("storage", "local;x"), ("storage", "a b"), ("template_vmid", 5),
                                         ("node", NS(id=1, node_name="pve1;x")),
                                         ("cloud_image", NS(**{**vars(IMAGE), "filename": "../x.img"})),
                                         ("cloud_image", NS(**{**vars(IMAGE), "filename": "a.img\n"}))])
def test_malformed_values_run_nothing(node, field, value):
    with pytest.raises(ValueError):
        node.create(**{field: value})
    assert node.commands == []


@pytest.mark.parametrize("url", ["file:///etc/passwd", "-O/x", "ftp://example.com/x"])
def test_download_url_schemes(node, url):
    with pytest.raises(PublicError):
        node.create(cloud_image=NS(**{**vars(IMAGE), "is_downloaded": False, "download_url": url, "checksum": None}))
    assert node.commands == []


def test_locks_are_waited_for_and_never_removed(monkeypatch):
    waits = []
    monkeypatch.setattr(dep.time, "sleep", waits.append)
    monkeypatch.setattr(ex, "run_ssh", lambda *a, **kw: pytest.fail("no command may run"))
    svc = dep.DeploymentService(None)
    answers = iter([Exception("VM is locked (backup)"), Exception("can't lock file '/var/lock/qemu-server/lock-9005.conf'"), "ok"])

    def call():
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer
    assert svc._retry_while_locked(call) == "ok" and len(waits) == 2

    def locked():
        raise Exception("VM is locked (backup)")
    with pytest.raises(RuntimeError, match="stayed locked"):
        svc._retry_while_locked(locked, attempts=3)
    with pytest.raises(KeyError):
        svc._retry_while_locked(lambda: {}["other errors are not retried"])
    import inspect
    assert not re.search(r"qm unlock|lock-\{", inspect.getsource(dep))


# ── redundant host entries ────────────────────────────────────────────────

@pytest.fixture
def db():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    s = SessionLocal()
    yield s
    s.close()


def cluster(name, **nodes):
    items = [{"type": "node", "name": n, "ip": ip} for n, ip in nodes.items()]
    if name:
        items.append({"type": "cluster", "name": name, "nodes": len(nodes)})
    return NS(proxmox=NS(cluster=NS(status=NS(get=lambda: items))))


@pytest.mark.parametrize("other_address,other_service,remaining", [
    # another site with the same node and cluster names
    ("198.51.100.7", cluster("homelab", pve1="198.51.100.6", pve2="198.51.100.7"), [1, 2]),
    ("198.51.100.7", cluster(None, pve2="198.51.100.7"), [1, 2]),
    # the server really is a node of this cluster now
    ("192.0.2.2", cluster("homelab", pve1="192.0.2.1", pve2="192.0.2.2"), [1]),
    ("192.0.2.2", None, [1]),                                    # and can no longer be signed in to
])
def test_host_entries_are_merged_by_address_not_by_name(db, monkeypatch, other_address, other_service, remaining):
    for hid, address in ((1, "192.0.2.1"), (2, other_address)):
        db.add(ProxmoxHost(id=hid, name=f"pve{hid}", hostname=address, username="root@pam", is_active=True))
    db.commit()

    def connect(host):
        if other_service is None:
            raise RuntimeError("sign-in failed")
        return other_service
    monkeypatch.setattr(px, "ProxmoxService", connect)
    first = db.get(ProxmoxHost, 1)
    px._auto_delete_if_joined_cluster(db, first, cluster("homelab", pve1="192.0.2.1", pve2="192.0.2.2"))
    assert [h.id for h in db.query(ProxmoxHost).order_by(ProxmoxHost.id)] == remaining
