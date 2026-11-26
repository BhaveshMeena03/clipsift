"""Layouts that switch during a recording (a facecam moved mid-stream)."""
import sqlite3
import subprocess
import time

from clipsift.analysis import visual_scan
from clipsift.analysis.visual_scan import BLOCK_S, piece_tag, scan_span
from clipsift.db import DB, SCHEMA, SCHEMA_VERSION
from clipsift.pipeline.layouts import layout_for_clip, layout_plan, scan_pieces
from tests.conftest import make_home, needs_media

BOTTOM_RIGHT = {"facecam": [0.7, 0.65, 0.3, 0.35], "gameplay": [0.25, 0.0, 0.5, 1.0], "gameplay_mode": "crop"}
TOP_LEFT = {"facecam": [0.0, 0.0, 0.3, 0.35], "gameplay": [0.25, 0.0, 0.5, 1.0], "gameplay_mode": "crop"}


def _layout(db, name, data):
    return db.insert("layouts", name=name, data_json=data, created_at=time.time(), updated_at=time.time())


def _source(db, path="x.mp4", **kw):
    sid = db.insert("sources", kind="local", path=str(path), title="s", duration=3600.0, orientation="horizontal",
                    info_json={"width": 1920, "height": 1080, "fps": 60, "audio": []}, game="wardogs",
                    created_at=time.time(), updated_at=time.time(), **kw)
    return db.one("SELECT * FROM sources WHERE id=?", (sid,))


def test_old_database_gets_layout_switches(tmp_path):
    f = tmp_path / "old.db"
    c = sqlite3.connect(f)
    c.executescript(SCHEMA.replace("  layout_changes_json TEXT DEFAULT '[]',", ""))
    c.execute("INSERT INTO sources(kind, title) VALUES ('local', 'from before')")
    c.execute("PRAGMA user_version=1")
    c.commit()
    c.close()
    db = DB(f)
    assert db.one("SELECT * FROM sources")["layout_changes"] == []
    assert db.one("PRAGMA user_version")["user_version"] == SCHEMA_VERSION
    assert not db.one("SELECT * FROM glossary WHERE term='CS2'")  # defaults are only added to a new database


def test_new_column_is_fine_when_another_process_adds_it_first(tmp_path):
    f = tmp_path / "x.db"
    mine, other = sqlite3.connect(f), sqlite3.connect(f)
    mine.execute("CREATE TABLE sources (id INTEGER)")
    mine.commit()

    class Racing:
        """Sees the old table, then the worker process adds the column just before this one does."""
        def execute(self, sql, *args):
            if sql.startswith("ALTER"):
                other.execute(sql)
                other.commit()
            return mine.execute(sql, *args)
    DB._add_column(Racing(), "sources", "layout_changes_json", "TEXT DEFAULT '[]'")
    assert "layout_changes_json" in {r[1] for r in mine.execute("PRAGMA table_info(sources)")}


def test_plan_covers_the_recording_and_a_deleted_layout_is_full_frame(tmp_path):
    db = DB(tmp_path / "db.sqlite")
    a, b = _layout(db, "bottom right", BOTTOM_RIGHT), _layout(db, "top left", TOP_LEFT)
    src = _source(db, layout_id=a, layout_changes_json=[{"t": 3000, "layout_id": 999}, {"t": 1800, "layout_id": b},
                                                        {"t": 9000, "layout_id": a}])
    plan = layout_plan(db, src)
    assert [(p["start"], p["end"], p["name"]) for p in plan] == [(0.0, 1800.0, "bottom right"),
                                                                 (1800.0, 3000.0, "top left"), (3000.0, 3600.0, None)]
    assert plan[1]["data"]["facecam"] == TOP_LEFT["facecam"] and plan[2]["data"] == {}
    no_switch = layout_plan(db, _source(db, layout_id=a))
    assert len(no_switch) == 1 and no_switch[0]["end"] == 3600.0


