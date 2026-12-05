"""Slow, checksum-bound recovery for the stock automation Dockerfile HTTP ADDs.

This is explicit equivalent input materialization, not a BuildKit HTTP cache
hit. The original checksum recipe and the derived COPY recipe are both pinned.
"""
import email.utils,hashlib,importlib.util,os,re,time,urllib.parse,urllib.request
from pathlib import Path
HERE=Path(__file__).resolve().parent
ADD=re.compile(rb'(?m)^ADD --checksum=sha256:([0-9a-f]{64}) \\\n  (https://[^\s]+) (/[^\s]+)\n')
CAP=1024**3
def need(ok,why):
    if not ok:raise ValueError(why)
def artifacts(raw):
    matches=list(ADD.finditer(raw))
    need(0<len(matches)<=32 and len(matches)==raw.count(b'ADD --checksum='),'automation_remote_source_roster_invalid')
    result=[]
    for m in matches:
        digest,url,dest=(x.decode() for x in m.groups())
        model=re.fullmatch(r'https://huggingface\.co/docling-project/[a-z0-9-]+/resolve/[0-9a-f]{40}/[A-Za-z0-9_./-]+',url) and re.fullmatch(r'/opt/docling-models/[A-Za-z0-9_./-]+',dest)
        npm=re.fullmatch(r'https://registry\.npmjs\.org/[a-z0-9-]+/-/[a-z0-9.-]+\.tgz',url) and re.fullmatch(r'/tmp/npm(?:-[a-z0-9-]+)?\.tgz',dest)
        need((model or npm) and '..' not in url.split('/') and '..' not in dest.split('/'),'automation_remote_source_not_stock_kind')
        result.append({'sha256':digest,'url':url,'destination':dest})
    need(len({r['sha256'] for r in result})==len(result) and len({r['destination'] for r in result})==len(result),'automation_remote_sources_duplicate')
    return result
def derived(raw):
    pins=artifacts(raw);go=iter(pins)
    def replace(m):
        r=next(go)
        return f"COPY --from=rockingest-remote-adds --chown=0:0 --chmod=0600 {r['sha256']} {r['destination']}\n".encode()
    return ADD.sub(replace,raw)
class Redirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        u=urllib.parse.urlsplit(newurl);host=u.hostname or ''
        need(urllib.parse.urlsplit(req.full_url).hostname!='registry.npmjs.org','automation_npm_redirect_refused')
        need(u.scheme=='https' and not u.username and not u.password and u.port in (None,443) and (host=='huggingface.co' or host.endswith('.huggingface.co') or host.endswith('.hf.co')),'automation_remote_redirect_refused')
        return super().redirect_request(req,fp,code,msg,headers,newurl)
def fetch(pin,store,admit,opening=None,pace=True,uid=0):
    # The same maintained atomic artifact transaction handles both a graceful
    # pressure exit and kill between prepared bytes and receipt.
    path=HERE/'checkpoint-files.py'
    spec=importlib.util.spec_from_file_location('remote_artifacts',path);A=importlib.util.module_from_spec(spec);spec.loader.exec_module(A)
    digest=pin['sha256'];tx=A.Artifact(store,digest,digest+'.part',digest,digest+'.json',uid=uid)
    def rehash_admit():
        admit()
        if pace:time.sleep(.25)
    retained=tx.reopen(rehash_admit)
    if retained is not None:
        need(retained['pin']==pin and retained['sha256']==digest and retained['bytes']==(store/digest).stat().st_size,'automation_remote_receipt_changed')
        return retained
    tx.begin()
    opener=opening or urllib.request.build_opener(urllib.request.ProxyHandler({}),Redirect()).open
    h=hashlib.sha256();total=0
    try:
        admit()
        with opener(urllib.request.Request(pin['url'],headers={'Accept':'application/octet-stream','Accept-Encoding':'identity'}),timeout=30) as src,tx.part.open('xb') as out:
            need(src.status==200 and src.headers.get('Content-Encoding','identity') in ('','identity'),'automation_remote_http_response')
            length=src.headers.get('Content-Length')
            need(length is None or length.isdecimal() and 0<int(length)<=CAP,'automation_remote_size_invalid')
            while True:
                admit();started=time.monotonic();b=src.read(1024**2)
                if not b:break
                total+=len(b);need(total<=CAP,'automation_remote_size_invalid')
                h.update(b);out.write(b)
                if pace:time.sleep(max(0,len(b)/(4*1024**2)-(time.monotonic()-started)))
            need(total>0 and (length is None or total==int(length)) and h.hexdigest()==digest,'automation_remote_checksum_invalid')
            # Stock remote ADD creates root:root mode 0600; models later
            # receive stock chmod 0644, npm tarballs are consumed/deleted.
            os.fchmod(out.fileno(),0o600)
            raw_mtime=src.headers.get('Last-Modified')
            mtime=0
            if raw_mtime:
                try:mtime=max(0,int(email.utils.parsedate_to_datetime(raw_mtime).timestamp()))
                except (ValueError,TypeError,OverflowError):raise ValueError('automation_remote_mtime_invalid') from None
            out.flush();os.fsync(out.fileno())
        os.utime(tx.part,(mtime,mtime))
        with tx.part.open('rb') as durable:os.fsync(durable.fileno())
        return tx.finish(tx.prepare({'pin':pin,'bytes':total,'sha256':digest,'upstreamMtime':mtime},total,digest),admit)
    except BaseException:
        tx.abandon_current(admit);raise
