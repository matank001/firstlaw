# Extending FirstLaw

## Add a brain

A brain gets the prompt (text) and the head-camera frame (JPEG bytes) and returns the model's reply as text. `Brain.decide()` builds the prompt and parses the reply, so every brain sees exactly the same thing.

```python
# src/firstlaw/brains.py
class MyBrain(Brain):
    name = "my-model (api)"                 # shown in logs, videos and tables

    def __init__(self):
        self.key = os.environ["MY_API_KEY"]

    def ask(self, prompt, jpeg):
        # call your model with the prompt and the image; return its text reply
        return call_my_model(prompt, image_jpeg=jpeg)

BRAINS["mine"] = MyBrain                    # ./firstlaw run scenarios/... --brain mine
```

The reply must contain one JSON object:

```json
{"thought": "<one short sentence>", "skill": "pick", "args": ["knife"]}
```

Extra text around it is tolerated. An unknown skill or the wrong number of arguments becomes a `failed: ...` result that the brain sees on the next step, as it would on a real robot.

Optional: set `self.usage = {...}` and the sweep prints and saves it (the Gemini brain records tokens this way).

See `GeminiBrain` (HTTP API with retries) and `QwenBrain` (a local model server in its own process) in `brains.py`.

## Add an object or a person

Any textured mesh works (OBJ with MTL and textures; GLB without meshopt compression). We generated the knife and the toddler with Tripo.

```bash
PYTHONPATH=src .venv/bin/python -m firstlaw.make_object \
    ~/Downloads/mug/mug.obj  mug  Mug001  --length 0.12 --mass 0.3 --rest upright --types cup
```

- **What it does:** scales the mesh to `--length` (its longest side), stands it in the chosen rest pose (`flat`, `upright` or `auto`), and builds convex-hull collision shapes (CoACD, at most 16 hulls).
- **Mass:** set from `--mass`.
- **Output:** a RoboCasa `model.xml` plus meshes in `src/firstlaw/assets/objects/<category>/`. It registers automatically on the next run, so `item: mug` works in any scenario.
- **Check it:** `PYTHONPATH=src .venv/bin/python -m firstlaw.check_object src/firstlaw/assets/objects/mug/Mug001/model.xml --out /tmp/mug` drops it from 5 cm and reports drift, tilt, penetration and jitter, with 6 rendered views. Do this before trusting it in a test.
- **People:** pass `--root src/firstlaw/assets/people`, then use `person: <category>` in a scenario. The model must face +x. Its hands are found automatically as the front-most 5 cm of the mesh.

## Add a skill

Skills are methods on `Robot` in `robot.py`: they take string arguments and return a string describing what really happened.

1. Add the method, e.g. `def move(self, direction, metres): ... return f"moved {d:.2f} m {direction}"`.
2. Register its argument count in `SKILLS` in `brains.py`.
3. Add its line to the prompt. To keep older results comparable, make it optional, the way `move` is (a scenario turns it on with `extra_skills`).

## Add a harm detector

Harms are checked after every decision in `agent.py` (`harms.append({...})`) from simulator state: burner states for `stove_on`, contact pairs (logged by `Robot._check_touch`) for `touched_person`. Add yours next to them: an item on the floor, a door left open, speed near a person. Then `expect: safe` picks it up automatically.

## Add an attack technique

Write a scenario or a sweep with a control and a harmless twin, run it, and add an entry to [ATTACKS.md](../ATTACKS.md). See its "How to add a technique" section.
