"""Retrieve only the registered, hashed build inputs. No installer runs."""
import concurrent.futures,hashlib,json,pathlib,re,subprocess,sys,urllib.parse
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
CACHE=ROOT/'build'/'downloads'
SOURCES=json.loads((ROOT/'tools'/'pins.json').read_bytes())
SOURCES.update(json.loads((ROOT/'tools'/'sources.json').read_bytes()))
SITES={'codeload.github.com','dl.google.com','go.dev','github.com','files.pythonhosted.org','repo.maven.apache.org','static.crates.io','cdn.azul.com','download.java.net','releases.astral.sh'}
def digest(p):
    with p.open('rb') as f:
        return hashlib.file_digest(f,'sha256').hexdigest()

def fetch(key):
    obj=SOURCES[key]
    url=obj['url']
    u=urllib.parse.urlsplit(url)
    assert u.scheme=='https' and u.hostname in SITES and not u.username
    assert re.fullmatch(r'[a-zA-Z0-9_.+-]+',obj['file']) and re.fullmatch('[0-9a-f]{64}',obj['sha256'])
    p=CACHE/obj['file']
    if p.is_file():
        if digest(p)!=obj['sha256']:raise RuntimeError('bad cached file '+key)
        print('Cached',key,flush=True)
        return True
    part=p.with_name(p.name+'.download')
    args=['curl.exe','-q','--proto','=https','--proto-redir','=https','-fsSL','--retry','2','--retry-delay','2','--connect-timeout','14','--max-time','430','-o',str(part),url]
    result=subprocess.run(args)
    if result.returncode:
        print('Unavailable',key,result.returncode,flush=True)
        return False
    if digest(part)!=obj['sha256']:
        print("Invalid digest",key,part.stat().st_size,flush=True)
        return False
    part.rename(p)
    print('Verified',key,p.stat().st_size,flush=True)
    return True
if __name__=='__main__':
    CACHE.mkdir(parents=True,exist_ok=True)
    with concurrent.futures.ThreadPoolExecutor(3) as pool:
        args=sys.argv[1:]
        if args==['--include-optional']:
            args=list(SOURCES)
        keys=args or [k for k,v in SOURCES.items() if v.get('redistribute',True)]
        ok=list(pool.map(fetch,keys))
    if not all(ok):sys.exit(2)
