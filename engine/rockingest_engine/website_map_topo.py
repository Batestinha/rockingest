"""Read and retain single numbered topo originals embedded in public placemarks."""
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
from io import BytesIO
import math
import re
from urllib.parse import urlsplit

from bs4 import BeautifulSoup
from PIL import Image, ImageChops, ImageStat, UnidentifiedImageError

from . import blobs, capture, linked_maps
from .web_sector_reading import caption_rows, cited, normalized, place_name, table_fields

MAX_BYTES = capture.MAX_IMAGE
MAX_PIXELS = 24_000_000
MAX_SECTOR_IMAGES = 4
MAX_SOURCE_IMAGES = 12
MAX_ROUTES = 64
MAX_DESCRIPTIONS = 128
MAX_HOLDS = 16
SUPPLEMENT = 'rockingest.linked-map-topo-supplement.v1'
SHA256 = re.compile(r'[0-9a-f]{64}\Z')
COMPARE_EDGE = 768


def roster(caption):
    rows = list(caption_rows(caption))
    if not 2 <= len(rows) <= MAX_ROUTES or len({row['label'] for row in rows}) != len(rows):
        return None
    if sum(bool(row['name']) for row in rows) < 2:
        return None
    return {row['label']:(normalized(row['name'] or ''), ' '.join(row['grade'].split())) for row in rows}


def placemarks(root):
    """The exact point, its description and its immediate embedded image(s)."""
    kml = linked_maps.KML
    for number, item in enumerate(root.iter(kml+'Placemark'),1):
        name = item.findtext(kml+'name','').strip()
        coords = item.findall(kml+'Point/'+kml+'coordinates')
        description = item.findtext(kml+'description','')
        if not name or linked_maps.marker_kind(name)=='parking' or len(coords)!=1 or not description or '<img' not in description.lower():
            continue
        try:
            longitude,latitude = (float(value) for value in (coords[0].text or '').strip().split(',')[:2])
        except ValueError:
            continue
        if not math.isfinite(longitude) or not math.isfinite(latitude) or abs(longitude)>180 or abs(latitude)>90:
            continue
        markup = BeautifulSoup(description,'html.parser')
        images = [image.get('src') or '' for image in markup.find_all('img')]
        if not images:
            continue
        for br in markup.find_all('br'):
            br.replace_with('\n')
        yield {'ordinal':number,'name':name,'point':[longitude,latitude],
               'descriptionSha256':hashlib.sha256(description.encode()).hexdigest()}, images, roster(markup.get_text())


def table_rosters(doc):
    rows = defaultdict(dict)
    ambiguous = set()
    for block in doc['blocks']:
        if block['kind']!='row' or not {'#','Sub Sector','Route Name','Grade','Type'}<=set(block['headers']):
            continue
        fields = table_fields(block)
        scope = place_name(fields['Sub Sector'])
        number = fields['#']
        if number in rows[scope] or fields['Type'].casefold() not in ('single','multipitch'):
            ambiguous.add(scope)
        name = fields['Route Name']
        rows[scope][number] = ('' if name.strip() in ('','?','-') else normalized(name),fields['Grade'])
    return rows,ambiguous


def candidates(root, docs):
    """A named marker's complete route list binds one same-numbered publisher plate in each edition."""
    if len(docs)<2 or len({doc['language'] for doc in docs})!=len(docs):
        return [],[]
    possible, holds = [], []
    indexed_tables = [table_rosters(doc) for doc in docs]
    indexed_galleries = []
    for doc in docs:
        slots = defaultdict(list)
        for block in doc['blocks']:
            if (item:=block.get('galleryItem')) and (listed:=roster(item['caption'])):
                slots[tuple(sorted(listed.items()))].append(block)
        indexed_galleries.append(slots)
    for index,(marker, images, rows) in enumerate(placemarks(root)):
        if index==MAX_DESCRIPTIONS:
            holds.append({'code':'linked_map_topo_description_limit','marker':marker,'limit':MAX_DESCRIPTIONS})
            break
        scope = place_name(marker['name'])
        tables = [table.get(scope) for table,_ in indexed_tables]
        if not rows or not all(tables):
            continue
        if len(images)!=1:
            holds.append({'code':'linked_map_topo_multiple_images','marker':marker,'imageCount':len(images)})
            continue
        if any(scope in ambiguous for _,ambiguous in indexed_tables):
            continue
        if not all({number:value[0] for number,value in table.items()} ==
                   {number:value[0] for number,value in rows.items()} for table in tables):
            holds.append({'code':'linked_map_topo_table_unresolved','marker':marker})
            continue
        galleries = []
        for slots in indexed_galleries:
            matches = slots.get(tuple(sorted(rows.items())),[])
            if len(matches)==1:
                galleries.append(matches[0])
        if len(galleries)!=len(docs):
            holds.append({'code':'linked_map_topo_gallery_unresolved','marker':marker})
            continue
        identity = {(b['galleryItem']['index']+1,b['galleryItem']['slug']) for b in galleries}
        if len(identity)!=1:
            holds.append({'code':'linked_map_topo_gallery_unresolved','marker':marker})
            continue
        slot,slug = next(iter(identity))
        url = images[0]
        if not url.startswith('https://') or len(url)>4096:
            holds.append({'code':'linked_map_topo_unsupported_url','marker':marker,'slot':slot})
            continue
        try:
            if not urlsplit(url).hostname:
                raise ValueError('missing hostname')
            capture.normalized_url(url)
        except (ValueError,capture.CaptureError):
            holds.append({'code':'linked_map_topo_unsupported_url','marker':marker,'slot':slot})
            continue
        possible.append({'marker':marker,'requestedUrl':url,'slot':slot,'slug':slug,
                         'galleryPages':[cited(block,doc) for block,doc in zip(galleries,docs,strict=True)],
                         'routes':[{'number':number,'name':name,'printedGrade':grade,
                                    'tableGrades':sorted({table[number][1] for table in tables})}
                                   for number,(name,grade) in rows.items()]})
    by_slot = defaultdict(list)
    for item in possible:
        by_slot[item['slot']].append(item)
    accepted = []
    for slot,items in sorted(by_slot.items()):
        if len(items)!=1:
            holds.append({'code':'linked_map_topo_competing_markers','slot':slot,
                          'markers':[item['marker'] for item in items[:2]],'count':len(items)})
        else:
            accepted.append(items[0])
    if len(holds)>MAX_HOLDS:
        holds = holds[:MAX_HOLDS]+[{'code':'linked_map_topo_hold_limit','count':len(holds),'limit':MAX_HOLDS}]
    return accepted,holds


