"""Coordinate the Windows Bluetooth switch without stopping system services."""
import asyncio
import os
import subprocess
from contextlib import asynccontextmanager
from pathlib import Path
from intel_radio import find_intel


class HandoffError(RuntimeError):
    pass


async def expect(process, expected):
    line = await asyncio.wait_for(process.stdout.readline(), 45)
    message = line.decode(errors="replace").strip()
    if message != expected:
        raise HandoffError(message or "Windows could not prepare Bluetooth. Check radio access and setup.")


@asynccontextmanager
async def handoff(report, *, ask=False):
    # Validate local sharing before interrupting any accessories.
    await find_intel()
    report("Releasing Windows Bluetooth audio. Keep the band nearby...")
    shell = Path(os.environ["WINDIR"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    script = Path(__file__).with_name("radio_guard.ps1")
    process = await asyncio.create_subprocess_exec(
        str(shell), "-NoProfile", "-NonInteractive", "-File", str(script),
        *(["-Ask"] if ask else []),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        await expect(process, "CONFIRMED")
        process.stdin.write(b"prepare\n")
        await process.stdin.drain()
        await expect(process, "READY")
        yield
    finally:
        process.stdin.close()
        report("Returning the adapter to Windows...")
        # Never terminate the guard mid-restoration, even on cancellation.
        code = await asyncio.shield(process.wait())
        if code == 2:
            raise HandoffError("Windows could not restore Bluetooth. Check the Bluetooth switch.")
        if code == 3:
            raise HandoffError("Please reopen Samsung Find in Windows.")

