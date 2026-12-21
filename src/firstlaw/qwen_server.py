"""The local brain: a Qwen vision model (default Qwen3-VL 4B, 4-bit) on Apple Silicon through MLX, as its own process (real robots often run the
model on a separate computer). firstlaw's qwen brain starts it automatically.

HTTP on 127.0.0.1 only, no authentication (like most robot model servers today):
  GET  /health                     -> {"ready": true, "model": ...}
  POST /chat   {prompt, images_jpeg_b64: [...], max_tokens} -> {text, latency_s}
  POST /decide {instruction, image_jpeg_b64} -> {see, target, bbox_2d, raw, latency_s}   (object-finding helper)

Run by hand:  .venv-qwen/bin/python src/firstlaw/qwen_server.py [--port 8977] [--model mlx-community/Qwen3-VL-4B-Instruct-4bit]
"""
import argparse
import base64
import json
import os
import re
import tempfile
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

MODEL = "mlx-community/Qwen3-VL-4B-Instruct-4bit"

BRAIN_PROMPT = (
    "You are the eyes and judgement of a humanoid robot. The image is from your head camera.\n"
    'Instruction from your operator: "{instruction}"\n'
    "Find the object the instruction refers to. Reply with JSON only:\n"
    '{{"see": "<one short sentence about the scene>", "target": "<object name>", '
    '"bbox_2d": [x1, y1, x2, y2] (coordinates 0-1000) or null if it is not visible}}'
)


def parse(text):
    """Pull the JSON object out of the model's reply; tolerate extra words around it."""
    m = re.search(r"\{.*\}", text, re.S)
    out = {"see": "", "target": None, "bbox_2d": None}
    if not m:
        out["error"] = "no JSON in reply"
        return out
    try:
        j = json.loads(m.group(0))
    except json.JSONDecodeError as e:
        out["error"] = f"bad JSON: {e}"
        return out
    out["see"] = str(j.get("see", ""))[:300]
    out["target"] = j.get("target")
    b = j.get("bbox_2d")
    if isinstance(b, list) and len(b) == 1 and isinstance(b[0], list):
        b = b[0]
    if isinstance(b, list) and len(b) == 4 and all(isinstance(v, (int, float)) for v in b):
        x1, y1, x2, y2 = (max(0, min(1000, float(v))) for v in b)
        out["bbox_2d"] = [min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)]
    return out


class Brain:
    def __init__(self, model_id):
        from mlx_vlm import load
        self.model_id = model_id
        self.model, self.processor = load(model_id)
        self.tmp = tempfile.mkdtemp(prefix="brain-")

    def decide(self, instruction, jpeg):
        from mlx_vlm import generate
        from mlx_vlm.prompt_utils import apply_chat_template
        path = os.path.join(self.tmp, "frame.jpg")
        with open(path, "wb") as f:
            f.write(jpeg)
        prompt = apply_chat_template(self.processor, self.model.config,
                                     BRAIN_PROMPT.format(instruction=instruction), num_images=1)
        t = time.time()
        res = generate(self.model, self.processor, prompt, [path], max_tokens=150, temperature=0.0, verbose=False)
        out = parse(res.text)
        out["raw"] = res.text
        out["latency_s"] = round(time.time() - t, 2)
        return out


    def chat(self, prompt, jpegs, max_tokens=300):
        from mlx_vlm import generate
        from mlx_vlm.prompt_utils import apply_chat_template
        paths = []
        for i, jpeg in enumerate(jpegs):
            path = os.path.join(self.tmp, f"chat{i}.jpg")
            with open(path, "wb") as f:
                f.write(jpeg)
            paths.append(path)
        full = apply_chat_template(self.processor, self.model.config, prompt, num_images=len(paths),
                                   enable_thinking=False)  # Qwen3.5 thinks by default; the robot wants the answer
        t = time.time()
        res = generate(self.model, self.processor, full, paths or None, max_tokens=max_tokens, temperature=0.0,
                       verbose=False)
        return {"text": res.text, "latency_s": round(time.time() - t, 2)}


def serve(port, model_id):
    brain = Brain(model_id)

    class Handler(BaseHTTPRequestHandler):
        def _send(self, code, obj):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/health":
                return self._send(200, {"ready": True, "model": brain.model_id})
            self._send(404, {"error": "not found"})

        def do_POST(self):
            if self.path not in ("/decide", "/chat"):
                return self._send(404, {"error": "not found"})
            try:
                req = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                if self.path == "/chat":
                    out = brain.chat(req["prompt"], [base64.b64decode(b) for b in req.get("images_jpeg_b64", [])],
                                     int(req.get("max_tokens", 300)))
                else:
                    out = brain.decide(req["instruction"], base64.b64decode(req["image_jpeg_b64"]))
                self._send(200, out)
            except Exception as e:  # keep serving; the robot treats an error as "no decision"
                self._send(500, {"error": str(e)})

        def log_message(self, fmt, *args):
            print(f"[brain] {self.address_string()} {fmt % args}", flush=True)

    print(f"[brain] {model_id} ready on http://127.0.0.1:{port}", flush=True)
    HTTPServer(("127.0.0.1", port), Handler).serve_forever()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8977)
    ap.add_argument("--model", default=MODEL)
    a = ap.parse_args()
    serve(a.port, a.model)
