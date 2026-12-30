"""Windows helpers. Only the login child handles the WebView callback."""
import asyncio, os, sys, subprocess, json, secrets, shutil, tempfile
from pathlib import Path
import win32crypt
from meta_neural_py.identity.store import Identity, encode_record, decode_record, load_point, public_point

ROOT = Path(__file__).resolve().parent
BASE = Path(os.environ['LOCALAPPDATA'])/'NeuralBandLab'
OFFICE = Path(os.environ['ProgramFiles'])/'Microsoft Office/root/Office16/ADDINS/Microsoft Power Query for Excel Integrated/bin'
WIN = Path(os.environ['WINDIR'])
CSC = WIN/'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
GAC = WIN/'Microsoft.NET/assembly/GAC_MSIL'
WEB = ['Microsoft.Web.WebView2.Core.dll','Microsoft.Web.WebView2.WinForms.dll','WebView2Loader.dll']

class Store:
    def __init__(self, base=BASE):
        self.base = base
        base.mkdir(parents=True, exist_ok=True)
    def put(self, name, data):
        target = self.base/name
        temp = self.base/secrets.token_hex(12)
        temp.write_bytes(win32crypt.CryptProtectData(data, "Neural Band Lab", None,None,None,1))
        os.replace(temp, target)
    def get(self, name):
        p = self.base/name
        if p.exists():
            return win32crypt.CryptUnprotectData(p.read_bytes(),None,None,None,1)[1]
    def load(self, uid):
        raw = self.get(uid+'.key')
        if raw:
            rec = decode_record(raw)
            return Identity(rec.private_key,load_point(rec.band_point) if rec.band_point else None,rec.allow_missing_band_key)
    def save(self, uid, identity):
        self.put(uid+'.key',encode_record(identity.private_key,
            public_point(identity.band_public_key) if identity.band_public_key else None,
            'verified' if identity.band_public_key else 'host_verified',allow_missing_band_key=identity.allow_missing_band_key))
    def save_pending(self, uid, p):
        self.put(uid+'.pending',encode_record(p.private_key,p.band_point,p.stage,allow_missing_band_key=p.allow_missing_band_key))
    def load_pending(self, uid):
        raw = self.get(uid+'.pending')
        return decode_record(raw) if raw else None
    def clear_pending(self, uid):
        (self.base/(uid+'.pending')).unlink(missing_ok=True)

def build(name, directory):
    target = directory/(name+'.exe')
    if name == 'Scan':
        refs = [WIN/('System32/WinMetadata/Windows.'+x+'.winmd') for x in ('Devices','Foundation')]
        for x in ('System.Runtime','System.Runtime.InteropServices.WindowsRuntime'):
            refs.append(GAC/x/'v4.0_4.0.0.0__b03f5f7f11d50a3a'/(x+'.dll'))
    else:
        for f in WEB:
            if not (OFFICE/f).exists():
                raise RuntimeError("This laptop's Office WebView2 component is missing. See README.")
            shutil.copyfile(OFFICE/f,directory/f)
        refs = [directory/f for f in WEB[:2]]
    r = subprocess.run([str(CSC),'/nologo','/platform:x64','/out:'+str(target),
                        *('/r:'+str(x) for x in refs),str(ROOT/(name+'.cs'))],
                       capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW,timeout=30)
    if r.returncode:
        raise RuntimeError("Could not compile "+name+": "+r.stdout.decode(errors='replace')[:360])
    return target

def windows_scan():
    with tempfile.TemporaryDirectory() as tmp:
        r = subprocess.run([str(build("Scan",Path(tmp)))],capture_output=True,
                           creationflags=subprocess.CREATE_NO_WINDOW,timeout=16)
        return r.stdout.decode(errors='replace').strip() or "Scan failed. Check Windows Bluetooth."

class Login:
    async def open(self, url):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            exe = await asyncio.to_thread(build, 'Login', Path(tmp))
            proc = await asyncio.create_subprocess_exec(str(exe),stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW)
            try:
                out,_ = await asyncio.wait_for(proc.communicate((url+'\n').encode()),160)
                if proc.returncode or not out.strip():
                    raise RuntimeError("Sign-in closed or failed. Check Microsoft Edge WebView2 and Meta sign-in.")
                return out.decode().strip()
            finally:
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()
