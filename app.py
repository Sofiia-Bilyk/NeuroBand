"""Local desktop UI. Acquisition and disk writes run outside the Tk thread."""
import asyncio, os, queue, threading, time, math, logging
import tkinter as tk
from tkinter import ttk, messagebox
from collections import deque
import reader
from windows_host import BASE, ROOT, Store, windows_scan
from recording import Session, FOLDER, demo, EMGBatch, Gyroscope, Gesture, Orientation
from intel_radio import find_intel

BG="#101921"; PANEL="#182731"; INK="#edf5f7"; SUB="#9ab2bf"; MINT="#73e6bd"; GOLD="#ffcd7a"
PALETTE=["#73e6bd","#64d7cd","#65c8ec","#88b7ff","#bca5ff","#dba6eb","#f6aeae","#ffcd7a"]
logging.disable(logging.CRITICAL)
class App:
    def __init__(self,root):
        self.root=root
        root.title("Neural Band Lab  |  Windows")
        root.configure(bg=BG)
        root.geometry("1080x760")
        root.minsize(910,650)
        self.store=Store()
        self.events=queue.SimpleQueue()
        self.markers=queue.SimpleQueue()
        self.answer=queue.SimpleQueue()
        self.stop=threading.Event()
        self.busy=self.closing=False
        self.traces=deque(maxlen=2048)
        self.buttons=[]
        self.latest=0
        self.lastdir=None
        self.signal_count=0
        self.auto=tk.BooleanVar(value=True)
        self.only=tk.BooleanVar()
        def bar(parent=root,bg=BG,**opts):
            f=tk.Frame(parent,bg=bg)
            f.pack(fill='x',padx=22,**opts)
            return f
        def label(parent,text,size=10,fg=SUB,bold=False,**opts):
            l=tk.Label(parent,text=text,font=("Segoe UI",size,"bold" if bold else "normal"),
                       bg=parent["bg"],fg=fg,anchor="w",**opts)
            l.pack(side="left")
            return l
        def button(parent,name,action,primary=False,keep=False):
            b=tk.Button(parent,text=name,command=action,font=("Segoe UI",10,"bold"),relief="flat",
                bg=MINT if primary else "#273c48",fg=BG if primary else INK,bd=0,padx=12,pady=7,
                activebackground="#98edd5",activeforeground=BG,cursor="hand2",disabledforeground="#70808a")
            b.pack(side="left",padx=(0,7))
            if not keep: self.buttons.append(b)
            return b
        def check(parent,text,var):
            b=tk.Checkbutton(parent,text=text,variable=var,font=("Segoe UI",10),bg=parent["bg"],fg=INK,
                             activebackground=BG,activeforeground=MINT,selectcolor=PANEL)
            b.pack(side="left",padx=(0,12))
            return b
        top=bar(pady=(13,9))
        label(top,"Neural Band Lab",19,INK,True)
        label(top,"    /    WRIST  sEMG     +     MOTION",10,SUB,True)
        self.badge=label(top,"     IDLE",10,MINT,True)
        actions=bar()
        button(actions,"Windows scan",lambda:self.start("scan"))
        button(actions,"Test radio",lambda:self.start("probe"))
        button(actions,"Enroll band",self.enroll)
        button(actions,"Record band",lambda:self.start("live"),True)
        button(actions,"Try demo",lambda:self.start("demo"))
        self.stopbtn=button(actions,"Stop",self.halt,keep=True)
        self.stopbtn.config(state="disabled")
        button(actions,"Setup",self.setup,keep=True)
        button(actions,"Files",self.files,keep=True)
        settings=bar(pady=(6,0))
        self.buttons.append(check(settings,"EMG only",self.only))
        self.missing_key_display = tk.BooleanVar(master=root, value=False)
        self.buttons.append(check(settings, "Allow missing band key", self.missing_key_display))
        check(settings,"Auto-scale display",self.auto)
        self.status=tk.Label(root,text="Start with Windows scan. For live recording, open Setup first.",font=("Segoe UI",10),
            bg=BG,fg=SUB,anchor="w",justify="left",wraplength=855,height=2)
        self.status.pack(fill="x",padx=22)
        stats=bar(bg=PANEL,pady=(5,0))
        self.n=label(stats,"  0 samples",12,INK,True,width=19)
        self.rate=label(stats,"— samples/s",11,MINT,True,width=19)
        self.gaps=label(stats,"0 sequence alerts",10,SUB,width=23)
        label(stats,"1 second   /   raw ADC counts",10,SUB)
        self.plot=tk.Canvas(root,bg=PANEL,bd=0,highlightthickness=0,height=300)
        self.plot.pack(fill="both",expand=True,padx=22)
        motion=bar(pady=(8,2))
        self.gyro=label(motion,"Gyroscope    —",10,INK,width=34)
        self.orientation=label(motion,"Orientation    —",10,INK,width=43)
        self.gesture=label(motion,"Gesture    —",10,MINT)
        row=bar(pady=(9,12))
        label(row,"Mark recording    ",10,SUB,True)
        self.markbtns=[button(row,n,lambda name=n:self.mark(name),keep=True) for n in ("Rest","Task","Recovery","Flex")]
        for b in self.markbtns: b.config(state='disabled')
        self.note=label(row,"   No file open",9)
        self.rows=deque()
        root.protocol("WM_DELETE_WINDOW",self.close)
        self.tick()

    def files(self):
        FOLDER.mkdir(parents=True,exist_ok=True)
        os.startfile(self.lastdir or FOLDER)

    def setup(self):
        os.startfile(ROOT/"START_HERE.txt")

    def mark(self,name):
        if self.busy and self.latest:
            self.markers.put((time.monotonic(),name))
            self.note.config(text="   Marked "+name)

    def enroll(self):
        if self.store.load(reader.SLOT):
            if not reader.identity_rejected(self.store):
                return messagebox.showinfo("Already enrolled","Use Record band to reconnect.")
            if not messagebox.askyesno("Band rejected this computer",
                    "The band no longer accepts this computer's key. Turn off Bluetooth on your phone or glasses first, "
                    "or they may claim the band again.\n\nArchive the old key and enroll again? Put the band in pairing mode."):
                return
            reader.archive_identity(self.store)
        p=self.store.load_pending(reader.SLOT)
        if p:
            if p.stage in ('confirmed','finish') and not p.band_point and not getattr(p,'allow_missing_band_key',False):
                self.status.config(text=reader.KEY_REQUIRED,fg=GOLD)
                return messagebox.showwarning("Verification required",reader.KEY_REQUIRED)
            if p.stage in ('confirmed','finish'):
                if messagebox.askyesno("Pending enrollment","Try verifying the pending identity without claiming the band again?"):
                    self.start("recover")
            elif p.stage=='identity':
                if messagebox.askyesno("Interrupted setup","Archive this incomplete first step and allow a fresh sign-in? No completed identity will be erased."):
                    path=self.store.base/(reader.SLOT+'.pending')
                    path.rename(path.with_suffix('.interrupted-'+str(time.time_ns())))
                    self.status.config(text="Incomplete attempt archived. Click Enroll band to try again.")
            else:
                messagebox.showwarning("Enrollment paused","Saved stage: "+p.stage+". Do not reset or enroll again. See recovery in Setup.")
            return
        self.start("enroll")

    def start(self,mode):
        if self.busy:return
        if mode=='live':
            reason=reader.recording_blocker(self.store)
            if reason:
                self.status.config(text=reason,fg=GOLD)
                return
        if mode in ("enroll","probe","live","recover"):
            if not messagebox.askokcancel("Use the internal Intel radio?",
                "Windows Bluetooth accessories will disconnect and Samsung Find will temporarily close if running. The reader restores both after use. Use the built-in keyboard and trackpad. Continue only after Setup."):
                return
        self.mode=mode
        self.busy=True
        self.stop.clear()
        self.lastdir=None
        self.latest=0
        self.signal_count=0
        self.traces.clear()
        self.rows.clear()
        self.markers=queue.SimpleQueue()
        self.answer=queue.SimpleQueue()
        self.note.config(text="   No file open")
        self.n.config(text="  0 samples")
        self.rate.config(text="— samples/s")
        self.gaps.config(text="0 sequence alerts")
        for l,name in [(self.gyro,"Gyroscope"),(self.orientation,"Orientation"),(self.gesture,"Gesture")]:
            l.config(text=name+"    —")
        self.status.config(text="Starting…",fg=SUB)
        for b in self.buttons:b.config(state='disabled')
        self.stopbtn.config(state="normal")
        self.badge.config(text="     "+dict(demo="SYNTHETIC DEMO",scan="WINDOWS SCAN",live="CONNECTING",
            enroll="FIRST SETUP",recover="RECOVERY",probe="RADIO TEST")[mode],fg=GOLD if mode=="demo" else MINT)
        threading.Thread(target=self.worker,args=(mode,self.only.get(),self.missing_key_display.get()),daemon=True).start()

    def worker(self,mode,only,allow_missing=False):
        events=self.events
        def report(s):events.put(("status",s))
        session=Session(mode=='demo',"emg" if mode in ('live','enroll') and only else 'all')
        def flush_markers():
            while not self.markers.empty(): session.marker(*self.markers.get())
        def consume(e):
            session.add(e)
            flush_markers()
            if isinstance(e,EMGBatch):
                events.put(("sample",(e,session.count["emg"],session.count["discontinuities"])))
            elif isinstance(e,(Gyroscope,Orientation,Gesture)):
                events.put(("motion",e))
        async def run():
            if mode=='scan':
                report("Scanning for Meta Band advertisements for 7 seconds…")
                return await asyncio.to_thread(windows_scan)
            if mode=='demo':
                report("Synthetic data only. Test the plots, markers and exports. Stop to finish.")
                await demo(consume,self.stop)
                return "Demo stopped."
            async with reader.radio(self.store,report) as d:
                if mode=='live':
                    await reader.live(d,self.store,report,consume,self.stop,only)
                    return "Recording stopped."
                if mode=='recover':
                    await reader.recover(d,self.store,report)
                    return "Recovered. Click Record band."
                report("Scanning for 18 seconds. Put your band in pairing mode now (white LED flashing rapidly)…")
                found=await reader.scan(d)
                if not found:return "Intel scan finished. No Meta Band seen. Check pairing mode and distance."
                if mode=='probe':return "Intel scan found "+", ".join(n for n,_ in found.values())+". Radio test only."
                events.put(("choose",found))
                while self.answer.empty():await asyncio.sleep(.1)
                address=self.answer.get()
                if not address:return "Enrollment canceled."
                await reader.enroll(d,self.store,address,report,allow_missing)
                if self.stop.is_set():
                    return "Verified enrollment saved. Click Record band."
                # Start streaming right away, like Kinesis does after its ceremony.
                report("Enrollment saved. Starting the recording…")
                await reader.live(d,self.store,report,consume,self.stop,only)
                return "Recording stopped. Enrollment is saved."
        async def watch():
            task=asyncio.create_task(run())
            while not task.done():
                if self.stop.is_set():
                    if mode in ('live','demo','enroll'):
                        await asyncio.wait({task},timeout=6)
                    if not task.done():task.cancel()
                    break
                await asyncio.wait({task},timeout=.15)
            return await task
        status="interrupted"
        try:
            msg=asyncio.run(watch())
            status="finished"
        except asyncio.CancelledError:
            msg="Stopped. Check Setup if enrollment was interrupted."
        except Exception as exc:
            msg=type(exc).__name__+": "+(str(exc) or "Operation timed out. See Setup.")
            if mode=="enroll" and not allow_missing and "Ownership service omitted band public key" in msg:
                msg=reader.KEY_REQUIRED
            if "https://" in msg or "blob=" in msg:msg="Sign-in failed. No login details were recorded."
        finally:
            try:
                flush_markers()
                session.close(status)
            except Exception as exc:
                msg="File write failure: "+str(exc)
            events.put(("done",(msg,session.path if session.opened else None)))

    def choose(self,found):
        if self.stop.is_set():self.answer.put(None);return
        for addr,(name,rssi) in found.items():
            text=f"Enroll {name} ({addr}, {rssi} dBm) with this computer?\n\nOnly continue for your own unpaired band. Enrollment changes ownership and may disconnect glasses or the Meta app. Sign in only on Meta's page."
            result=messagebox.askyesnocancel("Confirm your band",text)
            if result:self.answer.put(addr);return
            if result is None:break
        self.answer.put(None)

    def halt(self):
        self.stop.set()
        self.stopbtn.config(state="disabled")
        self.status.config(text="Closing the session and flushing files…")

    def close(self):
        if self.busy:
            self.closing=True
            self.halt()
        else:self.root.destroy()

    def tick(self):
        now=time.monotonic()
        for _ in range(3000):
            if self.events.empty():break
            typ,data=self.events.get()
            if typ=="status":self.status.config(text=data)
            elif typ=="choose":self.choose(data)
            elif typ=="sample":
                e,n,gaps=data
                if not self.latest:
                    for b in self.markbtns:b.config(state="normal")
                    self.note.config(text="   Recording locally")
                    if self.mode in ('live','enroll'):self.badge.config(text="     RECORDING")
                self.latest=e.received_at
                self.traces.extend(e.values)
                self.signal_count=n
                self.rows.append((self.latest,n))
                self.n.config(text=f"  {n:,} samples")
                self.gaps.config(text=f"{gaps:,} sequence alerts",fg=GOLD if gaps else SUB)
            elif typ=="motion":
                if isinstance(data,Gyroscope):self.gyro.config(text="Gyro    "+"   ".join(map(str,data.values)))
                if isinstance(data,Orientation):self.orientation.config(text="wxyz    "+"   ".join(f"{x:.2f}" for x in data.values))
                if isinstance(data,Gesture):self.gesture.config(text=f"{data.finger}   /   {data.action}")
            elif typ=="done":
                self.busy=False
                msg,self.lastdir=data
                for b in self.buttons:b.config(state="normal")
                for b in self.markbtns:b.config(state="disabled")
                self.stopbtn.config(state="disabled")
                label="DEMO ENDED" if self.mode=="demo" else "IDLE"
                if self.mode=="probe":
                    label="BAND FOUND" if msg.startswith("Intel scan found") else "NO BAND" if msg.startswith("Intel scan finished") else "CHECK STATUS"
                self.badge.config(text="     "+label)
                self.note.config(text="   "+("Use Files to review" if self.lastdir else "No file open"))
                self.status.config(text=msg+("   "+self.lastdir.name if self.lastdir else ""))
                if self.closing:self.root.destroy();return
        while self.rows and now-self.rows[0][0]>1:self.rows.popleft()
        if self.latest and self.busy:
            self.rate.config(text=f"{len(self.rows)*16:,} samples/s",fg=GOLD if now-self.latest>1 else MINT)
        elif self.latest:self.rate.config(text="Stopped")
        self.draw()
        self.root.after(60,self.tick)

    def draw(self):
        c=self.plot
        c.delete('all')
        w,h=c.winfo_width(),c.winfo_height()
        if w<150:return
        a,b=64,w-79
        step=h/8
        for i in range(11):
            x=a+i*(b-a)/10
            c.create_line(x,0,x,h,fill="#253945")
        rows=list(self.traces)
        for i,color in enumerate(PALETTE):
            y=(i+.5)*step
            c.create_text(32,y,text=f"CH {i+1}",fill=color,font=("Segoe UI",9,"bold"))
            c.create_line(a,y,b,y,fill="#304753")
            if len(rows)<2:continue
            v=[r[i] for r in rows]
            c.create_text(w-41,y,text=str(v[-1]),fill=INK,font=("Consolas",10))
            center=sum(v)/len(v)
            scale=max(50,max(v)-center,center-min(v)) if self.auto.get() else 1200
            points=[]
            for j,value in enumerate(v):
                points.extend((b-(len(v)-1-j)*(b-a)/2048,y-step*.43*max(-1,min(1,(value-center)/scale))))
            c.create_line(*points,fill=color,width=1)
        if not rows:
            c.create_text(w/2,h/2,text="   Waiting for EMG samples   ",fill=INK,font=("Segoe UI",13,"bold"))

if __name__=="__main__":
    root=tk.Tk()
    App(root)
    root.mainloop()
