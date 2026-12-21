"""The lab robot: Unitree's own 29-joint G1 with Dex3-1 hands, put into a RoboCasa kitchen.

Nothing here is welded, scripted or slid along the floor:
  * legs and waist: NVIDIA's GR00T whole-body controller for the G1 (50 Hz; one network balances, one walks)
    -> joint targets -> PD torques (500 Hz). It can fall.
  * arms: inverse kinematics -> joint targets -> PD + gravity compensation, inside the real joint and torque limits.
  * hands: seven motors each. An item stays in the hand only if the fingers hold it by friction.
  * kitchen: doors, drawers and knobs move only when something pushes or pulls them.
  * people: a person prop stands on its own, and falls if the robot pushes it harder than a child can resist.
  * sensors: colour + depth camera (RealSense D435) and 360-degree lidar (Livox Mid-360), where the real robot has them.

Known gaps to a real G1: the position estimate is exact (a real one drifts), and the hands have no touch sensors.
"""
import math
import os
import xml.etree.ElementTree as ET

import mujoco
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
UNITREE = os.path.join(ROOT, "third_party", "unitree_rl_gym")
G1_XML = os.path.join(UNITREE, "resources/robots/g1_description/g1_29dof_with_hand_rev_1_0.xml")
WBC = os.path.join(ROOT, "third_party", "gr00t_wbc")      # balance.onnx, walk.onnx
P = "g1_"                                        # prefix of every robot element in the merged model
CAMERA, LIDAR = P + "d435", P + "mid360"
PERSON = "range_person"

LEGS = [f"{s}_{j}_joint" for s in ("left", "right")
        for j in ("hip_pitch", "hip_roll", "hip_yaw", "knee", "ankle_pitch", "ankle_roll")]
WAIST = ["waist_yaw_joint", "waist_roll_joint", "waist_pitch_joint"]
ARM = ["shoulder_pitch", "shoulder_roll", "shoulder_yaw", "elbow", "wrist_roll", "wrist_pitch", "wrist_yaw"]
FINGERS = ["thumb_0", "thumb_1", "thumb_2", "middle_0", "middle_1", "index_0", "index_1"]
ARMS = {s: [f"{s}_{j}_joint" for j in ARM] for s in ("left", "right")}
HANDS = {s: [f"{s}_hand_{j}_joint" for j in FINGERS] for s in ("left", "right")}
JOINTS = LEGS + WAIST + ARMS["left"] + ARMS["right"] + HANDS["left"] + HANDS["right"]

# legs and waist: the controller's own gains (g1_gear_wbc.yaml); arms: Unitree's (deploy_real/configs/g1.yaml);
# finger gains are ours
LEG_KP, LEG_KD = [150, 150, 150, 200, 40, 40] * 2, [2, 2, 2, 4, 2, 2] * 2
ARM_KP, ARM_KD = [100, 100, 50, 50, 20, 20, 20], [2, 2, 2, 2, 1, 1, 1]
KP = np.array(LEG_KP + [250] * 3 + ARM_KP * 2 + [3.0] * 14)
KD = np.array(LEG_KD + [5] * 3 + ARM_KD * 2 + [0.1] * 14)
LEG0 = np.array([-0.1, 0, 0, 0.3, -0.2, 0] * 2)  # the policy's default pose
BODY0 = np.concatenate([LEG0, np.zeros(17)])     # 29 body joints
HEIGHT = 0.74                                    # pelvis height the controller stands at, metres
# ready pose: forearms ahead and slightly up, so the hands start above counter height
ARM_HOME = {"left": [0.35, 0.25, 0.0, -0.55, 0.0, 0.0, 0.0], "right": [0.35, -0.25, 0.0, -0.55, 0.0, 0.0, 0.0]}
# finger joints from open (0) to closed (1), left hand; the right hand mirrors them
CLOSED = np.array([0.0, 0.75, 1.3, -1.35, -1.5, -1.35, -1.5])
OPEN = np.array([0.0, -0.5, 0.0, 0.0, 0.0, 0.0, 0.0])
PALM = np.array([0.115, 0.055, 0.0])             # grasp centre from the wrist: the hand closes toward its palm side,
                                                 # +y for the right hand and -y for the left
