"""One-band Windows transport. All live operations require explicit user actions."""
import asyncio, contextlib, json, secrets, sys, time, uuid
from pathlib import Path
from windows_host import Store, Login, ROOT
sys.path[:0] = [str(ROOT/"vendor"/name) for name in
                ("bumble-0.0.236-py3-none-any.whl","pyee-16.1.0-py3-none-any.whl")]
from bumble import device, hci, keys, pairing, l2cap, core
from intel_radio import intel_pipe
from meta_neural_py import Band, Streams, Timeouts
from meta_neural_py.identity.meta_auth import MetaAuth
from meta_neural_py.errors import DeviceDisconnected, IdentityMismatch
from meta_neural_py.identity.store import Identity, load_point

PSM_UUID = '2D41DA7C-82B6-42AA-B34E-E2E01DF8CC1A'
# Single device slot per Windows account. The BLE address may rotate.
SLOT = str(uuid.uuid5(uuid.NAMESPACE_URL, 'urn:neural-band-lab:first')).upper()

class Bonds(keys.MemoryKeyStore):
    def __init__(self, store):
        super().__init__()
        self.store = store
        for name, record in json.loads(store.get("bonds") or b"{}").items():
            self.all_keys[name] = keys.PairingKeys.from_dict(record)

    async def update(self, name, key):
        await super().update(name,key)
        self.store.put("bonds",json.dumps({n:k.to_dict() for n,k in self.all_keys.items()}).encode())

def make_device(source, sink, store):
    record = store.get("radio")
    if not record:
        record = bytes(hci.Address.generate_static_address()) + secrets.token_bytes(16)
        store.put("radio",record)
    config = device.DeviceConfiguration(name="Neural Band Lab",address=hci.Address(record[:6]),irk=record[6:])
    d = device.Device.from_config_with_hci(config, source, sink)
    d.keystore = Bonds(store)
    d.pairing_config_factory = lambda _: pairing.PairingConfig(sc=True,mitm=False,bonding=True,
        identity_address_type=pairing.PairingConfig.AddressType.RANDOM)
    return d

@contextlib.asynccontextmanager
async def radio(store, report, *, ask=False):
    from radio_handoff import handoff
    async with handoff(report, ask=ask):
        async with _controller(store, report) as device:
            yield device

@contextlib.asynccontextmanager
async def _controller(store, report):
    report("Requesting the Intel controller from local usbipd…")
    async with intel_pipe() as (source,sink):
        d = make_device(source,sink,store)
        report("Starting the Intel Bluetooth controller…")
        try:
            await asyncio.wait_for(d.power_on(), 15)
        except Exception as exc:
            raise RuntimeError("Intel initialization failed. The controller may need Windows firmware initialization. Release it in Setup. "+str(source.failure or type(exc).__name__)) from None
        try:
            yield d
        finally:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(d.power_off(),3)

async def scan(d, duration=18):
    found = {}
    def seen(adv):
        name = adv.data.get(core.AdvertisingData.COMPLETE_LOCAL_NAME) or adv.data.get(core.AdvertisingData.SHORTENED_LOCAL_NAME) or ""
        if isinstance(name,str) and name.lower().startswith(("meta band", "meta neural band")):
            found[str(adv.address)] = (name, adv.rssi)
    d.on('advertisement',seen)
    try:
        # Use Bumble's capability selection for both commands. Mixing a
        # legacy start with an extended stop fails on Intel 8087:0037.
        await d.start_scanning(scan_interval=60,scan_window=60,
                               scanning_phys=[hci.HCI_LE_1M_PHY])
        try:
            await asyncio.sleep(duration)
        finally:
            await d.stop_scanning()
    finally:
        d.remove_listener('advertisement',seen)
    return found

