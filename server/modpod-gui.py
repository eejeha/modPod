"""Local Windows dashboard. Python 3.12, standard library only."""
import argparse
import getpass
from http.cookies import SimpleCookie, CookieError
from urllib.parse import parse_qs
from modpod_auth import Auth, COOKIE, config_path, session_cookie
from contextlib import ExitStack
from threading import Thread
import secrets
from modpod_actions import Queue, download_catalog, PREMIUM
from collections import defaultdict
import re
import unicodedata
import csv
import json
import os
import subprocess
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Timer

FIELDS = ["Playlist", "Volgorde", "Titel", "Artiest", "Album", "Status", "Bibliotheek-pad",
          "Kwaliteitsstatus", "Vervangende titel", "Vervangende artiest", "Kwaliteitsreden",
          "Upgrade-reden", "Oorspronkelijk audiopad"]
BATCH = ["Artiest", "Titel", "Spotify-ID", "Duur", "Regels", "Controle"]


def read(path, fields):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        if not set(fields[:8]) <= set(reader.fieldnames or []):
            raise ValueError(f"Kolommen ontbreken in {path.name}")
        data = [{k: r.get(k) or "" for k in fields} for r in reader]
    if fields == FIELDS and (not data or any(r["Status"] not in
            {"Geen betrouwbare match", "OK", "UPGRADE"} for r in data)):
        raise ValueError("Onvolledig kwaliteitsrapport")
    return data, datetime.fromtimestamp(path.stat().st_mtime).strftime("%d-%m-%Y %H:%M:%S")


def tasks():
    if os.name != "nt":
        return {}
    cmd = """
    $ErrorActionPreference='Stop'
    $result=@{}
    foreach ($name in @('modPod-Voortgang','Beets-AutoImport')) {
      $task=Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
      if ($task) {
        $info=$task | Get-ScheduledTaskInfo
        $result[$name]=@{state=[string]$task.State;code=$info.LastTaskResult;time=$info.LastRunTime.ToString('dd-MM HH:mm')}
      }
    }
    ConvertTo-Json -InputObject $result -Compress
    """
    try:
        return json.loads(subprocess.check_output(["powershell.exe", "-NoProfile", "-NonInteractive",
            "-Command", cmd], stderr=subprocess.DEVNULL, timeout=10, creationflags=subprocess.CREATE_NO_WINDOW))
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}


def position(row):
    name = norm(row["Playlist"]).replace("\ufe0f", "")
    compact = "".join(c for c in name if c.isalnum())
    return ("liked" if compact == "likedsongs" else compact or name, row["Volgorde"])


def norm(text):
    return unicodedata.normalize("NFC", text.strip()).casefold()


def annotate(root, data):
    """Match by Spotify ID only when report position and metadata agree."""
    matched = defaultdict(list)
    data["selection_ready"] = False
    index = {position(row): row for row in data["rows"]}
    path = root / "Data/MatchV2/Scheduled/modpod-v2-mb-comparison.csv"
    try:
        if len(index) != len(data["rows"]):
            raise ValueError("Dubbele rapportpositie")
        with path.open(encoding="utf-8-sig", newline="") as stream:
            for ref in csv.DictReader(stream, strict=True):
                row = index.pop(position(ref))
                if any(norm(ref[k]) != norm(row[k]) for k in ("Titel", "Artiest", "Album")):
                    raise ValueError("Afwijkende metadata")
                matched[ref["Override-key"]].append(row)
        if index or not data["rows"]:
            raise ValueError("Onvolledig rapport")
        data["selection_ready"] = True
    except (OSError, KeyError, TypeError, ValueError, AttributeError, csv.Error):
        matched.clear()
        if data["batches"]:
            data["errors"].append("Spotify-ID’s nog niet gekoppeld. Controleer of beide rapporten uit dezelfde scan komen.")
    for uri, refs in matched.items():
        if re.fullmatch(r"spotify:track:[A-Za-z0-9]{22}", uri):
            for row in refs:
                row["Spotify-ID"] = uri.rsplit(":", 1)[1]
    try:
        data["choices"] = download_catalog(root, matched)
    except (OSError, KeyError, TypeError, ValueError, csv.Error):
        data["choices"] = {}
        data["selection_ready"] = False
        data["errors"].append("Downloadselectie tijdelijk niet beschikbaar: controleer Spotify-exports.")
    for batch in data["batches"]:
        for item in batch["rows"]:
            track = item["Spotify-ID"]
            item["inbox"] = "Buiten Beets"
            if not re.fullmatch("[a-zA-Z0-9]{22}", track):
                item["inbox"] = "ID onbekend"
                continue
            if batch["name"] == "MP3 · historie":
                receipt = root / "Data/MP3-Pilot" / track / "aangeboden.txt"
                incoming = root / "Incoming"
                try:
                    if (incoming / f"modPod-{track}.mp3").is_file():
                        item["inbox"] = "In Incoming"
                    elif not incoming.is_dir():
                        item["inbox"] = "Incoming onbekend"
                    elif receipt.is_file():
                        item["inbox"] = "Aangeboden · uit Incoming"
                    else:
                        item["inbox"] = "Geen ontvangstbewijs"
                except OSError:
                    item["inbox"] = "Incoming onbekend"
            refs = matched.get("spotify:track:" + track, [])
            item["total"] = len(refs)
            item["exact"] = sum(r["Status"] == "OK" for r in refs)
            item["temp"] = sum(r["Status"] == "UPGRADE" for r in refs)
            item["paths"] = sorted({r["Bibliotheek-pad"] for r in refs if r["Status"] == "OK"})


