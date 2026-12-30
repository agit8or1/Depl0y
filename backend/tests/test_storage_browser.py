"""Storage browser: node storage, content listing/deletion, upload, download-url,
and cluster storage definitions, against a simulated Proxmox API."""
import re

import pytest

from tests.pve_route_harness import ADMIN, DENIED, MINE, OPER, OTHER, VIEWER, PVEError, env  # noqa: F401

API = "/api/v1/pve-node"
N = f"{API}/{MINE}/nodes/pve1"


def test_node_storage_lists_enabled_and_is_cached(env):
    env.pve.reply("GET", "nodes/pve1/storage", [{"storage": "local", "type": "dir"}])
    r = env.client.get(f"{N}/storage", headers=VIEWER)
    assert r.status_code == 200 and r.json() == [{"storage": "local", "type": "dir"}]
    assert env.pve.calls == [("GET", "nodes/pve1/storage", {"enabled": 1})]
    env.client.get(f"{N}/storage", headers=VIEWER)
    assert len(env.pve.calls) == 1  # second read served from the 60 s cache


def test_storage_content_passes_content_filter(env):
    env.pve.reply("GET", "nodes/pve1/storage/local/content", [{"volid": "local:iso/a.iso"}])
    r = env.client.get(f"{N}/storage/local/content?content=iso", headers=VIEWER)
    assert r.json() == [{"volid": "local:iso/a.iso"}]
    env.client.get(f"{N}/storage/local/content", headers=VIEWER)
    assert env.pve.calls == [("GET", "nodes/pve1/storage/local/content", {"content": "iso"}),
                             ("GET", "nodes/pve1/storage/local/content", {})]


def test_storage_content_unreachable_storage_is_empty_other_errors_500(env):
    env.pve.reply("GET", "nodes/pve1/storage/nfs/content", PVEError("storage 'nfs' is not online"))
    assert env.client.get(f"{N}/storage/nfs/content", headers=VIEWER).json() == []
    env.pve.reply("GET", "nodes/pve1/storage/nfs/content", RuntimeError("boom /opt/depl0y/x.py"))
    r = env.client.get(f"{N}/storage/nfs/content", headers=VIEWER)
    assert r.status_code == 500 and "boom" not in r.json()["detail"] and re.search(r"\(ref [0-9a-f]{8}\)$", r.json()["detail"])


def test_delete_volume_admin_only_and_exact_path(env):
    url = f"{N}/storage/local/content/local:iso/ubuntu.iso"
    assert env.client.delete(url, headers=OPER).status_code == 403
    assert env.pve.calls == []
    r = env.client.delete(url, headers=ADMIN)
    assert r.status_code == 200 and r.json() == {"success": True}
    assert env.pve.writes == [("DELETE", "nodes/pve1/storage/local/content/local:iso/ubuntu.iso", {})]


# Dots are percent-encoded so the test client does not collapse them itself; the
# server decodes them back to "..", as it would for a raw request (curl --path-as-is).
@pytest.mark.parametrize("volid", [
    "local:iso/%2E%2E/%2E%2E/%2E%2E/%2E%2E/%2E%2E/access/users/bob@pve",
    "%2E%2E",
    "local:iso/%2E/x.iso",
    "local:iso//x.iso",
])
def test_delete_volume_refuses_path_traversal(env, volid):
    r = env.client.delete(f"{N}/storage/local/content/{volid}", headers=ADMIN)
    assert r.status_code == 422 and r.json()["detail"] == "Invalid volume ID"
    assert env.pve.calls == []


def _upload(env, headers=OPER, field="filename", name="ubuntu.iso", body=b"ISO-DATA", content=None,
            storage="local"):
    data = {"content": content} if content else {}
    return env.client.post(f"{N}/storage/{storage}/upload", headers=headers, data=data,
                           files={field: (name, body, "application/octet-stream")})


def test_upload_sends_named_file_object_as_proxmox_filename(env, monkeypatch):
    from app.api import node
    sent = []

    class Recorded(node._NamedUpload):
        def __init__(self, upload):
            super().__init__(upload)
            sent.append((self.len, self.read(3), self.read(), self.seek(0)))
    monkeypatch.setattr(node, "_NamedUpload", Recorded)
    env.pve.reply("POST", "nodes/pve1/storage/local/upload", "UPID:pve1:upload")
    r = _upload(env)  # the browser sends the file in the 'filename' field
    assert r.status_code == 200 and r.json() == {"upid": "UPID:pve1:upload"}
    [(method, path, kw)] = env.pve.calls
    assert (method, path, set(kw)) == ("POST", "nodes/pve1/storage/local/upload", {"content", "filename"})
    assert kw["content"] == "iso"
    f = kw["filename"]
    assert f.name == "ubuntu.iso" and sent == [(8, b"ISO", b"-DATA", 0)]


def test_large_uploads_are_streamed():
    """The object works with the encoder proxmoxer uses for large files."""
    import io
    import tempfile
    from types import SimpleNamespace

    from requests_toolbelt import MultipartEncoder
    from app.api import node
    with tempfile.SpooledTemporaryFile(max_size=10) as file:
        file.write(b"x" * 100_000)
        upload = node._NamedUpload(SimpleNamespace(file=file, filename="big.iso"))
        assert isinstance(upload, io.IOBase)
        encoder = MultipartEncoder(fields={"filename": (upload.name, upload, "application/octet-stream")})
        assert len(encoder.read(1000)) == 1000 and upload.tell() < 100_000
        assert encoder.read().count(b"x") > 98_000