def test_clip_uses_the_layout_covering_most_of_it(tmp_path):
    db = DB(tmp_path / "db.sqlite")
    a, b = _layout(db, "bottom right", BOTTOM_RIGHT), _layout(db, "top left", TOP_LEFT)
    plan = layout_plan(db, _source(db, layout_id=a, layout_changes_json=[{"t": 1800, "layout_id": b}]))
    assert layout_for_clip(plan, 100, 130) == (plan[0], None)
    assert layout_for_clip(plan, 2000, 2030) == (plan[1], None)
    span, note = layout_for_clip(plan, 1790, 1830)
    assert span is plan[1] and note == {"switch_at": [1800.0], "used": "top left"}


def test_scan_pieces_merge_neighbours_that_read_the_same_boxes(tmp_path):
    db = DB(tmp_path / "db.sqlite")
    a, b = _layout(db, "a", BOTTOM_RIGHT), _layout(db, "b", TOP_LEFT)
    same = _layout(db, "a again, other brand", {**BOTTOM_RIGHT, "brand": {"text": "x"}})
    plan = layout_plan(db, _source(db, layout_id=a, layout_changes_json=[{"t": 600, "layout_id": same},
                                                                        {"t": 1800, "layout_id": b}]))
    pieces = scan_pieces(plan, "wardogs", horizontal=True)
    assert [(p["start"], p["end"]) for p in pieces] == [(0.0, 1800.0), (1800.0, 3600.0)]
    assert pieces[1]["regions"]["facecam"] == TOP_LEFT["facecam"] and "killfeed" in pieces[1]["hud"]
    vertical = scan_pieces(plan, "wardogs", horizontal=False)
    assert len(vertical) == 1 and vertical[0]["regions"] == {"facecam": None, "gameplay": None}


def test_scan_switches_boxes_at_the_change(monkeypatch):
    calls = []

    def fake(path, start, end, *, regions, hud_cfg, on_progress=None, **kw):
        calls.append((round(start, 3), round(end, 3), regions["facecam"]))
        return {"t": [start], "motion": [], "bright": [], "cut": [], "face": [], "gp": [], "events": []}
    monkeypatch.setattr(visual_scan, "scan_range", fake)
    pieces = [{"start": 0.0, "end": 100.0, "regions": {"facecam": "BR"}, "hud": {}},
              {"start": 100.0, "end": 200.0, "regions": {"facecam": "TL"}, "hud": {}}]
    out = scan_span("x.mp4", 50, 150, pieces=pieces, ocr=None, names=[], game_id="wardogs", fps=1.0,
                    keyframes_only=False)
    assert calls == [(50, 99.999, "BR"), (100, 150, "TL")] and out["t"] == [50, 100]
    calls.clear()
    scan_span("x.mp4", 120, 180, pieces=pieces, ocr=None, names=[], game_id="wardogs", fps=1.0, keyframes_only=False)
    assert calls == [(120, 180, "TL")]


def test_block_caches_before_a_switch_keep_their_names():
    base = {"regions": {"facecam": [0.7, 0.65, 0.3, 0.35]}, "hud": {}}
    moved = {"regions": {"facecam": [0.0, 0.0, 0.3, 0.35]}, "hud": {}}
    one = [{"start": 0.0, "end": 4 * BLOCK_S, **base}]
    two = [{"start": 0.0, "end": 2.5 * BLOCK_S, **base}, {"start": 2.5 * BLOCK_S, "end": 4 * BLOCK_S, **moved}]
    assert piece_tag(0, BLOCK_S, one) == piece_tag(0, BLOCK_S, two) == ""
    assert piece_tag(BLOCK_S, 2 * BLOCK_S, two) == ""
    t2, t3 = piece_tag(2 * BLOCK_S, 3 * BLOCK_S, two), piece_tag(3 * BLOCK_S, 4 * BLOCK_S, two)
    assert t2 and t3 and t2 != t3
    later = [two[0] | {"end": 2.6 * BLOCK_S}, two[1] | {"start": 2.6 * BLOCK_S}]
    assert piece_tag(2 * BLOCK_S, 3 * BLOCK_S, later) != t2  # moving the switch rescans that block
    assert piece_tag(3 * BLOCK_S, 4 * BLOCK_S, later) == t3


