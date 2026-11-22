"""A parsed owner snapshot shared read-only between the completions of one cache entry (19d, 2026-11-22).

Each completion parsed Cabo da Roca's 13.3 MB snapshot again (0.73 s, 39 MiB). One parse per cache entry is shared
instead, as containers that refuse every change: a reader that wrote into it would change every later completion's
input, so it fails loudly instead. A deep copy is an ordinary, writable one (copy.deepcopy), so code that takes the
owner's values into its own records keeps working on its own copy.
"""
import copy
import json

REFUSED = 'owner_snapshot_is_shared_read_only'


def _refuse(self, *args, **kwargs):
    raise TypeError(REFUSED)


class FrozenDict(dict):
    __slots__ = ()
    __setitem__ = __delitem__ = update = pop = popitem = setdefault = clear = __ior__ = _refuse

    def __copy__(self):
        return dict(self)

    def __deepcopy__(self, memo):
        return {key: copy.deepcopy(value, memo) for key, value in self.items()}

    def __reduce_ex__(self, protocol):
        return (dict, (dict(self),))


class FrozenList(list):
    __slots__ = ()
    append = extend = insert = remove = pop = clear = sort = reverse = _refuse
    __setitem__ = __delitem__ = __iadd__ = __imul__ = _refuse

    def __copy__(self):
        return list(self)

    def __deepcopy__(self, memo):
        return [copy.deepcopy(value, memo) for value in self]

    def __reduce_ex__(self, protocol):
        return (list, (list(self),))


def _list(values):
    return FrozenList(_list(v) if type(v) is list else v for v in values)


def _object(pairs):
    return FrozenDict((key, _list(value) if type(value) is list else value) for key, value in pairs.items())


def frozen(text):
    """The JSON text parsed into read-only containers (nested objects are frozen bottom-up by the decoder)."""
    value = json.loads(text, object_hook=_object)
    return _list(value) if type(value) is list else value
