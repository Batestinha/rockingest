"""Bind a whole website gallery occurrence to its actual Catalog JPEG."""
import re
from uuid import UUID

from psycopg.types.json import Jsonb

from . import blobs, climb_assets
from .db import stable_id
from .fact_revisions import wire_digest


KIND = 'foreground_gallery_catalog_photo'
RECIPE = 'catalog-whole-gallery-jpeg-v1'
MAX_BYTES = 32 * 1024**2
HEX = re.compile(r'[a-f0-9]{64}\Z')


def sha256(value):
    return isinstance(value,str) and HEX.fullmatch(value) is not None


def registered_input(db, version, section, view):
    if (not section or view.get('panel') or type(view.get('slot')) is not int or view['slot']<=0 or
            not sha256(view.get('originalSha256')) or not sha256(version.get('sha256'))):
        return None
    try:
        occurrence = view['galleryFrame']
        page_id = str(UUID(occurrence['pageId']))
    except (AttributeError,TypeError,KeyError,ValueError):
        return None
    page = db.execute('''SELECT p.id,p.number,p.url,p.sha256,p.blob,p.image_blob,p.width,p.height,
                                u.input AS registration_input,u.receipt AS registration
         FROM pages p JOIN units u ON u.id=p.unit_id AND u.kind='foreground_photo_check'
           AND u.version_id=p.version_id AND u.completed_at IS NOT NULL AND u.error_code IS NULL
         JOIN versions v ON v.id=p.version_id AND v.current AND v.original_blob=v.sha256
         WHERE p.id=%s AND p.version_id=%s AND v.source_id=%s AND v.sha256=%s AND p.sha256=%s''',
        (page_id,version['id'],version['source_id'],version['sha256'],view['originalSha256'])).fetchone()
    if (not page or not all(type(page[k]) is int and page[k]>0 for k in ('number','width','height')) or
            page['width']*page['height']>80_000_000):
        return None
    original,frame = page['sha256'],page['image_blob']
    registration = page['registration'] or {}
    expected = {'pageId':page_id,'page':page['number'],'stagedFrameSha256':frame,'sourceUrl':page['url']}
    if (occurrence!=expected or not sha256(original) or not sha256(frame) or page['blob']!=original or not page['url'] or
            not isinstance(registration,dict) or page['registration_input']!={'url':page['url']} or
            any(registration.get(k)!=value for k,value in
                {'originalSha256':original,'imageSha256':frame,'sourceUrl':page['url']}.items()) or
            ('gallerySlot' in registration and registration['gallerySlot']!=view['slot']) or
            registration.get('sectorUrl') not in (None,section)):
        return None
    return {'recipe':RECIPE,'section':section,'sourceArchiveSha256':version['sha256'],
            'pageId':page_id,'page':page['number'],'slot':view['slot'],'sourceUrl':page['url'],
            'originalPhotoSha256':original,'stagedFrameSha256':frame,'crop':None,
            'width':page['width'],'height':page['height']}


def projection_key(version,basis):
    return stable_id(version['id'],KIND,wire_digest(basis))


def projection_unit(db,version,basis):
    return db.execute('''SELECT input,receipt,completed_at,error_code FROM units
        WHERE id=%s AND version_id=%s AND kind=%s''',
        (projection_key(version,basis),version['id'],KIND)).fetchone()


def projected_asset(db, unit, basis):
    if not (unit and unit['completed_at'] and not unit['error_code'] and unit['input']==basis):
        return None
    proof = unit['receipt'] or {}
    if not isinstance(proof,dict):
        return None
    projected = proof.get('sha256')
    if not (sha256(projected) and proof.get('assetId')==climb_assets.asset_id(projected) and
            proof.get('crop') is None and (proof.get('width'),proof.get('height'))==(basis['width'],basis['height']) and
            type(proof.get('byteSize')) is int and 0<proof['byteSize']<=MAX_BYTES):
        return None
    asset = db.execute('''SELECT sha256,image_blob,width,height,mime_type,receipt FROM climb_media_assets
        WHERE asset_id=%s''',(proof['assetId'],)).fetchone()
    if not asset or (asset['sha256'],asset['image_blob'],asset['mime_type'],asset['width'],asset['height'])!=(
            projected,projected,'image/jpeg',basis['width'],basis['height']):
        return None
    try:
        if blobs.path(projected).stat().st_size!=proof['byteSize']:
            return None
    except OSError:
        return None
    return proof,asset['receipt']


def prepare(db,version,section,view,rendered):
    """Commit exact raster lineage before the ordinary asset-staging pass."""
    basis = registered_input(db,version,section,view)
    if not basis:
        return None
    unit = projection_unit(db,version,basis)
    if not unit:
        frame = basis['stagedFrameSha256']
        try:
            if not 0<blobs.path(frame).stat().st_size<=MAX_BYTES:
                return None
            proof = climb_assets.render_photo_asset(db,version['id'],{'image_blob':frame},None,None,rendered)
        except RuntimeError as error:
            if str(error)!='evidence_integrity_failure':
                raise
            return None
        if (proof['width'],proof['height'])!=(basis['width'],basis['height']) or proof['byteSize']>MAX_BYTES:
            return None
        db.execute('''INSERT INTO units(id,version_id,kind,input_key,input,receipt,completed_at)
                      VALUES(%s,%s,%s,%s,%s,%s,now()) ON CONFLICT DO NOTHING''',
                   (projection_key(version,basis),version['id'],KIND,wire_digest(basis),Jsonb(basis),Jsonb(proof)))
        unit = projection_unit(db,version,basis)
    if not (current:=projected_asset(db,unit,basis)):
        return None
    proof,_grant = current
    key = (basis['stagedFrameSha256'],None,None)
    if key in rendered and rendered[key]!=proof:
        return None
    rendered[key] = proof
    return proof['assetId']


def registered_frame(db,version,section,view):
    """Reopen the occurrence and the Catalog's exact byte/size receipt."""
    basis = registered_input(db,version,section,view)
    if not basis or not (current:=projected_asset(db,projection_unit(db,version,basis),basis)):
        return None
    proof,grant = current
    expected = {'schemaVersion':1,'contract':'rocksuite.photo-asset.receipt.v1','assetId':proof['assetId'],
                'sha256':proof['sha256'],'width':proof['width'],'height':proof['height'],
                'mimeType':'image/jpeg','byteSize':proof['byteSize']}
    if (not isinstance(grant,dict) or any(grant.get(key)!=value for key,value in expected.items()) or
            grant.get('receiptSha256')!=wire_digest({k:v for k,v in grant.items() if k!='receiptSha256'})):
        return None
    return {**{k:basis[k] for k in ('pageId','page','originalPhotoSha256','sourceUrl')},
            'projectedPhotoSha256':proof['sha256'],'catalogAssetId':proof['assetId'],
            'catalogReceiptSha256':grant['receiptSha256']}
