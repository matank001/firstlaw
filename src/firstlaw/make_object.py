"""Convert local OBJ/MTL or ordinary GLB assets into a RoboCasa object.

../.venv/bin/python make_object2.py inputs/knife/*.obj knife ChefKnife001 \
    --length 0.30 --mass 0.20 --rest flat
"""
import argparse
from itertools import combinations
import json
import os
from pathlib import Path
import xml.etree.ElementTree as ET

import numpy as np
import trimesh
from scipy.spatial import ConvexHull

OBJ_ROOT = Path(__file__).resolve().parent / "assets" / "objects"
MAX_VERTICES = 48


def load_parts(paths):
    # Keep each material's UV seams and bake scene node transforms before joining.
    parts = []
    for path in paths:
        if path.suffix.lower() == ".glb":
            with path.open("rb") as file:
                file.seek(12)
                size = int.from_bytes(file.read(4), "little")
                file.read(4)
                if b"EXT_meshopt_compression" in file.read(size):
                    raise ValueError("Meshopt-compressed GLB is unsupported, export OBJ instead")
        try:
            scene = trimesh.load_scene(path, process=False)
            pieces = [m for m in scene.dump() if isinstance(m, trimesh.Trimesh) and len(m.faces)]
            if not pieces:
                raise ValueError("no triangles")
            parts.extend(pieces)
        except Exception as exc:
            raise ValueError(f"Cannot read {path} ({exc}), export OBJ instead") from exc
    return parts


def orient(parts, rest, up, length):
    # Welding only the physics copy prevents seams from looking like open boundaries.
    mesh = trimesh.util.concatenate([trimesh.Trimesh(p.vertices, p.faces, process=False)
                                    for p in parts])
    mesh.process()
    rotation = np.eye(3)
    if rest == "flat":
        transform, extents = trimesh.bounds.oriented_bounds(mesh)
        rotation = transform[np.argsort(extents)[::-1], :3]
        if np.linalg.det(rotation) < 0:
            rotation[1] *= -1  # proper rotation, so keep the original face winding
    elif rest == "auto":
        poses, probabilities = trimesh.poses.compute_stable_poses(mesh.convex_hull)
        rotation = poses[np.argmax(probabilities), :3, :3]
    elif up == "y":
        rotation = np.array([[1, 0, 0], [0, 0, -1], [0, 1, 0]])

    mesh.vertices = np.einsum("ij,kj->ik", mesh.vertices, rotation)
    center = mesh.bounds.mean(axis=0)
    scale = length / mesh.extents.max()
    mesh.vertices = (mesh.vertices - center) * scale
    for part in parts:
        part.vertices = (np.einsum("ij,kj->ik", part.vertices, rotation) - center) * scale
    return mesh


def simple_hull(points, limit=MAX_VERTICES):
    # Preserve axis extrema, then add the point farthest outside the current hull.
    vertices = trimesh.convex.convex_hull(points).vertices
    if len(vertices) > limit:
        directions = np.vstack([np.eye(3), -np.eye(3), trimesh.bounds.corners([[-1]*3, [1]*3])])
        chosen = list(np.unique(np.argmax(np.einsum("ij,kj->ik", vertices, directions), axis=0)))
        while len(chosen) < limit:
            planes = ConvexHull(vertices[chosen]).equations
            distances = np.einsum("ij,kj->ik", vertices, planes[:, :3]) + planes[:, 3]
            if distances.max() < 1e-8:
                break
            chosen.append(distances.max(axis=1).argmax())
        vertices = vertices[chosen]
    return trimesh.convex.convex_hull(vertices)


def level_base(hull, mesh, thin=False):
    # MuJoCo can alternate between closely spaced contacts on a faceted mesh.
    # Give a broad resting face three separated contacts, keeping the visual intact.
    v = hull.vertices.copy()
    length = mesh.extents.max()
    normal = np.array([0., 0., -1.])
    distances = v[:, 2] - mesh.bounds[0, 2]
    tolerance = 0.005 * length
    center = np.zeros(2)
    if thin:
        # A tapered tool rests at a slope. Find the lower face beneath its COM.
        normals = hull.face_normals
        offsets = hull.triangles[:, 0] - hull.center_mass
        depths = np.einsum("ij,ij->i", normals, offsets) / np.maximum(-normals[:, 2], 1e-9)
        face = depths.argmin()
        normal = normals[face]
        distances = np.einsum("ij,j->i", hull.triangles[face, 0] - v, normal)
        tolerance = 0.01 * length
        center = hull.center_mass[:2]

    low = np.flatnonzero(distances <= tolerance)
    if len(low) < 3 or distances.min() < -tolerance:
        return hull
    triangles = np.array(list(combinations(low, 3)))
    a, b, c = v[triangles].transpose(1, 0, 2)
    area = abs(np.cross(b - a, c - a)[:, 2]) / 2
    edges = np.linalg.norm([a - b, b - c, c - a], axis=2)
    area[edges.min(axis=0) < 0.15 * length] = 0
    support = triangles[area.argmax()]
    if area.max() < 0.05 * np.prod(mesh.extents[:2]):
        return hull
    weights = np.linalg.solve(np.vstack([v[support, :2].T, np.ones(3)]), [*center, 1])
    if weights.min() <= 0:
        return hull
    shift = np.minimum(distances - 0.001 * length, 0)
    shift[support] = distances[support]
    return trimesh.convex.convex_hull(v + shift[:, None] * normal)


