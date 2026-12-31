"""A BMC that got another address is followed only if it proves to be the same device.

Up to 2.2.145 its MAC address was enough, so any machine on the network could take the MAC of a
BMC that was switched off and receive the BMC's root password."""
import pytest

from app.api.idrac import bmc_status_cache
from app.core.database import SessionLocal, engine
from app.models.database import AuditLog, Base, StandaloneBMC, SystemSettings, TlsCertificate
from app.services import scheduler, tls_trust

OLD, NEW, MAC = "192.0.2.10", "192.0.2.20", "aa:bb:cc:dd:ee:ff"


def _probe(fingerprint):
    return tls_trust.Probe(**{**{f: None for f in tls_trust.Probe.__dataclass_fields__}, "fingerprint": fingerprint, "pem": "PEM",
                              "subject": "bmc", "issuer": "bmc", "dns_names": [], "ca_valid_for_host": False})


@pytest.fixture
def lost(monkeypatch):
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    tls_trust.invalidate()
    db = SessionLocal()
    db.add(StandaloneBMC(id=1, name="fw", idrac_hostname=OLD, idrac_username="root", idrac_password="x"))
    db.add(SystemSettings(key="bmc_mac:standalone:1", value=MAC))
    db.commit()
    tls_trust._approve(db, tls_trust._record(db, OLD, 443, _probe("f1"), "pin", "pending"), "pin", None)
    monkeypatch.setitem(bmc_status_cache, "standalone:1", {"stale": True})
    monkeypatch.setattr(scheduler, "_arp_table", lambda: {NEW: MAC})
    monkeypatch.setattr(scheduler, "_sweep_subnet", lambda ip: None)
    polled = []

    def run():
        obj = db.get(StandaloneBMC, 1)
        db.expunge(obj)
        scheduler._relocate_moved_bmcs([("standalone", 1, obj)], lambda *a: polled.append(a))
        db.expire_all()
        return db.get(StandaloneBMC, 1).idrac_hostname, len(polled)
    yield db, run
    db.close()
    tls_trust.invalidate()


def test_the_same_device_is_followed(lost, monkeypatch):
    db, run = lost
    monkeypatch.setattr(tls_trust, "probe", lambda host, port, **kw: _probe("f1"))
    assert run() == (NEW, 1)
    assert db.query(TlsCertificate).filter_by(host=NEW, status="approved").one().fingerprint == "f1"
    assert db.query(AuditLog).filter(AuditLog.action == "tls_cert_followed_device").count() == 1


def test_another_device_with_its_mac_gets_nothing(lost, monkeypatch):
    db, run = lost
    monkeypatch.setattr(tls_trust, "probe", lambda host, port, **kw: _probe("other"))
    assert run() == (OLD, 0)
    assert db.query(TlsCertificate).filter_by(host=NEW).count() == 0


def test_without_a_known_certificate_the_address_stays(lost, monkeypatch):
    db, run = lost
    db.query(TlsCertificate).delete()
    db.commit()
    tls_trust.invalidate()
    monkeypatch.setattr(tls_trust, "probe", lambda host, port, **kw: _probe("f1"))
    assert run() == (OLD, 0)