def test_export_uses_the_layout_at_the_clip(tmp_path):
    from clipsift.pipeline.export import build_spec
    paths, db = make_home(tmp_path)
    video = tmp_path / "stream.mp4"
    video.write_bytes(b"not decoded here")
    a, b = _layout(db, "bottom right", BOTTOM_RIGHT), _layout(db, "top left", TOP_LEFT)
    src = _source(db, video, layout_id=a, layout_changes_json=[{"t": 1800, "layout_id": b}])
    early = db.insert("candidates", source_id=src["id"], start=100, end=130, category="skill")
    late = db.insert("candidates", source_id=src["id"], start=2000, end=2030, category="skill")
    for cid, fc in ((early, BOTTOM_RIGHT["facecam"]), (late, TOP_LEFT["facecam"])):
        spec, _, _ = build_spec(db, paths, db.settings(), cid, preview=True)
        assert spec.layout["facecam"] == fc


@needs_media
def test_scan_reads_a_moved_facecam(tmp_path):
    """A facecam that jumps from bottom right to top left at 10 s: with the switch its movement is still read."""
    clip = tmp_path / "moved.mp4"
    # overlay works out its position every frame (drawbox only once)
    face = "[0][1]overlay=x='if(lt(t,10),250,10)+8*sin(t*5)':y='if(lt(t,10),125,10)'"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=320x180:r=10:d=20", "-f", "lavfi",
                    "-i", "color=c=white:s=50x40:r=10:d=20", "-filter_complex", face, "-c:v", "libx264", "-g", "10",
                    "-pix_fmt", "yuv420p", str(clip)], check=True)
    br = {"facecam": [0.7, 0.6, 0.3, 0.4], "gameplay": None}
    tl = {"facecam": [0.0, 0.0, 0.3, 0.4], "gameplay": None}
    kw = dict(ocr=None, names=[], game_id="generic", fps=2.0, keyframes_only=False)

    def face_after_move(pieces):
        out = scan_span(clip, 0, 20, pieces=pieces, **kw)
        late = [f for t, f in zip(out["t"], out["face"], strict=True) if t > 11]
        return sum(late) / len(late)
    one = [{"start": 0.0, "end": 20.0, "regions": br, "hud": {}}]
    switched = [{"start": 0.0, "end": 10.0, "regions": br, "hud": {}},
                {"start": 10.0, "end": 20.0, "regions": tl, "hud": {}}]
    assert face_after_move(one) < 0.5 < 2 < face_after_move(switched)


def test_facecam_spikes_use_each_boxes_own_normal_level():
    """After a switch to a bigger, closer facecam its normal movement is higher; that is not a spike.
    Shaped like the real Wardogs stream: most of it on the old box, the last part on a busier new one."""
    import numpy as np

    from clipsift.analysis.candidates import build_features
    n = 1200
    rng = np.random.default_rng(1)
    face = np.where(np.arange(n) < 900, 2.0, 6.0) + rng.uniform(-0.4, 0.4, n)
    face[[300, 1000]] = [12.0, 16.0]  # one real spike under each box
    vis = {"t": list(range(n)), "motion": [1.0] * n, "bright": [50.0] * n, "cut": [0.0] * n, "face": list(face),
           "gp": [1.0] * n}
    audio = {"rms_all": np.full(n * 10, -40.0), "rms_voice": np.full(n * 10, -45.0), "flux": np.full(n * 10, 0.5),
             "tags": {}, "has_tags": False, "speech": []}
    tr = {"segments": [], "words": []}
    one = build_features(n, audio, tr, vis, [])["face"]
    split = build_features(n, audio, tr, vis, [], face_breaks=[900.0])["face"]
    assert np.mean(one[900:] >= 0.5) > 0.9  # one baseline: the whole new box looks like a spike
    assert set(np.flatnonzero(split >= 0.5).tolist()) == {300, 1000}