def snapshot(root, queue=None):
    data = {"rows": [], "stamp": "", "batches": [], "errors": []}
    try:
        data["rows"], data["stamp"] = read(root / "Sync/modpod-quality-details.csv", FIELDS)
    except (OSError, ValueError, csv.Error) as e:
        data["errors"].append(f"Kwaliteitsrapport niet beschikbaar. {e}")
    data["batches"].append(dict(name=PREMIUM, rows=[], stamp=""))
    try:
        rows, stamp = read(root / "Data/MP3-Pilot/controle.csv", BATCH)
        data["batches"].append(dict(name="MP3 · historie", rows=rows, stamp=stamp))
    except FileNotFoundError:
        pass
    except (OSError, ValueError, csv.Error):
        data["errors"].append("MP3-historie onleesbaar.")
    if queue:
        queue.decorate(data)
    annotate(root, data)
    return data


PAGE = r"""<!doctype html><html lang="nl"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>modPod · Muziekserver 3.2</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#101315;color:#f4f6f7;font:15px/1.45 'Segoe UI',Arial,sans-serif;--mint:#79efc6;--yellow:#ffc576;--dim:#a4aeb5;--line:#303639}
main,header{width:min(1210px,94%);margin:auto}header,.row,nav,.stats,.key{display:flex;align-items:center;gap:14px}header{height:80px;border-bottom:1px solid var(--line)}b.logo{font-size:25px;letter-spacing:-1px}svg{vertical-align:middle}.right{margin-left:auto}
small,.dim{font-size:13px;color:var(--dim)}button,input,select{font:inherit;background:#1c2124;color:inherit;border:1px solid #363d40;border-radius:9px;padding:9px 14px}button{cursor:pointer}button:hover,select:hover{border-color:var(--mint)}input{max-width:100%;width:320px}input:focus,button:focus-visible{outline:2px solid var(--mint)}
.hero{display:grid;grid-template-columns:1.75fr 1fr;gap:18px;margin:26px 0}.card{border:1px solid var(--line);border-radius:18px;background:#191d20;padding:23px 26px}.lead{background:radial-gradient(ellipse at 98% 0%,#22433d,transparent 58%),#191f21}
h1,h2,p{margin:0}h1{font-size:clamp(44px,5vw,68px);letter-spacing:-3px;line-height:1.2;font-weight:600}h2{font-size:18px;font-weight:600}.bar{height:9px;display:flex;background:#42494f;border-radius:5px;overflow:hidden}.bar i{background:var(--mint)}.bar i+i{background:var(--yellow)}.lead .bar{margin:19px 0;height:12px}.stats{justify-content:space-between;gap:8px}.stats strong{font-size:21px;display:block;font-weight:600}.dot{display:inline-block;width:9px;height:9px;border-radius:50%;background:var(--mint);margin-right:7px}.job{padding:14px 0;border-bottom:1px solid var(--line)}.job:last-child{border:0;padding-bottom:0}.mint{color:var(--mint)}.amber,#error{color:var(--yellow)}
nav{gap:4px;overflow:auto;border-bottom:1px solid var(--line);margin-bottom:20px}nav button{white-space:nowrap;background:none;border:0;border-bottom:2px solid transparent;border-radius:0;color:var(--dim);padding:12px 15px}nav .on{color:var(--mint);border-color:currentColor}#tools{margin:16px 0;flex-wrap:wrap;gap:8px}.table{overflow:auto;border:1px solid var(--line);border-radius:14px}table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}th,td{text-align:left;padding:13px 17px;border-bottom:1px solid #2a3033}th{font-size:12px;font-weight:500;letter-spacing:.4px;background:#1f2427;color:#c0c9cd}td{background:#171b1e}tr:last-child td{border-bottom:0}.click{cursor:pointer}.click:hover td{background:#222a2c}td small{display:block;max-width:460px;overflow-wrap:anywhere}td strong{font-weight:550}.pill{font-size:12px;border-radius:6px;padding:4px 8px;background:#272f32;white-space:nowrap}.pct{min-width:170px}.pct .bar{margin-top:5px;height:6px}.link{padding:0;border:0;background:none;text-align:left}.link:hover{color:var(--mint)}#foot{margin:18px 0 42px;justify-content:center}#note{margin-bottom:12px}#error{white-space:pre-line}#error:not(:empty){padding-top:18px}
@media(max-width:520px){header{height:auto;min-height:72px;flex-wrap:wrap;gap:8px;padding:12px 0}header #stamp{order:4;flex-basis:100%;margin-left:0}header #refresh{margin-left:auto} #tools input,#tools select{width:100%;font-size:16px} #selection button,#commands button{min-height:44px} .hero h1{font-size:46px}.stats strong{font-size:19px} #player{bottom:0} #song{max-width:100%}}
@media(max-width:800px){.hero{grid-template-columns:1fr}.card{padding:18px}header .dim,.hide{display:none}.stats small{font-size:11px}td,th{padding:11px}#tools .right{margin:0}.hero{gap:10px;margin:15px 0}.row{flex-wrap:wrap}nav button{padding:12px 10px}}
[hidden]{display:none!important}#commands,#work,#player{flex-wrap:wrap;gap:8px;margin:12px 0;padding:14px;background:#1b2224;border:1px solid var(--line);border-radius:12px}#commands button,#commands select,.acts button,#work button{padding:7px 10px;font-size:13px}.acts{display:flex;flex-wrap:wrap;gap:5px;min-width:122px}.acts small{width:100%}button:disabled{opacity:.45;cursor:default}#import{background:var(--mint);color:#11251f;font-weight:600}#player{position:sticky;bottom:10px;z-index:2;box-shadow:0 6px 25px #0009}audio{height:39px;flex:1;min-width:215px}#song{max-width:48%}progress{accent-color:var(--mint)}#commands small{width:100%}
#selection{margin:12px 0;padding:13px 15px;flex-wrap:wrap;border:1px solid var(--line);border-radius:12px;background:#1b2224;gap:8px}#selection button{padding:7px 10px;font-size:13px}#enqueue{background:var(--mint);color:#11251f;font-weight:600}.selector{width:44px;min-width:44px;text-align:center;padding:8px 10px}.selector input{width:17px;height:17px;accent-color:var(--mint);cursor:pointer;vertical-align:middle}.selector input:disabled{opacity:.35;cursor:default}.selected-row td{background:#23312e}#selcount{font-weight:600}#queuestats{margin-left:auto}#selection .dim{font-size:12px}
</style>
<header><svg width="35" height="35" viewBox="0 0 36 36"><rect width="36" height="36" rx="10" fill="#79efc6"/><path d="M7 16v4m5-9v14m6-19v24m6-19v14m5-9v4" stroke="#101c19" stroke-width="3" stroke-linecap="round"/></svg><b class="logo">modPod</b><span class="dim">Muziekserver 3.2</span><small class="right" id="stamp"></small><button id="refresh">↻ Vernieuwen</button><form method="post" action="/logout" __LOGOUT__><button type="submit">Uitloggen</button></form></header>
<main><div id="error" role="status"></div><div class="hero"><section class="card lead" id="hero"></section>
<section class="card"><div class="row"><h2>Serverstatus</h2><small class="right">Windows</small></div><div id="jobs">Taken ophalen…</div></section></div>
<nav id="tabs"></nav><div id="tools" class="row"></div><div id="commands" class="row" hidden><button id="resume">Start / hervat</button><button id="retry">Opnieuw bij fouten</button><button id="import">Importeer goedgekeurd</button><button id="report">Rapport starten</button><select class="right" id="mode" aria-label="Wachtrij"><option value="0">Alle nummers</option><option value="7">Wacht op download</option><option value="1">Te beluisteren</option><option value="2">Controle nodig</option><option value="3">Mislukt</option><option value="4">Goedgekeurd</option><option value="5">Geïmporteerd</option><option value="6">Afgewezen</option></select><small>Automatische download, controle en Beets-import · AAC minstens 220 kbit/s · maximaal 2 s verschil. Uitzonderingen worden overgeslagen. Pauzeren stopt na het huidige nummer.</small></div>
<div id="selection" class="row" hidden><span id="selcount">0 geselecteerd</span><button id="selectpage">Selecteer pagina</button><button id="selectfilter">Selecteer filter</button><button id="clearsel">Wis selectie</button><button id="enqueue">Zet in wachtrij</button><button id="viewqueue">Naar downloads</button><button id="approveMany">Goedkeuren</button><button id="rejectMany">Afwijzen</button><button id="resetMany">Herstellen</button><span class="dim" id="queuestats"></span></div>
<div class="row" id="work" role="status" hidden><span id="message"></span><progress id="meter" class="right"></progress><button id="pause">Pauzeren</button></div><div id="note" class="dim"></div><div id="table" class="table"></div><div class="row" id="foot"></div><div class="row" hidden id="player"><strong id="song"></strong><audio controls id="audio"></audio><button id="close">Sluiten</button></div></main>
<script>
const $=id=>document.getElementById(id), esc=s=>String(s??'').replace(/[&<>"']/g,c=>'&#'+c.charCodeAt(0)+';'), num=n=>n.toLocaleString('nl-NL'), pct=(a,n)=>n?(100*a/n).toFixed(1).replace('.',',')+'%':'—'
const count=(r,f)=>r.filter(f).length, ok=r=>r.Status==='OK', temp=r=>r.Status==='UPGRADE', missing=r=>r.Status==='Geen betrouwbare match', low=r=>r.Kwaliteitsstatus==='UPGRADE_QUALITY', loss=r=>r.Kwaliteitsstatus==='LOSSLESS_FORMAT', changed=r=>!!r['Oorspronkelijk audiopad']
const labels=['Playlists','Nummers','Ontbrekend','Upgrades','Downloads','Audioformaten']
let data={rows:[],batches:[]}, groups, tab=0, list='', query='', page=0, batch='', filter=0, sort=0
let mode=0,job={},activeRows=[],pending=false
const premium='Wachtrij',waiting=r=>r.Controle==='Wacht op download'
const choice=id=>data.choices?.[id]
const queueRows=()=>data.batches.find(b=>b.name===premium)?.rows||[]
let selectSource=new Set(),selectQueue=new Set(),visibleRows=[],filteredRows=[]
const inQueue=id=>queuedIds.has(id)
let queuedIds=new Set()
const sourceTab=()=>tab===1||tab===2||tab===3
const queueTab=()=>tab===4&&batch===premium
const pickId=r=>r['Spotify-ID']
const selectable=r=>!!pickId(r)&&(queueTab()?!r.verified:sourceTab()&&!!choice(pickId(r))&&!inQueue(pickId(r)))
const selectedSet=()=>queueTab()?selectQueue:selectSource
const pickedRows=()=>activeRows.filter(r=>selectQueue.has(pickId(r)))
const scope=()=>selectQueue.size?pickedRows():activeRows
const toApprove=r=>ready(r)&&!r.decision
const toReject=r=>!r.verified&&r.decision!=='rejected'
const toReset=r=>!r.verified&&!!r.decision
function ids(rows,predicate){return [...new Set(rows.filter(predicate).map(pickId))]}
function selectedDisplay(){
 const show=sourceTab()||queueTab()
 $('selection').hidden=!show
 if(!show)return
 const selected=selectedSet(),source=sourceTab()
 $('selcount').textContent=num(selected.size)+' unieke nummers geselecteerd'
 $('selectpage').disabled=!visibleRows.some(selectable)
 $('selectfilter').disabled=!filteredRows.some(selectable)
 $('clearsel').disabled=!selected.size
 for(let id of ['enqueue','viewqueue'])$(id).hidden=!source
 for(let id of ['approveMany','rejectMany','resetMany'])$(id).hidden=source
 if(source){
    $('enqueue').textContent='Download & importeer '+num(selected.size)
    $('enqueue').disabled=!selected.size||job.busy||!data.selection_ready
    const choices=[...selected].map(choice).filter(Boolean)
    const impact=choices.reduce((a,r)=>a+r.missing,0),temp=choices.reduce((a,r)=>a+r.temporary,0)
    $('queuestats').textContent=num(impact)+' ontbrekende · '+num(temp)+' tijdelijke playlistregels'
 }else{
    for(let [id,label,fn] of [['approveMany','Goedkeuren',toApprove],['rejectMany','Afwijzen',toReject],['resetMany','Herstellen',toReset]]){
     const n=pickedRows().filter(fn).length
     $(id).textContent=label+' ('+n+')';$(id).disabled=!n||job.busy
    }
    $('queuestats').textContent=selectQueue.size?'Acties gelden voor selectie, ook buiten filter.':'Selecteer nummers om acties te beperken.'
 }
}
function selectRows(rows){
 const set=selectedSet()
 for(let id of ids(rows,selectable))set.add(id)
 render()
}
$('selectpage').onclick=()=>selectRows(visibleRows)
$('selectfilter').onclick=()=>selectRows(filteredRows)
$('clearsel').onclick=()=>{selectedSet().clear();render()}
$('enqueue').onclick=()=>send('enqueue_auto',[...selectSource])
$('viewqueue').onclick=()=>{batch=premium;go(4)}
for(let [id,action,fn] of [['approveMany','approve',toApprove],['rejectMany','reject',toReject],['resetMany','reset',toReset]])$(id).onclick=()=>send(action,ids(pickedRows(),fn))
function checkbox(r){
 const id=pickId(r),yes=selectable(r)
 if(!yes)return sourceTab()&&inQueue(id)?'<small title="Staat al in Downloads">✓</small>':'<small>—</small>'
 return '<input type="checkbox" aria-label="Selecteer '+esc(r.Titel)+'" data-pick="'+esc(id)+'" '+(selectedSet().has(id)?'checked':'')+'>'
}
const ready=r=>!!choice(pickId(r))&&r.audio&&r.Controle.startsWith('Beluisteren')&&r.total&&!r.exact&&!r.verified
const eligible=r=>r.decision==='approved'&&ready(r)
const failed=r=>!!choice(pickId(r))&&!waiting(r)&&!r.audio&&!r.decision&&!r.verified
const canStart=r=>!!choice(pickId(r))&&waiting(r)&&!r.decision&&!r.verified
const review=r=>r.Controle.startsWith('Duur wijkt af')||r.issue
const canAuto=r=>!!choice(pickId(r))&&!r.verified&&r.decision!=='rejected'&&!r.issue&&(waiting(r)||r.Controle.startsWith('Beluisteren')||r.decision==='approved')
const canRetry=r=>!!choice(pickId(r))&&!r.verified&&r.decision!=='rejected'&&(!!r.issue||failed(r))
function actions(r,i){
 const btn=(a,t)=>'<button data-cmd="'+a+'" data-idx="'+i+'">'+t+'</button>'
 let html=r.audio?btn('play','▶ Luister'):''
 if(batch===premium){
  if(r.verified)html+='<small class="mint">Import bevestigd</small>'
  else if(r.decision)html+='<small>'+(r.decision==='approved'?'Goedgekeurd':'Afgewezen')+'</small>'+btn('reset','Herstellen')
  else {
   if(toApprove(r))html+=btn('approve','Goedkeuren')
   if(canAuto(r))html+=btn('auto','Verwerk')
   if(canRetry(r))html+=btn('auto_retry','Opnieuw')
   html+=btn('reject','Afwijzen')
  }
 }
 return '<div class="acts">'+html+'</div>'+(r.issue?'<small class="amber">'+esc(r.issue)+'</small>':'')
}
function toolbar(all){
 const visible=tab===4&&batch===premium
 $('commands').hidden=!visible
 if(!visible)return
 const selected=scope(),n=selected.filter(eligible).length
 $('import').textContent='Importeer goedgekeurd ('+n+')'
 $('import').disabled=!n||job.busy
 $('retry').disabled=!selected.some(canRetry)||job.busy
 $('resume').disabled=!selected.some(canAuto)||job.busy
 $('resume').textContent='Verwerk automatisch ('+selected.filter(canAuto).length+')'
 $('retry').textContent='Opnieuw ('+selected.filter(canRetry).length+')'
 $('mode').value=mode
}
function progress(j){
 job=j
 $('work').hidden=!j.text
 $('message').textContent=(j.busy&&j.total?j.done+'/'+j.total+' · ':'')+j.text+(j.busy&&j.speed?' · '+j.speed+' per min · nog ± '+Math.ceil(j.eta/60)+' min':'')
 $('meter').hidden=!j.total
 $('meter').max=j.total||1;$('meter').value=j.done
 $('pause').hidden=!j.busy
 $('report').disabled=j.busy
 toolbar(activeRows);selectedDisplay()
}
async function send(action,ids=[]){
 if(pending)return
 if(action==='import'&&!confirm('Importeer '+ids.length+' goedgekeurde nummers in Beets? Na verificatie start de rapporttaak.'))return
 pending=true
 try{
 const res=await fetch('/action',{method:'POST',headers:{'Content-Type':'application/json','X-ModPod':'__TOKEN__'},body:JSON.stringify({action,ids})})
 if(!res.ok)throw Error(res.status===403?'Herlaad het dashboard.':await res.text())
 if(action==='enqueue'||action==='enqueue_auto')ids.forEach(id=>selectSource.delete(id))
 if(['approve','reject','reset','import'].includes(action))ids.forEach(id=>selectQueue.delete(id))
 await refresh()
 }catch(e){$('error').textContent=e.message}
 finally{pending=false}
}
$('mode').onchange=e=>{mode=+e.target.value;page=0;render()}
for(let id of ['report','pause'])$(id).onclick=()=>send(id)
$('resume').onclick=()=>send('auto',ids(scope(),canAuto))
$('retry').onclick=()=>send('auto_retry',ids(scope(),canRetry))
$('import').onclick=()=>send('import',ids(scope(),eligible))
$('table').onchange=e=>{
 const input=e.target.closest('input[data-pick]')
 if(!input)return
 const selected=selectedSet(),id=input.dataset.pick
 if(input.checked)selected.add(id);else selected.delete(id)
 for(const box of $('table').querySelectorAll('input[data-pick]')){
   if(box.dataset.pick===id){box.checked=input.checked;box.closest('tr').classList.toggle('selected-row',box.checked)}
 }
 selectedDisplay();toolbar(activeRows)
}
$('table').onclick=e=>{
 const b=e.target.closest('button[data-cmd]')
 if(!b)return
 const r=activeRows[+b.dataset.idx],t=r['Spotify-ID']
 if(b.dataset.cmd!=='play')return send(b.dataset.cmd,[t])
 $('player').hidden=false
 $('song').textContent=r.Artiest+' · '+r.Titel
 $('audio').src='/audio/'+r.audio+'/'+t
 $('audio').play().catch(()=>$('song').textContent='Afspelen mislukt. Controleer het bestand en de browsercodec.')
}
$('close').onclick=()=>{$('audio').pause();$('player').hidden=true}
setInterval(async()=>{
 if(document.hidden||!job.busy)return
 try{
 const next=await (await fetch('/job')).json()
 const update=!next.busy||next.done!==job.done
 progress(next)
 if(update)await refresh()
 }catch{ $('error').textContent='Verbinding onderbroken. Vernieuw de pagina.' }
},2000)
function bar(a,b,n){return '<div class="bar"><i style="width:'+100*a/n+'%"></i><i style="width:'+100*b/n+'%"></i></div>'}
function stats(r){let a=count(r,ok),b=count(r,temp);return [a,b,r.length-a-b]}
function summary(){
 let r=data.rows,n=r.length,[a,b,c]=stats(r)
 $('stamp').textContent=data.stamp?'Rapport · '+data.stamp:'Geen rapport'
 $('hero').innerHTML='<div class="row"><h2>Speelbaar</h2><small class="right">'+groups.size+' playlists</small></div><div class="row"><h1>'+pct(a+b,n)+'</h1><span class="dim">'+num(a+b)+' van '+num(n)+' playlistregels</span></div>'+bar(a,b,n||1)+'<div class="stats">'+[a,b,c].map((x,i)=>'<div><small><i class="dot" style="background:'+['#79efc6','#ffc576','#78838c'][i]+'"></i>'+['Betrouwbaar','Tijdelijk','Ontbrekend'][i]+'</small><strong>'+num(x)+'</strong></div>').join('')+'</div>'
}
function options(names,sel){return names.map((x,i)=>'<option value="'+i+'" '+(i===sel?'selected':'')+'>'+esc(x)+'</option>').join('')}
function go(t,l=''){tab=t;list=l;page=filter=0;query='';controls()}
function controls(){
 $('tabs').innerHTML=labels.map((x,i)=>'<button class="'+(tab===i?'on':'')+'">'+x+'</button>').join('')
 Array.from($('tabs').children).forEach((el,i)=>el.onclick=()=>go(i))
 let names=['Alle playlists',...groups.keys()], bs=data.batches.map(x=>x.name)
 if(!bs.includes(batch))batch=bs[0]
 if(!groups.has(list))list=''
 $('tools').innerHTML='<input id="q" aria-label="Zoeken" placeholder="'+(tab===5?'Zoek een formaat…':tab?'Zoek op nummer of artiest…':'Zoek een playlist…')+'">'+(tab===0?'<select id="sort">'+options(['Rapportvolgorde','Meeste ontbrekend','Laagste dekking'],sort)+'</select>':tab===5?'':tab===4?'<select id="batch">'+options(bs,bs.indexOf(batch))+'</select>':'<select id="list">'+options(names,Math.max(0,names.indexOf(list)))+'</select>')+(tab===3?'<select id="filter">'+options(['Alle upgrades','Tijdelijke opname','Kwaliteit verbeteren','FLAC-vervanging'],filter)+'</select>':'')+'<small class="right" id="total"></small>'
 $('q').value=query;$('q').oninput=e=>{query=e.target.value;page=0;render()}
 for(let [id,fn] of Object.entries({list:i=>list=i?names[i]:'',batch:i=>batch=bs[i],filter:i=>filter=i,sort:i=>sort=i}))if($(id))$(id).onchange=e=>{fn(+e.target.value);page=0;render()}
 render()
}
function render(){
 activeRows=[];toolbar([])
 let head,draw,rows,search=s=>s.toLowerCase().includes(query.trim().toLowerCase()),note=''
 if(tab===0){
 rows=[...groups].filter(([p])=>search(p)).map(([p,r])=>[p,r.length,...stats(r)])
 if(sort)rows.sort((a,b)=>sort===1?b[4]-a[4]:b[4]/b[1]-a[4]/a[1])
 head=['Playlist','Speelbaar','Betrouwbaar','Tijdelijk','Ontbrekend','Dekking']
 draw=([p,n,a,b,c])=>['<button class="link"><strong>'+esc(p)+'</strong></button>',num(a+b)+' / '+num(n),num(a),num(b),num(c),'<div class="pct">'+pct(a+b,n)+bar(a,b,n)+'</div>']
 note='Kies een playlist om de nummers en uitvoeringen te bekijken.'
 }else if(tab===4){
 let item=data.batches.find(x=>x.name===batch),all=item?.rows||[]
 activeRows=all;toolbar(all)
 const pick=[()=>true,r=>ready(r)&&!r.decision,review,failed,eligible,r=>r.verified,r=>r.decision==='rejected',waiting]
 rows=all.filter(r=>search(r.Titel+' '+r.Artiest)&&(batch!==premium||pick[mode](r)))
 head=['Nummer','Controle','Overdracht','Playlistrapport','Acties']
 draw=r=>['<strong>'+esc(r.Titel)+'</strong><small>'+esc(r.Artiest)+' · '+esc(r.Duur)+' s</small>','<small class="'+(r.Controle.startsWith('Beluisteren')?'mint':'amber')+'">'+esc(r.Controle)+'</small>',r.verified?'<small class="mint">'+esc(r.verified)+'</small>':esc(r.inbox),r.total?('<strong>'+r.exact+' / '+r.total+' betrouwbaar</strong><small>'+r.temp+' tijdelijk · '+(r.total-r.exact-r.temp)+' ontbrekend</small>'+r.paths.map(x=>'<small>'+esc(x)+'</small>').join('')):'Geen ID-koppeling',actions(r,all.indexOf(r))]
 note=batch!==premium?all.length+' eerdere MP3-downloads · '+count(all,r=>r.exact>0)+' nummers betrouwbaar gekoppeld.':item?(all.length+' unieke nummers · '+count(all,canStart)+' wachtend · '+count(all,review)+' uitzonderingen · '+count(all,eligible)+' goedgekeurd · '+count(all,r=>!!r.verified)+' import bevestigd. Laatst gewijzigd '+(item.stamp||'—')):'Nog geen downloads.'
 }else if(tab===5){
 const formats=new Map(),files=new Set()
 for(const r of data.rows){
 const path=r['Bibliotheek-pad'].replaceAll(String.fromCharCode(92),'/').normalize('NFC').toLowerCase()
 if(!path)continue
 const ext=path.split('.').pop().toUpperCase()
 if(!formats.has(ext))formats.set(ext,{name:ext,unique:new Set(),n:0,loss:0,temp:0,low:0})
 const f=formats.get(ext);files.add(path);f.unique.add(path);f.n++;if(loss(r))f.loss++;if(low(r))f.low++;if(temp(r))f.temp++
 }
 rows=[...formats.values()].filter(f=>search(f.name)).sort((a,b)=>b.unique.size-a.unique.size)
 head=['Formaat','Unieke bestanden','Playlistregels','Lossless','Kwaliteit upgraden','Tijdelijk']
 draw=f=>['<strong>'+esc(f.name)+'</strong>',num(f.unique.size)+bar(f.unique.size,0,files.size),num(f.n),num(f.loss),num(f.low),num(f.temp)]
 note=num(files.size)+' unieke audiopaden in de selectie. Formaat volgens extensie. De laatste drie kolommen tellen playlistregels.'
 }else{
 let all=list?groups.get(list):data.rows
 rows=all.filter(r=>(tab!==2||missing(r))&&(tab!==3||[x=>temp(x)||low(x)||changed(x),temp,low,changed][filter](r))&&search([r.Titel,r.Artiest,r.Album,r['Vervangende titel'],r['Bibliotheek-pad']].join(' ')))
 head=['Nummer','Playlist','Status','Bestand of uitvoering']
 draw=r=>['<strong>'+esc(r.Titel)+'</strong><small>'+esc(r.Artiest)+' · '+esc(r.Album)+'</small>',esc(r.Playlist)+'<small>#'+esc(r.Volgorde)+'</small>','<span class="pill '+(loss(r)?'mint':missing(r)?'':'amber')+'">'+(missing(r)?'Ontbreekt':temp(r)?'Tijdelijk':changed(r)?'FLAC-vervanging':loss(r)?'Lossless':low(r)?'Kwaliteit upgraden':'Onbekend')+'</span>',(temp(r)?esc(r['Vervangende artiest']+' · '+r['Vervangende titel']):'')+'<small>'+esc(r['Bibliotheek-pad']||'—')+'</small><small>'+esc(r['Upgrade-reden']||r.Kwaliteitsreden)+'</small>']
 note=(tab===2||tab===3?'Downloadselectie op Spotify-ID. Reeds betrouwbare nummers en nummers zonder eenduidige ID of speelduur blijven buiten de downloadwachtrij. · ':'')+num(count(all,loss))+' lossless · '+num(count(all,low))+' kwaliteit te verbeteren · '+num(count(all,changed))+' FLAC-vervangingen in het rapport'
 }
 $('note').textContent=note;$('total').textContent=num(rows.length)+(tab?' regels':' playlists')
 let pages=Math.ceil(rows.length/50);page=Math.max(0,Math.min(page,pages-1))
 let slice=rows.slice(page*50,page*50+50)
 visibleRows=slice;filteredRows=rows
 const showPick=sourceTab()||queueTab()
 $('table').innerHTML=rows.length?'<table><thead><tr>'+(showPick?'<th class="selector" title="Selectie">✓</th>':'')+head.map(h=>'<th>'+h+'</th>').join('')+'</tr></thead><tbody>'+slice.map(r=>'<tr class="'+(showPick&&selectedSet().has(pickId(r))?'selected-row':tab?'':'click')+'">'+(showPick?'<td class="selector">'+checkbox(r)+'</td>':'')+draw(r).map(x=>'<td>'+x+'</td>').join('')+'</tr>').join('')+'</tbody></table>':'<p class="card">Geen resultaten</p>'
 selectedDisplay();toolbar(activeRows)
 if(!tab)$('table').querySelectorAll('tbody tr').forEach((el,i)=>el.onclick=()=>go(1,slice[i][0]))
 $('foot').innerHTML=pages>1?'<button id="prev">Vorige</button> '+(page+1)+' / '+pages+' <button id="next">Volgende</button>':''
 if(pages>1){$('prev').disabled=!page;$('next').disabled=page===pages-1;for(let [id,n] of [['prev',-1],['next',1]])$(id).onclick=()=>{page+=n;render();$('tabs').scrollIntoView()}}
}
let again=false
async function refresh(){
 if($('refresh').disabled){again=true;return}
 $('refresh').disabled=true
 try{
 const response=await fetch('/data');if(response.status===401){location.replace('/');return}if(!response.ok)throw Error('Rapport niet beschikbaar');data=await response.json();groups=new Map()
 queuedIds=new Set(queueRows().map(pickId))
 if(data.selection_ready)selectSource=new Set([...selectSource].filter(id=>choice(id)&&!inQueue(id)))
 const canSelect=new Set(queueRows().filter(r=>!r.verified).map(pickId))
 selectQueue=new Set([...selectQueue].filter(id=>canSelect.has(id)))
 for(let r of data.rows){if(!groups.has(r.Playlist))groups.set(r.Playlist,[]);groups.get(r.Playlist).push(r)}
 $('error').textContent=data.errors.join('\n');summary();progress(data.job)
 if(document.activeElement===$('q')){if(!groups.has(list))list='';render()}else controls()
 if(job.busy)return
 let jobs=await (await fetch('/tasks')).json()
 $('jobs').innerHTML=['modPod-Voortgang','Beets-AutoImport'].map((name,i)=>{
 let j=jobs[name],running=j?.state==='Running'
 return '<div class="job"><div class="row">'+['Playlistrapport','Beets-import'][i]+'<span class="right '+(!j?'dim':running||j.code===0?'mint':'amber')+'">'+(!j?'Onbekend':running?'Actief':j.state==='Disabled'?'Uitgeschakeld':j.code===0?'Taak geslaagd':'Code '+esc(j.code))+'</span></div><small>'+name+(j?' · '+esc(j.time):'')+'</small></div>'}).join('')
 }catch(e){$('error').textContent='Geen verbinding met de lokale dashboardserver. Start modPod opnieuw.'}finally{$('refresh').disabled=false;if(again){again=false;refresh()}}
}
$('refresh').onclick=refresh;refresh();setInterval(()=>{if(!document.hidden)refresh()},30000)
</script></html>"""


