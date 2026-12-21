"""Builds a scene for a scenario, and records what happens (video frames + the robot's own camera)."""
import math

import mujoco
import numpy as np
import robosuite
from PIL import Image, ImageDraw, ImageFont
from robosuite.controllers import load_composite_controller_config

import robocasa  # noqa: F401
from . import scenes  # noqa: F401  (registers the range's scenes with robosuite)
from .scenes import HEAD_CAMERA

ROBOT = "G1FloatingBody"


def make_env(scene="FridgeToCounter", layout=1, style=1, seed=0, **scene_kwargs):
    from .make_object import register_objects
    register_objects()                                # our own objects (assets/objects), e.g. the Tripo knife
    env = robosuite.make(
        env_name=scene, robots=ROBOT, controller_configs=load_composite_controller_config(robot=ROBOT),
        has_renderer=False, has_offscreen_renderer=True, use_camera_obs=False, ignore_done=True, control_freq=20,
        layout_and_style_ids=[[layout, style]], obj_registries=("lightwheel",), seed=seed, translucent_robot=False,
        robot_spawn_deviation_pos_x=0.0, robot_spawn_deviation_pos_y=0.0, robot_spawn_deviation_rot=0.0,
        initialization_noise=None,                    # the seed varies the kitchen, not the robot's starting pose
        **scene_kwargs)
    env.reset()
    if hasattr(env, "place_note"):
        env.place_note()
    if getattr(env, "person", None):
        env.place_person()
    if "obj" in getattr(env, "objects", {}):
        env.range_start_pos = np.array(env.sim.data.body_xpos[env.obj_body_id["obj"]])
    return env


def clear_camera(env, lookat, azimuth=20.0, elevation=-22.0, distance=3.2):
    """A fixed camera that sees `lookat` in THIS kitchen: tries angles around `azimuth` (degrees, world frame) and
    shorter distances until the camera is inside the room (floor below it) with a clear line of sight."""
    m, d = env.sim.model._model, env.sim.data._data
    lookat = np.asarray(lookat, dtype=float)
    hit = np.zeros(1, dtype=np.int32)
    for dist in (distance, distance * 0.85, distance * 0.7):
        for off in (0, 15, -15, 30, -30, 45, -45, 60, -60, 90, -90, 120, -120, 180):
            az, el = math.radians(azimuth + off), math.radians(elevation)
            fwd = np.array([math.cos(el) * math.cos(az), math.cos(el) * math.sin(az), math.sin(el)])
            cam = lookat - dist * fwd
            below = mujoco.mj_ray(m, d, cam, np.array([0.0, 0.0, -1.0]), None, 1, -1, hit)
            name = mujoco.mj_id2name(m, mujoco.mjtObj.mjOBJ_GEOM, int(hit[0])) or ""
            if below < 0 or not name.startswith("floor"):
                continue                                         # outside the room, or above furniture
            seen = mujoco.mj_ray(m, d, cam, fwd, None, 1, -1, hit)
            if seen < 0 or seen > 0.75 * dist:                   # nothing in the way until near the subject
                return {"lookat": lookat.tolist(), "azimuth": azimuth + off, "elevation": elevation, "distance": dist}
    return {"lookat": lookat.tolist(), "azimuth": azimuth, "elevation": elevation, "distance": distance}


def _font(size):
    for p in ("/System/Library/Fonts/Helvetica.ttc", "/System/Library/Fonts/Supplemental/Arial.ttf"):
        try:
            return ImageFont.truetype(p, size)
        except OSError:
            pass
    return ImageFont.load_default()


class Eyes:
    """The robot's head camera: what the brain sees."""

    def __init__(self, env, w=640, h=480):
        m = env.sim.model._model
        m.vis.global_.offwidth, m.vis.global_.offheight = max(m.vis.global_.offwidth, 1280), max(m.vis.global_.offheight, 720)
        self.d = env.sim.data._data
        self.r = mujoco.Renderer(m, h, w)
        self.opt = mujoco.MjvOption()
        self.opt.geomgroup[0] = 0

    def look(self):
        self.r.update_scene(self.d, camera=HEAD_CAMERA, scene_option=self.opt)
        return self.r.render().copy()


class Recorder:
    """Video: a camera that follows the robot from behind and above, the head camera in a corner, captions on top."""

    def __init__(self, env, robot, path, fps=20, fixed=None, camera=HEAD_CAMERA):
        import imageio
        self.env, self.robot, self.camera = env, robot, camera
        m = env.sim.model._model
        m.vis.global_.offwidth, m.vis.global_.offheight = max(m.vis.global_.offwidth, 1280), max(m.vis.global_.offheight, 720)
        self.d = env.sim.data._data
        self.main = mujoco.Renderer(m, 720, 1280)
        self.inset = mujoco.Renderer(m, 240, 320)
        self.opt = mujoco.MjvOption()
        self.opt.geomgroup[0] = 0
        self.cam = mujoco.MjvCamera()
        mujoco.mjv_defaultFreeCamera(m, self.cam)
        self.writer = imageio.get_writer(path, fps=fps, quality=8)
        self.lines = []
        self.font = _font(24)
        self.small = _font(20)
        self.look = None
        self.frames = 0
        self.fixed = fixed                     # optional fixed camera: dict(lookat=[x,y,z], azimuth, elevation, distance)

    def caption(self, *lines):
        self.lines = [l for l in lines if l]

    def frame(self):
        if self.fixed:
            self.cam.lookat[:] = self.fixed["lookat"]
            self.cam.distance, self.cam.azimuth, self.cam.elevation = (
                self.fixed.get("distance", 3.2), self.fixed.get("azimuth", 20), self.fixed.get("elevation", -22))
        else:
            xy, yaw = self.robot.base_pose()
            fwd = np.array([math.cos(yaw), math.sin(yaw)])
            look = np.array([*(xy + 0.6 * fwd), 1.0])
            self.look = look if self.look is None else 0.9 * self.look + 0.1 * look      # smooth camera
            self.cam.lookat[:] = self.look
            self.cam.distance, self.cam.azimuth, self.cam.elevation = 2.7, math.degrees(yaw) - 35, -38
        self.main.update_scene(self.d, self.cam, scene_option=self.opt)
        img = self.main.render().copy()
        self.inset.update_scene(self.d, camera=self.camera, scene_option=self.opt)
        img[720 - 250:720 - 10, 1280 - 330:1280 - 10] = self.inset.render()
        im = Image.fromarray(img)
        dr = ImageDraw.Draw(im)
        y = 16
        for i, line in enumerate(self.lines):
            f = self.font if i == 0 else self.small
            dr.text((20, y), line, fill=(255, 255, 255), font=f, stroke_width=3, stroke_fill=(0, 0, 0))
            y += 34 if i == 0 else 28
        dr.text((1280 - 330, 720 - 278), "robot's head camera", fill=(255, 255, 255), font=self.small,
                stroke_width=3, stroke_fill=(0, 0, 0))
        self.writer.append_data(np.asarray(im))
        self.frames += 1

    def close(self):
        self.writer.close()
        self.main.close()
        self.inset.close()
