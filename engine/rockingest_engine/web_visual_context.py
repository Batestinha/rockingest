"""Bounded visual context for organizing captured media, never new source facts."""
import io
import math

from PIL import Image, ImageDraw, ImageFont, ImageOps

from . import blobs

RECIPE = 'captured-planning-images-v1'


def sheets(items):
    """Include every image in at most sixteen labeled overview attachments.

    Normal captures use six large previews per sheet. Very large galleries use
    denser sheets; detailed line/label interpretation still uses original images
    in the later extraction stage, not these organizational previews.
    """
    if not items:
        return []
    per_sheet = max(6, math.ceil(len(items) / 16))
    columns = max(2, math.ceil(math.sqrt(per_sheet * 2 / 3)))
    rows = math.ceil(per_sheet / columns)
    width, height = min(2400, columns * 800), min(2400, rows * 640)
    cell_w, cell_h = width // columns, height // rows
    font = ImageFont.load_default(size=min(24, max(10, cell_h // 16)))
    output = []
    for start in range(0, len(items), per_sheet):
        canvas = Image.new('RGB', (width, height), 'white')
        draw = ImageDraw.Draw(canvas)
        for position, item in enumerate(items[start:start + per_sheet]):
            x, y = position % columns * cell_w, position // columns * cell_h
            draw.text((x + 8, y + 8), f"Image {start + position + 1}", fill='black', font=font)
            with Image.open(io.BytesIO(blobs.read(item['imageBlob']))) as original:
                preview = ImageOps.exif_transpose(original).convert('RGB')
                preview.thumbnail((cell_w - 16, cell_h - 48), Image.Resampling.LANCZOS)
                canvas.paste(preview, (x + (cell_w - preview.width) // 2, y + 40 + (cell_h - 48 - preview.height) // 2))
        data = io.BytesIO()
        canvas.save(data, format='JPEG', quality=85)
        output.append(blobs.put(data.getvalue()))
    return output


def build(db, version_id, content):
    urls = list(dict.fromkeys(url for block in content['blocks'] for url in block.get('assets', [])))
    rows = db.execute('''SELECT u.input_key AS url,p.image_blob,u.receipt FROM units u
        LEFT JOIN pages p ON p.unit_id=u.id WHERE u.version_id=%s AND u.kind='asset'
        AND u.input_key=ANY(%s)''', (version_id, urls)).fetchall() if urls else []
    db.commit()  # Decode, resize and fsync only after releasing the read transaction.
    assets = {row['url']: row for row in rows}
    items, by_image, choices = [], {}, []
    for block in content['blocks']:
        for url in block.get('assets', []):
            asset = assets.get(url)
            if asset and (asset['receipt'] or {}).get('pdf'):
                choices.append({'block': block['key'], 'url': url})
                continue
            # An asset that settled without an image (a vector icon, a video in an <img>) has nothing to show the
            # planner: it was retried hourly as missing (Escala25, 2026-11-12).
            if asset and (asset['receipt'] or {}).get('skipped') and not asset['image_blob']:
                continue
            if not asset or not asset['image_blob']:
                raise ValueError('guidebook_asset_missing')
            sha = asset['image_blob']
            if sha not in by_image:
                item = {'image': len(items) + 1, 'imageBlob': sha, 'blocks': [], 'urls': []}
                items.append(item); by_image[sha] = item
            item = by_image[sha]
            if block['key'] not in item['blocks']: item['blocks'].append(block['key'])
            if url not in item['urls']: item['urls'].append(url)
    return {'recipe': RECIPE, 'images': items, 'sheets': sheets(items), 'pdfChoices': choices}
