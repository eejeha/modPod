"""Local read-only Windows dashboard. Python 3.12, standard library only."""
import argparse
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
        if index:
            raise ValueError("Onvolledig rapport")
    except (OSError, KeyError, TypeError, ValueError, AttributeError, csv.Error):
        matched.clear()
        if data["batches"]:
            data["errors"].append("Spotify-ID’s nog niet gekoppeld. Controleer of beide rapporten uit dezelfde scan komen.")
    for batch in data["batches"]:
        for item in batch["rows"]:
            track = item["Spotify-ID"]
            item["inbox"] = "Buiten Beets"
            if not re.fullmatch("[a-zA-Z0-9]{22}", track):
                item["inbox"] = "ID onbekend"
                continue
            if batch["name"] == "MP3 · 10":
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


def snapshot(root):
    data = {"rows": [], "stamp": "", "batches": [], "errors": []}
    try:
        data["rows"], data["stamp"] = read(root / "Sync/modpod-quality-details.csv", FIELDS)
    except (OSError, ValueError, csv.Error) as e:
        data["errors"].append(f"Kwaliteitsrapport niet beschikbaar. {e}")
    for title, name in [("Premium · 50", "M4A-Pilot-50/controle.csv"),
                        ("Premium · test", "M4A-Pilot-50/test.csv"), ("MP3 · 10", "MP3-Pilot/controle.csv")]:
        try:
            rows, stamp = read(root / "Data" / name, BATCH)
            data["batches"].append(dict(name=title, rows=rows, stamp=stamp))
        except FileNotFoundError:
            continue
        except (OSError, ValueError, csv.Error):
            data["errors"].append(f"{title} wordt bijgewerkt of is onleesbaar.")
    annotate(root, data)
    return data