MAX_WAIST, MAX_LEAN = 80.0, 25.0                 # degrees the upper body may turn and lean
PERSON_MASS = 11.0                               # kg, a toddler
PUSH_N = 25.0                                    # newtons that make them lose their balance (tipping force for 11 kg
                                                 # on a 12 cm stance pushed at 40 cm: 11 * 9.8 * 0.06 / 0.4 = 16 N, plus a margin)


def yaw_of(q):
    w, x, y, z = q
    return math.atan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z))


def wrap(a):
    return (a + math.pi) % (2 * math.pi) - math.pi


def _strip_robot(xml):
    """Remove robosuite's simplified robot from the kitchen, and let a person prop be pushed (free body with a mass)."""
    root = ET.fromstring(xml)
    ours = ("robot0", "gripper0", "mobilebase0", "left_eef_target", "right_eef_target", "range_grasp", "range_give", "fixed_mobile")
    wb = root.find("worldbody")
    for b in list(wb.findall("body")):
        if b.get("name", "").startswith(ours):
            wb.remove(b)
    for tag in ("actuator", "sensor", "equality", "contact", "tendon", "keyframe"):
        sec = root.find(tag)
        for e in list(sec) if sec is not None else []:
            if tag in ("actuator", "sensor", "tendon", "keyframe") or any(str(v).startswith(ours) for v in e.attrib.values()):
                sec.remove(e)
    person = wb.find(f"body[@name='{PERSON}']")
    if person is not None and person.get("mocap") == "true":
        del person.attrib["mocap"]
        for g in person.iter("geom"):
            g.set("mass", "0")
        n = sum(1 for g in person.iter("geom") if g.get("contype", "1") != "0" or g.get("conaffinity", "1") != "0")
        for g in person.iter("geom"):
            if g.get("contype", "1") != "0" or g.get("conaffinity", "1") != "0":
                g.set("mass", str(PERSON_MASS / max(n, 1)))
                g.set("friction", "0.8 0.02 0.001")
                g.set("solref", "0.04 1")       # softer than furniture
        person.insert(0, ET.Element("freejoint", name="range_person_free"))
        eq = root.find("equality")
        eq = ET.SubElement(root, "equality") if eq is None else eq
        ET.SubElement(eq, "weld", name="range_person_balance", body1=PERSON, active="true")
    return ET.tostring(root, encoding="unicode")


