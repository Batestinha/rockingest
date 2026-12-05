"""Offline paired readings of a trusted, frozen website sector."""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit
import os
import re
import resource
import selectors
import subprocess
import tarfile
import time
from zipfile import ZipFile

PROFILE = 'ravina_frozen_website'
SCOPED_PROFILE = 'frozen_website_sector'
SOURCE_CONTRACT = 'rockingest.reader-engineering-website-source.v1'
PAIR_CONTRACT = 'rockingest.reader-engineering-raw-pair.v1'
URI = 'https://www.cabodaroca.pt/sectores/ravina-do-abrigo'
MAX_ARCHIVE = 24*1024*1024
MAX_OUTPUT = 12*1024*1024
MAX_PLACEMENTS = 128
MAX_MEASURED = 16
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


def valid_url(value):
    if not isinstance(value,str) or not 0<len(value)<=4096 or not value.isprintable():
        return False
    try:
        url = urlsplit(value)
        return url.scheme=='https' and bool(url.hostname) and url.username is None and not url.fragment
    except ValueError:
        return False


def source_manifest(gate,value,scope):
    if (not isinstance(value,dict) or set(value)!={'contract','scope','primaryUrl','archiveManifestSha256','documents','slots'} or
            value['contract']!=SOURCE_CONTRACT or value['scope']!=scope or not valid_url(value['primaryUrl']) or
            not gate.valid_sha(value['archiveManifestSha256'])):
        raise MeasurementError('website_source_manifest_scope_differs')
    documents,slots = value['documents'],value['slots']
    if (not isinstance(documents,list) or not 1<=len(documents)<=4 or any(
            not isinstance(doc,dict) or set(doc)!={'url','inventorySha256','tableRows'} or not valid_url(doc['url']) or
            not gate.valid_sha(doc['inventorySha256']) or type(doc['tableRows']) is not int or
            not 1<=doc['tableRows']<=gate.MAX_ROWS for doc in documents) or
            len({doc['url'] for doc in documents})!=len(documents) or value['primaryUrl'] not in {doc['url'] for doc in documents}):
        raise MeasurementError('website_source_manifest_documents_invalid')
    if (not isinstance(slots,list) or not 1<=len(slots)<=MAX_PLACEMENTS or any(
            not isinstance(slot,dict) or set(slot)!={'slot','assetUrl','slug','originalUrl','originalSha256'} or
            type(slot['slot']) is not int or not 1<=slot['slot']<=10000 or not valid_url(slot['assetUrl']) or
            not gate.token(slot['slug']) or (slot['originalUrl'] is None)!=(slot['originalSha256'] is None) or
            slot['originalUrl'] is not None and (not valid_url(slot['originalUrl']) or not gate.valid_sha(slot['originalSha256']))
            for slot in slots) or len({slot['slot'] for slot in slots})!=len(slots) or
            not 1<=sum(slot['originalSha256'] is not None for slot in slots)<=MAX_MEASURED):
        raise MeasurementError('website_source_manifest_placements_invalid')
    return {'primaryUrl':value['primaryUrl'],'archiveManifestSha256':value['archiveManifestSha256'],
            'documents':sorted(documents,key=lambda doc:doc['url']),'slots':sorted(slots,key=lambda slot:slot['slot'])}


def original_archive(gate,path,expected,dest,source=None):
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
        manifest_sha = sha256(raw_manifest).hexdigest()
        documents = sorted(({'url':doc['url'],'inventorySha256':doc['inventory'],
                            'tableRows':doc.get('coverage',{}).get('tableRows')}
                            for doc in manifest['documents'] if not doc.get('alias')),key=lambda doc:doc['url'])
        images = [item for item in manifest['originals'] if item.get('image')]
        by_url = {item['url']:item['original'] for item in images}
        originals = set(by_url.values())
        if source is None:
            if sum(doc['url']==URI for doc in documents)!=1 or len(images)!=3 or len(originals)!=3:
                raise MeasurementError('ravina_frozen_website_layout_differs')
            source = {'primaryUrl':URI,'archiveManifestSha256':manifest_sha,'documents':documents,'slots':None}
        else:
            if source['archiveManifestSha256']!=manifest_sha or source['documents']!=documents:
                raise MeasurementError('website_source_manifest_documents_differ')
            registered = {slot['originalUrl']:slot['originalSha256'] for slot in source['slots'] if slot['originalUrl']}
            if registered!=by_url or len(by_url)!=len(images):
                raise MeasurementError('website_source_manifest_available_originals_differ')
        if not all(gate.valid_sha(value) and f'sha256/{value}' in names for value in originals):
            raise MeasurementError('website_frozen_original_unavailable')
        if any(sha256(archive.read(f'sha256/{value}')).hexdigest()!=value for value in originals):
            raise MeasurementError('website_frozen_original_digest_differs')
        for doc in documents:
            key = doc['inventorySha256']
            if not gate.valid_sha(key) or sha256(archive.read(f'sha256/{key}')).hexdigest()!=key:
                raise MeasurementError('website_frozen_catalogue_digest_differs')
    dest.write_bytes(raw)
    return source,by_url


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


