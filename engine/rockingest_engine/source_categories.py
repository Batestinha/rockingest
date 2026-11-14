"""Editable source organisation, independent of processing and approved climbing facts."""
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request

from .db import audit, connect

router = APIRouter()
MAX_CATEGORIES = 200
MAX_ASSIGNMENTS = 50


def reject(code, message, status=400):
    raise HTTPException(status, {'error': code, 'message': message})


def present(row):
    return {'id': str(row['id']), 'name': row['name'], 'description': row['description'],
            'position': row['position'], 'archived': row['archived'], 'revision': row['revision']}


def catalog(db):
    return [present(row) for row in db.execute('SELECT * FROM source_categories ORDER BY position,lower(name),id').fetchall()]


def category_input(body):
    if not isinstance(body, dict) or set(body) != {'name', 'description', 'position', 'archived', 'expectedRevision'}:
        reject('invalid_category', 'Provide the category name, description, order, archive state and revision.')
    if not isinstance(body['name'], str) or not 1 <= len(body['name'].strip()) <= 80:
        reject('invalid_category_name', 'Category names must contain between 1 and 80 characters.')
    if not isinstance(body['description'], str) or len(body['description'].strip()) > 500:
        reject('invalid_category_description', 'Category descriptions must be at most 500 characters.')
    if type(body['position']) is not int or not 0 <= body['position'] <= 10000 or type(body['archived']) is not bool:
        reject('invalid_category', 'Choose a valid category order and archive state.')
    revision = body['expectedRevision']
    if revision is not None and (type(revision) is not int or revision < 1):
        reject('invalid_category_revision', 'A saved category revision is required.')
    return {**body, 'name': body['name'].strip(), 'description': body['description'].strip()}


def save(db, actor, category_id, body):
    value = category_input(body)
    # Serialise these rare edits, including the name uniqueness check and catalog bound.
    db.execute("SELECT pg_advisory_xact_lock(hashtext('rockingest-source-categories'))")
    current = db.execute('SELECT * FROM source_categories WHERE id=%s', (category_id,)).fetchone()
    fields = ('name', 'description', 'position', 'archived')
    if current and all(current[key] == value[key] for key in fields):
        return present(current)  # Retried saves do not write WAL or audit entries.
    if (current is None and value['expectedRevision'] is not None) or (current and current['revision'] != value['expectedRevision']):
        reject('category_changed', 'This category changed. Reload it before saving.', 409)
    if db.execute('SELECT id FROM source_categories WHERE lower(name)=lower(%s) AND id<>%s', (value['name'], category_id)).fetchone():
        reject('category_name_exists', 'A category with this name already exists.', 409)
    if current is None:
        if db.execute('SELECT count(*) AS n FROM source_categories').fetchone()['n'] >= MAX_CATEGORIES:
            reject('category_limit', 'The category limit has been reached.', 409)
        row = db.execute('''INSERT INTO source_categories(id,name,description,position,archived)
            VALUES(%s,%s,%s,%s,%s) RETURNING *''', (category_id, *(value[key] for key in fields))).fetchone()
    else:
        row = db.execute('''UPDATE source_categories SET name=%s,description=%s,position=%s,archived=%s,
            revision=revision+1 WHERE id=%s RETURNING *''', (*(value[key] for key in fields), category_id)).fetchone()
    result = present(row)
    audit(db, actor, 'source_category.saved', category_id, result)
    return result


def ids(value):
    if not isinstance(value, list) or len(value) > MAX_ASSIGNMENTS or any(not isinstance(item, str) for item in value):
        reject('invalid_category_ids', 'Choose up to 50 categories.')
    try:
        result = [str(UUID(item)) for item in value]
    except ValueError:
        reject('invalid_category_ids', 'Choose categories from the list.')
    if len(set(result)) != len(result):
        reject('invalid_category_ids', 'Choose each category only once.')
    return sorted(result)


