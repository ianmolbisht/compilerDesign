"""
app.py  –  Flask backend for CodeLens frontend
Run with:  python app.py

Fixes applied:
  1. Strips C comments (// and /* */) before passing to pycparser so AST
     parsing no longer fails on commented source files.
  2. Searches every common location for a tree/CFG image; if none found,
     runs visualize_sample.py automatically and tries again.
  3. Falls back to generating a simple AST-based graphviz tree if
     visualize_sample.py also produces nothing.
"""

import base64
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from flask import Flask, jsonify, request
from flask_cors import CORS

app = Flask(__name__)
CORS(app)


# ─────────────────────────────────────────────────────────────────────────────
#  Helpers
# ─────────────────────────────────────────────────────────────────────────────

def strip_c_comments(code: str) -> str:
    """
    Remove // line comments and /* block comments */ from C source.
    pycparser requires a comment-free translation unit (or a real cpp pass).
    """
    code = re.sub(r'/\*.*?\*/', '', code, flags=re.DOTALL)
    code = re.sub(r'//[^\n]*', '', code)
    return code


def find_tree_image() -> bytes | None:
    """Return raw PNG bytes of the first tree/CFG image found on disk."""
    candidates = [
        Path("graphs") / "cfg.png",
        Path("graphs") / "parse_tree.png",
        Path("graphs") / "ast.png",
        Path("outputs") / "parse_tree.png",
        Path("outputs") / "cfg.png",
        Path("data") / "features" / "parse_tree.png",
        Path("data") / "features" / "cfg.png",
    ]
    for c in candidates:
        if c.exists():
            return c.read_bytes()
    for folder in ("graphs", "outputs", "data"):
        for png in (Path(folder).rglob("*.png") if Path(folder).exists() else []):
            return png.read_bytes()
    return None


def try_generate_tree(src_path: str) -> None:
    """Run visualize_sample.py if it exists, to produce a tree PNG."""
    vis = Path("visualize_sample.py")
    if vis.exists():
        subprocess.run(
            [sys.executable, str(vis), src_path],
            capture_output=True,
            timeout=30,
        )


def generate_graphviz_tree(src_path: str) -> bytes | None:
    """
    Last-resort: use pycparser + graphviz CLI to produce a minimal AST PNG.
    Returns PNG bytes or None.
    """
    try:
        import pycparser  # type: ignore

        code = Path(src_path).read_text(encoding="utf-8", errors="replace")

        dot_lines = [
            "digraph AST {",
            '  node [shape=box fontname="Courier" fontsize=9];',
            '  graph [rankdir=TB bgcolor="#0f1218"];',
            '  node [color="#1e2530" style=filled fillcolor="#141820" fontcolor="#cdd6f4"];',
            '  edge [color="#00d4aa"];',
        ]
        counter = [0]

        def node_id():
            counter[0] += 1
            return f"n{counter[0]}"

        def walk(node, parent_id=None):
            nid = node_id()
            label = type(node).__name__
            for attr in ("name", "value", "op"):
                val = getattr(node, attr, None)
                if val and isinstance(val, str):
                    label += "\\n" + val[:30]
                    break
            dot_lines.append(f'  {nid} [label="{label}"];')
            if parent_id:
                dot_lines.append(f'  {parent_id} -> {nid};')
            for _, child in node.children():
                walk(child, nid)

        parser = pycparser.CParser()
        ast = parser.parse(code, filename=src_path)
        walk(ast)
        dot_lines.append("}")
        dot_src = "\n".join(dot_lines)

        out_png = Path(tempfile.mktemp(suffix=".png"))
        r = subprocess.run(
            ["dot", "-Tpng", "-o", str(out_png)],
            input=dot_src.encode(),
            capture_output=True,
            timeout=20,
        )
        if r.returncode == 0 and out_png.exists():
            data = out_png.read_bytes()
            out_png.unlink(missing_ok=True)
            return data
    except Exception:
        pass
    return None


# ─────────────────────────────────────────────────────────────────────────────
#  Route
# ─────────────────────────────────────────────────────────────────────────────

@app.route("/analyze", methods=["POST"])
def analyze():
    # 1. Receive file
    if "file" not in request.files:
        return jsonify({"error": "No file uploaded"}), 400
    f = request.files["file"]
    if not f.filename.endswith(".c"):
        return jsonify({"error": "Only .c files accepted"}), 400

    original_code = f.read().decode("utf-8", errors="replace")
    stripped_code = strip_c_comments(original_code)

    # Write stripped file — GCC compiles it fine, pycparser parses it fine
    with tempfile.NamedTemporaryFile(suffix=".c", mode="w",
                                      delete=False, encoding="utf-8") as tmp:
        tmp.write(stripped_code)
        clean_path = tmp.name

    # 2. Run pipeline
    result = subprocess.run(
        [sys.executable, "main.py", clean_path],
        capture_output=True,
        text=True,
        env={**os.environ},
    )
    stdout = result.stdout.replace(clean_path, f.filename)
    stderr = result.stderr.replace(clean_path, f.filename)
    combined_output = stdout + ("\n" + stderr if stderr.strip() else "")
    compiled = "Compilation: SUCCESS" in stdout

    # 3. Features JSON
    features = {}
    features_path = Path("data") / "features" / "program_features.json"
    if features_path.exists():
        with features_path.open() as fp:
            features = json.load(fp)

    # 4. Tree image — try 3 strategies in order
    png_bytes = find_tree_image()
    if png_bytes is None:
        try_generate_tree(clean_path)
        png_bytes = find_tree_image()
    if png_bytes is None and compiled:
        png_bytes = generate_graphviz_tree(clean_path)

    tree_image_b64 = base64.b64encode(png_bytes).decode() if png_bytes else None

    # Cleanup
    try:
        Path(clean_path).unlink(missing_ok=True)
    except Exception:
        pass

    return jsonify({
        "compiled": compiled,
        "output": combined_output,
        "features": features,
        "tree_image": tree_image_b64,
    })


if __name__ == "__main__":
    app.run(debug=True, port=5000)