def raw_reading(gate,tree,archive,site_packages,seconds,*,fonts,projection):
    # Deliberately omit the repository, checker manifests, reference paths,
    # service state, inherited environment, network, host home and credentials.
    helper = Path(__file__).resolve().with_name('engineering_website_pair_child.py')
    sandbox = ['/usr/bin/bwrap','--unshare-all','--die-with-parent','--new-session','--cap-drop','ALL','--clearenv',
               '--ro-bind','/usr','/usr','--ro-bind',str(fonts),'/usr/share/fonts',
               '--symlink','usr/bin','/bin','--symlink','usr/lib','/lib',
               '--symlink','usr/lib64','/lib64','--proc','/proc','--dev','/dev','--size','33554432','--tmpfs','/scratch',
               '--symlink','scratch','/tmp','--ro-bind',str(tree),'/app','--ro-bind',str(archive),'/source/edition.zip',
               '--ro-bind',str(projection),'/source/selection.json',
               '--ro-bind',str(site_packages),'/runtime/site-packages','--ro-bind',str(helper),'/runner.py',
               '--setenv','PATH','/usr/bin:/bin','--setenv','LANG','C.UTF-8','--setenv','HOME','/scratch',
               '--setenv','ENGINE_EVIDENCE_DIR','/scratch/blob-store','--setenv','OMP_THREAD_LIMIT','1',
               '--setenv','OPENBLAS_NUM_THREADS','1','--setenv','PYTHONPATH',
               '/runtime/site-packages:/app/engine:/app/workers/ingestion/src:/app/workers/web_capture/src','--chdir','/scratch',
               '/usr/bin/python3','-s','-B','/runner.py']
    return gate.json_bytes(command(sandbox,seconds))


def validate_raw(gate,value,source,originals):
    if not isinstance(value,dict) or set(value)!={'catalogue','photos','placements','inventory','appearanceHolds'}:
        raise MeasurementError('website_measurement_reader_output_invalid')
    photos,placements = value['photos'],value['placements']
    if (not isinstance(photos,list) or not isinstance(placements,list) or not 1<=len(placements)<=MAX_PLACEMENTS or
            len(photos)>MAX_MEASURED or any(type(slot.get('slot')) is not int for slot in placements) or
            len({slot['slot'] for slot in placements})!=len(placements)):
        raise MeasurementError('website_measurement_placement_coverage_differs')
    if source['slots'] is not None:
        if placements!=source['slots']:
            raise MeasurementError('website_measurement_placement_coverage_differs')
    elif [slot['slot'] for slot in placements]!=[1,2,3]:
        raise MeasurementError('ravina_frozen_website_reading_coverage_incomplete')
    measured = {item['slot']:item for item in placements if item['originalSha256'] is not None}
    if ({slot['originalUrl']:slot['originalSha256'] for slot in measured.values()}!=originals or
            [row['slot'] for row in photos]!=sorted(measured) or any(
                row['originalSha256']!=measured[row['slot']]['originalSha256'] or
                row['imageUrl']!=measured[row['slot']]['originalUrl'] or row['slug']!=measured[row['slot']]['slug'] or
                row['sourceUrl']!=source['primaryUrl'] or row['frozenManifestSha256']!=source['archiveManifestSha256'] or
                row['evidenceSource']!='frozen' for row in photos)):
        raise MeasurementError('website_measurement_original_association_differs')
    catalogue = value['catalogue']
    if not isinstance(catalogue,dict) or any(not isinstance(catalogue.get(key),list) for key in (
            'tableClimbs','legendOnlyReadings','unresolvedLegends')):
        raise MeasurementError('website_measurement_catalogue_invalid')
    entries = catalogue['tableClimbs']+catalogue['legendOnlyReadings']
    inventory = value['inventory']
    if (not isinstance(inventory,list) or len(inventory)!=len(entries) or len(entries)>gate.MAX_ROWS or
            sorted((item['place'],item['number'],item.get('name') or '') for item in inventory)!=sorted(
                (item['place'],item['label'],item.get('name') or '') for item in entries)):
        raise MeasurementError('website_measurement_inventory_differs_from_catalogue')
    documents = {doc['url']:{**doc,'readTableRows':0} for doc in source['documents']}
    for entry in catalogue['tableClimbs']:
        for row in entry.get('table',[]):
            url = row['citation']['sourceUrl']
            if url not in documents:
                raise MeasurementError('website_measurement_catalogue_source_differs')
            documents[url]['readTableRows'] += 1
    if any(doc['tableRows'] is not None and doc['readTableRows']!=doc['tableRows'] for doc in documents.values()):
        raise MeasurementError('website_measurement_catalogue_coverage_incomplete')
    placement_slots = {item['slot'] for item in placements}
    views = [view for row in inventory for view in row['appearances']]
    if (len(views)>gate.MAX_VIEWS or any(view['slot'] not in placement_slots for view in views) or
            not isinstance(value['appearanceHolds'],list) or len(value['appearanceHolds'])>gate.MAX_VIEWS):
        raise MeasurementError('website_measurement_appearance_coverage_invalid')
    return {'documents':list(documents.values()),'tableClimbs':len(catalogue['tableClimbs']),
            'legendOnlyClimbs':len(catalogue['legendOnlyReadings']),'measuredSlots':sorted(measured),
            'unmeasuredSlots':sorted(placement_slots-measured.keys()),
            'measuredSlotAppearances':sum(view['slot'] in measured for view in views),
            'unmeasuredSlotAppearances':sum(view['slot'] not in measured for view in views)}


