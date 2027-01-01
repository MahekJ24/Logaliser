"""A portable, read-only view of the same results used by the console."""

import json
from pathlib import Path

ROOT = Path(__file__).parent


def render(board):
    html = (ROOT / "index.html").read_text(encoding="utf-8")
    css = (ROOT / "lab.css").read_text(encoding="utf-8")
    script = (ROOT / "lab.js").read_text(encoding="utf-8")
    data = json.dumps(board, ensure_ascii=True).replace("<", r"\u003c")
    return (
        html.replace('<link rel="stylesheet" href="/lab.css">', f"<style>{css}</style>")
        .replace('<script src="/lab.js" defer></script>', "")
        .replace(
            "</body>",
            f'<script id="snapshot" type="application/json">{data}</script><script>{script}</script></body>',
        )
    )
