"""An experimental localhost USB/IP client for one Intel Bluetooth controller.
No sharing, device-driver changes or network configuration happen here.
"""
import asyncio
import struct
import contextlib

INTEL = (0x8087, 0x0037)
OP = struct.Struct(">HHI")
DEV = struct.Struct(">256x32sIIIHHH6B")
URB = struct.Struct(">IIIIIiiiii8s")
NO_SERVICE = "USB/IP is unavailable. See Setup for the Intel radio. A Windows scan alone cannot stream."

async def opened():
    try:
        return await asyncio.wait_for(asyncio.open_connection("127.0.0.1", 3240), 3)
    except OSError:
        raise RuntimeError(NO_SERVICE) from None

async def response(reader, op):
    v, code, status = OP.unpack(await reader.readexactly(8))
    if (v, code, status) == (0x111, 3, 2):
        raise RuntimeError("Intel Bluetooth is busy. Close Bluetooth apps and end calls before retrying.")
    if (v, code, status) != (0x111, op, 0):
        raise RuntimeError(f"Local USB/IP request failed (operation {op}, status {status}). Check sharing.")

async def find_intel():
    reader, writer = await opened()
    try:
        async with asyncio.timeout(5):
            writer.write(OP.pack(0x111, 0x8005, 0))
            await response(reader, 5)
            count = int.from_bytes(await reader.readexactly(4), "big")
            found = []
            for _ in range(min(count, 256)):
                d = DEV.unpack(await reader.readexactly(DEV.size))
                await reader.readexactly(4 * d[-1])
                if d[4:6] == INTEL:
                    found.append(d[0].rstrip(b"\0"))
            if len(found) != 1:
                raise RuntimeError("Expected exactly one shared Intel 8087:0037. Check usbipd list in Setup.")
            return found[0]
    finally:
        writer.close()
        with contextlib.suppress(OSError, asyncio.TimeoutError):
            await asyncio.wait_for(writer.wait_closed(), 1)

def endpoints(data):
    pos = 0
    active = False
    values = {}
    while pos + 2 <= len(data):
        n, kind = data[pos:pos+2]
        if n < 2 or pos+n > len(data):
            raise ValueError("Bad USB descriptor")
        if kind == 4 and n >= 9:
            active = data[pos+2:pos+4] == b'\0\0' and data[pos+5:pos+8] == b'\xe0\x01\x01'
        elif active and kind == 5 and n >= 7:
            ep, attr = data[pos+2:pos+4]
            values[attr & 3, bool(ep & 128)] = ep & 15
        pos += n
    try:
        return values[3, True], values[2, True], values[2, False]
    except KeyError:
        raise RuntimeError("Intel radio does not expose the expected Bluetooth HCI interface. Stop and release it.") from None

class HciPipe:
    """Preserve event and ACL packet boundaries even when USB transfers split them."""
    def __init__(self, reader, writer, devid):
        self.reader, self.writer, self.devid = reader, writer, devid
        self.terminated = asyncio.get_running_loop().create_future()
        self.sink = None
        self.seq = 0
        self.requests = {}
        self.buffers = {2: bytearray(), 4: bytearray()}
        self.tasks = []
        self.failure = None
        self.closing = False
        self.metadata = {"vendor_id":INTEL[0], "product_id":INTEL[1]}

    def set_packet_sink(self, sink):
        self.sink = sink

    async def submit(self, ep, direction, length, setup=b"", out=b"", interval=0):
        self.seq += 1
        seq = self.seq
        pending = asyncio.get_running_loop().create_future()
        self.requests[seq] = (direction, length, pending)
        self.writer.write(URB.pack(1, seq, self.devid, direction, ep, 0, length, 0, -1, interval, setup) + out)
        return await pending

    async def receive(self):
        while True:
            cmd, seq, _, _, _, status, n, _, _, _, _ = URB.unpack(await self.reader.readexactly(48))
            if cmd != 3 or seq not in self.requests:
                raise RuntimeError("Unexpected USB/IP reply")
            direction, limit, result = self.requests[seq]
            if status or not 0 <= n <= limit:
                raise RuntimeError(f"Intel USB transfer failed ({status}). Release Bluetooth and check Windows.")
            data = await self.reader.readexactly(n) if direction else b""
            del self.requests[seq]
            if not result.done():
                result.set_result(data)

    def feed(self, kind, data):
        buf = self.buffers[kind]
        buf.extend(data)
        size = 2 if kind == 4 else 4
        while len(buf) >= size:
            end = size + int.from_bytes(buf[size//2:size], 'little')
            if len(buf) < end:
                break
            pkt = bytes([kind]) + buf[:end]
            del buf[:end]
            if self.sink:
                self.sink.on_packet(pkt)

    async def read_endpoint(self, kind, ep):
        while True:
            data = await self.submit(ep, 1, 260 if kind == 4 else 4096, interval=1 if kind==4 else 0)
            self.feed(kind, data)

    def on_packet(self, packet):
        if packet[0] not in (1, 2):
            raise ValueError("Only HCI commands and ACL are supported")
        self.out.put_nowait(packet)

    async def send(self, bulk):
        while True:
            packet = await self.out.get()
            command = packet[0] == 1
            payload = packet[1:]
            setup = struct.pack("<BBHHH",0x20,0,0,0,len(payload)) if command else b""
            await self.submit(0 if command else bulk, 0, len(payload), setup, payload)

    def run(self, coro):
        task = asyncio.create_task(coro)
        self.tasks.append(task)
        task.add_done_callback(self.finished)

    def finished(self, task):
        if task.cancelled() or self.closing:
            return
        self.failure = task.exception() or RuntimeError("Radio task stopped")
        self.writer.close()
        if not self.terminated.done():
            self.terminated.set_result(None)
        for _, _, future in list(self.requests.values()):
            if not future.done():
                future.set_exception(self.failure)

    async def start(self):
        self.run(self.receive())
        async def descriptor(n):
            return await self.submit(0, 1, n, struct.pack("<BBHHH",0x80,6,0x0200,0,n))
        header = await descriptor(9)
        length = int.from_bytes(header[2:4], "little")
        if not 9 <= length <= 8192:
            raise RuntimeError("Invalid USB configuration")
        config = await descriptor(length)
        events, acl, bulk = endpoints(config)
        await self.submit(0,0,0,struct.pack("<BBHHH",0,9,config[5],0,0))
        self.out = asyncio.Queue(512)
        self.run(self.read_endpoint(4,events))
        self.run(self.read_endpoint(2,acl))
        self.run(self.send(bulk))

    async def close(self):
        self.closing = True
        self.writer.close()
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        if not self.terminated.done():
            self.terminated.set_result(None)
        with contextlib.suppress(Exception):
            await asyncio.wait_for(self.writer.wait_closed(), 1)

@contextlib.asynccontextmanager
async def intel_pipe():
    bus = await find_intel()
    reader, writer = await opened()
    pipe = None
    try:
        async with asyncio.timeout(18):
            writer.write(OP.pack(0x111, 0x8003, 0) + bus.ljust(32, b"\0"))
            await response(reader, 3)
            d = DEV.unpack(await reader.readexactly(DEV.size))
            if d[4:6] != INTEL or d[0].rstrip(b"\0") != bus:
                raise RuntimeError("Unexpected device. Refusing USB access.")
            pipe = HciPipe(reader, writer, d[1]<<16 | d[2])
            await pipe.start()
        yield pipe, pipe
    finally:
        if pipe:
            await pipe.close()
        else:
            writer.close()
            with contextlib.suppress(OSError, asyncio.TimeoutError):
                await asyncio.wait_for(writer.wait_closed(), 1)