def assignments(db, source_id, *, lock=False):
    row = db.execute('SELECT id FROM sources WHERE id=%s AND retired_at IS NULL' + (' FOR UPDATE' if lock else ''), (source_id,)).fetchone()
    if not row:
        reject('source_not_found', 'Source not found.', 404)
    selected = db.execute('SELECT category_id FROM source_category_assignments WHERE source_id=%s ORDER BY category_id', (source_id,)).fetchall()
    return {'sourceId': str(source_id), 'categoryIds': [str(row['category_id']) for row in selected]}


def assign(db, actor, source_id, body):
    if not isinstance(body, dict) or set(body) != {'categoryIds', 'expectedCategoryIds'}:
        reject('invalid_category_assignment', 'Provide the selected categories and their previous selection.')
    selected, expected = ids(body['categoryIds']), ids(body['expectedCategoryIds'])
    # Match the catalog edit lock order: archive and assignment cannot race.
    db.execute("SELECT pg_advisory_xact_lock(hashtext('rockingest-source-categories'))")
    current = assignments(db, source_id, lock=True)['categoryIds']
    manual = db.execute('SELECT categories_manual FROM sources WHERE id=%s', (source_id,)).fetchone()['categories_manual']
    if selected == current and manual:
        return {'sourceId': str(source_id), 'categoryIds': current}
    # A human choice supersedes an automatic result, including one that arrived
    # after the editor loaded. Conflicting human edits still require a reload.
    if selected != current and expected != current and manual:
        reject('source_categories_changed', 'The categories for this source changed. Reload them before saving.', 409)
    available = {str(row['id']): row for row in db.execute('SELECT id,archived FROM source_categories WHERE id=ANY(%s::uuid[])', (selected,)).fetchall()}
    if any(category not in available or available[category]['archived'] and category not in current for category in selected):
        reject('category_unavailable', 'A selected category is missing or archived. Reload the category list.', 409)
    if not manual:
        db.execute('UPDATE sources SET categories_manual=true WHERE id=%s', (source_id,))
    removed, added = sorted(set(current) - set(selected)), sorted(set(selected) - set(current))
    if removed:
        db.execute('DELETE FROM source_category_assignments WHERE source_id=%s AND category_id=ANY(%s::uuid[])', (source_id, removed))
    if added:
        db.execute('''INSERT INTO source_category_assignments(source_id,category_id,assigned_by)
            SELECT %s,id,%s FROM unnest(%s::uuid[]) AS id''', (source_id, actor, added))
    audit(db, actor, 'source.categories', source_id, {'before': current, 'after': selected, 'mode': 'manual'})
    return {'sourceId': str(source_id), 'categoryIds': selected}


def decorate(db, items):
    """Fresh membership on cached rows: category edits never rebuild extraction progress."""
    if not items:
        return []
    selected = {item['sourceId']: [] for item in items}
    for row in db.execute('''SELECT source_id,category_id FROM source_category_assignments
            WHERE source_id=ANY(%s::uuid[]) ORDER BY category_id''', (list(selected),)).fetchall():
        selected[str(row['source_id'])].append(str(row['category_id']))
    return [{**item, 'categoryIds': selected[item['sourceId']]} for item in items]


def family_matches(rows, category):
    if category is None:
        return True
    if category == 'uncategorised':
        return any(not row['categoryIds'] for row in rows)
    return any(category in row['categoryIds'] for row in rows)


def counts(families, categories):
    return {key: sum(family_matches(rows, key) for rows in families)
            for key in ['uncategorised', *(category['id'] for category in categories)]}


@router.get('/source-categories')
def list_categories():
    with connect() as db:
        return {'items': catalog(db)}


@router.put('/source-categories/{category_id}')
async def save_category(category_id: UUID, request: Request):
    body = await request.json()
    with connect() as db:
        return save(db, request.headers['x-engine-actor'], category_id, body)


@router.get('/sources/{source_id}/categories')
def source_categories(source_id: UUID):
    with connect() as db:
        return assignments(db, source_id)


@router.put('/sources/{source_id}/categories')
async def save_assignments(source_id: UUID, request: Request):
    body = await request.json()
    with connect() as db:
        return assign(db, request.headers['x-engine-actor'], source_id, body)
