"""Find a publisher's printed access map in an original gallery illustration."""
import csv
import io
import re
import subprocess
from collections import defaultdict

from PIL import Image

from rockingest_engine.web_sector_reading import normalized, place_name
from read_website_photos import body


def printed_access_map(archive, plate, places):
    g = plate["gallery"]
    if not re.search(r"\b(?:croqui|mapa|map|sketch)\b", g["title"]+" "+g["caption"], re.I):
        return None
    names = [name for name in places if " "+place_name(name)+" " in " "+normalized(g["title"])+" "]
    if len(names) != 1:
        return None
    raw = body(archive, plate["original"]["original"])
    call = subprocess.run(["tesseract","stdin","stdout","-l","eng","--psm","11","tsv"],
                          input=raw,capture_output=True,check=True,timeout=35)
    lines = defaultdict(list)
    for r in csv.DictReader(io.StringIO(call.stdout.decode()), delimiter="\t"):
        if r["level"] == "5" and r["text"].strip():
            lines[r["block_num"],r["par_num"],r["line_num"]].append(r)
    text = " ".join(r["text"] for line in lines.values() for r in line)
    if place_name(names[0]) not in normalized(text):
        return None
    for words in lines.values():
        heading = normalized(" ".join(r["text"] for r in words))
        if heading not in ("mapa de acesso","access map","approach map"):
            continue
        bounds = [(int(r["left"]),int(r["top"]),int(r["width"]),int(r["height"])) for r in words]
        with Image.open(io.BytesIO(raw)) as im:
            left=max(0,min(x for x,y,w,h in bounds)-8); top=max(0,min(y for x,y,w,h in bounds)-8)
            right=min(im.width,max(x+w for x,y,w,h in bounds)+8); bottom=min(im.height,max(y+h for x,y,w,h in bounds)+8)
            buf=io.BytesIO()
            im.crop((left,top,right,bottom)).save(buf,"PNG")
        check = subprocess.run(["tesseract","stdin","stdout","-l","eng","--psm","7"],
                               input=buf.getvalue(),capture_output=True,check=True,timeout=15)
        if normalized(check.stdout.decode()) == heading:
            return {"subsector":names[0],"title":g["title"],"heading":heading,"headingPixelBox":[left,top,right,bottom],
                    "originalSha256":plate["original"]["original"],"slot":plate["reading"]["slot"]}
    return None