PAGE = r"""<!doctype html><html lang="nl"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>modPod · Muziekserver</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#101315;color:#f4f6f7;font:15px/1.45 'Segoe UI',Arial,sans-serif;--mint:#79efc6;--yellow:#ffc576;--dim:#a4aeb5;--line:#303639}
main,header{width:min(1210px,94%);margin:auto}header,.row,nav,.stats,.key{display:flex;align-items:center;gap:14px}header{height:80px;border-bottom:1px solid var(--line)}b.logo{font-size:25px;letter-spacing:-1px}svg{vertical-align:middle}.right{margin-left:auto}
small,.dim{font-size:13px;color:var(--dim)}button,input,select{font:inherit;background:#1c2124;color:inherit;border:1px solid #363d40;border-radius:9px;padding:9px 14px}button{cursor:pointer}button:hover,select:hover{border-color:var(--mint)}input{max-width:100%;width:320px}input:focus,button:focus-visible{outline:2px solid var(--mint)}
.hero{display:grid;grid-template-columns:1.75fr 1fr;gap:18px;margin:26px 0}.card{border:1px solid var(--line);border-radius:18px;background:#191d20;padding:23px 26px}.lead{background:radial-gradient(ellipse at 98% 0%,#22433d,transparent 58%),#191f21}
h1,h2,p{margin:0}h1{font-size:clamp(44px,5vw,68px);letter-spacing:-3px;line-height:1.2;font-weight:600}h2{font-size:18px;font-weight:600}.bar{height:9px;display:flex;background:#42494f;border-radius:5px;overflow:hidden}.bar i{background:var(--mint)}.bar i+i{background:var(--yellow)}.lead .bar{margin:19px 0;height:12px}.stats{justify-content:space-between;gap:8px}.stats strong{font-size:21px;display:block;font-weight:600}.dot{display:inline-block;width:9px;height:9px;border-radius:50%;background:var(--mint);margin-right:7px}.job{padding:14px 0;border-bottom:1px solid var(--line)}.job:last-child{border:0;padding-bottom:0}.mint{color:var(--mint)}.amber,#error{color:var(--yellow)}
nav{gap:4px;overflow:auto;border-bottom:1px solid var(--line);margin-bottom:20px}nav button{white-space:nowrap;background:none;border:0;border-bottom:2px solid transparent;border-radius:0;color:var(--dim);padding:12px 15px}nav .on{color:var(--mint);border-color:currentColor}#tools{margin:16px 0;flex-wrap:wrap;gap:8px}.table{overflow:auto;border:1px solid var(--line);border-radius:14px}table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}th,td{text-align:left;padding:13px 17px;border-bottom:1px solid #2a3033}th{font-size:12px;font-weight:500;letter-spacing:.4px;background:#1f2427;color:#c0c9cd}td{background:#171b1e}tr:last-child td{border-bottom:0}.click{cursor:pointer}.click:hover td{background:#222a2c}td small{display:block;max-width:460px;overflow-wrap:anywhere}td strong{font-weight:550}.pill{font-size:12px;border-radius:6px;padding:4px 8px;background:#272f32;white-space:nowrap}.pct{min-width:170px}.pct .bar{margin-top:5px;height:6px}.link{padding:0;border:0;background:none;text-align:left}.link:hover{color:var(--mint)}#foot{margin:18px 0 42px;justify-content:center}#note{margin-bottom:12px}#error{white-space:pre-line}#error:not(:empty){padding-top:18px}
@media(max-width:800px){.hero{grid-template-columns:1fr}.card{padding:18px}header .dim,.hide{display:none}.stats small{font-size:11px}td,th{padding:11px}#tools .right{margin:0}.hero{gap:10px;margin:15px 0}.row{flex-wrap:wrap}nav button{padding:12px 10px}}
</style>
<header><svg width="35" height="35" viewBox="0 0 36 36"><rect width="36" height="36" rx="10" fill="#79efc6"/><path d="M7 16v4m5-9v14m6-19v24m6-19v14m5-9v4" stroke="#101c19" stroke-width="3" stroke-linecap="round"/></svg><b class="logo">modPod</b><span class="dim">Muziekserver</span><small class="right" id="stamp"></small><button id="refresh">↻ Vernieuwen</button></header>
<main><div id="error" role="status"></div><div class="hero"><section class="card lead" id="hero"></section>
<section class="card"><div class="row"><h2>Serverstatus</h2><small class="right">Windows</small></div><div id="jobs">Taken ophalen…</div></section></div>
<nav id="tabs"></nav><div id="tools" class="row"></div><div id="note" class="dim"></div><div id="table" class="table"></div><div class="row" id="foot"></div></main>
<script>
const $=id=>document.getElementById(id), esc=s=>String(s??'').replace(/[&<>"']/g,c=>'&#'+c.charCodeAt(0)+';'), num=n=>n.toLocaleString('nl-NL'), pct=(a,n)=>n?(100*a/n).toFixed(1).replace('.',',')+'%':'—'
const count=(r,f)=>r.filter(f).length, ok=r=>r.Status==='OK', temp=r=>r.Status==='UPGRADE', missing=r=>r.Status==='Geen betrouwbare match', low=r=>r.Kwaliteitsstatus==='UPGRADE_QUALITY', loss=r=>r.Kwaliteitsstatus==='LOSSLESS_FORMAT', changed=r=>!!r['Oorspronkelijk audiopad']
const labels=['Playlists','Nummers','Ontbrekend','Upgrades','Proefbatches','Audioformaten']
let data={rows:[],batches:[]}, groups, tab=0, list='', query='', page=0, batch='', filter=0, sort=0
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
 let head,draw,rows,search=s=>s.toLowerCase().includes(query.trim().toLowerCase()),note=''
 if(tab===0){
 rows=[...groups].filter(([p])=>search(p)).map(([p,r])=>[p,r.length,...stats(r)])
 if(sort)rows.sort((a,b)=>sort===1?b[4]-a[4]:b[4]/b[1]-a[4]/a[1])
 head=['Playlist','Speelbaar','Betrouwbaar','Tijdelijk','Ontbrekend','Dekking']
 draw=([p,n,a,b,c])=>['<button class="link"><strong>'+esc(p)+'</strong></button>',num(a+b)+' / '+num(n),num(a),num(b),num(c),'<div class="pct">'+pct(a+b,n)+bar(a,b,n)+'</div>']
 note='Kies een playlist om de nummers en uitvoeringen te bekijken.'
 }else if(tab===4){
 let item=data.batches.find(x=>x.name===batch),all=item?.rows||[]
 rows=all.filter(r=>search(r.Titel+' '+r.Artiest));head=['Nummer','Duur','Controle','Overdracht','Playlistrapport']
 draw=r=>['<strong>'+esc(r.Titel)+'</strong><small>'+esc(r.Artiest)+'</small>',esc(r.Duur)+' s','<span class="'+(r.Controle.startsWith('Beluisteren')?'mint':'amber')+'">'+esc(r.Controle)+'</span>',esc(r.inbox),r.total?('<strong>'+r.exact+' / '+r.total+' betrouwbaar</strong><small>'+r.temp+' tijdelijk · '+(r.total-r.exact-r.temp)+' ontbrekend</small>'+r.paths.map(x=>'<small>'+esc(x)+'</small>').join('')):'Geen ID-koppeling']
 note=item?item.stamp+' · '+count(all,r=>r.Controle.startsWith('Beluisteren'))+' van '+all.length+' klaar om te beluisteren · '+count(all,r=>r.exact>0)+' nummers betrouwbaar gekoppeld. Een koppeling kan ook van een andere bron komen.':'Nog geen testrapport.'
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
 note=num(count(all,loss))+' lossless · '+num(count(all,low))+' kwaliteit te verbeteren · '+num(count(all,changed))+' FLAC-vervangingen in het rapport'
 }
 $('note').textContent=note;$('total').textContent=num(rows.length)+(tab?' regels':' playlists')
 let pages=Math.ceil(rows.length/50);page=Math.max(0,Math.min(page,pages-1))
 let slice=rows.slice(page*50,page*50+50)
 $('table').innerHTML=rows.length?'<table><thead><tr>'+head.map(h=>'<th>'+h+'</th>').join('')+'</tr></thead><tbody>'+slice.map(r=>'<tr class="'+(tab?'':'click')+'">'+draw(r).map(x=>'<td>'+x+'</td>').join('')+'</tr>').join('')+'</tbody></table>':'<p class="card">Geen resultaten</p>'
 if(!tab)$('table').querySelectorAll('tbody tr').forEach((el,i)=>el.onclick=()=>go(1,slice[i][0]))
 $('foot').innerHTML=pages>1?'<button id="prev">Vorige</button> '+(page+1)+' / '+pages+' <button id="next">Volgende</button>':''
 if(pages>1){$('prev').disabled=!page;$('next').disabled=page===pages-1;for(let [id,n] of [['prev',-1],['next',1]])$(id).onclick=()=>{page+=n;render();$('tabs').scrollIntoView()}}
}
async function refresh(){
 if($('refresh').disabled)return
 $('refresh').disabled=true
 try{
 data=await (await fetch('/data')).json();groups=new Map()
 for(let r of data.rows){if(!groups.has(r.Playlist))groups.set(r.Playlist,[]);groups.get(r.Playlist).push(r)}
 $('error').textContent=data.errors.join('\n');summary()
 if(document.activeElement===$('q')){if(!groups.has(list))list='';render()}else controls()
 let jobs=await (await fetch('/tasks')).json()
 $('jobs').innerHTML=['modPod-Voortgang','Beets-AutoImport'].map((name,i)=>{
 let j=jobs[name],running=j?.state==='Running'
 return '<div class="job"><div class="row">'+['Playlistrapport','Beets-import'][i]+'<span class="right '+(!j?'dim':running||j.code===0?'mint':'amber')+'">'+(!j?'Onbekend':running?'Actief':j.state==='Disabled'?'Uitgeschakeld':j.code===0?'Taak geslaagd':'Code '+esc(j.code))+'</span></div><small>'+name+(j?' · '+esc(j.time):'')+'</small></div>'}).join('')
 }catch(e){$('error').textContent='Geen verbinding met de lokale dashboardserver. Start modPod opnieuw.'}finally{$('refresh').disabled=false}
}
$('refresh').onclick=refresh;refresh();setInterval(()=>{if(!document.hidden)refresh()},30000)
</script></html>"""


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
            return self.send_error(403)
        if self.path == "/":
            content, mime = PAGE, "text/html"
        elif self.path in {"/data", "/tasks"}:
            content = json.dumps(tasks() if self.path == "/tasks" else snapshot(self.server.root))
            mime = "application/json"
        else:
            return self.send_error(404)
        body = content.encode()
        self.send_response(200)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; frame-ancestors 'none'")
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
    args = parser.parse_args()
    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
        server.root = args.root
        url = f"http://127.0.0.1:{server.server_port}/"
        print(f"modPod  {url}  |  Alleen lezen. Stop met Ctrl+C.", flush=True)
        if not args.no_browser:
            Timer(0.3, webbrowser.open, args=(url,)).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