def diag(store, text):
    # Local troubleshooting log. Stages and reason codes only, never keys or data.
    with contextlib.suppress(Exception):
        with open(store.base/"diagnostics.log","a",encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ")+text+"\n")

class BandTransport:
    def __init__(self, d, store, report, target=None):
        self.d, self.store, self.report, self.target = d,store,report,target
        self.connection = self.channel = self.error = None
        self.queue = asyncio.Queue(2048)
        self.step = "idle"
        self.session = None
        self.received = 0
        self.started = time.monotonic()

    def fail(self,reason=None):
        # The channel can close before the link reports its reason; keep the reason.
        if self.error and not isinstance(reason,int):
            return
        detail = f"step={self.step}, after {time.monotonic()-self.started:.1f}s, {self.received} bytes received"
        if isinstance(reason,int):
            detail = f"{hci.HCI_Constant.error_name(reason)}, "+detail
        if self.session is not None:
            detail += ", session "+self.session.stage
        diag(self.store,"disconnected: "+detail)
        if self.session is not None:
            diag(self.store,"  frames: "+" ".join(self.session.trace))
        self.error = DeviceDisconnected("The band disconnected ("+detail+"). Check battery, proximity and pairing.")
        if not self.queue.full():
            self.queue.put_nowait(b'')

    def receive(self, data):
        if self.queue.full():
            self.error = RuntimeError("Bluetooth queue overflow. Try EMG only.")
        elif data:
            if not self.received:
                self.step = "session"
            self.received += len(data)
            self.queue.put_nowait(bytes(data))

    async def connect(self, device_id, timeout):
        async with asyncio.timeout(timeout):
            address = self.target or (self.store.get("address") or b"").decode()
            if not address:
                raise RuntimeError('No enrolled device. Use first-time setup.')
            self.report("Opening the Bluetooth link…")
            prefs = device.ConnectionParametersPreferences(connection_interval_min=7.5,
                connection_interval_max=15, supervision_timeout=4000)
            c = self.connection = await self.d.connect(hci.Address(address),timeout=18,
                connection_parameters_preferences={hci.Phy.LE_1M:prefs})
            c.on("disconnection", self.fail)
            self.step = "discovery"
            peer = device.Peer(c)
            services = await peer.discover_service("FEB8")
            if not services:
                raise RuntimeError("This device lacks the expected FEB8 band service.")
            chars = await peer.discover_characteristics([PSM_UUID], services[0])
            if len(chars)!=1:
                raise RuntimeError("Band channel characteristic is unavailable.")
            self.report("Securing Bluetooth…")
            self.step = "encryption"
            bond = await self.d.keystore.get(str(c.peer_address))
            if not c.is_encrypted:
                if bond and (bond.ltk or bond.ltk_central):
                    await c.encrypt()
                elif self.target is not None:
                    await c.pair()
                else:
                    raise RuntimeError("The Bluetooth bond is missing. No automatic pairing attempted.")
            if not c.is_encrypted:
                raise RuntimeError("Bluetooth encryption failed.")
            if await chars[0].read_value() != b"\xff\x00":
                raise RuntimeError("Unknown band channel. This firmware is unsupported.")
            self.store.put("address",str(c.peer_address).encode())
            with contextlib.suppress(Exception):
                await asyncio.wait_for(c.set_data_length(251,2120), 2)
            self.report("Opening L2CAP and checking the band session…")
            self.step = "l2cap"
            self.channel = await c.create_l2cap_channel(l2cap.LeCreditBasedChannelSpec(psm=255,mtu=2048,mps=247,max_credits=128))
            self.channel.sink = self.receive
            self.channel.on("close",self.fail)
            self.step = "waiting for band"
            diag(self.store,"L2CAP open")

    async def read(self):
        if self.error:
            raise self.error
        data = await self.queue.get()
        if self.error:
            raise self.error
        return data

    async def write(self,data):
        if self.error:
            raise self.error
        self.channel.write(data)
        await asyncio.wait_for(self.channel.drain(),5)

    async def close(self):
        for item in (self.channel,self.connection):
            if item and not self.error:
                with contextlib.suppress(Exception):
                    if item is self.channel:
                        item.remove_listener('close',self.fail)
                    await asyncio.wait_for(item.disconnect(),2)
        if self.error and self.connection and self.connection.handle in self.d.connections:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self.connection.disconnect(),2)

async def enroll(d,store,address,report,allow_missing_band_key=False):
    if store.load(SLOT) or store.load_pending(SLOT):
        raise RuntimeError("A saved or pending identity exists. Use Connect or recovery first.")
    targets = [address]
    def factory():
        return BandTransport(d,store,report,targets.pop() if targets else None)
    report("Complete sign-in in the Meta window. Do not share login links or codes.")
    return await Band.enroll(SLOT,auth=MetaAuth(login=Login()),identity_store=store,
            lock_directory=store.base, transport_factory=factory, allow_missing_band_key=allow_missing_band_key,
            timeouts=Timeouts(enrollment=300, pairing=45))

