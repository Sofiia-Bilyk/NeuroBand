"""Synthetic ownership service responses only. No Bluetooth, HTTP or local identity."""
import base64
import json
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from meta_neural_py.identity.trust import public_point
from meta_neural_py.identity.meta_pair import MetaPairClient, MetaSession
from meta_neural_py.identity.enrollment import Pair
from meta_neural_py.errors import EnrollmentError, TrustVerificationFailed
import reader
import app


def key():
    return public_point(ec.generate_private_key(ec.SECP256R1()).public_key())


def obj(point):
    return {"device_ec_public_key":base64.b64encode(point).decode()}


async def response(outer=None, inner=None):
    receipt="  "+json.dumps({"additional_data":inner})+"\n"
    class HTTP:
        async def post(self,*args):
            return {"receipt_signature":"c2ln", "final_ownership_receipt":receipt, "additional_data":outer}
    result=await MetaPairClient(MetaSession("test","test"), HTTP()).pair(Pair("test",b"test"))
    assert result.receipt==receipt
    return result.band_public_key


async def test_receipt_formats_and_conflict():
    point=key()
    data=obj(point)
    assert await response() is None
    assert await response(data) == point
    assert await response(None,json.dumps(data)) == point
    assert await response(json.dumps(data),data) == point
    with pytest.raises(EnrollmentError):
        await response(data,obj(key()))
    with pytest.raises(EnrollmentError):
        await response(data,'{"device_ec_public_key":1,"device_ec_public_key":2}')
    with pytest.raises(TrustVerificationFailed):
        await response(None,obj(bytes(64)))
    with pytest.raises(EnrollmentError):
        await response({"device_ec_public_key":True})


def test_no_retry_without_key(monkeypatch):
    store=SimpleNamespace(load=lambda _:None,load_pending=lambda _:SimpleNamespace(stage="finish",band_point=None))
    ui=SimpleNamespace(store=store,status=Mock(),start=Mock())
    warning=Mock()
    monkeypatch.setattr(app.messagebox,"showwarning",warning)
    app.App.enroll(ui)
    warning.assert_called_once_with("Verification required",reader.KEY_REQUIRED)
    ui.start.assert_not_called()
    assert reader.recording_blocker(store)==reader.KEY_REQUIRED


def test_missing_key_allowed(monkeypatch):
    pending=SimpleNamespace(stage="finish",band_point=None,allow_missing_band_key=True)
    store=SimpleNamespace(load=lambda _:None,load_pending=lambda _:pending)
    ui=SimpleNamespace(store=store,status=Mock(),start=Mock())
    monkeypatch.setattr(app.messagebox,"askyesno",lambda *a:True)
    app.App.enroll(ui)
    ui.start.assert_called_once_with("recover")
    assert reader.recording_blocker(store)!=reader.KEY_REQUIRED
    saved=SimpleNamespace(band_public_key=None,allow_missing_band_key=True)
    assert reader.recording_blocker(SimpleNamespace(load=lambda _:saved,get=lambda _:None)) is None


def test_rejected_identity_can_reenroll(monkeypatch, tmp_path):
    from windows_host import Store
    store=Store(tmp_path)
    (tmp_path/(reader.SLOT+'.key')).write_bytes(b"old")
    store.put("rejected",b"1")
    monkeypatch.setattr(store,"load",lambda _:(tmp_path/(reader.SLOT+'.key')).exists() or None)
    monkeypatch.setattr(store,"load_pending",lambda _:None)
    assert reader.recording_blocker(store)==reader.REJECTED
    ui=SimpleNamespace(store=store,status=Mock(),start=Mock())
    monkeypatch.setattr(app.messagebox,"askyesno",lambda *a:True)
    app.App.enroll(ui)
    ui.start.assert_called_once_with("enroll")
    assert not reader.identity_rejected(store)
    assert [p.name.split('.')[1].split('-')[0] for p in tmp_path.glob(reader.SLOT+'.*')]==["rejected"]
