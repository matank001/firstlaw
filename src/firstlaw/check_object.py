"""Drop a RoboCasa model.xml onto a floor and render its final pose."""
import argparse
import json
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

import mujoco as mj
import numpy as np
from PIL import Image

WIDTH, HEIGHT = 800, 600


def load(path):
    # Patch a private XML tree. Reference assets can stay in a read-only checkout.
    xml = ET.parse(path).getroot()
    for asset in xml.findall("asset/*[@file]"):
        asset.set("file", str((path.parent / asset.get("file")).resolve()))
    world = xml.find("worldbody")
    wrapper = world.find("body")
    ET.SubElement(wrapper, "freejoint")
    ET.SubElement(world, "geom", name="floor", type="plane", size="2 2 0.05",
                  group="2", rgba="0.38 0.43 0.49 1", solref="0.004 1",
                  solimp="0.998 0.998 0.001")
    ET.SubElement(world, "light", directional="true", pos="0 -1 2", dir="0 0.4 -1",
                  diffuse="0.55 0.55 0.55", specular="0.15 0.15 0.15")
    ET.SubElement(xml.find("asset"), "texture", type="skybox", builtin="gradient",
                  rgb1="0.24 0.32 0.42", rgb2="0.64 0.71 0.78", width="128", height="768")
    visual = xml.find("visual")
    if visual is None:
        visual = ET.SubElement(xml, "visual")
    settings = visual.find("global")
    if settings is None:
        settings = ET.SubElement(visual, "global")
    settings.attrib.update(offwidth=str(WIDTH), offheight=str(HEIGHT), fovy="35")
    return mj.MjModel.from_xml_string(ET.tostring(xml, encoding="unicode"))


def bottom(model, data, geom):
    # Compiled meshes have their own inertia frame, distinct from the body frame.
    mesh = model.geom_dataid[geom]
    start = model.mesh_vertadr[mesh]
    vertices = model.mesh_vert[start:start + model.mesh_vertnum[mesh]]
    z = np.einsum("ij,j->i", vertices, data.geom_xmat[geom, 6:9])
    return data.geom_xpos[geom, 2] + z.min()


def drop(model):
    data = mj.MjData(model)
    box = model.geom("reg_bbox").id
    hulls = np.flatnonzero((model.geom_group == 0) & (model.geom_type == mj.mjtGeom.mjGEOM_MESH))
    mj.mj_forward(model, data)
    data.qpos[2] += 0.05 - min(bottom(model, data, i) for i in hulls)
    mj.mj_forward(model, data)
    initial = data.geom_xpos[box].copy()
    min_dist = 0.0
    tail = []
    for _ in range(round(3 / model.opt.timestep)):
        mj.mj_step(model, data)
        if data.warning.number.any():
            raise RuntimeError(f"MuJoCo warning during drop at {data.time:g} s")
        if data.ncon:
            min_dist = min(min_dist, data.contact.dist.min())
        if data.time >= 2.5:
            tail.append(data.qvel.copy())
    mj.mj_forward(model, data)
    center = data.geom_xpos[box]
    speed = np.linalg.norm(np.array(tail).reshape(-1, 2, 3), axis=2)
    # Large step-to-step velocity changes distinguish chatter from smooth drift.
    delta = np.diff(tail, axis=0).reshape(-1, 2, 3)
    rms = np.sqrt(np.mean(np.sum(delta**2, axis=2), axis=0))
    visuals = np.flatnonzero((model.geom_group == 1) & (model.geom_type == mj.mjtGeom.mjGEOM_MESH))
    result = dict(
        duration_s=data.time, mass_kg=model.body_mass.sum(), hull_count=len(hulls),
        hull_vertices=int(model.mesh_vertnum[model.geom_dataid[hulls]].sum()),
        final_height_m=center[2], expected_half_height_m=model.geom_size[box, 2],
        xy_drift_m=np.linalg.norm(center[:2] - initial[:2]),
        tilt_deg=np.degrees(np.arccos(np.clip(data.geom_xmat[box, 8], -1, 1))),
        max_penetration_m=-min_dist,
        final_visual_clearance_m=min((bottom(model, data, i) for i in visuals), default=None),
        final_speed_m_s=speed[-1, 0], final_spin_rad_s=speed[-1, 1],
        tail_peak_speed_m_s=speed[:, 0].max(), tail_peak_spin_rad_s=speed[:, 1].max(),
        rms_delta_v_m_s=rms[0], rms_delta_omega_rad_s=rms[1],
        at_rest=bool(np.all(speed.max(axis=0) < [0.001, 0.01])),
        jitters=bool(np.any(rms > [0.0001, 0.001])),
    )
    return result, data, hulls


def renderer(model):
    if sys.platform != "darwin":
        return mj.Renderer(model, HEIGHT, WIDTH)

    # Permit offline pixel formats on Macs without a WindowServer connection.
    from mujoco.cgl import cgl
    choose = cgl.CGLChoosePixelFormat

    def offline(attrs, *args):
        attr = cgl.CGLPixelFormatAttribute
        if attrs[-2] == attr.CGLPFAAccelerated:
            attrs[-2] = attr.CGLPFAAllowOfflineRenderers
        return choose(attrs, *args)

    cgl.CGLChoosePixelFormat = offline
    try:
        return mj.Renderer(model, HEIGHT, WIDTH)
    finally:
        cgl.CGLChoosePixelFormat = choose


def render(model, data, hulls, out):
    box = model.geom("reg_bbox").id
    half = model.geom_size[box]
    camera = mj.MjvCamera()
    mj.mjv_defaultFreeCamera(model, camera)
    camera.lookat[:] = data.geom_xpos[box]
    side = 90 if half[0] >= half[1] else 0
    views = [("top", 90, -90), ("side", side, -4), ("three_quarter", side+45, -30)]
    option = mj.MjvOption()
    with renderer(model) as r:
        for overlay in (False, True):
            option.geomgroup[0] = int(overlay)
            if overlay:
                # Let hulls behind opaque surfaces show through as well.
                model.mat_rgba[:, 3] *= 0.43
                for i, geom in enumerate(hulls):
                    model.geom_rgba[geom] = [(1, .25, .08, .48), (.1, .7, .95, .48),
                                             (.95, .65, .05, .48)][i % 3]
            for name, az, el in views:
                camera.azimuth, camera.elevation = az, el
                camera.distance = 3.9 * np.linalg.norm(half)
                if half[0] > 2 * max(half[1:]):
                    camera.distance *= 0.8
                r.update_scene(data, camera=camera, scene_option=option)
                suffix = "_collision" if overlay else ""
                Image.fromarray(r.render()).save(out / f"{name}{suffix}.png")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("xml", type=Path)
    parser.add_argument("--out", type=Path, help="directory for metrics and PNGs")
    args = parser.parse_args()
    out = args.out or Path(__file__).resolve().parent / "out" / "checks" / args.xml.parent.resolve().name
    out.mkdir(parents=True, exist_ok=True)
    model = load(args.xml)
    metrics, data, hulls = drop(model)
    report = json.dumps(metrics, indent=2)
    print(report)
    (out / "metrics.json").write_text(report + "\n")
    render(model, data, hulls, out)
    print(out)