def image_frame(data):
    if not 0 < len(data) <= MAX_BYTES:
        raise capture.CaptureError('linked_map_topo_invalid_member_size',3600)
    try:
        with Image.open(BytesIO(data),formats=('JPEG','PNG','WEBP')) as photo:
            w,h = photo.size
            if not 0<w*h<=MAX_PIXELS or getattr(photo,'n_frames',1)!=1:
                raise capture.CaptureError('linked_map_topo_pixel_limit',3600,{'limitPixels':MAX_PIXELS})
            media = Image.MIME[photo.format]
            photo.verify()
    except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError) as error:
        raise capture.CaptureError('linked_map_topo_invalid_image',3600) from error
    return [w,h],media


def checked_image(archive, receipt):
    """Reopen the original bytes and validate the claimed media and native frame."""
    sha = receipt.get('sha256')
    if not isinstance(sha,str) or not SHA256.fullmatch(sha):
        raise ValueError('linked_map_topo_invalid_digest')
    name = 'sha256/'+sha
    member = archive.getinfo(name)
    if type(receipt.get('bytes')) is not int or member.file_size != receipt['bytes'] or not 0 < member.file_size <= MAX_BYTES:
        raise ValueError('linked_map_topo_invalid_member_size')
    data = archive.read(member)
    if hashlib.sha256(data).hexdigest()!=sha:
        raise ValueError('linked_map_topo_original_digest_mismatch')
    try:
        pixels,media = image_frame(data)
    except capture.CaptureError as error:
        raise ValueError(error.code) from error
    if pixels!=receipt.get('pixels') or media!=receipt.get('media'):
        raise ValueError('linked_map_topo_original_frame_mismatch')
    return data


def compare_renditions(attachment, gallery):
    """Measure whole-frame image agreement without reusing any route pixels or coordinates."""
    try:
        with Image.open(BytesIO(attachment)) as left, Image.open(BytesIO(gallery)) as right:
            for image in (left,right):
                if (min(image.size)<128 or image.width*image.height>MAX_PIXELS or
                        getattr(image,'n_frames',1)!=1 or 'A' in image.getbands() or 'transparency' in image.info):
                    return None
            if abs(left.width/left.height/(right.width/right.height)-1)>.003:
                return None
            scale = min(1.,COMPARE_EDGE/max(left.size))
            size = tuple(round(dimension*scale) for dimension in left.size)
            if min(size)<96:
                return None
            attached_frame,gallery_frame = (image.convert('RGB').resize(size,Image.Resampling.BOX) for image in (left,right))
    except (UnidentifiedImageError,OSError,SyntaxError,Image.DecompressionBombError):
        return None
    difference = ImageChops.difference(attached_frame,gallery_frame)
    mean = max(ImageStat.Stat(difference).mean)
    worst_tile = 0.
    for row in range(8):
        for column in range(12):
            box = (column*size[0]//12,row*size[1]//8,(column+1)*size[0]//12,(row+1)*size[1]//8)
            worst_tile = max(worst_tile,*ImageStat.Stat(difference.crop(box)).mean)
    histogram = difference.histogram()
    above32 = max(sum(histogram[channel*256+33:(channel+1)*256])/(size[0]*size[1]) for channel in range(3))
    if mean>4 or worst_tile>8 or above32>.004:
        return None
    return {'method':'whole-rendition-rgb-difference-v1','comparisonPixels':list(size),
            'maximumChannelMean':round(mean,5),'maximumTileChannelMean':round(worst_tile,5),
            'maximumChannelFractionAbove32':round(above32,6)}


def download(url):
    response = capture.fetch(url,image_limit=MAX_BYTES)
    data = response.get('data',b'')
    pixels,media = image_frame(data)
    return {'finalUrl':response['url'],'capturedAt':datetime.now(timezone.utc).isoformat(),
            'sha256':blobs.put(data),'bytes':len(data),'pixels':pixels,'media':media}
