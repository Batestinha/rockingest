#!/usr/bin/env python3
"""Run the existing frozen website readers inside the fixed measurement sandbox."""
from contextlib import redirect_stdout
import json
from pathlib import Path
import runpy
import sys

URI = 'https://www.cabodaroca.pt/sectores/ravina-do-abrigo'
MAX_FILE = 6*1024*1024


def measure(last):
    root = Path('/scratch')
    catalogue = root/'catalogue.json'
    photos = root/'photos'
    with redirect_stdout(sys.stderr):
        sys.argv = ['read_sector_website.py','/source/edition.zip',URI,str(catalogue)]
        runpy.run_path('/app/scripts/qualification/read_sector_website.py',run_name='__main__')
        sys.argv = ['read_website_photos.py','/source/edition.zip',URI,str(photos),'--first','1','--last',str(last)]
        runpy.run_path('/app/scripts/qualification/read_website_photos.py',run_name='__main__')

    def read(path):
        with path.open('rb') as stream:
            raw = stream.read(MAX_FILE+1)
        if len(raw)>MAX_FILE:
            raise ValueError('raw website reading limit')
        return json.loads(raw)

    result = {'catalogue':read(catalogue),'photos':[read(photos/f'slot-{i:02d}.json') for i in range(1,last+1)]}
    print(json.dumps(result,ensure_ascii=False,separators=(',',':'),allow_nan=False))


if __name__=='__main__':
    sys.path.insert(0,'/app/scripts/qualification')
    measure(int(sys.argv[1]))