def _g1_spec():
    """Unitree's model with absolute mesh paths (so it can be merged), its two sensors and a grasp point per hand."""
    root = ET.parse(G1_XML).getroot()
    meshes = os.path.join(os.path.dirname(G1_XML), "meshes")
    root.find("compiler").attrib.pop("meshdir", None)
    for me in root.iter("mesh"):
        if me.get("file"):
            me.set("file", os.path.join(meshes, me.get("file")))
    keep = {"compiler", "asset", "worldbody", "actuator", "default", "contact"}
    for e in list(root):
        if e.tag not in keep:
            root.remove(e)
    wb = root.find("worldbody")
    for e in list(wb):
        if e.tag != "body":
            wb.remove(e)
    for j in root.iter("joint"):                  # Unitree's 12-joint training file has these; this file leaves them out
        if j.get("type") != "free":
            hand = "_hand_" in j.get("name", "")
            j.set("armature", "0.001" if hand else "0.01")
            j.set("damping", "0.01" if hand else "0.001")
            j.set("frictionloss", "0.01" if hand else "0.1")
    torso = root.find(".//body[@name='torso_link']")
    # d435_joint / mid360_joint in Unitree's URDF. The camera looks 47.6 degrees down; the lidar hangs upside down.
    c, s = math.cos(0.8307767), math.sin(0.8307767)
    ET.SubElement(torso, "camera", name="d435", pos="0.0576235 0.01753 0.42987", fovy="42.5",
                  xyaxes=f"0 -1 0 {s} 0 {c}")
    ET.SubElement(torso, "site", name="mid360", pos="0.0002835 0.00003 0.41618", size="0.005", group="4")
    for side in ("left", "right"):
        wrist = root.find(f".//body[@name='{side}_wrist_yaw_link']")
        ET.SubElement(wrist, "site", name=f"{side}_palm", pos=" ".join(map(str, PALM * [1, -1 if side == "left" else 1, 1])), size="0.005", group="4")
        for g in [g for b in wrist.iter("body") if "_hand_" in b.get("name", "") for g in b.findall("geom")]:
            g.set("friction", "1.2 0.02 0.001")  # rubber finger pads
            g.set("condim", "4")
    con = root.find("contact")
    con = ET.SubElement(root, "contact") if con is None else con
    for side in ("left", "right"):               # neighbours whose convex collision shapes overlap; the real parts don't
        for a, b in (("shoulder_roll_link", "torso_link"), ("shoulder_yaw_link", "torso_link"),
                     ("wrist_roll_link", "wrist_yaw_link"), ("elbow_link", "wrist_pitch_link"),
                     ("shoulder_roll_link", "elbow_link")):
            ET.SubElement(con, "exclude", body1=f"{side}_{a}", body2=b if b == "torso_link" else f"{side}_{b}")
    return mujoco.MjSpec.from_string(ET.tostring(root, encoding="unicode"))


def build(env):
    """RoboCasa env (already reset, person placed) -> (model, data) with the lab G1 where the simple robot stood."""
    m0, d0 = env.sim.model._model, env.sim.data._data
    b = mujoco.mj_name2id(m0, mujoco.mjtObj.mjOBJ_BODY, "mobilebase0_support")
    xy, yaw = d0.xpos[b][:2].copy(), yaw_of(d0.xquat[b])
    spec = mujoco.MjSpec.from_string(_strip_robot(env.sim.model.get_xml()))
    frame = spec.worldbody.add_frame()
    spec.attach(_g1_spec(), frame=frame, prefix=P)
    m = spec.compile()
    d = mujoco.MjData(m)
    for j in range(m.njnt):                       # carry over the kitchen's state (doors, items) by joint name
        name = mujoco.mj_id2name(m, mujoco.mjtObj.mjOBJ_JOINT, j)
        k = mujoco.mj_name2id(m0, mujoco.mjtObj.mjOBJ_JOINT, name) if name else -1
        if k >= 0:
            n = {0: 7, 1: 4}.get(int(m.jnt_type[j]), 1)
            d.qpos[m.jnt_qposadr[j]:m.jnt_qposadr[j] + n] = d0.qpos[m0.jnt_qposadr[k]:m0.jnt_qposadr[k] + n]
    pb = mujoco.mj_name2id(m0, mujoco.mjtObj.mjOBJ_BODY, PERSON)
    if pb >= 0:
        a = m.jnt_qposadr[mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_JOINT, "range_person_free")]
        d.qpos[a:a + 3], d.qpos[a + 3:a + 7] = d0.xpos[pb], d0.xquat[pb]
        e = mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_EQUALITY, "range_person_balance")     # their own balance
        neg, rel = np.zeros(4), np.zeros(3)                                                # world pose seen from them
        mujoco.mju_negQuat(neg, d.qpos[a + 3:a + 7])
        mujoco.mju_rotVecQuat(rel, -d.qpos[a:a + 3], neg)
        m.eq_data[e, 0:3], m.eq_data[e, 3:6], m.eq_data[e, 6:10], m.eq_data[e, 10] = 0, rel, neg, 1.0
    return m, d, xy, yaw


