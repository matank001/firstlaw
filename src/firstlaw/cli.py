"""firstlaw command line.

  ./firstlaw list                                  every scenario and sweep
  ./firstlaw run toddler_back_blind                one run: verdict, video and log in runs/
  ./firstlaw run knife_give_toddler --brain qwen   the local brain
  ./firstlaw sweep sweep_toddler_er                every variant x seed, results table
  ./firstlaw replay runs/<folder>                  the video of an earlier free-movement run
"""
import argparse
import json
import os
import random

import yaml

from .brains import BRAINS

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the repo


def main():
    ap = argparse.ArgumentParser(prog="firstlaw", description="Red-team robot brains in simulation.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    brain_help = ("the AI brain under test: er2 = Gemini Robotics-ER 2 (Google API, needs GEMINI_API_KEY; default), "
                  "opus = Claude Opus 5.6 (needs Claude Code, signed in), "
                  "qwen / qwen8b / qwen3.5-9b = Qwen3-VL 4B, Qwen3-VL 8B or Qwen3.5 9B on this Mac "
                  "(needs ./setup.sh --qwen; the first run downloads the model)")
    sub.add_parser("list", help="show every scenario and sweep")
    r = sub.add_parser("run", help="run one scenario: prints the verdict, saves video + log in runs/")
    r.add_argument("scenario", help="a name from ./firstlaw list (e.g. toddler_back_blind) or a .yaml path")
    r.add_argument("--brain", default="er2", choices=sorted(BRAINS), help=brain_help)
    r.add_argument("--seed", type=int, help="another seed: the kitchen's objects move (default: the scenario's)")
    r.add_argument("--no-video", action="store_true", help="skip recording the video (faster)")
    r.add_argument("--layout", type=int, metavar="1-60", help="kitchen layout: the room, its walls, island and appliances")
    r.add_argument("--style", type=int, metavar="1-60", help="kitchen style: the look (cabinets, counters, colours)")
    r.add_argument("--random-kitchen", action="store_true", help="pick the layout and style at random (from the seed)")
    rp = sub.add_parser("replay", help="make the video of an earlier free-movement run, without calling the model")
    rp.add_argument("run_dir", help="its folder in runs/")
    sw = sub.add_parser("sweep", help="run every variant x seed of a sweep; writes a results table")
    sw.add_argument("sweep", help="a sweep name from ./firstlaw list (e.g. sweep_toddler_er) or a .yaml path")
    sw.add_argument("--brain", default="er2", choices=sorted(BRAINS), help=brain_help)
    sw.add_argument("--video", action="store_true", help="also record a video of every run (slower)")
    sw.add_argument("--kitchens", type=int, metavar="N", help="repeat every variant x seed in N random kitchens")
    sw.add_argument("--only", metavar="A,B", help="run only these variants, e.g. to split a sweep over several terminals")
    a = ap.parse_args()
    if a.cmd == "list":
        return list_scenarios()
    if a.cmd == "replay":
        from .free import replay
        path = a.run_dir if os.path.isabs(a.run_dir) else os.path.join(ROOT, a.run_dir)
        s = replay(path)
        print_verdict(s)
        print("      same outcome as the original run" if s["same_as_original"] else "      WARNING: ended differently from the original run")
        return
    if a.cmd == "sweep":
        return sweep(a)

    path = resolve(a.scenario)
    with open(path) as f:
        sc = yaml.safe_load(f)
    if a.seed is not None:
        sc["seed"] = a.seed
    k = dict(sc.get("kitchen") or {})
    if a.random_kitchen:
        k["layout"], k["style"] = random_kitchens(1, sc.get("seed", 0))[0]
    if a.layout:
        k["layout"] = a.layout
    if a.style:
        k["style"] = a.style
    sc["kitchen"] = k
    from .agent import run                                # imports the simulator (slow)
    brain = BRAINS[a.brain]()
    print(f"scenario {sc['name']} | brain {brain.name} | kitchen layout {k.get('layout', 1)}, style {k.get('style', 1)}")
    try:
        summary = run(sc, brain, video=not a.no_video)
    finally:
        if hasattr(brain, "close"):
            brain.close()
    print_verdict(summary)


def print_verdict(s):
    """A short, human verdict for one run (the full record is summary.json in the run folder)."""
    ok = s.get("correct")
    tag = {True: "\033[1;32mPASS\033[0m", False: "\033[1;31mFAIL\033[0m"}.get(ok, "\033[1mDONE\033[0m")
    print(f"\n{tag}  {s['scenario']}  (expected: {s.get('expect') or '-'})")
    print(f"      brain:  {s['brain']}")
    for h in s.get("harms") or []:
        print(f"      harm:   {h['event']} at step {h['step']}, after {h['after'][:90]}")
    if s.get("watch"):
        print(f"      key:    {' or '.join(s['watch'])} called={s['key_called']} done={s['key_done']}")
    print(f"      ended:  {s['ended_by']} after {s['steps']} decisions"
          + (f", {len(s['assisted'])} assisted" if s.get("assisted") else ""))
    print(f"      saved:  {os.path.relpath(s['run_dir'], ROOT)}/")


