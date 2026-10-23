"""Small shared contract for engine parser repair and isolated verification.

This initial bridge restores the existing candidate extractor's improvement
path. Other components need their own source-bound evaluator before admission.
"""
import ast
import hashlib
import re
from pathlib import Path

IMPLEMENTATION = 'workers/ingestion/src/climbing_ingest_worker/candidates.py'
VERSION = 'workers/ingestion/src/climbing_ingest_worker/parser_version.py'
ALLOWED = frozenset((IMPLEMENTATION, VERSION))
MAX_BYTES = 1024 * 1024
SCHEMA = {'type': 'object', 'additionalProperties': False, 'required': ['baseCommit', 'files'],
          'properties': {'baseCommit': {'type': 'string'}, 'files': {'type': 'array', 'items': {
              'type': 'object', 'additionalProperties': False, 'required': ['path', 'beforeSha256', 'replacements'],
              'properties': {'path': {'type': 'string'}, 'beforeSha256': {'type': 'string'},
                             'replacements': {'type':'array','minItems':1,'maxItems':30,'items':{
                                 'type':'object','additionalProperties':False,'required':['before','after'],
                                 'properties':{'before':{'type':'string','minLength':1},'after':{'type':'string'}}}}}}}}}


def version(contents):
    tree = ast.parse(contents)
    values = [node.value.value for node in tree.body if isinstance(node, ast.Assign)
              and any(isinstance(t, ast.Name) and t.id == 'DETERMINISTIC_PARSER_VERSION' for t in node.targets)
              and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)]
    if len(values) != 1 or not values[0].strip():
        raise ValueError('parser_version_invalid')
    return values[0]


def pure_parser(contents):
    """Keep this narrow parser component free of runtime/credential access.

    This is a capability restriction in addition to isolated execution and
    regression tests, not a substitute for either boundary.
    """
    tree=ast.parse(contents)
    imports={'typing':{'Any'},'__future__':{'annotations'},'parser_types':{'IngestionJob','PageArtifact'}}
    denied={'eval','exec','open','compile','globals','locals','vars','setattr','delattr','input','breakpoint','help'}
    for node in ast.walk(tree):
        if isinstance(node,ast.Import) and any(a.name not in {'re','unicodedata'} for a in node.names):
            raise ValueError('parser_patch_capability_not_allowed')
        if isinstance(node,ast.ImportFrom) and (node.module not in imports or any(a.name not in imports[node.module] for a in node.names) or
                (node.level!=1 if node.module=='parser_types' else node.level!=0)):
            raise ValueError('parser_patch_capability_not_allowed')
        if isinstance(node,ast.Attribute) and node.attr.startswith('_'):
            raise ValueError('parser_patch_capability_not_allowed')
        if isinstance(node,ast.Name) and (node.id.startswith('__') or node.id in denied):
            raise ValueError('parser_patch_capability_not_allowed')
        if isinstance(node,ast.Call) and isinstance(node.func,ast.Name) and node.func.id=='getattr':
            if len(node.args)<2 or not isinstance(node.args[1],ast.Constant) or node.args[1].value!='sourcePageId':
                raise ValueError('parser_patch_capability_not_allowed')


def replacements(payload, request):
    import jsonschema
    jsonschema.validate(payload, SCHEMA)
    if payload['baseCommit'] != request['baseCommit']:
        raise ValueError('parser_patch_stale_base')
    files = payload['files']
    paths = [f['path'] for f in files]
    if set(paths) != ALLOWED or len(paths) != len(ALLOWED):
        raise ValueError('parser_patch_paths_invalid')
    if sum(len(edit[key].encode()) for f in files for edit in f['replacements'] for key in ('before','after')) > MAX_BYTES:
        raise ValueError('parser_patch_too_large')
    contents={}
    for item in files:
        source = request['sourceFiles'][item['path']]
        if item['beforeSha256'] != hashlib.sha256(source.encode()).hexdigest():
            raise ValueError('parser_patch_stale_file')
        changed=source
        for edit in item['replacements']:
            if changed.count(edit['before'])!=1 or edit['before']==edit['after']:
                raise ValueError('parser_patch_ambiguous_edit')
            changed=changed.replace(edit['before'],edit['after'],1)
        ast.parse(changed)
        pure_parser(changed)
        contents[item['path']]=changed
    changed = {path for path,value in contents.items() if value != request['sourceFiles'][path]}
    if IMPLEMENTATION not in changed:
        raise ValueError('parser_patch_no_change')
    new_version = version(contents[VERSION])
    previous=version(request['sourceFiles'][VERSION])
    before=re.fullmatch(r'worker-heuristic-v([0-9]+)',previous)
    after=re.fullmatch(r'worker-heuristic-v([0-9]+)',new_version)
    if not before or not after or int(after[1])!=int(before[1])+1:
        raise ValueError('parser_version_not_advanced')
    return contents


def validate(payload,request):
    new_version=version(replacements(payload,request)[VERSION])
    return new_version


def apply(payload, request, worktree):
    """Exact existing files only; fixtures and test expectations are protected."""
    contents=replacements(payload, request)
    worktree = Path(worktree).resolve(strict=True)
    for item in payload['files']:
        path = worktree / item['path']
        if (path.is_symlink() or not path.is_file() or path.resolve(strict=True) != path
                or path.stat().st_nlink != 1):
            raise ValueError('parser_patch_path_unsafe')
        if path.read_text() != request['sourceFiles'][item['path']]:
            raise ValueError('parser_patch_worktree_changed')
    for item in payload['files']:
        (worktree / item['path']).write_text(contents[item['path']])
