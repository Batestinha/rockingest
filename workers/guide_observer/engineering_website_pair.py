"""Fixed offline Ravina qualification adapter for immutable paired raw readings."""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import os
import re
import resource
import selectors
import subprocess
import tarfile
import time
from zipfile import ZipFile

PROFILE = 'ravina_frozen_website'
PAIR_CONTRACT = 'rockingest.reader-engineering-raw-pair.v1'
URI = 'https://www.cabodaroca.pt/sectores/ravina-do-abrigo'
MAX_ARCHIVE = 24*1024*1024
MAX_OUTPUT = 12*1024*1024
APP_PREFIXES = ('engine/rockingest_engine/','workers/ingestion/src/climbing_ingest_worker/',
                'workers/web_capture/src/climbing_web_capture/')
TOOLS = re.compile(r'(?:numbered_|website_|source_route_graph|shared_route_sections|dashed_line_graph|solid_web_lines|read_sector_website|read_website_photos)[a-z0-9_]*\.py\Z')
RUNTIME_CONTRACTS = frozenset(f'rockexplorer.{name}.json' for name in ('manifest','hierarchy','characteristics','information'))
GLYPHS = ('DejaVuSans.ttf','DejaVuSans-Bold.ttf','DejaVuSansMono.ttf','DejaVuSansMono-Bold.ttf',
          'DejaVuSerif.ttf','DejaVuSerif-Bold.ttf')


class MeasurementError(Exception):
    pass


def limit_child():
    resource.setrlimit(resource.RLIMIT_FSIZE,(32*1024*1024,)*2)
    resource.setrlimit(resource.RLIMIT_AS,(2500*1024*1024,)*2)
    resource.setrlimit(resource.RLIMIT_CORE,(0,0))


def command(args,seconds,maximum=MAX_OUTPUT):
    """Drain only bounded stdout and terminate the single child on interruption."""
    env = {'PATH':'/usr/bin:/bin','LANG':'C.UTF-8','GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':'/dev/null',
           'GIT_TERMINAL_PROMPT':'0','GIT_NO_LAZY_FETCH':'1','GIT_ALLOW_PROTOCOL':''}
    with subprocess.Popen(args,stdin=subprocess.DEVNULL,stderr=subprocess.DEVNULL,stdout=subprocess.PIPE,
                          cwd='/',env=env,preexec_fn=limit_child) as proc, selectors.DefaultSelector() as selector:
        output = bytearray()
        end = time.monotonic()+seconds
        selector.register(proc.stdout,selectors.EVENT_READ)
        try:
            while True:
                left = end-time.monotonic()
                if left<=0 or not selector.select(left):
                    raise MeasurementError('website_measurement_deadline')
                chunk = os.read(proc.stdout.fileno(),min(65536,maximum+1-len(output)))
                if not chunk:
                    break
                output.extend(chunk)
                if len(output)>maximum:
                    raise MeasurementError('website_measurement_output_limit')
            if proc.wait(timeout=max(0.01,end-time.monotonic())):
                raise MeasurementError('website_measurement_runner_failed')
            return bytes(output)
        except subprocess.TimeoutExpired:
            raise MeasurementError('website_measurement_deadline') from None
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


def exported_sources(gate,repo,revision,root):
    paths = ['scripts/qualification',*APP_PREFIXES]
    archive = command([gate.GIT,'--no-replace-objects','--git-dir',str(repo),'archive','--format=tar',revision,'--',*paths],
                      15,24*1024*1024)
    with tarfile.open(fileobj=BytesIO(archive),mode='r:') as tar:
        for entry in tar:
            path = Path(entry.name)
            runtime_data = path.parent==Path('engine/rockingest_engine/contracts') and (
                path.name in RUNTIME_CONTRACTS or path.name.endswith('.schema.json'))
            if entry.isdir() or path.suffix!='.py' and not runtime_data:
                continue
            limit = 1024*1024 if runtime_data else gate.MAX_GIT
            if path.is_absolute() or '..' in path.parts or not entry.isfile() or not 0<entry.size<=limit:
                raise MeasurementError('website_measurement_source_tree_invalid')
            if not (entry.name.startswith(APP_PREFIXES) or (
                    path.parent==Path('scripts/qualification') and TOOLS.fullmatch(path.name))):
                continue
            dest = root/path
            dest.parent.mkdir(parents=True,exist_ok=True)
            with tar.extractfile(entry) as stream:
                dest.write_bytes(stream.read(limit+1))


