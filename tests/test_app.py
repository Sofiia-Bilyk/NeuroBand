import asyncio, csv, struct, json, time
import tkinter as tk
import app, recording, reader
from intel_radio import HciPipe, URB
from windows_host import Store
from meta_neural_py.protocol.input import decode
from meta_neural_py.protocol.protobuf import field

def test_recording(tmp_path):
    session=recording.Session(False,'emg',tmp_path)
    payload=field(1,30)+field(2,50)+field(3,struct.pack('<128H',*range(65408,65536)))
    for i in range(128):
        session.add(decode(0x0200020A,payload,1.,recording.CONFIG))
    session.marker(1.,'Flex')
    session.close('finished')
    rows=list(csv.reader((session.path/'emg.csv').open()))
    assert len(rows)==2049 and rows[-1][-1]=='65535' and rows[1][4]=='65408'
    assert (session.path/'emg_payloads.bin').read_bytes()==(struct.pack('<I',len(payload))+payload)*128

async def test_usb():
    input=asyncio.StreamReader()
    events=[]
    class Output:
        def write(self,data):
            _,seq,_,direction,ep,_,n,*rest=URB.unpack(data[:48])
            responses={1:b'\x0e\x04',2:b'\x01\x00\x03\x00abc'}
            payload=responses[ep] if direction else b""
            input.feed_data(URB.pack(3,seq,0,0,0,0,len(payload) if direction else n,0,0,0,b'')+payload)
        def close(self):pass
        async def wait_closed(self):pass
        def on_packet(self,packet):events.append(packet)
    out=Output()
    pipe=HciPipe(input,out,0x10006)
    pipe.set_packet_sink(out)
    pipe.run(pipe.receive())
    pipe.feed(4,await pipe.submit(1,1,260))
    pipe.feed(4,b'\x01\x03\x0c\x00')
    pipe.feed(2,await pipe.submit(2,1,4096))
    assert events==[b'\x04\x0e\x04\x01\x03\x0c\x00',b'\x02\x01\x00\x03\x00abc']
    await pipe.close()

def test_window(tmp_path,monkeypatch):
    monkeypatch.setattr(app,"Store",lambda:Store(tmp_path))
    monkeypatch.setattr(app,"Session",lambda d,m:recording.Session(d,m,tmp_path))
    root=tk.Tk()
    root.withdraw()
    errors=[]
    root.report_callback_exception=lambda *args:errors.append(args)
    try:
        ui=app.App(root)
        ui.plot.winfo_width=lambda:945
        ui.plot.winfo_height=lambda:390
        ui.start('demo')
        deadline=time.monotonic()+7
        while ui.signal_count<2048 and time.monotonic()<deadline:
            root.update()
            time.sleep(.01)
        ui.mark("Rest")
        ui.halt()
        while ui.busy and time.monotonic()<deadline:
            root.update()
            time.sleep(.01)
        assert not errors and not ui.busy and ui.lastdir
        meta=json.loads((ui.lastdir/'session.json').read_text())
        assert meta['synthetic'] and meta['rows']['emg']>=2048 and meta['rows']['markers']==1
        assert all(meta['rows'][k]>0 for k in ('gyro','gestures','orientation'))
    finally:
        root.destroy()
