"""Resolve displayable attachments from the selected conversation, never a client path."""
import base64
import json
import re
import secrets
from pathlib import Path
from urllib.parse import unquote

RASTER = {".jpg":"jpeg", ".jpeg":"jpeg", ".png":"png", ".webp":"webp", ".gif":"gif"}
DOCUMENT = {".html":"html", ".htm":"html", ".svg":"svg", ".md":"markdown", ".mmd":"mermaid"}
KINDS = {**{s:"image" for s in RASTER}, **DOCUMENT}
# Public assistant references. Ignore unmatched text, other tool payloads and partial tokens.
LINK = re.compile(r'\[[^\]\n]*\]\((<[^>\n]+>|[^()\n]+(?:\([^()\n]*\)[^()\n]*)*)\)')
VISUAL = re.compile(r'\ue200visualize\ue202([^\ue201\n]{1,4096})\ue201')
MAX_IMAGE = 6 * 1024 * 1024
MAX_TEXT = 2 * 1024 * 1024
MAX_INLINE = 12 * 1024 * 1024


def local_name(href):
    value = unquote(href.split("#",1)[0].split("?",1)[0]).replace("\\","/")
    if value.lower().startswith("file:///"):
        value = value[7:]
    if re.match(r"^/[A-Za-z]:/",value):
        value = value[1:]
    if (not value or value.startswith("//") or "\x00" in value or
            ":" in re.sub(r"^[A-Za-z]:/", "", value) or ".." in value.split("/")):
        raise ValueError("invalid path")
    return value


def scoped_path(root, value):
    path = root / value
    if not path.is_relative_to(root) or path == root:
        raise ValueError("outside root")
    # Do not follow junctions, symlinks, UNC paths or alternate streams.
    for component in path.relative_to(root).parts:
        root = root / component
        if root.is_symlink() or getattr(root.lstat(),"st_file_attributes",0) & 0x400:
            raise ValueError("indirect path")
    real = path.resolve(strict=True)
    if not real.is_file() or real != path or real.stat().st_nlink > 1:
        raise ValueError("not a regular project file")
    return real


def read_file(path, limit):
    with path.open("rb") as f:
        data = f.read(limit+1)
    if len(data)>limit:
        raise ValueError("size limit")
    return data


def data_image(path, limit):
    data = read_file(path,limit)
    return "data:image/"+RASTER[path.suffix.lower()]+";base64,"+base64.b64encode(data).decode("ascii")


class Media:
    def __init__(self, home):
        self.home = home
        self.clear()

    def clear(self):
        self.project = None
        self.refs = {}
        self.blobs = {}

    def embed(self, url):
        # Keep binary data off the repeated state stream. Retain a bounded set per selection.
        if not isinstance(url,str) or len(url)>MAX_IMAGE*4//3+128:
            return None
        if not re.match(r"^data:image/(png|jpeg|webp|gif);base64,",url):
            return None
        while self.blobs and sum(map(len,self.blobs.values())) + len(url)>MAX_INLINE:
            del self.blobs[next(iter(self.blobs))]
        ref = "attachment-"+secrets.token_hex(12)
        self.blobs[ref] = url
        return ref

    def messages(self, rows, thread):
        previous = {value:key for key,value in self.refs.items()}
        refs, result = {}, []
        for message in rows:
            sources = []
            if message["who"] == "pc":
                text = message["text"]
                for match in VISUAL.finditer(text):
                    try:
                        name = json.loads(match[1]).get("path")
                        if isinstance(name,str):
                            sources.append((name,True))
                    except (ValueError,AttributeError):
                        continue
                sources.extend((m[1].strip("<>"),False) for m in LINK.finditer(text))
            assets = []
            for href,visual in dict.fromkeys(sources):
                if len(href)>4096 or len(assets)>=32:
                    continue
                try:
                    path = Path(local_name(href))
                except ValueError:
                    continue
                kind = KINDS.get(path.suffix.lower())
                if not kind or (visual and kind!="html"):
                    continue
                source = (thread,href,visual)
                key = previous.get(source) or secrets.token_hex(16)
                refs[key] = source
                assets.append(dict(key=key,href=href,kind=kind,name=path.name,visual=visual))
            for key in message.get("pictures",[]):
                if key in self.blobs:
                    refs[key] = (thread,key,False)
                    assets.append(dict(key=key,kind="image",name="첨부 이미지"))
            result.append(dict(message,assets=assets) if assets else message)
        self.refs = refs
        return result

    def load(self, key, thread):
        if not thread or not isinstance(key,str) or key not in self.refs:
            raise ValueError("stale reference")
        owner,href,visual = self.refs[key]
        if owner!=thread:
            raise ValueError("wrong thread")
        if key in self.blobs:
            return dict(format="image",value=self.blobs[key])
        path = Path(local_name(href))
        root = self.project
        if visual and self.home:
            base = Path(self.home)/"visualizations"
            if path.is_relative_to(base):
                parts = path.relative_to(base).parts
                if (len(parts)!=5 or parts[3]!=thread or
                        not re.fullmatch(r"\d{4}/\d{2}/\d{2}","/".join(parts[:3]))):
                    raise ValueError("wrong visualization scope")
                root = base
        if root is None:
            raise ValueError("no selected project")
        path = scoped_path(root,path)
        kind = KINDS[path.suffix.lower()]
        if kind=="image":
            return dict(format=kind,value=data_image(path,MAX_IMAGE))
        text = read_file(path,MAX_TEXT).decode("utf-8-sig")
        if kind=="html":
            # Resolve only raster images already linked in this document, within its own root.
            remaining = MAX_IMAGE
            def inline(match):
                nonlocal remaining
                try:
                    relative = Path(local_name(match[2]))
                    if relative.is_absolute() or relative.suffix.lower() not in RASTER:
                        return match[0]
                    asset = scoped_path(root,path.parent/relative)
                    value = data_image(asset,remaining)
                    remaining -= len(value)
                    return match[1]+value+match[3]
                except (OSError,ValueError):
                    return match[0]
            text = re.sub(r'''(<img\b[^>]*?\bsrc\s*=\s*["'])([^"']{1,2048})(["'])''',inline,text,flags=re.I)
        return dict(format=kind,value=text)