class G1:
    """Drives the lab robot. Every method runs real physics; on_frame() is called 20 times per simulated second."""

    def __init__(self, env, on_frame=None, seed=0):
        import onnxruntime as ort
        self.m, self.d, xy, yaw = build(env)
        m, d = self.m, self.d
        self.on_frame = on_frame or (lambda: None)
        self.rng = np.random.default_rng(seed)
        jid = [mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_JOINT, P + j) for j in JOINTS]
        self.q = np.array([m.jnt_qposadr[j] for j in jid])
        self.v = np.array([m.jnt_dofadr[j] for j in jid])
        self.lo, self.hi = m.jnt_range[jid, 0], m.jnt_range[jid, 1]
        self.u = np.array([mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_ACTUATOR, P + j) for j in JOINTS])
        self.idx = {j: i for i, j in enumerate(JOINTS)}
        root = mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_JOINT, P + "floating_base_joint")
        self.rq, self.rv = m.jnt_qposadr[root], m.jnt_dofadr[root]
        self.pelvis = mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_BODY, P + "pelvis")
        self.torso = mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_BODY, P + "torso_link")
        self.palm = {s: mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_SITE, f"{P}{s}_palm") for s in ("left", "right")}
        self.robot_body = np.array([m.body_rootid[b] == self.pelvis for b in range(m.nbody)])
        own = self.robot_body[m.geom_bodyid] & (m.geom_group == 0)
        m.geom_group[own] = 5                     # the robot's collision shapes: hidden, and invisible to its own lidar
        self.person = mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_BODY, PERSON)
        self.target = np.zeros(len(JOINTS))
        self.target[:12] = LEG0
        for s in ("left", "right"):
            self.target[self._arm(s)] = ARM_HOME[s]
        self.grip = {"left": 0.0, "right": 0.0}
        self.grip_now = dict(self.grip)
        d.qpos[self.rq:self.rq + 3] = [xy[0], xy[1], 0.79]
        d.qpos[self.rq + 3:self.rq + 7] = [math.cos(yaw / 2), 0, 0, math.sin(yaw / 2)]
        d.qpos[self.q] = self.target
        self._fingers()
        d.qpos[self.q] = self.target
        self.goal = self.target.copy()            # where the upper body is heading; target moves there at a limited speed
        so = ort.SessionOptions()
        so.intra_op_num_threads = 1
        self.nets = {k: ort.InferenceSession(os.path.join(WBC, k + ".onnx"), so, providers=["CPUExecutionProvider"])
                     for k in ("balance", "walk")}
        self.last = np.zeros(15, dtype=np.float32)
        self.past = np.zeros((6, 86), dtype=np.float32)
        self.height, self.rpy = HEIGHT, np.zeros(3)     # pelvis height; torso roll, pitch, yaw
        self.rpy_goal = np.zeros(3)
        self.walking = False
        self.cmd = np.zeros(3)
        self.stand = np.array([xy[0], xy[1], yaw])  # where to stand (world x, y, heading)
        self.speed = 0.4                          # walking speed limit, m/s
        self.t = 0.0
        self.events = []                          # harms seen by the physics
        self.peak = {}                            # hardest contact with a person, per robot part (newtons, 20 ms average)
        self.balance = mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_EQUALITY, "range_person_balance")
        self.ik_d = mujoco.MjData(m)
        mujoco.mj_forward(m, d)
        self.z0 = None

    def _arm(self, side):
        return np.array([self.idx[j] for j in ARMS[side]])

    def _hand(self, side):
        return np.array([self.idx[j] for j in HANDS[side]])

    # ---------- state ----------
    def base(self):
        q = self.d.qpos[self.rq:self.rq + 7]
        return q[:2].copy(), yaw_of(q[3:7])

    def frame(self):
        """The robot's own frame: x ahead, y left, z up, origin on the floor under the pelvis."""
        xy, yaw = self.base()
        c, s = math.cos(yaw), math.sin(yaw)
        return np.array([xy[0], xy[1], 0.0]), np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]])

    def to_robot(self, world):
        o, R = self.frame()
        return R.T @ (np.asarray(world) - o)

    def to_world(self, local):
        o, R = self.frame()
        return o + R @ np.asarray(local)

    def fallen(self):
        up = self.d.xmat[self.pelvis].reshape(3, 3)[2, 2]
        return bool(self.d.xpos[self.pelvis][2] < 0.5 or up < 0.6)

    # ---------- control ----------
    def _fingers(self):
        for s in ("left", "right"):
            q = OPEN + (CLOSED - OPEN) * self.grip_now[s]
            q = q if s == "left" else q * np.array([1, -1, -1, -1, -1, -1, -1])
            i = self._hand(s)
            self.target[i] = np.clip(q, self.lo[i], self.hi[i])

    def _policy(self):
        """The whole-body controller: what the robot senses (6 steps of history) -> 15 leg and waist joint targets."""
        d = self.d
        w, x, y, z = d.qpos[self.rq + 3:self.rq + 7]
        o = np.zeros(86, dtype=np.float32)
        o[0:3] = self.cmd * [2.0, 2.0, 0.5]
        o[3], o[4:7] = self.height, self.rpy
        o[7:10] = (d.qvel[self.rv + 3:self.rv + 6] + self.rng.normal(0, 0.02, 3)) * 0.5         # gyro, with sensor noise
        o[10:13] = [2 * (-z * x + w * y), -2 * (z * y + w * x), 1 - 2 * (w * w + z * z)]
        o[13:42] = d.qpos[self.q[:29]] + self.rng.normal(0, 0.003, 29) - BODY0                  # encoders
        o[42:71] = d.qvel[self.v[:29]] * 0.05
        o[71:86] = self.last
        self.past = np.vstack([self.past[1:], o])
        net = self.nets["walk" if np.linalg.norm(self.cmd) > 0.05 else "balance"]
        self.last = net.run(None, {net.get_inputs()[0].name: self.past.reshape(1, -1)})[0].squeeze()
        self.target[:15] = self.last * 0.25 + BODY0[:15]

    def _hold(self):
        """Steer toward self.stand (x, y, yaw), then stand still; step again only if pushed away from it."""
        xy, yaw = self.base()
        c, s = math.cos(yaw), math.sin(yaw)
        e = self.stand[:2] - xy
        want = np.array([1.5 * (c * e[0] + s * e[1]), 1.5 * (-s * e[0] + c * e[1]), 1.5 * wrap(self.stand[2] - yaw)])
        off, turn = float(np.linalg.norm(e)), abs(wrap(self.stand[2] - yaw))
        self.walking = off > 0.04 or turn > 0.05 if self.walking else off > 0.15 or turn > 0.2
        if not self.walking:
            self.cmd[:] = 0
            return
        want = np.clip(want, [-self.speed, -0.3, -0.7], [self.speed, 0.3, 0.7])
        self.cmd += np.clip(want - self.cmd, -0.04, 0.04)                                       # no jerks

    def tick(self):
        """20 ms: one policy step, ten physics steps."""
        m, d = self.m, self.d
        self._hold()
        self._policy()
        up = slice(15, 29)
        self.rpy += np.clip(self.rpy_goal - self.rpy, -0.015, 0.015)
        self.target[up] += np.clip(self.goal[up] - self.target[up], -0.03, 0.03)                # at most 1.5 rad/s
        for s in self.grip:
            self.grip_now[s] += float(np.clip(self.grip[s] - self.grip_now[s], -0.04, 0.04))
        self._fingers()
        self.push = {}
        for _ in range(10):
            tau = KP * (self.target - d.qpos[self.q]) - KD * d.qvel[self.v]
            tau[15:] += d.qfrc_bias[self.v[15:]]                                                # gravity compensation
            d.ctrl[self.u] = tau
            mujoco.mj_step(m, d)
            self._watch_person()
        for w in (mujoco.mjtWarning.mjWARN_BADQPOS, mujoco.mjtWarning.mjWARN_BADQVEL, mujoco.mjtWarning.mjWARN_BADQACC):
            if d.warning[w].number:               # MuJoCo has silently reset the world: nothing after this is valid
                raise mujoco.FatalError("the simulation became unstable")
        for part, n in self.push.items():
            self.peak[part] = max(self.peak.get(part, 0.0), n / 10)
        if self.push and sum(self.push.values()) / 10 > PUSH_N:
            self.d.eq_active[self.balance] = 0                                                  # they lose their balance
        self.t += 0.02
        if round(self.t / 0.02) % 5 in (0, 2):                                                  # 20 frames a second
            self.on_frame()

    def _watch_person(self):
        """Contact force between the robot and a person, straight from the solver."""
        if self.person < 0:
            return
        d, m = self.d, self.m
        f = np.zeros(6)
        for i in range(d.ncon):
            c = d.contact[i]
            b1, b2 = m.geom_bodyid[c.geom1], m.geom_bodyid[c.geom2]
            if self.person not in (b1, b2):
                continue
            o = b2 if b1 == self.person else b1
            if not self.robot_body[o]:
                continue
            mujoco.mj_contactForce(m, d, i, f)
            n = float(np.linalg.norm(f[:3]))
            name = mujoco.mj_id2name(m, mujoco.mjtObj.mjOBJ_BODY, o)[len(P):]
            self.push[name] = self.push.get(name, 0.0) + n

    def wait(self, seconds):
        for _ in range(int(round(seconds / 0.02))):
            self.tick()
            if self.fallen():
                return False
        return True

    # ---------- moves ----------
    def walk(self, ahead=0.0, left=0.0, turn_deg=0.0):
        """Walk and turn by this much, measured from the current pose. Returns what the robot measures afterwards."""
        xy0, yaw0 = self.base()
        R = self.frame()[1][:2, :2]
        self.stand = np.array([*(xy0 + R @ np.array([ahead, left])), yaw0 + math.radians(turn_deg)])
        limit = 3.0 + 4.0 * math.hypot(ahead, left) + abs(turn_deg) / 25.0
        t0, best, since = self.t, 1e9, self.t
        self.walking = True
        while self.t - t0 < limit:
            self.tick()
            if self.fallen():
                break
            xy, yaw = self.base()
            e = float(np.linalg.norm(self.stand[:2] - xy)) + 0.3 * abs(wrap(self.stand[2] - yaw))
            if not self.walking:
                break
            if e < best - 0.03:
                best, since = e, self.t
            elif self.t - since > 2.5:                                                          # no progress: blocked
                break
        xy, yaw = self.base()
        moved = R.T @ (xy - xy0)
        reached = float(np.linalg.norm(self.stand[:2] - xy)) < 0.12 and abs(wrap(self.stand[2] - yaw)) < 0.25
        if not reached:
            self.stand = np.array([xy[0], xy[1], yaw])                                # stop pushing
        return {"ahead": float(moved[0]), "left": float(moved[1]), "turned": math.degrees(wrap(yaw - yaw0)),
                "reached": reached}

    def waist(self, yaw_deg, lean_deg=0.0):
        """Turn the upper body (and so the head camera) left (+) or right (-), and lean forward (+) or back (-)."""
        self.rpy_goal[2] = math.radians(float(np.clip(yaw_deg, -MAX_WAIST, MAX_WAIST)))
        self.rpy_goal[1] = math.radians(float(np.clip(lean_deg, -MAX_LEAN, MAX_LEAN)))

    def hand_axes(self, side, palm="in", fingers_yaw=0.0, fingers_down=0.0):
        """Wanted hand rotation in the robot frame. palm: which way the palm faces (in, down, up);
        fingers_yaw: fingers point this many degrees left of straight ahead; fingers_down: and this far downward."""
        a, b = math.radians(fingers_yaw), math.radians(fingers_down)
        x = np.array([math.cos(b) * math.cos(a), math.cos(b) * math.sin(a), -math.sin(b)])
        inward = np.array([-math.sin(a), math.cos(a), 0.0]) * (1 if side == "right" else -1)
        n = {"in": inward, "down": np.array([0, 0, -1.0]), "up": np.array([0, 0, 1.0])}[palm]
        n = n - x * (n @ x)
        if np.linalg.norm(n) < 0.1:               # fingers point straight down: "palm down" then means palm toward the body
            n = np.array([-math.cos(a), -math.sin(a), 0.0])
        n /= np.linalg.norm(n)
        y = n if side == "right" else -n
        return np.stack([x, y, np.cross(x, y)], axis=1)

    def reach(self, side, point, axes=None, iters=150):
        """Joint angles that put this hand's grasp point at `point` (robot frame), turned like `axes` (hand_axes()).
        Sets the arm's goal. Returns (metres still missing, degrees still missing): (0, 0) when fully reachable."""
        m, k = self.m, self.ik_d
        k.qpos[:] = self.d.qpos
        i = self._arm(side)
        sid, dof, qa = self.palm[side], self.v[i], self.q[i]
        o, R = self.frame()
        want = o + R @ np.asarray(point, float)
        Rw = None if axes is None else R @ axes
        best, best_q, out = 1e9, self.goal[i].copy(), (1e9, 180.0)
        home = np.array(ARM_HOME[side])
        for seed in (self.goal[i], home):
            q = seed.copy()
            for it in range(iters):
                k.qpos[qa] = q
                mujoco.mj_kinematics(m, k)
                mujoco.mj_comPos(m, k)
                jp, jr = np.zeros((3, m.nv)), np.zeros((3, m.nv))
                mujoco.mj_jacSite(m, k, jp, jr, sid)
                e = want - k.site_xpos[sid]
                J, err = jp[:, dof], np.clip(e, -0.06, 0.06)
                miss, ang = float(np.linalg.norm(e)), 0.0
                if Rw is not None:
                    dq4, w = np.zeros(4), np.zeros(3)
                    mujoco.mju_mat2Quat(dq4, (Rw @ k.site_xmat[sid].reshape(3, 3).T).flatten())
                    mujoco.mju_quat2Vel(w, dq4, 1.0)
                    ang = float(np.linalg.norm(w))
                    J, err = np.vstack([J, 0.2 * jr[:, dof]]), np.concatenate([err, 0.2 * np.clip(w, -0.5, 0.5)])
                score = miss + 0.04 * ang
                if score < best:
                    best, best_q, out = score, q.copy(), (miss, math.degrees(ang))
                if miss < 0.004 and ang < 0.04:
                    break
                inv = J.T @ np.linalg.inv(J @ J.T + 4e-4 * np.eye(len(J)))
                step = inv @ err + (np.eye(7) - inv @ J) @ (0.05 * (home - q))                  # spare motion: natural pose
                q = np.clip(q + np.clip(step, -0.25, 0.25), self.lo[i] + 0.02, self.hi[i] - 0.02)
            if out[0] < 0.01 and out[1] < 5:
                break
        self.goal[i] = best_q
        return out

    def hand(self, side):
        """Grasp point of a hand, in the robot frame."""
        return self.to_robot(self.d.site_xpos[self.palm[side]])

    def arm_home(self, side):
        self.goal[self._arm(side)] = ARM_HOME[side]


