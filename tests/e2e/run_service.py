"""Lance un service VidP-Edge hors conteneur : run_service.py <racine> <script> <dossier_data>."""
import sys, types
from pathlib import Path

root, rel, data = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
src = (root / rel).read_text().replace('"/data/', f'"{data}/')
src = src.replace('"/app/yolov8n.onnx"', repr(str(root / "edge/animal-detect/yolov8n.onnx")))
mod = types.ModuleType("__main__")
mod.__file__ = str(root / rel)
sys.modules["__main__"] = mod
exec(compile(src, str(root / rel), "exec"), mod.__dict__)
