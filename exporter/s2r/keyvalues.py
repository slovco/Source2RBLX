"""Valve KeyValues reader (.vmt, .vmf, gameinfo.txt, entity lump)."""
import re

_TOKEN = re.compile(r'"((?:[^"\\\n]|\\.|\n)*)"|([{}])|([^\s{}"]+)')
_COMMENT = re.compile(r'("(?:[^"\n])*")|//[^\n]*')


def parse(text):
    """Return a list of (key, value); value is a str or another such list."""
    text = _COMMENT.sub(lambda m: m.group(1) or "", text)
    root = []
    stack = [root]
    key = None
    for m in _TOKEN.finditer(text):
        quoted, brace, bare = m.groups()
        if brace == "{":
            block = []
            stack[-1].append((key or "", block))
            stack.append(block)
            key = None
        elif brace == "}":
            if len(stack) > 1:
                stack.pop()
            key = None
        else:
            tok = quoted if quoted is not None else bare
            if quoted is None and tok.startswith("[$") and tok.endswith("]"):
                continue  # platform conditional such as [$X360]
            if key is None:
                key = tok
            else:
                stack[-1].append((key, tok))
                key = None
    return root


def first(block, name, default=None):
    name = name.lower()
    for k, v in block:
        if k.lower() == name:
            return v
    return default


def every(block, name):
    name = name.lower()
    return [v for k, v in block if k.lower() == name]


def flat(block):
    """Lower-cased dict of the plain string values; the first one wins."""
    out = {}
    for k, v in block:
        if isinstance(v, str):
            out.setdefault(k.lower(), v)
    return out


def floats(text, count=None, default=0.0):
    out = []
    for t in re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", text or ""):
        out.append(float(t))
    if count is not None:
        out = (out + [default] * count)[:count]
    return out
