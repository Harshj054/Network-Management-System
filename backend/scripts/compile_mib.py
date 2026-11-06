"""Resolve the Fortinet MIBs into numeric OIDs.

Deliberately narrow: it understands the two shapes these files actually use --
`name OBJECT IDENTIFIER ::= { parent N }` and `name OBJECT-TYPE ... ::= { parent N }`
-- and nothing else. A general ASN.1 compiler is not needed to read a vendor
MIB for its object names, syntaxes and OIDs.
"""
import re, sys, json

# Anchors for names the files import rather than define.
ROOTS = {
    "enterprises": "1.3.6.1.4.1",
    "mib-2": "1.3.6.1.2.1",
    "private": "1.3.6.1.4",
    "internet": "1.3.6.1",
}

# `name OBJECT IDENTIFIER ::= { parent N }`. The files wrap this across two
# lines as often as not, so newlines are allowed anywhere inside it.
OBJ_ID = re.compile(
    r"^(?P<name>[a-zA-Z][\w-]*)\s+OBJECT\s+IDENTIFIER\s*::=\s*\{\s*(?P<parent>[\w-]+)\s+(?P<num>\d+)\s*\}",
    re.M | re.S,
)
# Both files anchor their own root with MODULE-IDENTITY, not OBJECT IDENTIFIER:
# `fortinet ::= { enterprises 12356 }` and `fnFortiGateMib ::= { fortinet 101 }`.
# Without these two the whole tree is unresolvable.
MOD_ID = re.compile(
    r"^(?P<name>[a-zA-Z][\w-]*)\s+MODULE-IDENTITY\s+(?P<body>.*?)::=\s*\{\s*(?P<parent>[\w-]+)\s+(?P<num>\d+)\s*\}",
    re.M | re.S,
)
OBJ_TYPE = re.compile(
    r"^(?P<name>[a-zA-Z][\w-]*)\s+OBJECT-TYPE\s+(?P<body>.*?)::=\s*\{\s*(?P<parent>[\w-]+)\s+(?P<num>\d+)\s*\}",
    re.M | re.S,
)
SYNTAX = re.compile(r"\bSYNTAX\s+(?P<v>.+?)(?=\n\s*(?:UNITS|MAX-ACCESS|STATUS|DESCRIPTION|REFERENCE|INDEX|AUGMENTS|DEFVAL)\b)", re.S)
ACCESS = re.compile(r"\bMAX-ACCESS\s+([\w-]+)")
DESCR  = re.compile(r'\bDESCRIPTION\s+"(.*?)"', re.S)

def parse(paths):
    raw = {}   # name -> (parent, num, kind, syntax, access, description)
    for p in paths:
        text = open(p, encoding="utf-8", errors="replace").read()
        # Strip full-line comments so commented-out assignments are not picked up.
        text = "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("--"))
        for m in MOD_ID.finditer(text):
            raw.setdefault(m["name"], (m["parent"], int(m["num"]), "Folder", None, "not-accessible", None))
        for m in OBJ_ID.finditer(text):
            raw.setdefault(m["name"], (m["parent"], int(m["num"]), "Folder", None, "not-accessible", None))
        for m in OBJ_TYPE.finditer(text):
            body = m["body"]
            syn = SYNTAX.search(body)
            acc = ACCESS.search(body)
            des = DESCR.search(body)
            raw[m["name"]] = (
                m["parent"], int(m["num"]), "Object",
                " ".join(syn["v"].split()) if syn else None,
                acc.group(1) if acc else "read-only",
                " ".join(des.group(1).split()) if des else None,
            )
    # The core MIB anchors the vendor arc; it is written `::= { enterprises 12356 }`.
    oids, pending = dict(ROOTS), True
    while pending:
        pending = False
        for name, (parent, num, *_rest) in raw.items():
            if name in oids:
                continue
            if parent in oids:
                oids[name] = f"{oids[parent]}.{num}"
                pending = True
    return raw, oids

if __name__ == "__main__":
    raw, oids = parse(sys.argv[1:-1])
    out = {}
    for name, (parent, num, kind, syn, acc, des) in raw.items():
        if name in oids:
            out[name] = {"oid": oids[name], "parent": parent, "kind": kind,
                         "syntax": syn, "access": acc, "description": des}
    unresolved = sorted(set(raw) - set(oids))
    json.dump(out, open(sys.argv[-1], "w"), indent=1)
    print(f"resolved {len(out)} objects, {len(unresolved)} unresolved")
    if unresolved:
        print("unresolved:", unresolved[:15])