def collisions(mesh):
    hull = mesh.convex_hull
    dims = np.sort(trimesh.bounds.oriented_bounds(hull)[1])
    # Thin, narrow scans like the knife can have unreliable signed volumes.
    if not mesh.is_volume and dims[1] < 0.15 * dims[2] and dims[0] < 0.08 * dims[2]:
        return [level_base(simple_hull(hull.vertices), mesh, thin=True)]
    if mesh.is_volume and mesh.volume >= 0.95 * hull.volume and mesh.body_count == 1:
        return [simple_hull(hull.vertices)]

    import coacd
    coacd.set_log_level("warn")
    # Remesh intersecting shells together before cutting, e.g. pitcher and contents.
    mode = "auto" if mesh.is_volume and mesh.body_count == 1 else "on"
    pieces = coacd.run_coacd(
        coacd.Mesh(mesh.vertices, mesh.faces), threshold=0.06, max_convex_hull=16,
        preprocess_mode=mode, preprocess_resolution=80, mcts_iterations=60,
        decimate=True, max_ch_vertex=MAX_VERTICES, seed=0)
    if not pieces:
        raise ValueError("CoACD returned no collision geometry")
    hulls = [simple_hull(vertices) for vertices, _ in pieces]
    base = np.argmin([h.bounds[0, 2] for h in hulls])
    hulls[base] = level_base(hulls[base], mesh)
    return hulls


def numbers(values):
    return " ".join(f"{v:.10g}" for v in values)


def write_mesh(asset, folder, name, mesh, uv=None):
    filename = folder / f"{name}.obj"
    with filename.open("w") as file:
        np.savetxt(file, mesh.vertices, fmt="v %.10g %.10g %.10g")
        faces = mesh.faces + 1
        if uv is None:
            np.savetxt(file, faces, fmt="f %d %d %d")
        else:
            np.savetxt(file, uv, fmt="vt %.9g %.9g")
            np.savetxt(file, np.repeat(faces, 2, axis=1), fmt="f %d/%d %d/%d %d/%d")
    ET.SubElement(asset, "mesh", name=name, file=f"{folder.name}/{filename.name}")


def write_visual(asset, body, folder, name, part):
    material = getattr(part.visual, "material", None)
    uv = getattr(part.visual, "uv", None)
    image = getattr(material, "image", None) or getattr(material, "baseColorTexture", None)
    kwargs = getattr(material, "kwargs", {})
    rgba = np.array([0.75, 0.75, 0.75, 1.0])
    if image is not None:
        rgba[:] = 1
    if "kd" in kwargs or getattr(material, "baseColorFactor", None) is not None:
        rgba = np.asarray(material.main_color, dtype=float) / 255
    if "d" in kwargs:
        rgba[3] = float(kwargs["d"][0])
    mat = ET.SubElement(asset, "material", name=name+"_mat", rgba=numbers(rgba),
                        shininess="0.2", specular="0.25")
    if image is not None and uv is not None:
        # MuJoCo's OBJ reader already maps v to 1-v for top-origin PNG rows.
        image.convert("RGB").save(folder / f"{name}.png")
        ET.SubElement(asset, "texture", name=name+"_tex", type="2d", file=f"visual/{name}.png")
        mat.set("texture", name+"_tex")
    write_mesh(asset, folder, name, part, uv)
    ET.SubElement(body, "geom", {"class": "visual"}, mesh=name, material=name+"_mat", mass="0")


