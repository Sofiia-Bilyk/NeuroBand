import asyncio
import reader as r
from bumble import link, controller, gatt
from intel_radio import HciPipe, endpoints
from conftest import Peer
from meta_neural_py import EMGBatch, Streams, Band

async def simulated(tmp_path):
    store = r.Store(tmp_path)
    air = link.LocalLink()
    a = controller.Controller("laptop", link=air, public_address="AA:00:00:00:01:01")
    b = controller.Controller("band", link=air, public_address="AA:00:00:00:01:02")
    client = r.make_device(a,a,store)
    server = r.device.Device.with_hci("Meta Band Test",r.hci.Address("F1:11:22:33:44:55"),b,b)
    server.add_service(gatt.Service("FEB8",[gatt.Characteristic(r.PSM_UUID,
        gatt.Characteristic.Properties.READ,gatt.Characteristic.Permissions.READABLE,b"\xff\x00")]))
    sim = Peer()
    store.save(r.SLOT,sim.identity)
    tasks = []
    def accept(channel):
        channel.sink=lambda data:tasks.append(asyncio.create_task(sim.write(data)))
        async def pump():
            while True:
                channel.write(await sim.read())
        tasks.append(asyncio.create_task(pump()))
    server.create_l2cap_server(r.l2cap.LeCreditBasedChannelSpec(psm=255),accept)
    await server.power_on()
    await client.power_on()
    name=b'Meta Band Test'
    await server.start_advertising(auto_restart=True,advertising_interval_min=60,advertising_interval_max=60,advertising_data=bytes([len(name)+1,9])+name)
    address = str(server.random_address)
    server.pairing_config_factory=client.pairing_config_factory
    assert address in await r.scan(client,1.5)
    print('virtual address',address)
    transport = r.BandTransport(client,store,print,address)
    try:
        async with Band(r.SLOT,identity_store=store,transport_factory=lambda:transport,lock_directory=store.base) as band:
            async with band.subscribe(Streams(emg=True,gyro=True,orientation=True)) as stream:
                for kind in (0x0200020A,0x0200020F,0x02000212,0x0200020D):
                    sim.sensor(kind)
                events = [await anext(stream) for _ in range(4)]
                assert isinstance(events[0],EMGBatch) and events[0].values[-1][-1]==127
                assert events[1].values[0]==-32768 and events[2].values[0]==1
                assert events[3].action=="tap" and band.band_verified
        assert not any(sim.flags.values())
        assert r.Bonds(store).all_keys
        again = r.BandTransport(client,store,print)
        print('simulated bond',store.get('address'))
        await again.connect(r.SLOT,6)
        assert again.connection.is_encrypted
        await again.close()
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks,return_exceptions=True)
        await client.power_off()
        await server.power_off()

def test_simulated(tmp_path):
    asyncio.run(asyncio.wait_for(simulated(tmp_path),20))

def test_descriptor():
    raw = bytes.fromhex("0902200001010080320904000003e0010100070581034000010705820240000007050202400000")
    assert endpoints(raw)==(1,2,2)


