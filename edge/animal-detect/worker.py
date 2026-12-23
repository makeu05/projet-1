import json
import os
import time
from pathlib import Path

import cv2
import numpy as np
import onnxruntime as ort

PROCESSED = Path("/data/processed")
MOTION_FILE = Path("/data/policy/motion_thres")
PROCESSED.mkdir(parents=True, exist_ok=True)

ANIMAL_CLASSES = {
    14: "bird", 15: "cat", 16: "dog", 17: "horse", 18: "sheep",
    19: "cow", 20: "elephant", 21: "bear", 22: "zebra", 23: "giraffe",
}
CONF_THRES = float(os.getenv("CONF_THRES", "0.50"))
DEFAULT_MOTION_THRES = 2.0
MOTION_THRES_OVERRIDE = os.getenv("MOTION_THRES", "")

print("[animal] Chargement YOLOv8n ONNX (1 thread)...", flush=True)
sess_opts = ort.SessionOptions()
sess_opts.intra_op_num_threads = 1
sess_opts.inter_op_num_threads = 1
session = ort.InferenceSession("/app/yolov8n.onnx", sess_options=sess_opts, providers=["CPUExecutionProvider"])
input_name = session.get_inputs()[0].name
print("[animal] Pret.", flush=True)


def atomic_write_text(dest: Path, text: str):
    tmp = dest.with_name(dest.name + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, dest)


def get_motion_thres() -> float:
    if MOTION_THRES_OVERRIDE != "":
        return max(0.0, min(50.0, float(MOTION_THRES_OVERRIDE)))
    if MOTION_FILE.exists():
        try:
            return max(0.0, min(50.0, float(MOTION_FILE.read_text().strip())))
        except ValueError:
            pass
    return DEFAULT_MOTION_THRES


def letterbox(img: np.ndarray, size: int = 640) -> np.ndarray:
    h, w = img.shape[:2]
    scale = min(size / w, size / h)
    nw, nh = int(round(w * scale)), int(round(h * scale))
    resized = cv2.resize(img, (nw, nh))
    canvas = np.full((size, size, 3), 114, dtype=np.uint8)
    top, left = (size - nh) // 2, (size - nw) // 2
    canvas[top:top + nh, left:left + nw] = resized
    return canvas


def detect_animals_in_image(img_bgr: np.ndarray):
    lb = letterbox(img_bgr, 640)
    img_rgb = cv2.cvtColor(lb, cv2.COLOR_BGR2RGB)
    blob = (img_rgb.astype(np.float32) / 255.0).transpose(2, 0, 1)[None, ...]
    preds = session.run(None, {input_name: blob})[0][0].T

    animal_ids = list(ANIMAL_CLASSES.keys())
    animal_scores = preds[:, [4 + cid for cid in animal_ids]]
    best_idx = np.argmax(animal_scores, axis=1)
    best_conf = animal_scores[np.arange(len(preds)), best_idx]

    mask = best_conf >= CONF_THRES
    found = {}
    for idx_in_list, conf in zip(best_idx[mask], best_conf[mask]):
        label = ANIMAL_CLASSES[animal_ids[int(idx_in_list)]]
        c = round(float(conf), 2)
        if label not in found or c > found[label]:
            found[label] = c
    return found


def process_frames(split_file: Path):
    m = json.loads(split_file.read_text())
    seg_id = m["segment_id"]
    out_file = PROCESSED / f"{seg_id}.anim.json"
    if out_file.exists():
        return

    if m.get("skip_animal"):
        return

    raw_dir = m.get("frames_dir", "")
    frames_dir = Path(raw_dir) if raw_dir else None
    if not frames_dir or not frames_dir.exists():
        atomic_write_text(out_file, json.dumps({"animals_detected": [], "frames_scanned": 0, "frames_skipped": 0}))
        return

    motion_thres = get_motion_thres()
    best_animals = {}
    prev_gray = None
    scanned = 0
    skipped = 0

    for fpath in sorted(frames_dir.glob("*.jpg")):
        img = cv2.imread(str(fpath))
        if img is None:
            continue
        gray = cv2.resize(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), (160, 90))
        if prev_gray is not None and np.mean(cv2.absdiff(prev_gray, gray)) < motion_thres:
            skipped += 1
            continue
        prev_gray = gray
        scanned += 1
        for label, conf in detect_animals_in_image(img).items():
            if label not in best_animals or conf > best_animals[label]:
                best_animals[label] = conf

    animals_list = [{"label": k, "confidence": v} for k, v in best_animals.items()]
    if not split_file.exists():
        return
    atomic_write_text(out_file, json.dumps({"animals_detected": animals_list, "frames_scanned": scanned, "frames_skipped": skipped}))
    print(f"[animal] {seg_id} -> {animals_list} (scan={scanned}, skip={skipped})", flush=True)


while True:
    for sf in sorted(PROCESSED.glob("*.split.json")):
        try:
            process_frames(sf)
        except Exception as e:
            print(f"[animal] Erreur {sf.name}: {e}", flush=True)
    time.sleep(0.5)