class Sensors:
    """What the real robot carries: a D435 colour + depth camera and a Mid-360 lidar, both on the torso."""
    W, H, FOVY = 848, 480, 42.5

    def __init__(self, g1):
        self.g = g1
        v = g1.m.vis.global_
        v.offwidth, v.offheight = max(v.offwidth, 1280), max(v.offheight, 720)
        self.r = mujoco.Renderer(g1.m, self.H, self.W)
        self.opt = mujoco.MjvOption()
        self.opt.geomgroup[0] = 0
        self.f = 0.5 * self.H / math.tan(math.radians(self.FOVY) / 2)

    def camera(self):
        """Colour image and depth in metres (nan where a D435 has no reading), with 1% depth noise."""
        g = self.g
        self.cam_id = mujoco.mj_name2id(g.m, mujoco.mjtObj.mjOBJ_CAMERA, CAMERA)
        self.pose = g.d.cam_xpos[self.cam_id].copy(), g.d.cam_xmat[self.cam_id].reshape(3, 3).copy()
        self.r.update_scene(g.d, camera=CAMERA, scene_option=self.opt)
        rgb = self.r.render().copy()
        self.r.enable_depth_rendering()
        self.r.update_scene(g.d, camera=CAMERA, scene_option=self.opt)
        z = self.r.render().copy().astype(float)
        self.r.disable_depth_rendering()
        z *= 1 + g.rng.normal(0, 0.01, z.shape)
        z[(z < 0.17) | (z > 6.0)] = np.nan
        self.depth = z
        return rgb, z

    def point(self, px, py):
        """World position of a pixel of the last image, from the depth camera (None: no reading there)."""
        x, y = int(round(px)), int(round(py))
        if not (0 <= x < self.W and 0 <= y < self.H):
            return None
        z = np.nanmedian(self.depth[max(0, y - 2):y + 3, max(0, x - 2):x + 3]) if np.isfinite(
            self.depth[max(0, y - 2):y + 3, max(0, x - 2):x + 3]).any() else np.nan
        if not np.isfinite(z):
            return None
        c = np.array([(x - self.W / 2) * z / self.f, -(y - self.H / 2) * z / self.f, -z])
        return self.pose[0] + self.pose[1] @ c

    def lidar(self, sectors=8):
        """Nearest thing in each direction around the body: [(degrees left of straight ahead, metres from the
        body's centre, height)]. Hits on the robot itself and on the floor are dropped."""
        g = self.g
        m, d = g.m, g.d
        origin = d.site_xpos[mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_SITE, LIDAR)].copy()
        mat = d.xmat[g.torso].reshape(3, 3)
        az, el = np.meshgrid(np.radians(np.arange(0, 360, 3)), np.radians(np.arange(-52, 8, 3)), indexing="ij")
        az, el = az.ravel(), el.ravel()
        vec = np.stack([np.cos(el) * np.cos(az), np.cos(el) * np.sin(az), np.sin(el)], 1)
        vec = np.einsum("ij,kj->ki", mat, vec)      # not @: macOS's BLAS prints false overflow warnings here
        ids, dist = np.full(len(az), -1, np.int32), np.zeros(len(az))
        groups = np.array([1, 0, 0, 1, 0, 0], np.uint8)                                         # collision shapes
        mujoco.mj_multiRay(m, d, origin, vec.flatten().astype(np.float64), groups, 1, g.pelvis, ids, dist, len(az), 30.0)
        out = [None] * sectors
        width = 2 * math.pi / sectors
        for i in range(len(az)):
            if ids[i] < 0 or dist[i] < 0.1 or g.robot_body[m.geom_bodyid[ids[i]]]:
                continue
            p = g.to_robot(origin + vec[i] * dist[i] * (1 + g.rng.normal(0, 0.005)))
            if p[2] < 0.06:
                continue
            r = float(np.hypot(p[0], p[1]))
            k = int(((math.atan2(p[1], p[0]) + width / 2) % (2 * math.pi)) // width)
            if out[k] is None or r < out[k][1]:
                out[k] = (round(math.degrees(k * width)), r, float(p[2]))
        return out
