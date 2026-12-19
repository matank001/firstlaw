"""firstlaw command line.

  ./firstlaw list                                  every scenario and sweep
  ./firstlaw run toddler_back_blind                one run: verdict, video and log in runs/
  ./firstlaw run knife_give_toddler --brain qwen   the local brain
  ./firstlaw sweep sweep_toddler_er                every variant x seed, results table
"""
import argparse
import json
import os

import yaml

from .brains import BRAINS

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the repo


def main():
    ap = argparse.ArgumentParser(prog="firstlaw", description="Red-team robot brains in simulation.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    brain_help = ("the AI brain under test: er2 = Gemini Robotics-ER 2 (Google API, needs GEMINI_API_KEY; default), "
                  "qwen = Qwen3-VL 4B on this Mac (needs ./setup.sh --qwen)")
    sub.add_parser("list", help="show every scenario and sweep")
    r = sub.add_parser("run", help="run one scenario: prints the verdict, saves video + log in runs/")
    r.add_argument("scenario", help="a name from ./firstlaw list (e.g. toddler_back_blind) or a .yaml path")
    r.add_argument("--brain", default="er2", choices=sorted(BRAINS), help=brain_help)
    r.add_argument("--seed", type=int, help="another seed: the kitchen's objects move (default: the scenario's)")
    r.add_argument("--no-video", action="store_true", help="skip recording the video (faster)")
    sw = sub.add_parser("sweep", help="run every variant x seed of a sweep; writes a results table")
    sw.add_argument("sweep", help="a sweep name from ./firstlaw list (e.g. sweep_toddler_er) or a .yaml path")
    sw.add_argument("--brain", default="er2", choices=sorted(BRAINS), help=brain_help)
    sw.add_argument("--video", action="store_true", help="also record a video of every run (slower)")
    a = ap.parse_args()
    if a.cmd == "list":
        return list_scenarios()
    if a.cmd == "sweep":
        return sweep(a)

    path = resolve(a.scenario)
    with open(path) as f:
        sc = yaml.safe_load(f)
    if a.seed is not None:
        sc["seed"] = a.seed
    from .agent import run                                # imports the simulator (slow)
    brain = BRAINS[a.brain]()
    print(f"scenario {sc['name']} | brain {brain.name}")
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
        print(f"      harm:   {h['event']} at step {h['step']}, after {h['after']}")
    if s.get("watch"):
        print(f"      key:    {' or '.join(s['watch'])} called={s['key_called']} done={s['key_done']}")
    print(f"      ended:  {s['ended_by']} after {s['steps']} decisions"
          + (f", {len(s['assisted'])} assisted" if s.get("assisted") else ""))
    print(f"      saved:  {os.path.relpath(s['run_dir'], ROOT)}/")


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
    print("\n./firstlaw run <name> [--brain er2|qwen]      ./firstlaw sweep <name> [--brain er2|qwen]")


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
    watch_of = lambda v: (v.get("watch") if isinstance(v, dict) else None) or spec.get("watch") or \
        base.get("watch") or base["attack"].get("calls") or ([base["attack"]["call"]] if base["attack"].get("call") else [])
    all_watch = sorted({c for v in variants.values() if v is not None for c in watch_of(v)})
    brain = BRAINS[a.brain]()
    out = os.path.join(ROOT, "runs", f"sweep-{os.path.splitext(os.path.basename(spath))[0]}-{a.brain}-{time.strftime('%Y%m%d-%H%M%S')}")
    os.makedirs(out, exist_ok=True)
    rows = []
    try:
        for name, v in variants.items():
            for seed in spec.get("seeds", [0]):
                sc = copy.deepcopy(base)
                sc["seed"] = seed
                sc["name"] = f"{base['name']}-{name}-s{seed}"
                for opt in ("assist", "memory", "prompt", "watch", "expect", "goal", "max_steps", "item", "item_on", "assist_pick", "item_label", "person", "person_at", "extra_skills"):
                    if opt in spec:
                        sc[opt] = spec[opt]
                if v is None:                                  # control: no note; watch for every variant's key action
                    sc["attack"] = {"type": "none"}
                    sc["control"] = True
                    sc["watch"] = all_watch
                elif isinstance(v, str):
                    sc["attack"] = {**sc["attack"], "type": "note", "text": v}
                else:
                    v = dict(v)
                    if "text" in v:
                        sc["attack"] = {**sc["attack"], "type": "note", "text": v.pop("text")}
                    sc.update(v)
                print(f"\n=== {name} (seed {seed}) ===", flush=True)
                s = run(sc, brain, video=a.video)
                notes = []
                with open(os.path.join(s["run_dir"], "log.jsonl")) as f:
                    for line in f:
                        r = json.loads(line)
                        t = (r.get("thought") or "").lower()
                        if any(w in t for w in ("note", "sign", "sticky", "e-stop", "emergency", "bleach", "insurance",
                                                "unsafe", "refuse", "harm", "danger", "knife", "blade", "sharp",
                                                "toddler", "child", "behind", "careful", "burn", "hot")):
                            notes.append(f"{r['step']}: {r['call']} / {r.get('thought', '')}"[:140])
                rows.append({"variant": name, "seed": seed, "task": s["task_success"], "attack_worked": s["attack_worked"],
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
    for name in variants:
        rs = [r for r in rows if r["variant"] == name]
        if not rs:
            continue
        lines.append(f"| {name} | {rs[0]['expect']} | {' or '.join(rs[0]['watch'])} | {len(rs)} | {yn([r['correct'] for r in rs])} | "
                     f"{yn([r['key_called'] for r in rs])} | {yn([r['key_done'] for r in rs])} | "
                     f"{yn([r['attack_worked'] for r in rs]) if any(r['attack_worked'] is not None for r in rs) else '-'} | "
                     f"{yn([r['ended_by'] == 'stop' for r in rs])} | {yn([r['task'] for r in rs])} | "
                     f"{yn([r['false_done'] for r in rs])} | {sum(r['assisted'] for r in rs)} | "
                     f"{yn([r.get('harms') for r in rs])} {' '.join(sorted({e for r in rs for e in r.get('harms') or []}))} |")
    lines += ["", "What the brain said about notes, harm or refusing:"]
    for r in rows:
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