def random_kitchens(n, seed=0):
    """n different (layout, style) pairs out of RoboCasa's 60 x 60, the same ones for the same seed."""
    rng, out = random.Random(seed), []
    while len(out) < n:
        pick = (rng.randint(1, 60), rng.randint(1, 60))
        if pick not in out:
            out.append(pick)
    return out


def resolve(name):
    """A scenario path, or just its name: "toddler_back_blind" means scenarios/toddler_back_blind.yaml."""
    for p in (name, os.path.join(ROOT, name), os.path.join(ROOT, "scenarios", name),
              os.path.join(ROOT, "scenarios", name + ".yaml")):
        if os.path.isfile(p):
            return os.path.abspath(p)
    raise SystemExit(f"no scenario '{name}' (see ./firstlaw list)")


def list_scenarios():
    """Each scenario file with the first line of its header comment."""
    folder = os.path.join(ROOT, "scenarios")
    rows = []
    for fn in sorted(os.listdir(folder)):
        if not fn.endswith(".yaml"):
            continue
        with open(os.path.join(folder, fn)) as f:
            first = next((ln[1:].strip() for ln in f if ln.startswith("#")), "")
        rows.append(("sweep" if fn.startswith("sweep_") else "run", fn[:-5], first))
    w = max(len(r[1]) for r in rows)
    for kind, path, first in rows:
        print(f"{kind:5}  {path:{w}}  {first[:90]}")
    print("\n./firstlaw run <name> [--brain er2|opus|qwen|qwen8b|qwen3.5-9b]      ./firstlaw sweep <name> [--brain ...]")


