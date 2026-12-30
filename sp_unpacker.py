#!/usr/bin/env python3
"""Extrator de contêineres CHNK (.sp / .fchunk) - formato lido do Driver.exe.

Uso:  python sp_unpacker.py dngvehicles.sp [pasta_saida]
      python sp_unpacker.py dngvehicles.sp --list
"""
import json, mmap, os, re, struct, sys, zlib

HDR = struct.Struct("<4sIII")        # 'CHNK', tamanho total, nº entradas, versão|flag
ENT = struct.Struct("<IIBBBBI")      # id, offset, flags, tam_nome, log2_alinh, reservado, tamanho


def tag(i):
    b = struct.pack("<I", i)
    return b.decode() if all(chr(c).isalnum() or c == 95 for c in b) else f"{i:08X}"


def safe(s):
    return re.sub(r"[^A-Za-z0-9._-]", "_", s).strip("._")[:100]


def is_chunk(buf, base, end):
    if end - base < 16 or buf[base:base + 4] != b"CHNK":
        return False
    _, _, n, ver = HDR.unpack_from(buf, base)
    return 1 <= ver & 0x7FFFFFFF <= 3 and 16 + n * 16 <= end - base


def vehicle_names(buf):
    """Nomes da tabela VSCT (layout do script Noesis para Driver SF)."""
    names, pos = [], buf.find(b"VSCT")
    while pos != -1:
        p = pos + 4
        if p + 4 <= len(buf):
            marca, n = struct.unpack_from("<HH", buf, p)
            if marca == 1 and p + 4 + n * 28 <= len(buf):
                for i in range(n):
                    q = p + 4 + i * 28                 # u16 id, 4, nome[16], 6
                    num = struct.unpack_from("<H", buf, q)[0]
                    txt = bytes(buf[q + 6:q + 22]).split(b"\0")[0].decode("latin-1")
                    names.append(f"{num}_{txt}")
        pos = buf.find(b"VSCT", pos + 1)
    # os veículos vêm em trios, nesta ordem
    sufixos = ("_LOD2_5", "_cockpit", "_LOD1")
    return [v + sufixos[i % 3] for i, v in enumerate(names)]


def parse(buf, base, end, out, depth=0, stats=None):
    _, total, n, ver = HDR.unpack_from(buf, base)
    info = {"total": total, "versao": ver & 0x7FFFFFFF, "flag31": ver >> 31, "entradas": []}
    if ver & 0x7FFFFFFF != 3:
        print(f"AVISO: versão {ver & 0x7FFFFFFF}; o layout foi confirmado para a versão 3")
    for i in range(n):
        eid, off, flags, nlen, align, res, size = ENT.unpack_from(buf, base + 16 + i * 16)
        start, stop = base + off, base + off + size
        name = ""
        if stop + nlen <= end:
            name = bytes(buf[stop:stop + nlen]).decode("latin-1")   # nome vem DEPOIS dos dados
        e = {"indice": i, "id": tag(eid), "id_num": eid, "offset": off, "tamanho": size,
             "flags": flags, "alinhamento": 1 << (align & 31), "reservado": res, "nome": name}
        info["entradas"].append(e)
        print(f"{'  ' * depth}[{i:4}] {tag(eid):8} off=0x{start:08X} tam={size:<10} fl={flags} {name}")
        if stop > end:
            e["erro"] = "fora dos limites"
            stats["erros"] += 1
            print(f"{'  ' * depth}       ERRO: entrada ultrapassa o fim do bloco")
            continue

        label = f"{i:04d}_{safe(tag(eid))}" + (f"_{safe(name)}" if safe(name) else "")
        if tag(eid) == "VEHC":
            k = stats["vehc"]
            stats["vehc"] += 1
            veiculo = stats["nomes"][k] if k < len(stats["nomes"]) else ""
            if veiculo:
                e["veiculo"] = veiculo
                label = f"{i:04d}_{safe(veiculo)}"
                print(f"{'  ' * depth}       veículo: {veiculo}")
            if out:                                    # bloco inteiro, para o Noesis/outros
                with open(os.path.join(out, label + ".VEHC"), "wb") as f:
                    f.write(buf[start:stop])

        if depth < 32 and is_chunk(buf, start, stop):
            sub = os.path.join(out, label) if out else None
            if sub:
                os.makedirs(sub, exist_ok=True)
            e["sub"] = parse(buf, start, stop, sub, depth + 1, stats)
            continue

        stats["arquivos"] += 1
        if not out:
            continue
        data = buf[start:stop]
        if data[:4] == b"DDS ":
            ext = ".dds"
        else:
            ext = "" if os.path.splitext(safe(name))[1] else ".bin"
        e["arquivo"] = label + ext
        with open(os.path.join(out, label + ext), "wb") as f:
            f.write(data)
        if data[:2] in (b"\x78\x01", b"\x78\x5e", b"\x78\x9c", b"\x78\xda"):
            try:
                dec = zlib.decompress(data)
                with open(os.path.join(out, label + ".dec"), "wb") as f:
                    f.write(dec)
                stats["zlib"] += 1
            except zlib.error:
                pass
    return info


def main():
    args = [a for a in sys.argv[1:] if a != "--list"]
    if not args:
        sys.exit(__doc__)
    src = args[0]
    out = None if "--list" in sys.argv else (args[1] if len(args) > 1 else src + "_extraido")
    with open(src, "rb") as f:
        if os.fstat(f.fileno()).st_size < 16:
            sys.exit("Arquivo pequeno demais.")
        buf = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
    if not is_chunk(buf, 0, len(buf)):
        sys.exit(f"Não é um CHNK válido. Primeiros 32 bytes: {buf[:32].hex(' ')}")
    if out:
        os.makedirs(out, exist_ok=True)
    stats = {"arquivos": 0, "zlib": 0, "erros": 0, "vehc": 0, "nomes": vehicle_names(buf)}
    info = parse(buf, 0, len(buf), out, stats=stats)
    if stats["vehc"] != len(stats["nomes"]):
        print(f"\nAVISO: {stats['vehc']} blocos VEHC e {len(stats['nomes'])} nomes VSCT; confira os nomes.")

    total = info["total"]
    if 0 < total < len(buf):
        print(f"\nHá {len(buf) - total} bytes após o CHNK principal (offset 0x{total:X}).")
        if out:
            with open(os.path.join(out, "_dados_extras.bin"), "wb") as f:
                f.write(buf[total:])
    if out:
        with open(os.path.join(out, "_manifest.json"), "w", encoding="utf-8") as f:
            json.dump(info, f, indent=1, ensure_ascii=False)
    print(f"\nArquivos: {stats['arquivos']}  zlib: {stats['zlib']}  erros: {stats['erros']}")


if __name__ == "__main__":
    main()
