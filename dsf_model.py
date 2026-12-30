"""Leitura de modelos do Driver San Francisco (.sp / .vehc). Não depende do Blender."""
import os
import struct
from . import sp_unpacker as sp

u32 = lambda d, o: struct.unpack_from("<I", d, o)[0]
u64 = lambda d, o: struct.unpack_from("<Q", d, o)[0]


class Node:
    def __init__(self, tag, start, size, kids):
        self.tag, self.start, self.size, self.kids = tag, start, size, kids

    def get(self, tag):
        return next((k for k in self.kids or () if k.tag == tag), None)

    def walk(self):
        for k in self.kids or ():
            yield k
            yield from k.walk()


def tree(d, base, end, depth=0):
    out = []
    for i in range(u32(d, base + 8)):
        eid, off, _, _, _, _, size = sp.ENT.unpack_from(d, base + 16 + i * 16)
        s = base + off
        if s + size > end:
            continue
        kids = tree(d, s, s + size, depth + 1) if depth < 16 and sp.is_chunk(d, s, s + size) else None
        out.append(Node(struct.pack("<I", eid).decode("latin-1"), s, size, kids))
    return out


class DSFFile:
    def __init__(self, path):
        self.name = os.path.splitext(os.path.basename(path))[0]
        with open(path, "rb") as f:
            d = self.data = f.read()
        if not sp.is_chunk(d, 0, len(d)):
            raise ValueError("O arquivo não começa com um bloco CHNK válido")
        self.root = Node("ROOT", 0, len(d), tree(d, 0, len(d)))
        self.vbs, self.ibs, self.textures, self.materials = {}, {}, {}, {}
        macos = []
        for n in [self.root, *self.root.walk()]:
            if not n.kids:
                continue
            vh, vd = n.get("VXHD"), n.get("VXDT")
            if vh and vd:      # hash -> (offset, nº vértices, stride, bytes)
                self.vbs[u64(d, vh.start)] = (vd.start, u32(d, vh.start + 8), u32(d, vh.start + 12), vd.size)
            ih, idt = n.get("IXHD"), n.get("IXDT")
            if ih and idt:     # hash -> (offset, bytes por índice, bytes)
                self.ibs[u64(d, ih.start)] = (idt.start, u32(d, ih.start + 12), idt.size)
            uid, dx = n.get("UIDC"), n.get("DXTC")
            if uid and dx:
                self.textures[d[uid.start:uid.start + uid.size]] = (dx.start, dx.size)
            if n.tag == "MACO" and n.get("MAHE"):
                macos.append(n)
        for n in macos:        # primeira textura citada num parâmetro MARP do material
            found = None
            for c in n.walk():
                if c.tag == "MARP" and not found:
                    blob = d[c.start:c.start + c.size]
                    found = next((blob[p:p + 8] for p in range(len(blob) - 7)
                                  if blob[p:p + 8] in self.textures), None)
            self.materials[u64(d, n.get("MAHE").start)] = found
        self.models = self._find_models()

    def _find_models(self):
        has_mesh = lambda n: any(c.tag == "SBBH" for c in n.walk())
        root = self.root.kids
        if any(k.tag in ("MODL", "DRSP", "SBBH", "MDXN") for k in root):     # .vehc solto
            return [(self.name, self.root)]
        names, v, out = sp.vehicle_names(self.data), 0, []
        for i, k in enumerate(root):
            name = ""
            if k.tag == "VEHC":
                name = names[v] if v < len(names) else ""
                v += 1
            if has_mesh(k):
                out.append((name or f"{k.tag}_{i:03d}", k))
        return out

    def submeshes(self, node):
        d = self.data
        for c in node.walk():
            if c.tag == "SBBH" and c.size >= 64:
                o = c.start
                yield dict(dp=u64(d, o), mat=u64(d, o + 8), vx=u64(d, o + 16), base=u32(d, o + 32),
                           ix=u64(d, o + 48), first=u32(d, o + 56), count=u32(d, o + 60))

    def lod_map(self, node):
        """hash da submalha -> conjunto de níveis de LOD (bloco MODL)."""
        d, lods = self.data, {}
        for c in node.walk():
            if c.tag != "MODL":
                continue
            try:
                p, end = c.start + 16, c.start + c.size
                counts = []
                for _ in range(u32(d, c.start)):
                    counts.append(u32(d, p + 72))
                    p += 96
                groups = []
                for n in counts:
                    for level in range(n):
                        if p + 16 > end:
                            raise ValueError
                        groups.append((level, u32(d, p + 4)))
                        p += 16
                for level, n in groups:
                    for _ in range(n):
                        if p + 8 > end:
                            raise ValueError
                        lods.setdefault(u64(d, p), set()).add(level)
                        p += 8
            except (ValueError, struct.error):
                print("Aviso: bloco MODL com layout inesperado; LOD ignorado")
        return lods

    def parts(self, node):
        """Partes do MODL: [(centro da caixa, {hashes das submalhas})]."""
        d, out = self.data, []
        for c in node.walk():
            if c.tag != "MODL":
                continue
            try:
                end = c.start + c.size
                recs, p = [], c.start + 16
                for _ in range(u32(d, c.start)):
                    m = struct.unpack_from("<16f", d, p)       # canto + 3 arestas da caixa
                    center = tuple(m[a] + (m[4 + a] + m[8 + a] + m[12 + a]) / 2 for a in range(3))
                    recs.append((center, u32(d, p + 72)))
                    p += 96
                groups = []
                for i, (_, n) in enumerate(recs):
                    for _ in range(n):
                        groups.append((i, u32(d, p + 4)))
                        p += 16
                hashes = [set() for _ in recs]
                for i, n in groups:
                    for _ in range(n):
                        if p + 8 > end:
                            raise ValueError
                        hashes[i].add(u64(d, p))
                        p += 8
                out += [(center, h) for (center, _), h in zip(recs, hashes)]
            except (ValueError, struct.error):
                print("Aviso: não foi possível separar as partes do MODL")
        return out

    def levels(self, node):
        lods = self.lod_map(node)
        used = set()
        for s in self.submeshes(node):
            used |= lods.get(s["dp"], set())
        return sorted(used)

    def geometry(self, sub):
        """(posições, uvs, faces) ou None se faltarem buffers."""
        d, vb, ib = self.data, self.vbs.get(sub["vx"]), self.ibs.get(sub["ix"])
        if not vb or not ib:
            return None
        voff, nverts, stride, vlen = vb
        ioff, isize, ilen = ib
        count = sub["count"] - sub["count"] % 3
        if stride < 12 or isize not in (2, 4) or (sub["first"] + count) * isize > ilen:
            return None
        idx = struct.unpack_from(f"<{count}{'H' if isize == 2 else 'I'}", d, ioff + sub["first"] * isize)
        remap, pos, uvs, loop = {}, [], [], []
        for raw in idx:
            v = raw + sub["base"]
            if v >= nverts or (v + 1) * stride > vlen:
                return None
            if v not in remap:
                remap[v] = len(pos)
                x, y, z = struct.unpack_from("<3h", d, voff + v * stride)
                pos.append((x / 4096, y / 4096, z / 4096))
                uvs.append(struct.unpack_from("<2e", d, voff + v * stride + 8))
            loop.append(remap[v])
        faces = [tuple(loop[i:i + 3]) for i in range(0, len(loop), 3)]
        return pos, uvs, [f for f in faces if len(set(f)) == 3]
