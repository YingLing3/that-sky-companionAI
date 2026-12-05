"""Merge only the T116 rows into the installed Android name table.

The table is build-/data-pack-specific. Never install the sidecar AS catalog.json.
Optional packaging: python t116_catalog.py original/catalog.json staging/catalog.json
"""
import json
import os
from pathlib import Path
import tempfile
import unicodedata


def _norm(value):
    return "".join(unicodedata.normalize("NFKC", str(value)).split()).casefold()


def merge_catalog(doc):
    if not isinstance(doc, dict) or not isinstance(doc.get("emotes"), dict):
        raise ValueError("T116: expected an existing Android emote catalog")
    rows = json.loads(Path(__file__).with_name("catalog.t116.merge.json").read_text(encoding="utf-8"))
    emotes = dict(doc["emotes"])
    ground = rows["emotes"]["坐姿"]
    reserved = {_norm(k) for k in ["坐姿",*ground["aliases"]]}
    # Rename by stable EN; retain this Android data pack's animations, effects,
    # durations and any Android-only aliases. Never substitute server Wallow data.
    wallows = [name for name, row in emotes.items()
               if isinstance(row,dict) and _norm(row.get("en","")) == "wallow"]
    if len(wallows)>1 or (wallows and "打滚" in emotes and wallows[0]!="打滚"):
        raise ValueError("T116: 打滚/Wallow collides with another local row")
    if wallows:
        original=wallows[0]
        entry = dict(emotes.pop(original))
        aliases = []
        seen = {_norm("打滚"), *reserved}
        for name in [original,*entry.get("aliases",[]),"旧躺平","wallow"]:
            norm = _norm(name)
            if norm and norm not in seen:
                aliases.append(name)
                seen.add(norm)
        entry["aliases"]=aliases
        emotes["打滚"]=entry
    if "坐姿" in emotes and _norm(emotes["坐姿"].get("en","")) != "groundsit":
        raise ValueError("T116: 坐姿 collides with another local row")
    emotes["坐姿"] = {**emotes.get("坐姿",{}),**ground}
    games = dict(doc.get("minigames",{}))
    for name,row in rows["minigames"].items():
        previous=games.get(name,{})
        if "en" in previous and _norm(previous["en"])!=_norm(row["en"]):
            raise ValueError("T116: conflicting minigame: "+name)
        games[name]={**previous,**row}
    return {**doc,"emotes":emotes,"minigames":games}


if __name__=="__main__":
    import argparse
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("base",type=Path)
    p.add_argument("output",type=Path)
    a=p.parse_args()
    if a.base.resolve()==a.output.resolve():
        p.error("give a separate staging path, not the original file")
    merged=merge_catalog(json.loads(a.base.read_text(encoding="utf-8-sig")))
    data=(json.dumps(merged,ensure_ascii=False,indent=1)+"\n").encode("utf-8")
    a.output.parent.mkdir(parents=True,exist_ok=True)
    temp=None
    try:
        with tempfile.NamedTemporaryFile(dir=a.output.parent,delete=False) as f:
            temp=Path(f.name);f.write(data)
        os.replace(temp,a.output)
    finally:
        if temp: temp.unlink(missing_ok=True)
