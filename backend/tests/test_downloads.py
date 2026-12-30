"""Downloads from addresses that users enter: where they may go, how large they may get, and that
a file only appears when it is complete and correct."""
import bz2
import gzip
import hashlib
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlsplit

import pytest

from app.core.errors import PublicError
from app.services import disk_image, downloads
from app.services.downloads import check_url, fetch

DATA = bytes(range(256)) * 8192         # 2 MiB
FILES = {"/ok.iso": DATA, "/ok.iso.gz": gzip.compress(DATA), "/ok.iso.bz2": bz2.compress(DATA),
         "/bomb.gz": gzip.compress(b"\0" * (64 << 20)), "/cut.gz": gzip.compress(DATA)[:-50], "/empty": b""}
real_allowed = downloads._allowed


@pytest.fixture
def server(monkeypatch):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path = urlsplit(self.path).path
            if path.startswith("/to/"):
                self.send_response(302)
                self.send_header("Location", self.server.targets[path])
                self.end_headers()
                return
            body = FILES.get(path)
            self.send_response(200 if body is not None else 404)
            if path != "/short":
                self.send_header("Content-Length", str(len(body or b"") + (10 if "extra" in self.path else 0)))
            self.end_headers()
            self.wfile.write(body or b"")

        def log_message(self, *args):
            pass
    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    httpd.targets = {}
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    monkeypatch.setattr(downloads, "_allowed", lambda a: a == "127.0.0.1" or real_allowed(a))
    httpd.url = f"http://127.0.0.1:{httpd.server_port}"
    yield httpd
    httpd.shutdown()
    httpd.server_close()


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/x", "http://127.1/x", "http://[::1]/x", "http://[::ffff:127.0.0.1]/x", "http://169.254.169.254/latest",
    "http://0.0.0.0/x", "http://224.0.0.1/x", "http://[fe80::1]/x", "ftp://192.0.2.1/x", "file:///etc/passwd", "//192.0.2.1/x",
    "http:///x", "http://192.0.2.1:99999/x", "",
])
def test_refused_addresses(url):
    with pytest.raises(PublicError):
        check_url(url)


@pytest.mark.parametrize("url", ["http://192.168.1.5/a.iso", "https://10.0.0.1:8443/a.iso", "http://192.0.2.1/a", "http://[fd00::5]/a"])
def test_local_mirrors_are_allowed(url):
    assert check_url(url) == url


@pytest.mark.parametrize("name,compression", [("ok.iso", None), ("ok.iso.gz", "gzip"), ("ok.iso.bz2", "bz2")])
def test_download(server, tmp_path, name, compression):
    seen = []
    target = tmp_path / "a.iso"
    result = fetch(f"{server.url}/{name}", str(target), max_bytes=len(DATA), sha256=hashlib.sha256(DATA).hexdigest().upper(),
                   compression=compression, progress=seen.append)
    assert target.read_bytes() == DATA and result.size == len(DATA) and seen[-1] == 100
    assert target.stat().st_mode & 0o777 == 0o640


@pytest.mark.parametrize("path,options,message", [
    ("/ok.iso", {"max_bytes": len(DATA) - 1}, "larger"),
    ("/bomb.gz", {"compression": "gzip"}, "larger"),
    ("/cut.gz", {"compression": "gzip"}, "incomplete"),
    ("/ok.iso", {"sha256": "0" * 64}, "checksum"),
    ("/empty", {}, "incomplete"),
])
def test_a_bad_download_leaves_nothing_behind(server, tmp_path, path, options, message):
    with pytest.raises(PublicError, match=message):
        fetch(server.url + path, str(tmp_path / "a.iso"), **{"max_bytes": 4 << 20, **options})
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("path", ["/missing", "/ok.iso?extra"])
def test_http_errors_and_cut_connections_fail(server, tmp_path, path):
    with pytest.raises((PublicError, OSError)):
        fetch(server.url + path, str(tmp_path / "a.iso"), max_bytes=4 << 20)
    assert list(tmp_path.iterdir()) == []