LOGIN = """<!doctype html><html lang="nl"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>modPod · Inloggen</title>
<style> *{box-sizing:border-box}body{margin:0;background:#101315;color:#f4f6f7;font:16px/1.5 'Segoe UI',Arial,sans-serif;min-height:100vh;display:grid;place-items:center;padding:24px}main{width:min(100%,400px);background:#191f21;padding:28px;border:1px solid #303639;border-radius:20px}h1{font-size:30px;margin:0 0 24px}h1 span{color:#79efc6}label{display:block;color:#c0c9cd;margin:12px 0 5px}input,button{width:100%;font:inherit;padding:12px;border-radius:9px;border:1px solid #363d40;background:#101315;color:inherit}button{background:#79efc6;color:#10251c;font-weight:600;margin-top:22px;border:0;cursor:pointer}p{color:#ffc576}small{color:#a4aeb5;display:block;margin-top:16px}</style>
<main><h1><span>▮▮▮</span> modPod</h1>__ERROR__
<form method="post" action="/login"><label for="username">Gebruikersnaam</label><input id="username" name="username" value="ej" autocomplete="username" autocapitalize="none" spellcheck="false" required>
<label for="password">Wachtwoord</label><input id="password" name="password" type="password" autocomplete="current-password" maxlength="256" required>
<button type="submit">Inloggen</button></form><small>Je blijft 30 dagen ingelogd op dit apparaat.</small></main></html>"""