def test_upload_accepts_file_field_and_template_content(env):
    r = _upload(env, field="file", name="debian-12.tar.zst", content="vztmpl")
    assert r.status_code == 200
    [(_, _, kw)] = env.pve.calls
    assert kw["content"] == "vztmpl" and kw["filename"].name == "debian-12.tar.zst"


@pytest.mark.parametrize("name", ["..", "../../etc/passwd", "a/b.iso", "a\\b.iso"])
def test_upload_refuses_path_in_file_name(env, name):
    r = _upload(env, name=name)
    assert r.status_code == 422, r.text
    assert env.pve.calls == []


def test_name_checks_refuse_control_characters():
    from fastapi import HTTPException
    from app.api import node
    for bad in ("x\x01.iso", "a\nb"):
        with pytest.raises(HTTPException):
            node._check_segment(bad, "file name")
        with pytest.raises(HTTPException):
            node._check_volid("local:iso/" + bad)
    node._check_segment("ubuntu-24.04 live.iso", "file name")
    node._check_volid("local:iso/ubuntu.iso")


def test_upload_refuses_bad_content_storage_and_missing_file(env):
    assert _upload(env, content="images").status_code == 422
    assert _upload(env, storage="..").status_code in (404, 422)
    r = env.client.post(f"{N}/storage/local/upload", headers=OPER, data={"content": "iso"})
    assert r.status_code == 422
    assert env.pve.calls == []


def test_upload_needs_operator_and_host_access(env):
    assert _upload(env, headers=VIEWER).status_code == 403
    r = env.client.post(f"{API}/{OTHER}/nodes/pve1/storage/local/upload", headers=OPER,
                        files={"filename": ("a.iso", b"x")})
    assert r.status_code == 403 and r.json()["detail"] == DENIED
    assert env.pve.calls == []


def test_upload_proxmox_error_is_500(env):
    env.pve.reply("POST", "nodes/pve1/storage/local/upload", PVEError("storage full"))
    r = _upload(env)
    assert r.status_code == 500 and "storage full" in r.json()["detail"]


def test_download_url_forwards_body(env):
    env.pve.reply("POST", "nodes/pve1/storage/local/download-url", "UPID:dl")
    body = {"url": "https://example.invalid/x.iso", "filename": "x.iso", "content": "iso"}
    r = env.client.post(f"{N}/storage/local/download-url", headers=OPER, json=body)
    assert r.json() == {"upid": "UPID:dl"}
    assert env.pve.calls == [("POST", "nodes/pve1/storage/local/download-url", body)]


@pytest.mark.parametrize("filename", ["../x.iso", "..", "dir/x.iso"])
def test_download_url_refuses_path_in_file_name(env, filename):
    r = env.client.post(f"{N}/storage/local/download-url", headers=OPER,
                        json={"url": "https://example.invalid/x.iso", "filename": filename, "content": "iso"})
    assert r.status_code == 422 and r.json()["detail"] == "Invalid file name"
    assert env.pve.calls == []


def test_download_url_needs_operator(env):
    r = env.client.post(f"{N}/storage/local/download-url", headers=VIEWER, json={"url": "https://x.invalid/a"})
    assert r.status_code == 403 and env.pve.calls == []


def test_cluster_storage_crud_admin_only_and_cache_cleared(env):
    env.pve.reply("GET", "storage", [{"storage": "local"}])
    assert env.client.get(f"{API}/{MINE}/storage", headers=VIEWER).json() == [{"storage": "local"}]
    for method, url, body in (("post", f"{API}/{MINE}/storage", {"storage": "nfs1", "type": "nfs"}),
                              ("put", f"{API}/{MINE}/storage/nfs1", {"content": "iso"}),
                              ("delete", f"{API}/{MINE}/storage/nfs1", None)):
        kw = {"json": body} if body is not None else {}
        assert getattr(env.client, method)(url, headers=OPER, **kw).status_code == 403
        assert getattr(env.client, method)(url, headers=ADMIN, **kw).json() == {"success": True}
    assert env.pve.writes == [("POST", "storage", {"storage": "nfs1", "type": "nfs"}),
                              ("PUT", "storage/nfs1", {"content": "iso"}),
                              ("DELETE", "storage/nfs1", {})]
    # each write invalidates the cached list, so the next read hits Proxmox again
    env.client.get(f"{API}/{MINE}/storage", headers=VIEWER)
    assert [c for c in env.pve.calls if c[0] == "GET"] == [("GET", "storage", {})] * 2


def test_reads_refuse_other_host_and_missing_host(env):
    r = env.client.get(f"{API}/{OTHER}/nodes/pve1/storage", headers=VIEWER)
    assert r.status_code == 403 and r.json()["detail"] == DENIED
    r = env.client.get(f"{API}/99/nodes/pve1/storage", headers=ADMIN)
    assert r.status_code == 404
    assert env.pve.calls == []