def test_an_existing_file_survives_a_failed_download(server, tmp_path):
    target = tmp_path / "a.iso"
    target.write_bytes(b"old")
    with pytest.raises(PublicError):
        fetch(server.url + "/ok.iso", str(target), max_bytes=10)
    assert target.read_bytes() == b"old"


def test_redirects_are_checked_and_limited(server, tmp_path):
    server.targets.update({"/to/good": "/ok.iso", "/to/meta": "http://169.254.169.254/latest", "/to/file": "file:///etc/passwd",
                           "/to/loop": "/to/loop"})
    target = str(tmp_path / "a.iso")
    assert fetch(server.url + "/to/good", target, max_bytes=4 << 20).size == len(DATA)
    for path in ("/to/meta", "/to/file", "/to/loop"):
        with pytest.raises(PublicError):
            fetch(server.url + path, target, max_bytes=4 << 20)


def test_the_connected_address_is_checked_too(server, tmp_path, monkeypatch):
    """A name that resolves to an allowed address first and to this server afterwards."""
    monkeypatch.setattr(downloads, "check_url", lambda url: url)
    monkeypatch.setattr(downloads, "_allowed", real_allowed)
    with pytest.raises(PublicError):
        fetch(server.url + "/ok.iso", str(tmp_path / "a.iso"), max_bytes=4 << 20)


def test_a_full_disk_stops_the_download(server, tmp_path, monkeypatch):
    monkeypatch.setattr(disk_image, "RESERVE", 1 << 60)
    with pytest.raises(PublicError, match="disk space"):
        fetch(server.url + "/ok.iso", str(tmp_path / "a.iso"), max_bytes=4 << 20)
    assert list(tmp_path.iterdir()) == []


# ── cloud images ────────────────────────────────────────────────────────────

@pytest.fixture
def images(monkeypatch, tmp_path):
    from app.core.database import SessionLocal, engine
    from app.models.database import Base, CloudImage
    from app.services import cloud_images
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    monkeypatch.setattr(cloud_images, "CLOUD_IMAGES_DIR", str(tmp_path / "images"))
    db = SessionLocal()
    db.add(CloudImage(id=1, name="Test", filename="t.qcow2", os_type="debian", download_url="https://x.invalid/t.qcow2"))
    db.commit()
    yield db, db.get(CloudImage, 1), cloud_images
    db.close()


def test_cloud_image_checksum_is_verified(server, images, tmp_path):
    db, image, cloud_images = images
    image.download_url, image.checksum = server.url + "/ok.iso", "0" * 64
    db.commit()
    with pytest.raises(PublicError):
        cloud_images.download_cloud_image(image, db)
    assert image.download_status == "error" and not image.is_downloaded and not list((tmp_path / "images").iterdir())
    image.checksum = hashlib.sha256(DATA).hexdigest()
    db.commit()
    path = cloud_images.download_cloud_image(image, db)
    assert image.is_downloaded and image.download_status == "completed" and image.file_size == len(DATA)
    server.shutdown()
    assert cloud_images.download_cloud_image(image, db) == path, "a second call uses the file"


def test_the_setup_script_quotes_catalogue_values(images):
    import shlex
    from app.api.cloud_images import get_template_setup_script
    db, image, _ = images
    image.name = "x'; touch /tmp/pwned; '\nreboot"
    image.download_url = "https://x.invalid/a'$(reboot)'b"
    db.commit()
    script = get_template_setup_script(db=db, current_user=None)["script"]
    assert "\nreboot" not in script
    wget = next(line for line in script.splitlines() if "wget" in line)
    assert shlex.split(wget)[-1] == image.download_url
    create = next(line for line in script.splitlines() if "qm create" in line)
    assert "x-touch-tmp-pwned-reboot" in shlex.split(create)
