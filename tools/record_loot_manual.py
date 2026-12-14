"""One passive MuMu demonstration, no touch injection, images or other input devices."""
from pathlib import Path
import sys,time,threading,subprocess,json,re
from maa.controller import AdbController
from maa.tasker import Tasker
root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root/"agent"))
from ma9_agent.td_hud_reader import TDHudReader, resolve_progress_template_path
from ma9_agent.training_tape import TrainingTape
from ma9_agent.mp_continuation import exclusive

def main():
    adb,address,node=sys.argv[1:]
    cmd=[adb,"-s",address]
    info=subprocess.check_output(cmd+["shell","getevent","-p",node],text=True)
    assert "0035" in info and "0036" in info and "0039" in info
    sid=str(time.time_ns())
    dest=root/"debug"/"daily_loot"/sid
    dest.mkdir(parents=True)
    Tasker.set_log_dir(str(dest))
    dev=AdbController(adb,address,screencap_methods=64,config={"extras":{"mumu":{"enable":True,"index":0,"path":Path(adb).parent.parent.as_posix()}}})
    dev.set_screenshot_target_short_side(720)
    assert dev.post_connection().wait().succeeded
    def grab():
        f=dev.post_screencap().get(wait=True)
        assert f.shape==(720,1280,3)
        return f
    reader=TDHudReader(resolve_progress_template_path(root),detect_icons=True)
    grab()
    t=TrainingTape(None,keep_images=False,event_id=2,manual=True,map_source="manual",detect_icons=True)
    t.input_config=dict(source="android_touch_event",node=node,orientation=1,viewport=[1600,900],raw_axis_max=[900,1600])
    now=time.perf_counter
    clocks=[]
    for _ in range(4):
        a=now()
        up=float(subprocess.check_output(cmd+["shell","cat","/proc/uptime"]).split()[0])
        b=now()
        clocks.append((b-a,(a+b)/2-up-.005))
    offset=min(clocks)[1]
    start=now()
    proc=subprocess.Popen(cmd+["exec-out","getevent","-t",node],stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
    raw=[]
    def collect():
        with (dest/"touch.jsonl").open("w",encoding="utf8",buffering=1) as log:
            for line in proc.stdout:
                m=re.search(rb"\[\s*(\d+\.\d+)\]\s+([0-9a-f]+)\s+([0-9a-f]+)\s+([0-9a-f]+)",line)
                if not m:continue
                typ,code,v=[int(x,16) for x in m.groups()[1:]]
                if not ((typ==3 and code in (47,53,54,57)) or (typ==0 and code==0)):continue
                e=[round((float(m[1])+offset-start)*1e6),typ,code,v,round((now()-start)*1e6)]
                raw.append(e)
                log.write(json.dumps(e)+"\n")
    thread=threading.Thread(target=collect,daemon=True)
    thread.start()
    last=0
    origin=None
    hits=0
    tick=0
    peak=0
    try:
        with (dest/"frames.jsonl").open("w",encoding="utf8",buffering=1) as out:
            while now()-start<360 and not (dest/"STOP").exists():
                a=now()
                f=grab()
                b=now()
                ts=(a+b)/2
                r=reader.read_frame(f,ts-start)
                alive=r.hud_liveness.alive
                p=r.accepted_progress or 0
                tick+=1
                if tick==2:
                    assert proc.poll() is None and thread.is_alive()
                    print("ARMED",dest,flush=True)
                if origin is None:
                    hits=hits+1 if alive and r.progress_result.raw_progress is not None else 0
                    if hits<2:
                        if not alive:reader.reset()
                        time.sleep(.045)
                        continue
                    origin=ts
                    t.origin_ns=round(ts*1e9)
                    print("HUD",round(ts-start,3),len(raw),flush=True)
                if alive and r.progress_result.raw_progress is not None:last=ts
                peak=max(p,peak)
                ms=round((ts-origin)*1000)
                t.record(tick,ms,r,dict(source="human"),None,None,{},f,round((b-a)*1e6),round((now()-b)*1e6),0,False)
                out.write(json.dumps([tick,ms,p,alive,len(raw)])+"\n")
                if (peak>=95 and ts-last>1.6) or ts-origin>100:break
    finally:
        if proc.poll() is None:proc.terminate()
        thread.join(2)
        if t.rows:
            t.settings.update(touch_raw_us=raw,hud_origin_us=round((origin-start)*1e6))
            row=dict(round=1,tape_id="human-"+sid,status="manual_capture",entered=True,
                selection=dict(card=dict(vehicle_title="KTM X BOW GTX",rating=1738,grade="D")),
                recognized_track=dict(city="大桥海湾",track="喧闹铁路",method="manual"),
                race_summary=dict(accepted_progress=peak,ticks=len(t.rows),status="manual_capture",elapsed_s=t.rows[-1]["ms"]/1000))
            path=t.save(None,root/"debug",sid,"daily_car_loot_manual",row,root/"data/generated/vehicle_catalog.json")
            print(path,peak,len(t.rows),len(raw),flush=True)
            (dest/"capture.json").write_text(json.dumps(dict(tape_id=row["tape_id"],local_training=path,events=len(raw),peak=peak)),"utf8")
if __name__=="__main__":
    with exclusive(root/"debug"):main()