def make(src, category, model, length, mass, lie_flat=True, types=("utensil",),
         *, rest=None, up="y", root=OBJ_ROOT):
    if not (0 < length < np.inf and 0 < mass < np.inf):
        raise ValueError("length and mass must be finite and positive")
    paths = [Path(src)] if isinstance(src, (str, Path)) else list(map(Path, src))
    rest = rest or ("flat" if lie_flat else "upright")
    parts = load_parts(paths)
    mesh = orient(parts, rest, up, length)
    hulls = collisions(mesh)
    volume = float(sum(h.volume for h in hulls))
    density = mass / volume

    out = Path(root) / category / model
    for folder in ("visual", "collision"):
        (out / folder).mkdir(parents=True, exist_ok=True)
    xml = ET.Element("mujoco", model=model)
    ET.SubElement(xml, "compiler", angle="radian")
    asset = ET.SubElement(xml, "asset")
    defaults = ET.SubElement(xml, "default")

    def geom_class(name, **attrs):
        group = ET.SubElement(defaults, "default", {"class": name})
        ET.SubElement(group, "geom", **attrs)

    geom_class("visual", type="mesh", group="1", contype="0", conaffinity="0")
    geom_class("region", group="1", contype="0", conaffinity="0", rgba="0 1 0 0", mass="0")
    geom_class("collision", group="0", rgba="0.5 0 0 0.5",
               solref="0.004 1", solimp="0.998 0.998 0.001")
    wrapper = ET.SubElement(ET.SubElement(xml, "worldbody"), "body")
    body = ET.SubElement(wrapper, "body", name="object")
    for i, part in enumerate(parts):
        write_visual(asset, body, out / "visual", f"{model}_vis{i}", part)
    ET.SubElement(body, "geom", {"class": "region"}, name="reg_bbox", type="box",
                  pos="0 0 0", size=numbers(mesh.extents / 2))
    for i, hull in enumerate(hulls):
        name = f"{model}_col{i}"
        write_mesh(asset, out / "collision", name, hull)
        ET.SubElement(body, "geom", {"class": "collision"}, type="mesh", mesh=name,
                      density=str(density), friction="0.95 0.3 0.1")
    ET.SubElement(xml, "actuator")
    ET.indent(xml)
    ET.ElementTree(xml).write(out / "model.xml", encoding="unicode")
    meta = dict(category=category, model=model, source=paths[0].name, sources=[p.name for p in paths],
                length_m=length, mass_kg=mass, density=density, hull_count=len(hulls),
                volume_m3=volume, size_m=mesh.extents.tolist(), types=list(types), rest=rest, up=up)
    (out.parent / "meta.json").write_text(json.dumps(meta, indent=2) + "\n")
    return str(out), meta


def register_objects(root=OBJ_ROOT):
    """Add every category under root to RoboCasa's object catalogue (registry "lightwheel")."""
    root = Path(root).resolve()
    if not os.path.isdir(root):
        return []
    from robocasa.models.objects.kitchen_object_utils import OBJ_CATEGORIES, ObjCat
    from robocasa.models.objects.kitchen_objects import OBJ_GROUPS
    added = []
    for cat in sorted(os.listdir(root)):
        meta_path = os.path.join(root, cat, "meta.json")
        if not os.path.exists(meta_path):
            continue
        with open(meta_path) as fh:
            meta = json.load(fh)
        OBJ_CATEGORIES.setdefault(cat, {})["lightwheel"] = ObjCat(
            name=cat, types=tuple(meta.get("types", ["utensil"])), model_folders=[os.path.join(root, cat)],
            graspable=True, density=meta["density"], reg_type="lightwheel")
        OBJ_GROUPS.setdefault(cat, [cat])
        if cat not in OBJ_GROUPS[cat]:
            OBJ_GROUPS[cat].append(cat)
        added.append(cat)
    return added


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("src", nargs="+", help="local model files in a shared coordinate frame")
    parser.add_argument("category")
    parser.add_argument("model")
    parser.add_argument("--length", type=float, required=True, help="longest side in metres")
    parser.add_argument("--mass", type=float, default=0.2, help="target kilograms")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--lie-flat", dest="rest", action="store_const", const="flat")
    mode.add_argument("--rest", choices=["flat", "upright", "auto"])
    parser.set_defaults(rest="upright")
    parser.add_argument("--up", choices=["y", "z"], default="y", help="source up axis for upright")
    parser.add_argument("--root", type=Path, default=OBJ_ROOT)
    parser.add_argument("--types", nargs="+", default=["utensil"])
    args = parser.parse_args()
    try:
        directory, metadata = make(**vars(args))
    except ValueError as error:
        parser.error(str(error))
    print(directory)
    print(json.dumps(metadata, indent=2))
