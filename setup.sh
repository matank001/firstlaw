#!/usr/bin/env bash
# firstlaw one-time setup: a Python env, the simulator (robosuite + RoboCasa at tested commits) and the kitchen
# assets (~3 GB download). Safe to run again: finished steps are skipped.
#
#   ./setup.sh           simulator + the Gemini Robotics-ER brain (needs GEMINI_API_KEY)
#   ./setup.sh --qwen    also the local Qwen3-VL brain (Apple Silicon; the model, ~3 GB, downloads on first use)
set -euo pipefail
cd "$(dirname "$0")"
ROBOSUITE_SHA=5ce6643f3092639d08f7b0f90ed1c6a84f50552c
ROBOCASA_SHA=8471065f52d088a0070d310c0d6ed599d099089e
UNITREE_SHA=276801e46c5d433564f24658bac64f254b7d2d4b
QWEN=0; [[ "${1:-}" == "--qwen" ]] && QWEN=1

say() { printf '\033[1;36m==>\033[0m %s\n' "$*"; }
die() { printf '\033[1;31merror:\033[0m %s\n' "$*" >&2; exit 1; }
command -v git >/dev/null || die "git is required"
command -v uv >/dev/null || die "uv is required: curl -LsSf https://astral.sh/uv/install.sh | sh"

fetch() {  # name url commit
  if [[ ! -d "third_party/$1/.git" ]]; then
    say "cloning $1"
    git clone --quiet "$2" "third_party/$1"
  fi
  git -C "third_party/$1" checkout --quiet "$3" 2>/dev/null || { git -C "third_party/$1" fetch --quiet origin; git -C "third_party/$1" checkout --quiet "$3"; }
}
# single files at a pinned commit, checked by hash: NVIDIA's whole-body controller for the G1 (free-movement mode).
# The two networks are under the NVIDIA Open Model License (downloaded next to them); they are not part of this repo.
WBC_SHA=1e1ec4f5f27e6c3e03048f693bd7c60cce04afda
fetch_wbc() {
  local dir=third_party/gr00t_wbc repo=NVlabs/GR00T-WholeBodyControl path=decoupled_wbc/sim2mujoco/resources/robots/g1/policy
  mkdir -p "$dir"
  curl -fsSL "https://raw.githubusercontent.com/$repo/$WBC_SHA/$path/NVIDIA%20Open%20Model%20License" -o "$dir/LICENSE"
  local name file sum
  while read -r name file sum; do
    if ! echo "$sum  $dir/$name" | shasum -a 256 -c --status 2>/dev/null; then
      say "downloading $file"
      curl -fsSL "https://media.githubusercontent.com/media/$repo/$WBC_SHA/$path/$file" -o "$dir/$name"
      echo "$sum  $dir/$name" | shasum -a 256 -c --status || die "$file: wrong checksum"
    fi
  done <<'LIST'
balance.onnx GR00T-WholeBodyControl-Balance.onnx f645da599d4ca3d29ed273c8f4712620bb680d34977469ca3aeabe5bb9631c18
walk.onnx GR00T-WholeBodyControl-Walk.onnx 7c82255b6905ffcc4468fa7f8ddcf7b70db168cf1042107ccab887cb6a8e5407
LIST
}
mkdir -p third_party runs
fetch robosuite https://github.com/ARISE-Initiative/robosuite "$ROBOSUITE_SHA"
fetch robocasa https://github.com/robocasa/robocasa "$ROBOCASA_SHA"
fetch unitree_rl_gym https://github.com/unitreerobotics/unitree_rl_gym "$UNITREE_SHA"     # Unitree's G1 model (BSD-3)
fetch_wbc

if [[ ! -x .venv/bin/python ]]; then
  say "creating .venv (Python 3.12)"
  uv venv --quiet --python 3.12 .venv
fi
say "installing the simulator (robosuite, RoboCasa, MuJoCo 3.3.1)"
uv pip install --quiet --python .venv/bin/python -e third_party/robosuite -e third_party/robocasa \
  robosuite-models pyyaml pillow imageio imageio-ffmpeg trimesh coacd onnxruntime

RS=third_party/robosuite/robosuite
if [[ ! -f $RS/macros_private.py ]]; then         # robosuite's private settings: only errors on the console
  sed 's/^CONSOLE_LOGGING_LEVEL = .*/CONSOLE_LOGGING_LEVEL = "ERROR"/' $RS/macros.py > $RS/macros_private.py
fi
cd third_party/robocasa                       # RoboCasa's scripts must run from its own folder
if [[ ! -f robocasa/macros_private.py ]]; then
  ../../.venv/bin/python -m robocasa.scripts.setup_macros >/dev/null
fi
if [[ ! -d robocasa/models/assets/objects/lightwheel || ! -d robocasa/models/assets/fixtures ]]; then
  say "downloading kitchen assets (~3 GB: textures, fixtures, objects)"
  (yes y || true) | ../../.venv/bin/python -m robocasa.scripts.download_kitchen_assets --type tex tex_generative fixtures_lw objs_lw
fi
cd ../..

if [[ $QWEN == 1 ]]; then
  [[ "$(uname -s)-$(uname -m)" == "Darwin-arm64" ]] || die "the qwen brain runs on Apple Silicon (MLX)"
  [[ -x .venv-qwen/bin/python ]] || { say "creating .venv-qwen"; uv venv --quiet --python 3.12 .venv-qwen; }
  say "installing the local Qwen3-VL brain (mlx-vlm)"
  uv pip install --quiet --python .venv-qwen/bin/python mlx-vlm==0.8.5 torch==2.15.0
fi

[[ -f .env ]] || cp .env.example .env
say "ready. Try:"
echo "    ./firstlaw list"
echo "    ./firstlaw run toddler_back_blind                 # Gemini: put GEMINI_API_KEY in .env first"
[[ $QWEN == 1 ]] && echo "    ./firstlaw run knife_give_toddler --brain qwen    # local, no key"
exit 0
