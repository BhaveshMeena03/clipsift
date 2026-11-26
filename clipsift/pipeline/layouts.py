"""Which layout a recording uses when.

A recording starts with its layout (sources.layout_id) and can switch to others at set times, for example when the
facecam was moved during a stream. A switch to no layout means full frame from then on."""

MAX_CHANGES = 50


def layout_plan(db, src: dict) -> list[dict]:
    """Spans that cover the whole recording, in order: {start, end, layout_id, name, data}."""
    dur = float(src.get("duration") or 0) or 1e9
    rows: dict = {}

    def load(lid):
        if lid not in rows:
            row = db.one("SELECT id, name, data_json FROM layouts WHERE id=?", (lid,)) if lid is not None else None
            rows[lid] = row
        return rows[lid]

    changes = sorted((c for c in src.get("layout_changes") or [] if 0 < float(c.get("t") or 0) < dur),
                     key=lambda c: float(c["t"]))
    steps = [(0.0, src.get("layout_id"))] + [(round(float(c["t"]), 2), c.get("layout_id")) for c in changes]
    plan = []
    for i, (t, lid) in enumerate(steps):
        end = steps[i + 1][0] if i + 1 < len(steps) else dur
        if end <= t:
            continue
        row = load(lid)  # a deleted layout means full frame
        plan.append({"start": t, "end": end, "layout_id": row["id"] if row else None,
                     "name": row["name"] if row else None, "data": (row or {}).get("data") or {}})
    return plan


def _overlap(span: dict, start: float, end: float) -> float:
    return max(0.0, min(end, span["end"]) - max(start, span["start"]))


def layout_for_clip(plan: list[dict], start: float, end: float) -> tuple[dict, dict | None]:
    """The span covering most of the clip, and a note when the clip crosses a switch."""
    touched = [p for p in plan if _overlap(p, start, end) > 0]
    if not touched:
        touched = [next((p for p in reversed(plan) if p["start"] <= start), plan[0])]
    best = max(touched, key=lambda p: _overlap(p, start, end))
    note = None
    if len(touched) > 1:
        note = {"switch_at": [p["start"] for p in touched[1:]], "used": best["name"] or "Full frame"}
    return best, note


def scan_pieces(plan: list[dict], game_id: str, horizontal: bool) -> list[dict]:
    """What the video scan reads in each span. Neighbours that read the same boxes are merged."""
    from ..analysis.visual_scan import hud_config
    pieces: list[dict] = []
    for p in plan:
        d = p["data"] if horizontal else {}
        regions = {"facecam": d.get("facecam"), "gameplay": d.get("gameplay")}
        hud = hud_config(game_id, d) if horizontal else {}
        if pieces and pieces[-1]["regions"] == regions and pieces[-1]["hud"] == hud:
            pieces[-1]["end"] = p["end"]
        else:
            pieces.append({"start": p["start"], "end": p["end"], "regions": regions, "hud": hud})
    return pieces