KEY_REQUIRED = ("Enrollment paused. The final step has no verified band public key. "
                "Keep the saved state and contact Meta support. Do not reset or enroll again.")


REJECTED = ("The band rejected this computer's key. Another device, most likely the Meta AI app "
            "on your phone or paired glasses, claimed it after enrollment. Turn off Bluetooth on that "
            "phone, then click Enroll band to enroll again.")


def identity_rejected(store):
    get = getattr(store, "get", None)
    return get is not None and get("rejected") is not None


def archive_identity(store):
    # Keep the rejected key on disk instead of deleting it.
    path = store.base/(SLOT+'.key')
    if path.exists():
        path.rename(path.with_suffix('.rejected-'+str(time.time_ns())))
    (store.base/"rejected").unlink(missing_ok=True)


def recording_blocker(store):
    identity = store.load(SLOT)
    if identity:
        if identity_rejected(store):
            return REJECTED
        if identity.band_public_key is None and not getattr(identity,"allow_missing_band_key",False):
            return "Recording blocked. This band does not have a verified public key."
        return None
    pending = store.load_pending(SLOT)
    if pending is None:
        return "No saved pairing. Complete one-time enrollment in Neural Band Lab first."
    if pending.stage in ("finish", "confirmed"):
        if pending.band_point is None and not getattr(pending,"allow_missing_band_key",False):
            return KEY_REQUIRED
        return "A saved identity needs verification. Open Enroll band in Neural Band Lab for recovery."
    return "Enrollment is incomplete. Check the saved stage in Neural Band Lab before continuing."


async def recover(d,store,report):
    pending = store.load_pending(SLOT)
    if not pending or store.load(SLOT) or pending.stage not in ("finish","confirmed"):
        raise RuntimeError("No recoverable enrollment. Check the pending stage in Setup.")
    if pending.band_point is None and not pending.allow_missing_band_key:
        raise RuntimeError(KEY_REQUIRED)
    candidate = Identity(pending.private_key,
            load_point(pending.band_point) if pending.band_point else None, pending.allow_missing_band_key)
    from meta_neural_py import MemoryIdentityStore
    temp = MemoryIdentityStore()
    temp.save(SLOT,candidate)
    async with Band(SLOT,identity_store=temp,lock_directory=store.base,
            transport_factory=lambda:BandTransport(d,store,report)) as band:
        if not band.band_verified and candidate.band_public_key is not None:
            raise RuntimeError(KEY_REQUIRED)
        store.save(SLOT,candidate)
        store.clear_pending(SLOT)

async def live(d,store,report,consume,stop,emg_only=False):
    try:
        await _live(d,store,report,consume,stop,emg_only)
    except IdentityMismatch as exc:
        if getattr(exc,"code",None) != 0x03001043:
            raise
        diag(store,"band rejected the saved key (0x03001043)")
        store.put("rejected",b"1")
        raise RuntimeError(REJECTED) from None

async def _live(d,store,report,consume,stop,emg_only=False):
    async with Band(SLOT,identity_store=store,lock_directory=store.base,
            transport_factory=lambda:BandTransport(d,store,report)) as band:
        unverified = store.load(SLOT).band_public_key is None
        if not band.band_verified and not unverified:
            raise RuntimeError(KEY_REQUIRED)
        verify = "band proof unverified (missing band key allowed)" if unverified else "verified"
        streams = Streams(emg=True,gestures=not emg_only,gyro=not emg_only,orientation=not emg_only)
        async with band.subscribe(streams,queue_size=4096,queue_samples=32768,queue_bytes=8<<20) as events:
            report("Waiting for samples · "+verify)
            last = asyncio.get_running_loop().time()
            first = True
            from meta_neural_py import EMGBatch
            while not stop.is_set():
                if asyncio.get_running_loop().time() - last > (16 if first else 4):
                    raise RuntimeError("No fresh EMG batches. Check the link or try EMG only.")
                try:
                    event = await asyncio.wait_for(anext(events),.5)
                except TimeoutError:
                    continue
                if isinstance(event,EMGBatch):
                    last = asyncio.get_running_loop().time()
                    if first:
                        report("Receiving EMG · "+verify)
                        first = False
                consume(event)
