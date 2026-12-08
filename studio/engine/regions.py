"""A59: what is in each still, measured once on free local models and cached on C:.

    python -m studio.engine.regions <film dir> [--write] [--json <report>]   measure every still (the analysis)
    python -m studio.engine.regions <film dir> --check                       which stills are unmeasured (exit 1)
    python -m studio.engine.regions fetch                                    the pinned model files, to model_dir

The content-aware camera (``studio.engine.cinematographer``) plans each still from its regions and the narration's
word timings. The regions are measured here, never at render (A45's rule: a render never infers):

- **faces**: OpenCV's YuNet (``cv2.FaceDetectorYN``), the always-available detector: it ships in the pinned
  ``opencv`` wheel (no torch, no GPU) and its 232 KB model is pinned by sha256. Never an identity: a face is a box.
- **text**: PP-OCRv3's text detector (English, 2.4 MB, pinned by sha256) through ``cv2.dnn``, with the DB
  post-processing done here (threshold, connected regions, unclip): boxes only, nothing is read.
- **saliency**: the house spectral-residual map (``vision.saliency_box``, pure numpy) and its strongest peaks.
- **objects** (optional): MediaPipe's EfficientDet-Lite2 (pinned in the A45 manifest), every COCO class but a
  person, when MediaPipe is installed; recorded as absent otherwise. MediaPipe's people and the VL's place,
  object and text labels (A45) are read from the vision sidecar when it holds them; they are never required.

A still is **measured** when its sidecar holds an entry for its image sha256 under the required key (faces, text
and saliency under the pinned models and ``REGIONS_VERSION``). A release render fails on any unmeasured still
(``still-measured``, R-C7); a draft, a check render and the contact sheets warn. The cache sits beside the stills
ledger (``<ledger stem>.regions.json``: film data, never in git) and is never written on a drive the manifest
lists under ``never_on`` (D:, failing since 2026-10). Each entry records its provenance: the file, its sha256,
every model's sha256, the OpenCV version and the detectors that ran.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import urllib.request
import uuid
from pathlib import Path

import numpy as np
from PIL import Image

from studio.engine import vision as VIS

REGIONS_VERSION = "1"
SIDECAR_VERSION = 1
ROUND = 4
FACE_SCORE = 0.6                 # YuNet's score floor
FACE_NMS = 0.3
FACE_MAX_SIDE = 4096             # a larger picture is measured at this longest side (boxes are fractions)
TEXT_SIDE = 960                  # the text detector sees the picture at this longest side, in multiples of 32
TEXT_PROB = 0.3                  # DB: a pixel is text over this probability
TEXT_BOX = 0.6                   # ... and a region is kept when its mean probability is over this
TEXT_UNCLIP = 1.5                # DB's unclip ratio: the shrunk text kernel grown back to the line
TEXT_MIN_PX = 3                  # a region under this many pixels high (at TEXT_SIDE) is noise
TEXT_MAX = 24
OBJECT_SCORE = 0.4
OBJECT_MAX = 12
SAL_PEAKS = 3
NORMALIZE = ((0.485, 0.456, 0.406), (0.229, 0.224, 0.225))   # PP-OCR's own input normalisation (RGB)


class MissingModel(VIS.MissingModel):
    pass


def manifest() -> dict:
    return VIS.manifest()


def r(v: float) -> float:
    return round(float(v), ROUND)


def required_key(man: dict | None = None) -> str:
    """The key a still's entry must carry to count as measured: the pinned OpenCV, YuNet and text models, the
    saliency method and ``REGIONS_VERSION``. Optional detectors (objects, people, VL) are recorded inside the
    entry and never change it, so a plan on another machine (a GitHub render) reads the same key."""
    cv = (man or manifest())["opencv"]
    return (f"rg{REGIONS_VERSION}:cv{cv['version']}:yn{cv['face']['sha256'][:12]}:tx{cv['text']['sha256'][:12]}"
            f":sr1")


def never_on(man: dict | None = None) -> tuple[str, ...]:
    return tuple(str(d).upper() for d in (man or manifest()).get("never_on") or ())


def drive_of(path) -> str:
    """The Windows drive a path names ("D:"), read from the string so it is the same on every OS (on Linux a
    "D:/..." path is a relative name, never a drive, and is still refused); never touches the disk."""
    s = str(path)
    m = re.match(r"^([A-Za-z]:)(?:[\\/]|$)", s) or re.match(r"^([A-Za-z]:)(?:[\\/]|$)", os.path.abspath(s))
    return m.group(1).upper() if m else ""


def refuse_drive(path: Path, man: dict | None = None, what: str = "the regions cache") -> None:
    drive = drive_of(path)
    if drive and drive in never_on(man):
        raise MissingModel(f"{what} would be written on {drive} ({path}); the manifest's never_on refuses it "
                           f"(the failing media drive): keep the film data and models on C:")


def model_dir(man: dict | None = None) -> Path:
    return VIS.model_dir(man)


def _checked(man: dict, spec: dict) -> str:
    p = model_dir(man) / spec["file"]
    if not p.exists():
        raise MissingModel(f"{spec['file']} is not in {p.parent} (python -m studio.engine.regions fetch)")
    got = VIS.sha256_file(p)
    if got != spec["sha256"]:
        raise MissingModel(f"{spec['file']} sha256 {got[:12]} is not the pinned {spec['sha256'][:12]}")
    return str(p)


# --------------------------------------------------------------------------
# Pure post-processing (tested without any model)
# --------------------------------------------------------------------------


def faces_from_yunet(rows, W: int, H: int, scale: float = 1.0) -> list[dict]:
    """YuNet's rows (x, y, w, h, 10 landmark coordinates, score) as boxes in picture fractions, clamped, sorted
    by score then position (deterministic)."""
    out = []
    for row in rows if rows is not None else []:
        x, y, w, h = (float(v) / scale for v in row[:4])
        x0, y0 = max(0.0, x), max(0.0, y)
        x1, y1 = min(float(W), x + w), min(float(H), y + h)
        if x1 - x0 < 1 or y1 - y0 < 1:
            continue
        eyes = [[r(float(row[4]) / scale / W), r(float(row[5]) / scale / H)],
                [r(float(row[6]) / scale / W), r(float(row[7]) / scale / H)]]
        out.append({"x": r(x0 / W), "y": r(y0 / H), "w": r((x1 - x0) / W), "h": r((y1 - y0) / H),
                    "score": r(row[14]), "eyes": eyes})
    return sorted(out, key=lambda f: (-f["score"], f["x"], f["y"]))


def text_boxes(prob: np.ndarray, *, thresh: float = TEXT_PROB, box_thresh: float = TEXT_BOX,
               unclip: float = TEXT_UNCLIP, min_px: int = TEXT_MIN_PX) -> list[dict]:
    """DB post-processing on a text probability map (H x W, 0 to 1): the connected regions over ``thresh``,
    kept when their mean probability is over ``box_thresh``, each grown back by DB's unclip (area x ratio /
    perimeter on every side), as boxes in map fractions, sorted top to bottom then left to right."""
    import cv2
    p = np.asarray(prob, dtype=np.float32)
    h, w = p.shape
    n, lab, stats, _ = cv2.connectedComponentsWithStats((p > thresh).astype(np.uint8), connectivity=4)
    out = []
    for k in range(1, n):
        x, y, bw, bh, area = (int(v) for v in stats[k])
        if bh < min_px or bw < min_px:
            continue
        score = float(p[lab == k].mean())
        if score < box_thresh:
            continue
        d = area * unclip / max(1.0, 2.0 * (bw + bh))
        x0, y0 = max(0.0, x - d), max(0.0, y - d)
        x1, y1 = min(float(w), x + bw + d), min(float(h), y + bh + d)
        out.append({"x": r(x0 / w), "y": r(y0 / h), "w": r((x1 - x0) / w), "h": r((y1 - y0) / h), "score": r(score)})
    out.sort(key=lambda b: (b["y"], b["x"]))
    return out[:TEXT_MAX]


def saliency_peaks(img: Image.Image, n: int = SAL_PEAKS) -> list[dict]:
    """The ``n`` strongest separate peaks of the house saliency map, as points in picture fractions with their
    strength (each peak suppresses a disc of a tenth of the map's width around it)."""
    s = VIS.saliency_map(img)
    h, w = s.shape
    s = s.copy()
    rad = max(2, w // 10)
    yy, xx = np.mgrid[0:h, 0:w]
    out = []
    for _ in range(n):
        k = int(np.argmax(s))
        y, x = divmod(k, w)
        v = float(s[y, x])
        if v <= 0.05:
            break
        out.append({"x": r((x + 0.5) / w), "y": r((y + 0.5) / h), "v": r(v)})
        s[(yy - y) ** 2 + (xx - x) ** 2 <= rad * rad] = 0.0
    return out


def text_input_size(W: int, H: int, side: int = TEXT_SIDE) -> tuple[int, int]:
    sc = side / max(W, H)
    return max(32, int(round(W * sc / 32)) * 32), max(32, int(round(H * sc / 32)) * 32)


# --------------------------------------------------------------------------
# The detectors
# --------------------------------------------------------------------------


class Detectors:
    """The pinned OpenCV stack (YuNet, the text detector) and, when installed, MediaPipe's object detector. Made
    once per run; a missing or mismatched required model raises MissingModel (nothing is then measured)."""

    def __init__(self, man: dict | None = None, objects: bool = True):
        self.man = man or manifest()
        cvm = self.man["opencv"]
        try:
            import cv2
        except Exception as e:                       # noqa: BLE001 - any import failure is "not installed here"
            raise MissingModel(f"OpenCV is not importable here ({e.__class__.__name__}: {e}); "
                               f"pip install opencv-python-headless=={cvm['wheel']}") from e
        if cv2.__version__ != cvm["version"]:
            raise MissingModel(f"OpenCV {cv2.__version__} is not the pinned {cvm['version']}")
        self.cv2 = cv2
        self.face_path = _checked(self.man, cvm["face"])
        self.text_net = cv2.dnn.readNet(_checked(self.man, cvm["text"]))
        self.key = required_key(self.man)
        self.objects = None
        self.objects_why = None
        if objects:
            try:
                self.objects = _Objects(self.man)
            except VIS.MissingModel as e:
                self.objects_why = str(e)
        else:
            self.objects_why = "not asked for"

    def faces(self, bgr: np.ndarray) -> list[dict]:
        H, W = bgr.shape[:2]
        sc = min(1.0, FACE_MAX_SIDE / max(W, H))
        img = bgr if sc >= 1.0 else self.cv2.resize(bgr, (round(W * sc), round(H * sc)),
                                                    interpolation=self.cv2.INTER_AREA)
        h, w = img.shape[:2]
        det = self.cv2.FaceDetectorYN.create(self.face_path, "", (w, h), FACE_SCORE, FACE_NMS, 5000)
        _, rows = det.detect(img)
        return faces_from_yunet(rows, W, H, sc)

    def text(self, rgb: np.ndarray) -> list[dict]:
        H, W = rgb.shape[:2]
        w, h = text_input_size(W, H)
        x = self.cv2.resize(rgb, (w, h), interpolation=self.cv2.INTER_AREA).astype(np.float32) / 255.0
        mean, std = (np.array(v, dtype=np.float32) for v in NORMALIZE)
        x = ((x - mean) / std).transpose(2, 0, 1)[None]
        self.text_net.setInput(np.ascontiguousarray(x, dtype=np.float32))
        prob = np.asarray(self.text_net.forward()).reshape(h, w)
        return text_boxes(prob)

    def measure(self, img: Image.Image) -> dict:
        rgb = np.asarray(img.convert("RGB"))
        bgr = np.ascontiguousarray(rgb[:, :, ::-1])
        W, H = img.size
        out = {"size": [W, H], "faces": self.faces(bgr), "text": self.text(rgb),
               "saliency": dict(VIS.saliency_box(img), peaks=saliency_peaks(img)), "objects": None}
        if self.objects is not None:
            out["objects"] = self.objects.measure(rgb)
        return out

    def provenance(self) -> dict:
        cvm = self.man["opencv"]
        mp_ = self.man["mediapipe"]
        return {"regions_version": REGIONS_VERSION, "key": self.key, "opencv": cvm["version"],
                "face": {"file": cvm["face"]["file"], "sha256": cvm["face"]["sha256"]},
                "text": {"file": cvm["text"]["file"], "sha256": cvm["text"]["sha256"]},
                "saliency": "spectral residual (vision.saliency_box, numpy)",
                "objects": ({"file": mp_["object"]["file"], "sha256": mp_["object"]["sha256"],
                             "package": mp_["package"]} if self.objects is not None else None),
                "objects_why": self.objects_why}


class _Objects:
    """MediaPipe's EfficientDet-Lite2, every class but a person (people are A45's), on the whole picture."""

    def __init__(self, man: dict):
        try:
            import mediapipe as mp
            from mediapipe.tasks.python import BaseOptions
            from mediapipe.tasks.python import vision as V
        except Exception as e:                       # noqa: BLE001
            raise VIS.MissingModel(f"mediapipe is not importable here ({e.__class__.__name__})") from e
        want = man["mediapipe"]["package"].split("==")[-1]
        if mp.__version__ != want:
            raise VIS.MissingModel(f"mediapipe {mp.__version__} is not the pinned {want}")
        self.mp = mp
        self.det = V.ObjectDetector.create_from_options(V.ObjectDetectorOptions(
            base_options=BaseOptions(model_asset_path=VIS._checked(man, "object"), delegate=BaseOptions.Delegate.CPU),
            score_threshold=OBJECT_SCORE, max_results=OBJECT_MAX * 2, category_denylist=["person"]))

    def measure(self, rgb: np.ndarray) -> list[dict]:
        H, W = rgb.shape[:2]
        res = self.det.detect(self.mp.Image(image_format=self.mp.ImageFormat.SRGB, data=np.ascontiguousarray(rgb)))
        out = []
        for d in res.detections:
            b = d.bounding_box
            c = max(d.categories, key=lambda q: q.score)
            out.append({"label": c.category_name, "score": r(c.score), "x": r(b.origin_x / W),
                        "y": r(b.origin_y / H), "w": r(b.width / W), "h": r(b.height / H)})
        out.sort(key=lambda o: (-o["score"], o["label"], o["x"], o["y"]))
        return out[:OBJECT_MAX]


# --------------------------------------------------------------------------
# Cache
# --------------------------------------------------------------------------


def sidecar_path(ledger_file) -> Path:
    p = Path(ledger_file)
    return p.with_name(p.stem + ".regions.json")


def read_sidecar(path: Path) -> dict:
    if path.exists():
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
            if d.get("version") == SIDECAR_VERSION and isinstance(d.get("entries"), dict):
                return d
        except ValueError:
            pass
    return {"version": SIDECAR_VERSION, "entries": {}}


def dump_sidecar(d: dict) -> str:
    d = dict(d, _note=("A59 regions cache: what each still holds (faces, text, saliency, objects), keyed by "
                       "'<image sha256>|<required key>', with each entry's provenance. Film data, never in git. "
                       "Regenerate with python -m studio.engine.regions <film dir> --write."))
    return json.dumps(d, sort_keys=True, indent=1, ensure_ascii=False) + "\n"


def write_sidecar(path: Path, d: dict, man: dict | None = None) -> bool:
    refuse_drive(path, man)
    text = dump_sidecar(d)
    if path.exists() and path.read_bytes() == text.encode("utf-8"):
        return False
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    tmp.write_bytes(text.encode("utf-8"))
    os.replace(tmp, path)
    return True


def still_assets(film: Path, play: dict, man: dict | None = None) -> dict:
    """The ledger items the still shots cite, with ``_path`` and ``_ledger_file``, read without touching any
    other item: ``render.load_ledgers`` resolves every path, and a footage ledger's reel on the failing D: hung
    it for minutes. A path on a ``never_on`` drive is never opened (``_never_on``)."""
    want = {s.get("asset") for part in play.get("parts", []) for s in part.get("shots", [])
            if s.get("kind") in ("archive_still", "drawn")}
    refs = play.get("ledgers") or ({"dossier": "dossier.json"} if (film / "dossier.json").exists() else {})
    bad = never_on(man)
    out: dict = {}
    for name, ref in refs.items():
        path = film / (ref if isinstance(ref, str) else ref["path"])
        media = (film / ref["media"]) if isinstance(ref, dict) and ref.get("media") else path.parent
        if drive_of(path) in bad or not path.exists():
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        items = data if isinstance(data, list) else (data.get("items") or data.get("assets") or [])
        for it in items:
            if not isinstance(it, dict) or it.get("id") not in want or not it.get("file"):
                continue
            p = os.path.abspath(media / it["file"])
            it = dict(it, _ledger=name, _ledger_file=str(path), _path=p)
            if drive_of(p) in bad:
                it["_never_on"] = True
            out[it["id"]] = it
    return out


def still_items(play: dict, assets: dict) -> list[dict]:
    """Every ledger item a still shot shows (archive stills and drawn pictures), once, in screenplay order."""
    seen, out = set(), []
    for part in play.get("parts", []):
        for s in part.get("shots", []):
            if s.get("kind") in ("archive_still", "drawn") and s.get("asset") in assets and s["asset"] not in seen:
                it = assets[s["asset"]]
                if it.get("_path") and it.get("_ledger_file"):
                    seen.add(s["asset"])
                    out.append(it)
    return out


def lookup(items: list[dict], man: dict | None = None) -> dict:
    """At plan time, from the caches only (never measuring): item id to {sha256, entry or None, vision}. The
    vision sidecar's people and VL regions are attached when that cache holds them (optional)."""
    man = man or manifest()
    key = required_key(man)
    caches: dict = {}
    vcaches: dict = {}
    vkey, vlkey = VIS.cpu_model_key(man), VIS.vl_model_key(man)
    out = {}
    for it in items:
        p = Path(it["_path"])
        if drive_of(p) in never_on(man):
            out[it["id"]] = {"sha256": None, "entry": None, "file": str(p),
                             "why": "the still is on a never_on drive (never opened): copy it to C: and cite it there"}
            continue
        if not p.exists():
            out[it["id"]] = {"sha256": None, "entry": None, "file": str(p), "why": "the file is missing"}
            continue
        sha = VIS.sha256_file(p)
        lf = it["_ledger_file"]
        sc = caches.setdefault(lf, read_sidecar(sidecar_path(lf)))
        vc = vcaches.setdefault(lf, VIS.read_sidecar(VIS.sidecar_path(lf)))
        e = sc["entries"].get(f"{sha}|{key}")
        out[it["id"]] = {"sha256": sha, "entry": e, "file": str(p), "key": key,
                         "people": (vc["measure"].get(f"{sha}|{vkey}") or {}).get("people"),
                         "vl": (vc["vl"].get(f"{sha}|{vlkey}") or {}).get("regions"),
                         "why": None if e is not None else "no regions entry for this image under the pinned key"}
    return out


def run(film: Path, *, write: bool, objects: bool = True, man: dict | None = None, detectors=None) -> dict:
    """Measure every still the screenplay shows, through the cache. ``detectors`` (tests) stands in for the
    pinned stack. Returns the report: per still {id, sha256, measured_now, faces, text, objects, ...}."""
    man = man or manifest()
    play = json.loads((film / "screenplay.json").read_text(encoding="utf-8"))
    items = still_items(play, still_assets(film, play, man))
    key = required_key(man)
    det = detectors
    caches: dict = {}
    rows = []
    for it in items:
        p = Path(it["_path"])
        lf = it["_ledger_file"]
        sc = caches.setdefault(lf, read_sidecar(sidecar_path(lf)))
        if it.get("_never_on") or drive_of(p) in never_on(man):
            rows.append({"id": it["id"], "sha256": None, "measured": False,
                         "why": f"{p} is on a never_on drive: copy the still to C: and cite it there"})
            continue
        if not p.exists():
            rows.append({"id": it["id"], "sha256": None, "measured": False, "why": f"missing file {p}"})
            continue
        sha = VIS.sha256_file(p)
        k = f"{sha}|{key}"
        now = False
        if k not in sc["entries"]:
            if det is None:
                det = Detectors(man, objects=objects)
            m = det.measure(VIS.load_rgb(p))
            sc["entries"][k] = dict(m, sha256=sha, file=p.name, item=it["id"], provenance=det.provenance())
            now = True
        e = sc["entries"][k]
        rows.append({"id": it["id"], "sha256": sha, "measured": True, "measured_now": now, "faces": len(e["faces"]),
                     "text": len(e["text"]), "objects": None if e.get("objects") is None else len(e["objects"]),
                     "saliency": e["saliency"].get("concentration")})
    wrote = []
    if write:
        for lf, sc in caches.items():
            used = {f"{row['sha256']}|{key}" for row in rows if row.get("sha256")}
            sc["entries"] = {k: v for k, v in sc["entries"].items() if k in used}
            if write_sidecar(sidecar_path(lf), sc, man):
                wrote.append(str(sidecar_path(lf)))
    return {"film": str(film), "key": key, "stills": rows, "written": wrote,
            "unmeasured": [row["id"] for row in rows if not row["measured"]],
            "measured_now": sum(1 for row in rows if row.get("measured_now")),
            "sidecars": {str(sidecar_path(lf)): hashlib.sha256(dump_sidecar(sc).encode()).hexdigest()
                         for lf, sc in caches.items()}}


def check(film: Path, man: dict | None = None) -> dict:
    play = json.loads((film / "screenplay.json").read_text(encoding="utf-8"))
    items = still_items(play, still_assets(film, play, man))
    got = lookup(items, man)
    miss = [iid for iid, v in got.items() if v["entry"] is None]
    return {"film": str(film), "key": required_key(man), "stills": len(got), "unmeasured": miss}


# --------------------------------------------------------------------------
# fetch: the pinned model files, to C:
# --------------------------------------------------------------------------

DISK_FLOOR_GB = 10.0             # Agentique rule 13: free disk stays above 10 GB


def model_specs(man: dict) -> list[dict]:
    mp_ = man["mediapipe"]
    return [man["opencv"]["face"], man["opencv"]["text"], mp_["object"], mp_["face"], mp_["pose"]]


def fetch(man: dict | None = None, dest: Path | None = None, only: tuple[str, ...] = ()) -> list[dict]:
    """Download each pinned model file that is missing or wrong into ``dest`` (model_dir), checking its sha256
    before it is kept, and the disk floor before each download. Never on a ``never_on`` drive. No identifying
    header is sent (urllib's default User-Agent only)."""
    man = man or manifest()
    dest = Path(dest or model_dir(man))
    refuse_drive(dest, man, "the model folder")
    dest.mkdir(parents=True, exist_ok=True)
    out = []
    for spec in model_specs(man):
        if only and spec["file"] not in only:
            continue
        p = dest / spec["file"]
        if p.exists() and VIS.sha256_file(p) == spec["sha256"]:
            out.append({"file": spec["file"], "status": "present"})
            continue
        free = shutil.disk_usage(dest).free / 1e9
        if free < DISK_FLOOR_GB:
            raise MissingModel(f"{free:.1f} GB free on {dest.drive or dest}: under the {DISK_FLOOR_GB:g} GB floor")
        tmp = p.with_name(p.name + f".{os.getpid()}.part")
        with urllib.request.urlopen(spec["url"], timeout=300) as resp, open(tmp, "wb") as f:
            shutil.copyfileobj(resp, f)
        got = VIS.sha256_file(tmp)
        if got != spec["sha256"]:
            tmp.unlink(missing_ok=True)
            raise MissingModel(f"{spec['file']} downloaded with sha256 {got[:12]}, not the pinned {spec['sha256'][:12]}")
        os.replace(tmp, p)
        out.append({"file": spec["file"], "status": "fetched"})
    return out


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["fetch"]:
        ap = argparse.ArgumentParser(prog="python -m studio.engine.regions fetch")
        ap.add_argument("--dir", type=Path)
        ap.add_argument("--only", nargs="*", default=[])
        a = ap.parse_args(argv[1:])
        try:
            for row in fetch(dest=a.dir, only=tuple(a.only)):
                print(f"{row['file']:<44} {row['status']}")
        except MissingModel as e:
            print(f"refused: {e}")
            return 2
        return 0
    ap = argparse.ArgumentParser(prog="python -m studio.engine.regions",
                                 description="A59: measure and cache each still's regions (faces, text, saliency, "
                                             "objects) for the content-aware camera.")
    ap.add_argument("film", type=Path)
    ap.add_argument("--write", action="store_true", help="write the cache beside each stills ledger")
    ap.add_argument("--check", action="store_true", help="list the unmeasured stills, measure nothing (exit 1 if any)")
    ap.add_argument("--no-objects", action="store_true", help="skip MediaPipe's object detector")
    ap.add_argument("--json", type=Path, help="write the report here as JSON")
    a = ap.parse_args(argv)
    if a.check:
        rep = check(a.film.resolve())
        print(f"{rep['stills']} stills, key {rep['key']}, unmeasured {len(rep['unmeasured'])}"
              + (": " + ", ".join(rep["unmeasured"]) if rep["unmeasured"] else ""))
        return 1 if rep["unmeasured"] else 0
    try:
        rep = run(a.film.resolve(), write=a.write, objects=not a.no_objects)
    except MissingModel as e:
        print(f"refused: {e}")
        return 2
    for s in rep["stills"]:
        if s["measured"]:
            print(f"{s['id']:<38} faces {s['faces']:>3}  text {s['text']:>3}  objects "
                  f"{'-' if s['objects'] is None else s['objects']:>3}  saliency {s['saliency']}"
                  f"{'  (now)' if s['measured_now'] else ''}")
        else:
            print(f"{s['id']:<38} NOT MEASURED: {s['why']}")
    print(f"key {rep['key']}, measured now {rep['measured_now']}, unmeasured {len(rep['unmeasured'])}"
          + (f", wrote {', '.join(rep['written'])}" if rep["written"] else ", nothing written"))
    for k, v in rep["sidecars"].items():
        print(f"sidecar {k} sha256 {v}")
    if a.json:
        a.json.write_text(json.dumps(rep, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    return 1 if rep["unmeasured"] else 0


if __name__ == "__main__":
    sys.exit(main())