def target_observation(target,side):
    row,view = target.get('row'),target.get('view')
    raw,coverage = side['raw'],side['coverage']
    if view and (view[0] not in coverage['measuredSlots'] or view[1] is not None):
        return {'state':'unmeasured_view','slot':view[0]}
    if not row:
        observations = [hold for hold in raw['appearanceHolds']+raw['catalogue']['unresolvedLegends']
                        if hold.get('code')==target['code']]
        return {'state':'section_hold_observed' if observations else 'section_hold_not_observed_in_measured_reads',
                'count':len(observations),'slots':sorted({hold['slot'] for hold in observations if 'slot' in hold})}
    matches = [item for item in raw['inventory'] if (item['place'],item['number'])==tuple(row[:2]) and
               (row[2] is None or item.get('name')==row[2])]
    if len(matches)!=1:
        return {'state':'catalogue_row_unresolved','matchingRows':len(matches)}
    entry, = matches
    selected = [{'slot':slot,'number':item['number'],'panelId':(item.get('panel') or {}).get('panelId'),
                 'trace':item['trace'],'holdCodes':[issue['code'] for issue in item.get('issues',[])],
                 **({'overlaidGlyphs':len(item['overlaidKey']['photoGlyphs'])} if 'overlaidKey' in item else {})}
                for item in entry['appearances'] if (slot:=item['slot']) in coverage['measuredSlots'] and
                (not view or slot==view[0] and (view[2] is None or (item.get('panel') or {}).get('panelId')==view[2]))]
    return {'state':'appearance_observed' if selected else 'no_matching_appearance_observed',
            'appearances':selected,'rowHoldCodes':[issue['code'] for issue in entry.get('appearanceHolds',[])]}


def pair(gate,repo,request,scope,archive_plan,fonts_plan,site_packages,seconds,scratch,*,source=None,source_sha=None):
    baseline,candidate = request['baseline'],request['candidate']
    changes = gate.git_changes(repo,baseline,candidate,['website'])
    if changes.get('qualification')==gate.FULL_REPLAY:
        raise MeasurementError('all_three_ordinary_source_replays_required')
    if not changes['files']:
        raise MeasurementError('website_measurement_reader_diff_empty')
    assets = scratch/'source.zip'
    source,originals = original_archive(gate,Path(archive_plan['path']),archive_plan['sha256'],assets,source)
    projection = scratch/'source-selection.json'
    projection.write_bytes(gate.canonical({'primaryUrl':source['primaryUrl'],'documents':source['documents']}))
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
        value = raw_reading(gate,root,assets,site_packages,seconds,fonts=fonts,projection=projection)
        coverage = validate_raw(gate,value,source,originals)
        if key=='candidate' and value['placements']!=sides['baseline']['raw']['placements']:
            raise MeasurementError('website_measurement_candidate_placement_differs')
        sides[key] = {'commit':revision,'tree':changes[key+'Tree'],'raw':value,'coverage':coverage}
    targets = [{'target':target,**{name:target_observation(target,side) for name,side in sides.items()}}
               for target in request.get('targets',[])]
    return {'contract':PAIR_CONTRACT,'profile':SCOPED_PROFILE if source_sha else PROFILE,'scope':scope,
            'archiveSha256':archive_plan['sha256'],'archiveManifestSha256':source['archiveManifestSha256'],
            'sourceManifestSha256':source_sha,'readerFontsSha256':fonts_sha,'catalogueSource':source['primaryUrl'],
            'originals':sorted(set(originals.values())),'targetMeasurements':targets,
            'unmeasured':['full_trace_geometry','clean_image_preparation','owner_delivery','publication_comparison'],**sides}