def original_archive(gate,path,expected,dest):
    raw = gate.file_bytes(path,MAX_ARCHIVE)
    if sha256(raw).hexdigest()!=expected:
        raise MeasurementError('website_archive_digest_differs')
    with ZipFile(BytesIO(raw)) as archive:
        infos = archive.infolist()
        names = {info.filename for info in infos}
        if (len(infos)!=len(names) or not 1<=len(infos)<=128 or sum(info.file_size for info in infos)>80*1024*1024 or
                any(info.file_size>20*1024*1024 for info in infos)):
            raise MeasurementError('website_archive_expansion_limit')
        raw_manifest = archive.read('manifest.json')
        manifest = gate.json_bytes(raw_manifest)
        documents = [doc for doc in manifest['documents'] if not doc.get('alias') and doc['url']==URI]
        if len(documents)!=1 or len(manifest['originals'])!=3:
            raise MeasurementError('ravina_frozen_website_layout_differs')
        originals = {item['original'] for item in manifest['originals']}
        if len(originals)!=3 or not all(gate.valid_sha(value) and f'sha256/{value}' in names for value in originals):
            raise MeasurementError('ravina_frozen_website_originals_unavailable')
        if any(sha256(archive.read(f'sha256/{value}')).hexdigest()!=value for value in originals):
            raise MeasurementError('ravina_frozen_website_original_digest_differs')
    dest.write_bytes(raw)
    return originals,sha256(raw_manifest).hexdigest()


def stage_fonts(gate,plan,root):
    source = Path(plan['path'])/'truetype/dejavu'
    target = root/'truetype/dejavu'
    target.mkdir(parents=True)
    files = []
    for basename in GLYPHS:
        raw = gate.file_bytes(source/basename,2*1024*1024)
        files.append([basename,sha256(raw).hexdigest()])
        (target/basename).write_bytes(raw)
    actual = gate.digest(files)
    if actual!=plan['sha256']:
        raise MeasurementError('website_runtime_font_package_differs')
    return actual


def raw_reading(gate,tree,archive,site_packages,seconds,*,fonts,last=3):
    # Deliberately omit the repository, checker manifests, reference paths,
    # service state, inherited environment, network, host home and credentials.
    helper = Path(__file__).resolve().with_name('engineering_website_pair_child.py')
    sandbox = ['/usr/bin/bwrap','--unshare-all','--die-with-parent','--new-session','--cap-drop','ALL','--clearenv',
               '--ro-bind','/usr','/usr','--ro-bind',str(fonts),'/usr/share/fonts',
               '--symlink','usr/bin','/bin','--symlink','usr/lib','/lib',
               '--symlink','usr/lib64','/lib64','--proc','/proc','--dev','/dev','--size','33554432','--tmpfs','/scratch',
               '--symlink','scratch','/tmp','--ro-bind',str(tree),'/app','--ro-bind',str(archive),'/source/edition.zip',
               '--ro-bind',str(site_packages),'/runtime/site-packages','--ro-bind',str(helper),'/runner.py',
               '--setenv','PATH','/usr/bin:/bin','--setenv','LANG','C.UTF-8','--setenv','HOME','/scratch',
               '--setenv','ENGINE_EVIDENCE_DIR','/scratch/blob-store','--setenv','OMP_THREAD_LIMIT','1',
               '--setenv','OPENBLAS_NUM_THREADS','1','--setenv','PYTHONPATH',
               '/runtime/site-packages:/app/engine:/app/workers/ingestion/src:/app/workers/web_capture/src','--chdir','/scratch',
               '/usr/bin/python3','-s','-B','/runner.py',str(last)]
    return gate.json_bytes(command(sandbox,seconds))


def validate_raw(value,originals,manifest_sha):
    if (not isinstance(value,dict) or set(value)!={'catalogue','photos'} or not isinstance(value['catalogue'],dict) or
            not isinstance(value['catalogue'].get('tableClimbs'),list) or not isinstance(value['photos'],list) or
            len(value['photos'])!=3 or {row['slot'] for row in value['photos']}!={1,2,3} or
            {row['originalSha256'] for row in value['photos']}!=originals or
            any(row['sourceUrl']!=URI or row['frozenManifestSha256']!=manifest_sha or row['evidenceSource']!='frozen'
                for row in value['photos'])):
        raise MeasurementError('ravina_frozen_website_reading_coverage_incomplete')


def pair(gate,repo,request,scope,archive_plan,fonts_plan,site_packages,seconds,scratch):
    baseline,candidate = request['baseline'],request['candidate']
    changes = gate.git_changes(repo,baseline,candidate,['website'])
    if not changes['files']:
        raise MeasurementError('website_measurement_reader_diff_empty')
    assets = scratch/'source.zip'
    originals,manifest_sha = original_archive(gate,Path(archive_plan['path']),archive_plan['sha256'],assets)
    fonts = scratch/'fonts'
    fonts_sha = stage_fonts(gate,fonts_plan,fonts)
    sides = {}
    for key,revision in (('baseline',baseline),('candidate',candidate)):
        root = scratch/key
        root.mkdir()
        exported_sources(gate,repo,baseline,root)
        blob_key = 'beforeBlob' if key=='baseline' else 'afterBlob'
        for change in changes['files']:
            path = root/change['path']
            path.write_bytes(gate.git(repo,'cat-file','blob',change[blob_key]))
        value = raw_reading(gate,root,assets,site_packages,seconds,fonts=fonts)
        validate_raw(value,originals,manifest_sha)
        sides[key] = {'commit':revision,'tree':changes[key+'Tree'],'raw':value}
    return {'contract':PAIR_CONTRACT,'profile':PROFILE,'scope':scope,'archiveSha256':archive_plan['sha256'],
            'readerFontsSha256':fonts_sha,'catalogueSource':URI,'originals':sorted(originals),
            'baseline':sides['baseline'],'candidate':sides['candidate']}
