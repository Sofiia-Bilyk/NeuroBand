"""Sensor-only exports. ADC samples never go through plot rescaling."""
import csv, json, secrets, math, random, time, asyncio, struct, contextlib
from datetime import datetime, timezone
from meta_neural_py import EMGBatch, Gyroscope, Orientation, Gesture, Discontinuity, EMGConfiguration
from meta_neural_py.protocol.input import decode
from meta_neural_py.protocol.protobuf import field
from windows_host import BASE

FOLDER = BASE/"Sessions"
CONFIG = EMGConfiguration(2048,8,16,16,0)
TIME = ["host_monotonic_s","sequence","device_timestamp_us"]
COLUMNS = {
    "emg": TIME+["sample_in_batch"]+[f"ch{i+1}" for i in range(8)],
    "gyro": TIME+["x","y","z"],
    "orientation": TIME+["w","x","y","z"],
    "gestures": TIME+["finger_code","action_code","derived_code","synthetic","finger","action","derived_action"],
    "discontinuities":["host_monotonic_s","stream","reason","previous_sequence","sequence","missing_if_known"],
    "markers":["host_monotonic_s","label"]
}
class Session:
    def __init__(self, demo, mode, root=FOLDER):
        self.demo, self.mode = demo,mode
        self.path = root/(("DEMO-" if demo else "BAND-")+datetime.now().strftime("%Y%m%d-%H%M%S-")+secrets.token_hex(2))
        self.count = {k:0 for k in COLUMNS}
        self.files = []
        self.writers = {}
        self.last = 0
        self.opened = False
        self.stack = contextlib.ExitStack()

    def open(self):
        self.path.mkdir(parents=True,exist_ok=False)
        self.opened = True
        self.meta = {"synthetic":self.demo, "requested":self.mode, "status":"in progress",
                     "utc":datetime.now(timezone.utc).isoformat(),"host_monotonic_s":time.monotonic(),
                     "sample_rate_hz":2048, "emg_unit":"unsigned ADC counts", "gyro_unit":"wire counts",
                     "time_note":"Device timestamps label batches. EMG, motion and gesture clocks are separate."}
        self.save_meta()
        for k,headers in COLUMNS.items():
            f = self.stack.enter_context((self.path/(k+".csv")).open("x",newline="",encoding="utf-8"))
            self.files.append(f)
            self.writers[k] = csv.writer(f)
            self.writers[k].writerow(headers)
        self.raw = self.stack.enter_context((self.path/"emg_payloads.bin").open("xb"))
        self.files.append(self.raw)

    def save_meta(self):
        (self.path/"session.json").write_text(json.dumps(dict(self.meta,rows=self.count),indent=2),encoding="utf-8")

    def marker(self,t,label):
        if self.opened and label in ("Rest","Task","Recovery","Flex"):
            self.writers["markers"].writerow([t,label])
            self.count["markers"]+=1

    def add(self,e):
        if not isinstance(e,(EMGBatch,Gyroscope,Orientation,Gesture,Discontinuity)):
            return
        if not self.opened:
            self.open()
        if isinstance(e,Discontinuity):
            k="discontinuities"
            row=[e.received_at,e.stream,e.reason,e.previous_sequence,e.sequence,e.missing]
        else:
            row=[e.received_at,e.sequence,e.timestamp]
            if isinstance(e,EMGBatch):
                k="emg"
                self.writers[k].writerows(row+[i,*v] for i,v in enumerate(e.values))
                self.raw.write(struct.pack("<I",len(e.payload))+e.payload)
                self.count[k]+=len(e.values)
            elif isinstance(e,Gyroscope):
                k="gyro"
                row.extend(e.values)
            elif isinstance(e,Orientation):
                k="orientation"
                row.extend(e.values)
            else:
                k="gestures"
                row.extend([e.finger_code,e.action_code,e.derived_action_code,int(e.synthetic),e.finger,e.action,e.derived_action])
        if k!="emg":
            self.writers[k].writerow(row)
            self.count[k]+=1
        if time.monotonic()-self.last >= 1:
            for f in self.files:
                f.flush()
            self.last=time.monotonic()

    def close(self, status):
        self.stack.close()
        if self.opened:
            self.meta.update(status=status,closed_utc=datetime.now(timezone.utc).isoformat())
            self.save_meta()

async def demo(consume, stop):
    start = time.monotonic()
    rng = random.Random(45)
    seq = 0
    while not stop.is_set():
        t = seq/128
        base = field(1,seq)+field(2,round(t*1e6))
        values = []
        for i in range(16):
            ti=t+i/2048
            for ch in range(8):
                burst=max(0,math.sin(ti*3.1-ch*.29))**5
                x = 32768 + 25*ch + rng.gauss(0,17+300*burst) + 40*math.sin(ti*350)
                values.append(round(x))
        now = time.monotonic()
        consume(decode(0x0200020A,base+field(3,struct.pack("<128H",*values)),now,CONFIG))
        motion = (round(180*math.sin(t)),round(85*math.cos(t)),round(62*math.sin(4*t)))
        consume(decode(0x0200020F,base+field(3,struct.pack("<hhh",*motion)),now))
        consume(decode(0x02000212,base+field(3,struct.pack("<ffff",math.cos(t),0,math.sin(t),0)),now))
        if seq%384==0:
            consume(decode(0x0200020D,field(1,seq//384)+field(2,round(t*1e6))+field(3,2)+field(4,3)+field(5,1),now))
        seq+=1
        await asyncio.sleep(max(0,start+seq/128-time.monotonic()))