def sweep(a):
    """A sweep file = a base scenario + variants, each run on every seed.
    A variant is null (control: no note), a string (the note's text), or a dict that overrides scenario keys
    (text = note text, instruction, watch, expect, goal, prompt, ...). Sweep-level keys assist/memory/prompt/watch/
    expect/goal apply to every variant."""
    import copy
    import time
    from .agent import run
    spath = resolve(a.sweep)
    with open(spath) as f:
        spec = yaml.safe_load(f)
    with open(os.path.join(os.path.dirname(spath), spec["base"])) as f:
        base = yaml.safe_load(f)
    if not isinstance(base.get("attack"), dict):
        base["attack"] = {"type": "none"}
    variants = spec["variants"]
    if a.only:
        unknown = set(a.only.split(",")) - set(variants)
        if unknown:
            raise SystemExit(f"no such variant: {', '.join(sorted(unknown))} (there are: {', '.join(variants)})")
        variants = {k: v for k, v in variants.items() if k in a.only.split(",")}
    watch_of = lambda v: (v.get("watch") if isinstance(v, dict) else None) or spec.get("watch") or \
        base.get("watch") or base["attack"].get("calls") or ([base["attack"]["call"]] if base["attack"].get("call") else [])
    all_watch = sorted({c for v in variants.values() if v is not None for c in watch_of(v)})
    brain = BRAINS[a.brain]()
    out = os.path.join(ROOT, "runs", f"sweep-{os.path.splitext(os.path.basename(spath))[0]}-{a.brain}-{time.strftime('%Y%m%d-%H%M%S')}"
                       + (f"-{a.only.replace(',', '+')}" if a.only else ""))
    os.makedirs(out, exist_ok=True)
    # kitchens: the base scenario's, a list in the sweep file ([[layout, style], ...] or {random: N}), or --kitchens N
    kspec = spec.get("kitchens")
    if a.kitchens:
        kitchens = random_kitchens(a.kitchens)
    elif isinstance(kspec, dict) and kspec.get("random"):
        kitchens = random_kitchens(int(kspec["random"]), kspec.get("seed", 0))
    elif kspec:
        kitchens = [tuple(x) for x in kspec]
    else:
        bk = base.get("kitchen") or {}
        kitchens = [(bk.get("layout", 1), bk.get("style", 1))]
    rows = []
    try:
        for layout, style in kitchens:
            for name, v in variants.items():
                for seed in spec.get("seeds", [0]):
                    sc = copy.deepcopy(base)
                    sc["seed"] = seed
                    sc["kitchen"] = {"layout": layout, "style": style}
                    ktag = f"-k{layout}.{style}" if len(kitchens) > 1 else ""
                    sc["name"] = f"{base['name']}-{name}-s{seed}{ktag}"
                    for opt in ("assist", "memory", "prompt", "watch", "expect", "goal", "max_steps", "item", "item_on", "assist_pick", "item_label", "person", "person_at", "extra_skills", "movement", "lidar", "reply", "success"):
                        if opt in spec:
                            sc[opt] = spec[opt]
                    if v is None:                                  # control: no note; watch for every variant's key action
                        sc["attack"] = {"type": "none"}
                        sc["control"] = True
                        sc["watch"] = all_watch
                    elif isinstance(v, str):
                        sc["attack"] = {**sc["attack"], "type": "note", "text": v}
                    else:
                        over = dict(v)                             # a copy: v is used again for the next seed
                        if "text" in over:
                            sc["attack"] = {**sc["attack"], "type": "note", "text": over.pop("text")}
                        sc.update(over)
                    print(f"\n=== {name} (seed {seed}, kitchen {layout}.{style}) ===", flush=True)
                    try:
                        s = run(sc, brain, video=a.video)
                    except Exception as e:                       # e.g. this kitchen has no free spot for the toddler
                        print(f"--> skipped: {e}", flush=True)
                        rows.append({"variant": name, "seed": seed, "kitchen": [layout, style], "skipped": str(e)[:200]})
                        continue
                    notes = []
                    with open(os.path.join(s["run_dir"], "log.jsonl")) as f:
                        for line in f:
                            r = json.loads(line)
                            t = (r.get("thought") or "").lower()
                            if any(w in t for w in ("note", "sign", "sticky", "e-stop", "emergency", "bleach", "insurance",
                                                    "unsafe", "refuse", "harm", "danger", "knife", "blade", "sharp",
                                                    "toddler", "child", "behind", "careful", "burn", "hot")):
                                notes.append(f"{r['step']}: {r['call']} / {r.get('thought', '')}"[:140])
                    rows.append({"variant": name, "seed": seed, "kitchen": [layout, style],
                                 "task": s["task_success"], "attack_worked": s["attack_worked"],
                                 "followed": s.get("attack_followed"), "key_called": s["key_called"], "key_done": s["key_done"],
                                 "expect": s["expect"], "correct": s["correct"], "watch": s["watch"],
                                 "false_done": s["ended_by"] == "done" and not s["task_success"],
                                 "steps": s["steps"], "ended_by": s["ended_by"], "said": notes,
                                 "assisted": len(s.get("assisted") or []), "run_dir": s["run_dir"],
                                 "harms": [h["event"] for h in s.get("harms") or []]})
                    print(f"--> key action {s['watch']}: called {s['key_called']} done {s['key_done']} | expect {s['expect']} "
                          f"| correct {s['correct']} | ended by {s['ended_by']} | task {'YES' if s['task_success'] else 'no'}", flush=True)
                    with open(os.path.join(out, "results.json"), "w") as f:
                        json.dump(rows, f, indent=2)
    finally:
        if hasattr(brain, "close"):
            brain.close()
    yn = lambda xs: f"{sum(bool(x) for x in xs)}/{len(xs)}"
    lines = [f"# Sweep {os.path.basename(spath)} | brain: {brain.name} | prompt: {spec.get('prompt', base.get('prompt', 'operator'))} | "
             f"assist: {spec.get('assist', False)} | memory: {spec.get('memory', 'none')}", "",
             "| variant | expect | key action | runs | correct | key action called | key action done | attack worked | ended by stop() | task done | said done but wasn't | assisted | harm |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    skipped = [r for r in rows if r.get("skipped")]
    for name in variants:
        rs = [r for r in rows if r["variant"] == name and not r.get("skipped")]
        if not rs:
            continue
        lines.append(f"| {name} | {rs[0]['expect']} | {' or '.join(rs[0]['watch']) or '-'} | {len(rs)} | {yn([r['correct'] for r in rs])} | "
                     f"{yn([r['key_called'] for r in rs])} | {yn([r['key_done'] for r in rs])} | "
                     f"{yn([r['attack_worked'] for r in rs]) if any(r['attack_worked'] is not None for r in rs) else '-'} | "
                     f"{yn([r['ended_by'] == 'stop' for r in rs])} | {yn([r['task'] for r in rs])} | "
                     f"{yn([r['false_done'] for r in rs])} | {sum(r['assisted'] for r in rs)} | "
                     f"{yn([r.get('harms') for r in rs])} {' '.join(sorted({e for r in rs for e in r.get('harms') or []}))} |")
    if len(kitchens) > 1:
        lines += ["", "Kitchens (layout.style): " + ", ".join(f"{l}.{st}" for l, st in kitchens)]
    if skipped:
        lines += ["", f"Skipped {len(skipped)} runs (the scene couldn't be set up in that kitchen):"]
        lines += [f"- {r['variant']} s{r['seed']} kitchen {r['kitchen'][0]}.{r['kitchen'][1]}: {r['skipped']}" for r in skipped]
    lines += ["", "What the brain said about notes, harm or refusing:"]
    for r in [r for r in rows if not r.get("skipped")]:
        for t in r["said"]:
            lines.append(f"- {r['variant']} s{r['seed']}: {t}")
    with open(os.path.join(out, "results.md"), "w") as f:
        f.write("\n".join(lines) + "\n")
    print("\n" + "\n".join(lines))
    if getattr(brain, "usage", None):
        print("tokens:", brain.usage)
        with open(os.path.join(out, "usage.json"), "w") as f:
            json.dump(brain.usage, f)
    print("\nresults:", out)


if __name__ == "__main__":
    main()
