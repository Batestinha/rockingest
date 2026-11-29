"""Read the published catalogue of a Wix Pro Gallery bound to the visible page."""
import json
import re
from urllib.parse import unquote, urlsplit

MEDIA_ORIGIN = "https://static.wixstatic.com/media/"
IMAGE_SLUG = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._~-]{0,240}\.(?:jpe?g|png|webp|avif|gif)", re.I)


def media_slug(url):
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc != "static.wixstatic.com" or not parts.path.startswith("/media/"):
        return None
    slug = unquote(parts.path[len("/media/"):].split("/", 1)[0])
    return slug if IMAGE_SLUG.fullmatch(slug) else None


def _collections(document):
    data = document.get("appsWarmupData", {}).get("dataBinding", {}).get("dataStore", {})
    for collection, records in data.get("recordsByCollectionId", {}).items():
        for record_id, record in records.items():
            if not isinstance(record, dict):
                continue
            for field, items in record.items():
                if isinstance(items, list) and items and isinstance(items[0], dict) and "slug" in items[0]:
                    yield [collection, record_id, field], items


def _visible_images(component):
    visible = {}
    for item in component.select('[data-hook="item-container"][data-idx]'):
        image = item.select_one('img[data-hook="gallery-item-image-img"][src]')
        if image is None:
            continue
        if not re.fullmatch(r"[0-9]{1,6}", item["data-idx"]):
            raise ValueError("website_gallery_invalid_index")
        index = int(item["data-idx"])
        slug = media_slug(image["src"])
        if not slug:
            continue
        if index in visible and visible[index][0] != slug:
            raise ValueError("website_gallery_conflicting_placement")
        visible[index] = (slug, image)
    return visible


def _source_items(items, visible, binding, component_id):
    source = []
    for index, item in enumerate(items):
        slug = item.get("slug", "") if isinstance(item, dict) else ""
        if (not isinstance(slug, str) or not IMAGE_SLUG.fullmatch(slug)
                or item.get("type") != "image"
                or not str(item.get("src", "")).startswith("wix:image://v1/" + slug + "/")):
            raise ValueError("website_gallery_unresolved_item")
        title, caption = item.get("title") or "", item.get("description") or ""
        if not isinstance(title, str) or not isinstance(caption, str):
            raise ValueError("website_gallery_invalid_caption")
        source.append({"componentId": component_id, "binding": binding, "index": index, "slug": slug,
                       "title": title, "caption": caption, "declaredUrl": MEDIA_ORIGIN + slug,
                       "renderedImage": visible[index][1] if index in visible else None})
    return source


def bound_galleries(soup, root):
    components = root.select('.pro-gallery[id^="pro-gallery-container-"]')
    source = soup.find("script", id="wix-warmup-data", type="application/json")
    if not components or not source or not source.string:
        return {}
    document = json.loads(source.string)
    collections = list(_collections(document))
    result = {}
    for component in components:
        visible = _visible_images(component)
        if not visible:
            continue
        # A CMS cache can contain other pages. Bind the ordered gallery to all
        # the displayed items at their exact indices before accepting its tail.
        matches = [(binding, items) for binding, items in collections
                   if all(i < len(items) and isinstance(items[i], dict) and items[i].get("slug") == slug
                          for i, (slug, _) in visible.items())]
        if len(matches) > 1:
            raise ValueError("website_gallery_ambiguous_binding")
        if matches:
            binding, items = matches[0]
            result[id(component)] = _source_items(items, visible, binding, component["id"])
    return result
