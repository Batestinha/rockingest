"""Printed notes that guides append to a problem's name, kept apart from the name.

Guides print how a problem starts or runs beside its name: "Tou a ver CS" (CS: começa sentado, sit start), "Sai da
Toca (trav)", "Atrasado eu Desc. CS". The note is not the name: the same problem in another guide is "Tou a ver"
(user decision 2026-11-10, for every guide). A note becomes a characteristic where Rockexplorer has one, and the
printed text always stays as source evidence.
"""
import re

# (pattern, characteristic key or None, meaning, allowed bare). A note is recognised only as the name's last word(s);
# words that are also ordinary name words ("sentado", "direita") count only in brackets, or not at all.
NOTES = (
    (r'c\.?\s?s\.?|s\.?\s?s\.?|sit\s?start|come[cç]a\s+sentad[oa]', 'SIT_START', 'sit start', True),
    (r'sit|sentad[oa]', 'SIT_START', 'sit start', False),
    (r'trav\.?|travessia|traverse', 'TRAVERSE', 'traverse', False),
    (r'trav\.', 'TRAVERSE', 'traverse', True),
    # "Desc." is "desconhecido" (unknown): Portuguese tables print it in empty name and grade cells ("5 Desc. Desc.",
    # Penoita p25), so it is a placeholder, not a characteristic (sidecar-da, 2026-11-10). "descida" is a descent.
    (r'desc\.', None, 'unknown (desconhecido)', True),
    (r'desc\.?', None, 'unknown (desconhecido)', False),
    (r'descida', None, 'descent', False),
)
_BARE = '|'.join(f'(?:{pattern})' for pattern, _, _, bare in NOTES if bare)
_ANY = '|'.join(f'(?:{pattern})' for pattern, _, _, _ in NOTES)
# One trailing note, in brackets or (when allowed) bare, after a space; repeated so "Desc. CS" splits into two notes.
TRAILING = re.compile(rf'\s+(?:\((?P<bracketed>{_ANY})\)|(?P<bare>{_BARE}))\s*$', re.I)
# A name never loses its last word: a name that is only notes stays as printed.
MINIMUM_WORDS = 1


def _sentence_stop(name):
    """A final full stop after an ordinary word ("Liga dos Últimos."), not an acronym (N.A.T.O.), an ellipsis or a note (Desc.)."""
    if not name.endswith('.') or name.endswith('..') or name[:-1].rstrip().endswith('…'):
        return False
    last = name.split()[-1]
    return last.count('.') == 1 and len(last) > 2 and not re.fullmatch(_BARE, last, re.I)


def _meaning(text):
    for pattern, key, meaning, _ in NOTES:
        if re.fullmatch(pattern, text.strip(), re.I):
            return key, meaning
    return None, None


def split_name_notes(name):
    """(clean name, [notes]) where each note is {'printed', 'characteristic', 'meaning'}; notes in printed order."""
    if not isinstance(name, str):
        return name, []
    clean, notes = name.strip(), []
    while True:
        trimmed = clean[:-1].rstrip() if _sentence_stop(clean) else clean
        match = TRAILING.search(trimmed)
        if not match or len(trimmed[:match.start()].split()) < MINIMUM_WORDS:
            if trimmed != clean and trimmed:
                clean = trimmed  # a trailing full stop is punctuation, not part of the name
            break
        printed = (match.group('bracketed') or match.group('bare')).strip()
        key, meaning = _meaning(printed)
        notes.insert(0, {'printed': printed, 'characteristic': key, 'meaning': meaning})
        clean = trimmed[:match.start()].rstrip(' ,;-–')
    return clean, notes
