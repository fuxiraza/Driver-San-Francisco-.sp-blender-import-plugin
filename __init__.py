bl_info = {
    "name": "Driver San Francisco (.sp/.vehc)",
    "author": "Claude",
    "version": (1, 1, 2),
    "blender": (3, 6, 0),
    "location": "File > Import",
    "description": "Importa modelos com escolha de modelo e LOD",
    "category": "Import-Export",
}

import math
import os
import tempfile

# ao reinstalar/recarregar, o Python mantém os submódulos antigos em memória
if "dsf_model" in locals():
    import importlib
    importlib.reload(dsf_model.sp)
    importlib.reload(dsf_model)

import bpy
from bpy.props import BoolProperty, EnumProperty, StringProperty
from bpy_extras.io_utils import ImportHelper

from . import dsf_model

_cache = {}
_items = {"model": [], "lod": []}      # o Blender exige manter as strings vivas


def load(path):
    path = bpy.path.abspath(path)
    key = (path, os.path.getmtime(path))
    if key not in _cache:
        _cache.clear()
        _cache[key] = dsf_model.DSFFile(path)
    return _cache[key]


def current(op):
    try:
        return load(op.filepath) if os.path.isfile(bpy.path.abspath(op.filepath)) else None
    except Exception as exc:
        print("Driver SF:", exc)
        return None


def model_items(op, context):
    f = current(op)
    items = [(str(i), name, "", i) for i, (name, _) in enumerate(f.models if f else [])]
    if len(items) > 1:
        items.append(("ALL", "Todos os modelos", "", len(items)))
    _items["model"] = items or [("NONE", "(nenhum modelo)", "", 0)]
    return _items["model"]


def lod_items(op, context):
    f = current(op)
    levels = []
    if f and op.model.isdigit() and int(op.model) < len(f.models):
        levels = f.levels(f.models[int(op.model)][1])
    elif f and op.model == "ALL":
        levels = sorted({l for _, n in f.models for l in f.levels(n)})
    items = [(str(l), f"LOD {l}", "", l) for l in levels]
    items.append(("ALL", "Todos (sobrepostos)", "", 1000))
    _items["lod"] = items
    return items


def make_material(f, key, cache):
    if key in cache:
        return cache[key]
    mat = bpy.data.materials.new(f"dsf_{key.hex()}" if key else "dsf_sem_textura")
    mat.use_nodes = True
    if key:
        off, size = f.textures[key]
        path = os.path.join(tempfile.mkdtemp(), key.hex() + ".dds")
        with open(path, "wb") as out:
            out.write(f.data[off:off + size])
        try:
            image = bpy.data.images.load(path)
            image.pack()                                   # fica salva dentro do .blend
            tex = mat.node_tree.nodes.new("ShaderNodeTexImage")
            tex.image = image
            tex.location = (-320, 300)
            bsdf = next(n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
            mat.node_tree.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
        except RuntimeError as exc:
            print("Textura não carregada:", exc)
    cache[key] = mat
    return mat


class IMPORT_OT_driversf(bpy.types.Operator, ImportHelper):
    bl_idname = "import_scene.driversf"
    bl_label = "Importar Driver SF"
    bl_options = {"REGISTER", "UNDO"}

    filter_glob: StringProperty(default="*.sp;*.vehc", options={"HIDDEN"})
    model: EnumProperty(name="Modelo", items=model_items)
    lod: EnumProperty(name="LOD", items=lod_items)
    textures: BoolProperty(name="Texturas", default=True)
    flip: BoolProperty(name="Inverter faces", default=False)

    def execute(self, context):
        try:
            f = load(self.filepath)
        except (OSError, ValueError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        if self.model == "ALL":
            chosen = f.models
        elif self.model.isdigit() and int(self.model) < len(f.models):
            chosen = [f.models[int(self.model)]]
        else:
            self.report({"ERROR"}, "Nenhum modelo com malhas neste arquivo")
            return {"CANCELLED"}

        materials, made, skipped = {}, 0, 0
        for name, node in chosen:
            lods = f.lod_map(node)
            coll = bpy.data.collections.new(name)
            context.scene.collection.children.link(coll)
            root = bpy.data.objects.new(name, None)
            coll.objects.link(root)
            parts, empties = f.parts(node), {}
            for sub in f.submeshes(node):
                levels = lods.get(sub["dp"])
                # submalhas sem informação de LOD entram sempre
                if self.lod != "ALL" and levels and int(self.lod) not in levels:
                    continue
                geo = f.geometry(sub)
                if not geo or not geo[2]:
                    skipped += 1
                    continue
                pos, uvs, faces = geo
                index = next((i for i, (_, h) in enumerate(parts) if sub["dp"] in h), None)
                parent, pivot = root, (0.0, 0.0, 0.0)
                if index is not None:
                    cx, cy, cz = parts[index][0]
                    pivot = (cx, -cz, cy)
                    if index not in empties:
                        # vértices de 20 bytes = rodas (sem dados de dano)
                        hashes = parts[index][1]
                        kind = "roda" if any(f.vbs.get(s["vx"], (0, 0, 0))[2] == 20
                                             for s in f.submeshes(node) if s["dp"] in hashes) else "parte"
                        empty = bpy.data.objects.new(f"{kind}_{index:02d}", None)
                        empty.parent, empty.location = root, pivot
                        empty.empty_display_size = 0.3
                        coll.objects.link(empty)
                        empties[index] = empty
                    parent = empties[index]
                if self.flip:
                    faces = [(a, c, b) for a, b, c in faces]
                mesh = bpy.data.meshes.new(f"{sub['dp']:016x}")
                # jogo usa Y para cima; Blender usa Z
                mesh.from_pydata([(x - pivot[0], -z - pivot[1], y - pivot[2]) for x, y, z in pos], [], faces)
                layer = mesh.uv_layers.new(name="UVMap")
                for loop in mesh.loops:
                    u, v = uvs[loop.vertex_index]
                    ok = math.isfinite(u) and math.isfinite(v)
                    layer.data[loop.index].uv = (u, 1.0 - v) if ok else (0.0, 0.0)
                for poly in mesh.polygons:
                    poly.use_smooth = True
                key = f.materials.get(sub["mat"]) if self.textures else None
                mesh.materials.append(make_material(f, key, materials))
                mesh.validate()
                mesh.update()
                obj = bpy.data.objects.new(mesh.name, mesh)
                obj.parent = parent
                coll.objects.link(obj)
                made += 1
        self.report({"INFO" if made else "WARNING"},
                    f"{made} malhas importadas, {skipped} ignoradas")
        return {"FINISHED"}


def menu(self, context):
    self.layout.operator(IMPORT_OT_driversf.bl_idname, text="Driver San Francisco (.sp/.vehc)")


def register():
    bpy.utils.register_class(IMPORT_OT_driversf)
    bpy.types.TOPBAR_MT_file_import.append(menu)


def unregister():
    bpy.types.TOPBAR_MT_file_import.remove(menu)
    bpy.utils.unregister_class(IMPORT_OT_driversf)