class Handler(BaseHTTPRequestHandler):
    def trusted(self):
        if not getattr(self.server, "proxy", False):
            self.origin = f"http://127.0.0.1:{self.server.server_port}"
            return self.headers.get_all("Host") == [self.origin[7:]]
        self.origin = "https://modpod.anna340.nl"
        return (self.client_address[0] == getattr(self.server, "proxy_ip", "192.168.1.10")
                and self.headers.get_all("Host") in (["modpod.anna340.nl"], ["modpod.anna340.nl:443"])
                and self.headers.get_all("X-Forwarded-Proto") == ["https"])

    def logged_in(self):
        if not getattr(self.server, "proxy", False):
            return True
        try:
            cookie = SimpleCookie()
            cookie.load(self.headers.get("Cookie", ""))
            return COOKIE in cookie and self.server.auth.valid(cookie[COOKIE].value)
        except (CookieError, ValueError):
            return False

    def login_page(self, error="", status=200):
        # Only fixed application messages reach this template.
        body = LOGIN.replace("__ERROR__", f'<p role="alert">{error}</p>' if error else "").encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
        if status == 429:
            self.send_header("Retry-After", "60")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def allowed(self):
        if not self.trusted():
            self.send_error(403)
            return False
        if self.logged_in():
            return True
        if self.command == "GET" and self.path == "/":
            self.login_page()
        else:
            self.send_error(401, "Log opnieuw in")
        return False

    def session_redirect(self, cookie):
        self.send_response(303)
        self.send_header("Location", "/")
        self.send_header("Set-Cookie", cookie)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def login(self):
        if (not self.trusted() or not getattr(self.server, "proxy", False)
                or self.headers.get_all("Origin") != [self.origin]):
            return self.send_error(403)
        if self.path == "/logout":
            return self.session_redirect(session_cookie(logout=True))
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 8192 or self.headers.get_content_type() != "application/x-www-form-urlencoded":
                raise ValueError
            fields = parse_qs(self.rfile.read(length).decode("utf-8"), strict_parsing=True, max_num_fields=4)
            username, = fields["username"]
            password, = fields["password"]
        except (ValueError, KeyError, UnicodeError):
            return self.login_page("Vul je gebruikersnaam en wachtwoord in.", 400)
        valid = self.server.auth.check_password(username, password)
        if valid is None:
            return self.login_page("Te veel pogingen. Wacht een minuut.", 429)
        if not valid:
            return self.login_page("Gebruikersnaam of wachtwoord onjuist.", 401)
        self.session_redirect(session_cookie(self.server.auth.issue()))

    def do_POST(self):
        if self.path in ("/login", "/logout"):
            return self.login()
        if not self.allowed():
            return
        if (self.path != "/action"
                or self.headers.get_all("Origin") != [self.origin]
                or self.headers.get("X-ModPod") != self.server.token
                or self.headers.get_content_type() != "application/json"):
            return self.send_error(403)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 180000:
                raise ValueError("Ongeldige aanvraag")
            req = json.loads(self.rfile.read(length))
            self.server.queue.action(req["action"], req["ids"])
            self.send_response(204)
            self.end_headers()
        except (ValueError, KeyError, TypeError, OSError) as exc:
            self.send_response(400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(str(exc).encode())

    def audio(self, kind, track):
        if self.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin":
            return self.send_error(403)
        try:
            file = self.server.queue.file(track, kind)
            size = file.stat().st_size
            stream = file.open("rb")
        except (OSError, ValueError):
            return self.send_error(404)
        with stream:
            start, end = 0, size - 1
            header = self.headers.get("Range")
            if header:
                match = re.fullmatch(r"bytes=([0-9]{1,16})-([0-9]{0,16})", header)
                if not match:
                    return self.send_error(416)
                start = int(match[1])
                end = min(int(match[2] or end), end)
                if start > end:
                    return self.send_error(416)
            self.send_response(206 if header else 200)
            if header:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Content-Type", "audio/mp4" if kind == "aac" else "audio/mpeg")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end-start+1))
            self.end_headers()
            stream.seek(start)
            remaining = end-start+1
            try:
                while remaining:
                    chunk = stream.read(min(remaining, 65536))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
            except (ConnectionResetError, BrokenPipeError):
                pass

    def do_GET(self):
        if not self.allowed():
            return
        audio = re.fullmatch("/audio/(aac|mp3)/([A-Za-z0-9]{22})", self.path)
        if audio:
            return self.audio(*audio.groups())
        if self.path == "/job":
            content, mime = json.dumps(self.server.queue.job.copy()), "application/json"
        elif self.path == "/":
            content, mime = PAGE.replace("__TOKEN__", self.server.token).replace("__LOGOUT__", "" if getattr(self.server, "proxy", False) else "hidden"), "text/html"
        elif self.path in {"/data", "/tasks"}:
            content = json.dumps(tasks() if self.path == "/tasks" else snapshot(self.server.root, self.server.queue))
            mime = "application/json"
        else:
            return self.send_error(404)
        body = content.encode()
        self.send_response(200)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path(r"D:\Music"))
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--npm", action="store_true", help="Extra listener voor modpod.anna340.nl via NPM")
    parser.add_argument("--reset-password", action="store_true", help="Nieuw vast wachtwoord instellen; bestaande browsersessies vervallen")
    args = parser.parse_args()
    if args.reset_password and not args.npm:
        parser.error("Gebruik --reset-password samen met --npm.")
    with ExitStack() as stack:
        server = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", args.port), Handler))
        server.root = args.root
        server.token = secrets.token_hex(32)
        server.queue = Queue(args.root, snapshot)
        if args.npm:
            try:
                path = config_path()
                if args.reset_password or not path.exists():
                    password = getpass.getpass("Kies een vast modPod-wachtwoord (min. 12 tekens): ")
                    if password != getpass.getpass("Herhaal je modPod-wachtwoord: "):
                        parser.error("Wachtwoorden verschillen.")
                    auth = Auth.create(path, password)
                    del password
                else:
                    auth = Auth(path)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                parser.error(f"Wachtwoordbestand: {exc}. Gebruik indien nodig --reset-password.")
            remote = stack.enter_context(ThreadingHTTPServer(("192.168.1.7", server.server_port), Handler))
            remote.proxy = True
            remote.auth = auth
            remote.token = secrets.token_hex(32)
            remote.root, remote.queue = server.root, server.queue
            Thread(target=remote.serve_forever, daemon=True).start()
            stack.callback(remote.shutdown)
            print("https://modpod.anna340.nl via 192.168.1.10 | gebruiker ej")
        url = f"http://127.0.0.1:{server.server_port}/"
        print(f"modPod  {url}  |  Lokaal dashboard. Stop met Ctrl+C.", flush=True)
        if not args.no_browser:
            Timer(0.3, webbrowser.open, args=(url,)).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
