"""Local web UI for benchmarking barcode preprocessing and decoding."""

from io import BytesIO
import ipaddress
from pathlib import Path
import os
# refuse decompression-bomb images before OpenCV allocates them (60 MP)
os.environ.setdefault("OPENCV_IO_MAX_IMAGE_PIXELS", str(60_000_000))
import shutil
import socket
import threading
from time import perf_counter
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen
import uuid
import webbrowser
import zipfile
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import cv2
import numpy as np
import psutil
from flask import Flask, jsonify, render_template, request, send_file, send_from_directory

import barcode_bbox_tester as engine
import quality
import decoders
import security


BASE_DIR = Path(__file__).resolve().parent
WORK_DIR = Path(os.environ.get("QRMETRICS_DATA_DIR") or BASE_DIR / ".web_data")
UPLOAD_DIR = WORK_DIR / "uploads"
RUN_DIR = WORK_DIR / "runs"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
RUN_DIR.mkdir(parents=True, exist_ok=True)

app = Flask(__name__)
security.init(app)
analysis_slots = threading.BoundedSemaphore(int(os.environ.get("QRMETRICS_PARALLEL", "2")))
MAX_ROI_PIXELS = 8_000_000
RETENTION_DAYS = float(os.environ.get("QRMETRICS_RETENTION_DAYS", "0") or 0)
uploads = {}
upload_names = {}
# PNG cut-outs are written in the background so the decode results come back sooner.
writer = ThreadPoolExecutor(max_workers=max(2, min(4, (os.cpu_count() or 2) - 1)))
pending_writes = {}
PNG_FAST = [cv2.IMWRITE_PNG_COMPRESSION, 1]
runs = {}
NAMES_FILE = UPLOAD_DIR / "names.json"
STANDARDS_FILE = WORK_DIR / "standards.json"
RUN_FILE = "run.json"
MAX_REMOTE_IMAGE_BYTES = 15 * 1024 * 1024

BARCODE_FORMATS = {
    "auto": "Auto detect — all supported formats",
    "DataMatrix": "Data Matrix",
    "QRCode": "QR Code",
    "MicroQRCode": "Micro QR Code",
    "RMQRCode": "rMQR Code",
    "Aztec": "Aztec",
    "MaxiCode": "MaxiCode",
    "PDF417": "PDF417",
    "CompactPDF417": "Compact PDF417",
    "MicroPDF417": "MicroPDF417",
    "Code128": "Code 128",
    "Code39": "Code 39",
    "Code93": "Code 93",
    "Codabar": "Codabar",
    "ITF": "ITF",
    "ITF14": "ITF-14",
    "EAN13": "EAN-13",
    "EAN8": "EAN-8",
    "UPCA": "UPC-A",
    "UPCE": "UPC-E",
    "DataBar": "DataBar",
}


def clean_stage_name(value):
    return engine.safe_name(value)


def result_data(items):
    return [
        {
            "text": item.text,
            "raw_hex": item.bytes.hex(" "),
            "raw_repr": repr(item.bytes),
            "format": str(item.format),
            "format_key": next(
                (key for key, label in BARCODE_FORMATS.items() if label == str(item.format)),
                None,
            ),
            "orientation": item.orientation,
            "matches_expected": engine.EXPECTED_VALUE is not None and item.text == engine.EXPECTED_VALUE,
        }
        for item in items
    ]


ZXING_ONLY_STAGES = {"Raw (all types)", "Raw + auto rotate (DataMatrix)"}


def displayed_stage(stage, selected_format):
    if stage == "Raw (all types)":
        return "Original ROI — all-format baseline"
    name = stage.replace(" (DataMatrix)", "")
    if name == "Raw":
        name = "Original ROI"
    if name == "Raw + auto rotate":
        name = "Original ROI + ZXing auto-rotation"
    return f"{name} — {BARCODE_FORMATS[selected_format]}"


def preprocessing_recipe(stage):
    recipes = {
        "Raw (all types)": "None. Original ROI pixels are passed directly to ZXing.",
        "Raw (DataMatrix)": "None. Original ROI pixels are passed directly to ZXing.",
        "Raw + auto rotate (DataMatrix)": "None. Original ROI; ZXing rotation search is enabled.",
        "Tight ROI crop (DataMatrix)": f"Crop {engine.TIGHT_CROP_PERCENT}% from every ROI edge.",
        "Upscale 2x (DataMatrix)": "Resize to 2× using bicubic interpolation.",
        "Upscale 3x (DataMatrix)": "Resize to 3× using bicubic interpolation.",
        "Contrast stretch (DataMatrix)": "Grayscale; stretch the 2nd–98th intensity percentiles to 0–255.",
        f"Gamma {engine.GAMMA_VALUE:g} (DataMatrix)": f"Grayscale; gamma correction γ={engine.GAMMA_VALUE:g}.",
        "Unsharp mask (DataMatrix)": "Grayscale; Gaussian blur σ=1.2; unsharp amount=1.5.",
        "Black-hat (DataMatrix)": "Grayscale; 9×9 morphological black-hat; normalize to 0–255.",
        "CLAHE (DataMatrix)": f"Grayscale; CLAHE clip={engine.CLAHE_CLIP_LIMIT}, tiles={engine.CLAHE_TILE_SIZE}.",
        "Adaptive (DataMatrix)": f"Grayscale; Gaussian adaptive threshold, block={engine.ADAPTIVE_BLOCK_SIZE}, C={engine.ADAPTIVE_C}.",
        "Otsu (DataMatrix)": "Grayscale; automatic global Otsu binary threshold.",
        "Sauvola (DataMatrix)": f"Grayscale; Sauvola local threshold, window={engine.LOCAL_THRESHOLD_WINDOW}, k=0.2, R=128.",
        "Niblack (DataMatrix)": f"Grayscale; Niblack local threshold, window={engine.LOCAL_THRESHOLD_WINDOW}, k=-0.2.",
        "Quiet zone (DataMatrix)": f"Grayscale; add a {engine.QUIET_ZONE_PIXELS}px white border on every side.",
        "Morph closing (DataMatrix)": "Grayscale; Otsu threshold; morphological closing with 3×3 kernel.",
        "Perspective rectify (DataMatrix)": "Grayscale; detect largest four-corner contour; perspective warp if found.",
        "Polarity inverted (DataMatrix)": "Grayscale; invert every pixel (255 − value).",
        "Denoise + sharpen (DataMatrix)": "Grayscale; fast NLM denoise h=10/template=7/search=21; unsharp amount=1.5.",
        "Wiener deblur (DataMatrix)": "Grayscale; Wiener deconvolution, Gaussian PSF=5, σ=1.2, noise=0.01.",
        "All preprocessing (DataMatrix)": "Crop 5% → rectify → bicubic 2× → NLM denoise → 2–98% contrast stretch → gamma 1.5 → CLAHE → Wiener deblur → unsharp → adaptive threshold → 3×3 close → 30px quiet zone.",
    }
    if stage.startswith("Threshold "):
        return f"Grayscale; fixed binary threshold at {stage.split()[1]}."
    if stage.startswith("Erode "):
        return f"Grayscale; Otsu threshold; erode with {stage.split()[1]} kernel."
    if stage.startswith("Dilate "):
        return f"Grayscale; Otsu threshold; dilate with {stage.split()[1]} kernel."
    return recipes.get(stage, stage)


def flags_for(stage, angle, selected_format, is_pure, try_harder):
    baseline = stage == "Raw (all types)"
    flags = {
        "Image treatment": preprocessing_recipe(stage),
        "Barcode search scope": "All supported formats (baseline)" if baseline else BARCODE_FORMATS[selected_format],
        "Input rotation": angle,
        "ZXing rotation search": stage == "Raw + auto rotate (DataMatrix)",
        "ZXing PureBarcode": is_pure,
        "Extended search (UI Try harder)": try_harder,
        "ZXing try invert": try_harder,
        "ZXing try downscale": try_harder,
        "Native TryHarder": "Always enabled internally by zxing-cpp Python binding",
        "ZXing binarizer": "LocalAverage (library default)",
    }
    return flags


@app.get("/")
def index():
    return render_template(
        "index.html", expected_value=engine.EXPECTED_VALUE,
        barcode_formats=BARCODE_FORMATS,
    )


@app.post("/api/upload")
def upload_image():
    uploaded = request.files.get("image")
    if not uploaded or not uploaded.filename:
        return jsonify(error="Choose an image first."), 400
    data = uploaded.read()
    try:
        decoded = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
    except cv2.error:
        decoded = None
    if decoded is None:
        return jsonify(error="That file could not be read as an image (or it is larger than 60 megapixels)."), 400
    return save_uploaded_image(decoded, uploaded.filename)


def save_uploaded_image(decoded, filename):
    image_id = uuid.uuid4().hex
    path = UPLOAD_DIR / f"{image_id}.png"
    cv2.imwrite(str(path), decoded)
    uploads[image_id] = path
    upload_names[image_id] = Path(str(filename)).name[:120] or "image"
    save_names()
    return jsonify(
        image_id=image_id,
        image_url=f"/api/image/{image_id}",
        width=decoded.shape[1],
        height=decoded.shape[0],
        filename=upload_names[image_id],
    )


def save_names():
    NAMES_FILE.write_text(json.dumps(upload_names))


def save_run(record):
    """Keep a run on disk so the history survives closing the app."""
    data = {k: v for k, v in record.items() if k not in ("output_dir", "created")}
    data["created"] = record["created"].isoformat(timespec="seconds")
    (record["output_dir"] / RUN_FILE).write_text(json.dumps(data))


def prune_old_runs():
    """Delete saved runs older than QRMETRICS_RETENTION_DAYS (0 = keep everything)."""
    if not RETENTION_DAYS:
        return
    cutoff = datetime.now().timestamp() - RETENTION_DAYS * 86400
    for run_id, record in list(runs.items()):
        if record["created"].timestamp() < cutoff:
            runs.pop(run_id, None)
            shutil.rmtree(record["output_dir"], ignore_errors=True)
    used = {r["image_id"] for r in runs.values()}
    for image_id, path in list(uploads.items()):
        if image_id not in used and path.exists() and path.stat().st_mtime < cutoff:
            path.unlink(missing_ok=True)
            uploads.pop(image_id, None)


def load_history():
    """Rebuild uploads and runs from disk at start-up."""
    try:
        upload_names.update(json.loads(NAMES_FILE.read_text()))
    except (OSError, ValueError):
        pass
    for path in UPLOAD_DIR.glob("*.png"):
        uploads[path.stem] = path
    loaded = []
    for path in RUN_DIR.glob(f"*/{RUN_FILE}"):
        try:
            data = json.loads(path.read_text())
            data["output_dir"] = path.parent
            data["created"] = datetime.fromisoformat(data["created"])
            loaded.append(data)
        except (OSError, ValueError, KeyError):
            continue
    for data in sorted(loaded, key=lambda d: d["created"]):
        runs[data["id"]] = data


class _CheckedRedirect(HTTPRedirectHandler):
    """Check every redirect hop, so a public URL cannot bounce the server to a private address."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validate_remote_host(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


SAFE_OPENER = build_opener(_CheckedRedirect)


def validate_remote_host(url):
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("Only public HTTP or HTTPS image URLs are supported.")
    for address in socket.getaddrinfo(parsed.hostname, parsed.port or 443):
        ip = ipaddress.ip_address(address[4][0])
        if not ip.is_global:
            raise ValueError("Local and private network URLs are not allowed.")


@app.post("/api/upload-url")
def upload_image_url():
    if not security.ALLOW_URL_UPLOAD:
        return jsonify(error="Dropping an image from another website is turned off on this server. Save the image and drop the file instead."), 403
    url = str((request.get_json(silent=True) or {}).get("url", "")).strip()[:2000]
    try:
        validate_remote_host(url)
        remote = SAFE_OPENER.open(Request(url, headers={"User-Agent": "Mozilla/5.0 QRMetrics/1.0"}), timeout=12)
        validate_remote_host(remote.geturl())
        data = remote.read(MAX_REMOTE_IMAGE_BYTES + 1)
        if len(data) > MAX_REMOTE_IMAGE_BYTES:
            return jsonify(error="Remote image is larger than 15 MB."), 400
        decoded = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
        if decoded is None:
            return jsonify(error="The dropped URL did not return a readable image."), 400
        filename = Path(urlparse(remote.geturl()).path).name or "remote-image"
        return save_uploaded_image(decoded, filename)
    except Exception as error:
        return jsonify(error=f"Could not fetch that image: {error}"), 400


@app.get("/api/image/<image_id>")
def uploaded_image(image_id):
    path = uploads.get(image_id)
    if path is None or not path.exists():
        return jsonify(error="Image not found."), 404
    return send_file(path)


@app.post("/api/analyze")
def analyze():
    run_started = perf_counter()
    process = psutil.Process()
    run_rss_before = process.memory_info().rss / (1024 * 1024)
    payload = request.get_json(silent=True) or {}
    image_id = payload.get("image_id")
    image_path = uploads.get(image_id)
    if image_path is None:
        return jsonify(error="Upload an image first."), 400
    image = cv2.imread(str(image_path))
    try:
        points = [[float(p[0]), float(p[1])] for p in payload.get("points", [])][:4]
    except (TypeError, ValueError, IndexError):
        return jsonify(error="Draw a valid box or four-point polygon."), 400
    kind = payload.get("kind")
    selected_format = payload.get("barcode_format", "auto")
    is_pure = bool(payload.get("is_pure", False))
    try_harder = bool(payload.get("try_harder", True))
    orientation = "straighten" if payload.get("orientation") == "straighten" else "all"
    region_id = str(payload.get("region_id") or uuid.uuid4().hex)[:40]
    if selected_format not in BARCODE_FORMATS:
        return jsonify(error="Unsupported barcode format."), 400

    if kind == "box" and len(points) == 2:
        x1, x2 = sorted((int(points[0][0]), int(points[1][0])))
        y1, y2 = sorted((int(points[0][1]), int(points[1][1])))
        x1, y1 = max(0, x1), max(0, y1)
        x2, y2 = min(image.shape[1], x2), min(image.shape[0], y2)
        roi = image[y1:y2, x1:x2]
        description = [x1, y1, x2, y2]
    elif kind == "polygon" and len(points) == 4:
        points = [[int(x), int(y)] for x, y in points]
        roi = engine.warp_four_points(image, points)
        description = points
    else:
        return jsonify(error="Draw a valid box or four-point polygon."), 400

    if roi is None or roi.size == 0 or min(roi.shape[:2]) < 2:
        return jsonify(error="The selected region is too small."), 400
    if roi.shape[0] * roi.shape[1] > MAX_ROI_PIXELS:
        return jsonify(error="The selected region is too large. Draw a tighter box around the code."), 400
    if not analysis_slots.acquire(timeout=90):
        return jsonify(error="The server is busy. Try again in a moment."), 503
    try:
        return run_analysis(payload, image_id, image, roi, kind, description, points, selected_format,
                            is_pure, try_harder, orientation, region_id, run_started, process, run_rss_before)
    finally:
        analysis_slots.release()


def run_analysis(payload, image_id, image, roi, kind, description, points, selected_format,
                 is_pure, try_harder, orientation, region_id, run_started, process, run_rss_before):

    for key in [k for k, f in pending_writes.items() if f.done()]:
        pending_writes.pop(key, None)
    run_id = uuid.uuid4().hex
    output_dir = RUN_DIR / run_id
    output_dir.mkdir(parents=True)
    straighten_deg = None
    test_roi = roi
    if orientation == "straighten":
        # one upright pass instead of trying 0/90/180/270
        test_roi, straighten_deg = quality.straighten(roi)
        rotations = {"straightened": None}
    else:
        rotations = engine.ROTATIONS
    variants, preprocessing_metrics = engine.make_variants_with_metrics(test_roi)
    requested = decoders.pick(payload.get("decoders"))
    chosen = [d for d in requested if d.supports(selected_format)]
    skipped = [{"key": d.key, "label": d.label, "reason": f"does not read {BARCODE_FORMATS[selected_format]}"}
               for d in requested if d not in chosen]
    if not chosen:
        chosen = [decoders.BY_KEY["zxingcpp"]]
    multi = len(chosen) > 1
    attempts = []
    table = []
    written = set()
    for decoder in chosen:
        for stage, variant in variants.items():
            if decoder.key != "zxingcpp" and stage in ZXING_ONLY_STAGES:
                continue  # these differ only in ZXing options; for other libraries they repeat "Raw"
            display_name = displayed_stage(stage, selected_format)
            preprocess = preprocessing_metrics[stage]
            row = {"stage": display_name, "decoder": decoder.key, "decoder_label": decoder.label,
                   "preprocessing": preprocess, "cells": []}
            for angle, rotation_code in rotations.items():
                config_rss_before = process.memory_info().rss / (1024 * 1024)
                rotation_started = perf_counter()
                test_image = engine.rotate(variant, rotation_code)
                rotation_ms = (perf_counter() - rotation_started) * 1000
                decode_started = perf_counter()
                try:
                    details = decoder.decode(
                        test_image, selected_format, try_harder=try_harder, is_pure=is_pure,
                        auto_rotate=stage == "Raw + auto rotate (DataMatrix)", all_types=stage == "Raw (all types)")
                except Exception:  # one library failing must not stop the run
                    details = []
                decode_ms = (perf_counter() - decode_started) * 1000
                for item in details:
                    item["matches_expected"] = engine.EXPECTED_VALUE is not None and item["text"] == engine.EXPECTED_VALUE
                config_rss_after = process.memory_info().rss / (1024 * 1024)
                performance = {
                    "preprocess_ms": preprocess["preprocess_ms"],
                    "rotation_ms": round(rotation_ms, 3),
                    "decode_ms": round(decode_ms, 3),
                    "configuration_ms": round(rotation_ms + decode_ms, 3),
                    "total_ms": round(preprocess["preprocess_ms"] + rotation_ms + decode_ms, 3),
                    "preprocess_rss_delta_mb": preprocess["rss_delta_mb"],
                    "configuration_rss_delta_mb": round(config_rss_after - config_rss_before, 3),
                    "rss_after_mb": round(config_rss_after, 3),
                    "output_mb": preprocess["output_mb"],
                }
                filename = f"{clean_stage_name(stage)}__{clean_stage_name(angle)}.png"
                if filename not in written:  # the same treated image is shared by every library
                    written.add(filename)
                    pending_writes[(run_id, filename)] = writer.submit(
                        cv2.imwrite, str(output_dir / filename), test_image, PNG_FAST)
                success = bool(details)
                row["cells"].append({
                    "angle": angle, "success": success, "barcode_count": len(details), "results": details,
                    "performance": performance,
                })
                flags = flags_for(stage, angle, selected_format, is_pure, try_harder)
                flags = {"Decoder library": decoder.label, **flags}
                if decoder.key != "zxingcpp":
                    for k in list(flags):
                        if k.startswith(("ZXing", "Extended search", "Native TryHarder", "Barcode search scope")):
                            flags.pop(k)
                attempts.append(
                    {
                        "stage": f"{decoder.label}: {display_name}" if multi else display_name,
                        "base_stage": display_name,
                        "decoder": decoder.key,
                        "decoder_label": decoder.label,
                        "angle": angle,
                        "success": success,
                        "barcode_count": len(details),
                        "results": details,
                        "flags": flags,
                        "performance": performance,
                        "image_url": f"/api/artifact/{run_id}/{filename}",
                        "filename": filename,
                    }
                )
            if multi:
                row["stage"] = f"{decoder.label}: {display_name}"
            table.append(row)

    record = {
        "id": run_id,
        "image_id": image_id,
        "kind": kind,
        "description": description,
        "barcode_format": selected_format,
        "is_pure": is_pure,
        "try_harder": try_harder,
        "orientation": orientation,
        "straighten_deg": straighten_deg,
        "region_id": region_id,
        "points": points,
        "decoders": [d.key for d in chosen],
        "skipped_decoders": skipped,
        "attempts": attempts,
        "table": table,
        "output_dir": output_dir,
    }
    runs[run_id] = record
    successes = sum(attempt["success"] for attempt in attempts)
    max_barcodes_found = max((attempt["barcode_count"] for attempt in attempts), default=0)
    detected_formats = sorted({
        result["format"] for attempt in attempts for result in attempt["results"]
    })
    raw_stages = {displayed_stage(s, selected_format) for s in
                  ("Raw (all types)", "Raw (DataMatrix)", "Raw + auto rotate (DataMatrix)")}
    working = {}
    for attempt in sorted(attempts, key=lambda a: a["performance"]["total_ms"]):
        if attempt["success"]:
            suffix = " — " + BARCODE_FORMATS[selected_format]
            base = attempt.get("base_stage", attempt["stage"])
            name = base[:-len(suffix)] if base.endswith(suffix) else base
            if multi:
                name = f"{attempt['decoder_label']}: {name}"
            working.setdefault(name, []).append(attempt["angle"])
    decoded_values = []
    for attempt in attempts:
        for item in attempt["results"]:
            key = (item["text"], item["format"])
            if key not in [(d["text"], d["format"]) for d in decoded_values]:
                decoded_values.append({"text": item["text"], "format": item["format"]})
    try:
        quality_report = quality.analyze_quality(roi, selected_format)
    except Exception as error:  # measurements must never break the decode run
        quality_report = {"ok": False, "error": f"Measurement failed: {error}"}
    summary = {
        "raw_success": any(a["success"] for a in attempts if a.get("base_stage", a["stage"]) in raw_stages)
        or bool(quality_report.get("decoded")),
        "any_success": successes > 0,
        "decoded_texts": [d["text"] for d in decoded_values],
        "decoded_formats": [d["format"] for d in decoded_values],
        "success_count": successes,
        "total": len(attempts),
    }
    standard = payload.get("standard") or quality.DEFAULT_STANDARD
    verdict = quality.build_verdict(quality_report, summary, standard)
    pending_writes[(run_id, "roi.png")] = writer.submit(cv2.imwrite, str(output_dir / "roi.png"), roi, PNG_FAST)
    record.update(quality=quality_report, summary=summary, verdict=verdict, standard=standard,
                  filename=upload_names.get(image_id, ""), created=datetime.now(),
                  working=[{"name": k, "angles": v} for k, v in working.items()],
                  decoded_values=decoded_values, success_count=successes, total=len(attempts),
                  stage_count=len(variants))
    run_rss_after = process.memory_info().rss / (1024 * 1024)
    record["run_performance"] = {
        "elapsed_ms": round((perf_counter() - run_started) * 1000, 3),
        "rss_before_mb": round(run_rss_before, 3),
        "rss_after_mb": round(run_rss_after, 3),
        "rss_delta_mb": round(run_rss_after - run_rss_before, 3),
    }
    record.update(max_barcodes_found=max_barcodes_found, detected_formats=detected_formats,
                  libraries=library_summary(record, raw_stages))
    save_run(record)
    prune_old_runs()
    return jsonify(run_payload(record))


def library_summary(record, raw_stages):
    """Side-by-side numbers for each decoder library in a run."""
    out = []
    for key in record.get("decoders", ["zxingcpp"]):
        mine = [a for a in record["attempts"] if a.get("decoder", "zxingcpp") == key]
        if not mine:
            continue
        times = sorted(a["performance"]["decode_ms"] for a in mine)
        ok = [a for a in mine if a["success"]]
        values = []
        for a in ok:
            for r in a["results"]:
                v = f"{r['format']}: {r['text']}"
                if v not in values:
                    values.append(v)
        out.append({
            "key": key, "label": decoders.BY_KEY[key].label if key in decoders.BY_KEY else key,
            "tests": len(mine), "passed": len(ok),
            "raw": any(a.get("base_stage", a["stage"]) in raw_stages for a in ok),
            "median_ms": round(times[len(times) // 2], 2), "total_ms": round(sum(times), 1),
            "fastest_ok_ms": round(min((a["performance"]["decode_ms"] for a in ok), default=0), 2) if ok else None,
            "values": values[:4],
        })
    return out


def run_payload(record):
    """Everything the page needs to show one run."""
    attempts = record["attempts"]
    successes = record.get("success_count", sum(a["success"] for a in attempts))
    return dict(
        run_id=record["id"],
        image_id=record["image_id"],
        filename=record.get("filename", ""),
        created=record["created"].isoformat(timespec="seconds"),
        kind=record["kind"],
        points=record.get("points", []),
        region_id=record.get("region_id") or record["id"],
        description=record["description"],
        table=record["table"],
        attempts=attempts,
        success_count=successes,
        failure_count=len(attempts) - successes,
        max_barcodes_found=record.get("max_barcodes_found", 0),
        expected_value=engine.EXPECTED_VALUE,
        barcode_format=record["barcode_format"],
        barcode_format_label=BARCODE_FORMATS.get(record["barcode_format"], record["barcode_format"]),
        run_performance=record.get("run_performance", {"elapsed_ms": 0, "rss_delta_mb": 0}),
        detected_formats=record.get("detected_formats", []),
        quality=record.get("quality", {}),
        verdict=record.get("verdict", {}),
        standard=record.get("standard"),
        working_treatments=record.get("working", []),
        decoded_values=record.get("decoded_values", []),
        is_pure=record["is_pure"],
        try_harder=record["try_harder"],
        orientation=record.get("orientation", "all"),
        decoders=record.get("decoders", ["zxingcpp"]),
        skipped_decoders=record.get("skipped_decoders", []),
        libraries=record.get("libraries", []),
        straighten_deg=record.get("straighten_deg"),
    )


def run_brief(record):
    v, q = record.get("verdict", {}), record.get("quality", {})
    return {
        "run_id": record["id"], "image_id": record["image_id"], "filename": record.get("filename", ""),
        "created": record["created"].isoformat(timespec="seconds"), "region_id": record.get("region_id") or record["id"],
        "kind": record["kind"], "status": v.get("status"), "title": v.get("title"),
        "meets_standard": v.get("meets_standard"), "ppm": q.get("ppm"),
        "value": (record.get("decoded_values") or [{}])[0].get("text"),
        "settings": settings_label(record), "image_exists": record["image_id"] in uploads,
    }


def settings_label(record):
    parts = [BARCODE_FORMATS.get(record["barcode_format"], record["barcode_format"]).split(" —")[0]]
    parts.append("straighten only" if record.get("orientation") == "straighten" else "4 rotations")
    libs = record.get("decoders", ["zxingcpp"])
    if libs != ["zxingcpp"]:
        parts.append(" + ".join(decoders.BY_KEY[k].label.split(" (")[0] for k in libs if k in decoders.BY_KEY))
    parts.append("try harder" if record["try_harder"] else "normal search")
    if record["is_pure"]:
        parts.append("pure")
    return " · ".join(parts)


@app.get("/api/decoders")
def decoder_list():
    return jsonify(items=decoders.catalog(), default=decoders.DEFAULT)


@app.get("/api/history")
def history():
    """Every saved run, newest first."""
    items = [run_brief(r) for r in runs.values() if "verdict" in r]
    items.sort(key=lambda b: b["created"], reverse=True)
    return jsonify(items=items)


@app.get("/api/run/<run_id>")
def get_run(run_id):
    record = runs.get(run_id)
    if record is None or "verdict" not in record:
        return jsonify(error="Run not found."), 404
    return jsonify(run_payload(record))


@app.get("/api/image-info/<image_id>")
def image_info(image_id):
    path = uploads.get(image_id)
    if path is None or not path.exists():
        return jsonify(error="That image is no longer on disk."), 404
    image = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
    return jsonify(image_id=image_id, image_url=f"/api/image/{image_id}", width=image.shape[1],
                   height=image.shape[0], filename=upload_names.get(image_id, ""),
                   runs=[run_payload(r) for r in runs.values() if r["image_id"] == image_id and "verdict" in r])


# ------------------------------------------------------------------ standards (saved on disk)
BUILTIN_STANDARDS = [
    {"id": "auto", "mode": "auto", "name": "Auto", "builtin": True,
     "notes": "Targets for the detected code type (Job 13 simulation for 1D, QRMetrics simulation for QR and Data Matrix)."},
    {"id": "job13-a", "mode": "custom", "name": "Job 13 option A", "min_ppm": 3.0, "max_sigma": 1.2,
     "min_contrast": 40, "min_white": 170, "min_narrow": 50, "min_quiet": 7, "code_type": "any",
     "expected_text": "", "notes": "Current sharpness, more resolution."},
    {"id": "job13-b", "mode": "custom", "name": "Job 13 option B", "min_ppm": 2.0, "max_sigma": 0.9,
     "min_contrast": 40, "min_white": 170, "min_narrow": 50, "min_quiet": 7, "code_type": "any",
     "expected_text": "", "notes": "Balanced: some more resolution and some more sharpness."},
    {"id": "job13-c", "mode": "custom", "name": "Job 13 option C", "min_ppm": 1.6, "max_sigma": 0.6,
     "min_contrast": 40, "min_white": 170, "min_narrow": 50, "min_quiet": 7, "code_type": "any",
     "expected_text": "", "notes": "Current resolution, much sharper image."},
]


STD_TEXT = {"id": 40, "name": 60, "notes": 400, "code_type": 30, "expected_text": 500, "mode": 10}
STD_NUM = ("min_ppm", "max_sigma", "min_contrast", "min_white", "min_narrow", "min_quiet")


def clean_standard(s):
    out = {k: str(s.get(k) or "")[:n] for k, n in STD_TEXT.items()}
    out["mode"] = "auto" if out["mode"] == "auto" else "custom"
    out["builtin"] = bool(s.get("builtin"))
    for k in STD_NUM:
        try:
            out[k] = None if s.get(k) in (None, "") else float(s.get(k))
        except (TypeError, ValueError):
            out[k] = None
    return out


def read_standards():
    try:
        data = json.loads(STANDARDS_FILE.read_text())
        if isinstance(data.get("items"), list) and data["items"]:
            return data
    except (OSError, ValueError, AttributeError):
        pass
    return {"active": "auto", "items": BUILTIN_STANDARDS}


@app.get("/api/standards")
def get_standards():
    return jsonify(read_standards())


@app.put("/api/standards")
def put_standards():
    payload = request.get_json(silent=True) or {}
    items = [clean_standard(s) for s in payload.get("items", [])[:200]
             if isinstance(s, dict) and s.get("id") and s.get("name")]
    if not any(s["id"] == "auto" for s in items):
        items.insert(0, BUILTIN_STANDARDS[0])
    active = payload.get("active") if any(s["id"] == payload.get("active") for s in items) else "auto"
    data = {"active": active, "items": items[:200]}
    tmp = STANDARDS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1))
    tmp.replace(STANDARDS_FILE)
    return jsonify(data)


@app.get("/api/artifact/<run_id>/<filename>")
def artifact(run_id, filename):
    record = runs.get(run_id)
    if record is None:
        return jsonify(error="Run not found."), 404
    wait_for_write(run_id, filename)
    return send_from_directory(record["output_dir"], filename)


def report_gaps(verdict):
    """Rows for the report's gap table: measured vs standard, and how far off it is."""
    rows = []
    for c in verdict["checks"]:
        m, t, op = c.get("measured"), c.get("threshold"), c.get("op")
        gap, gap_text = None, ""
        if m is not None and t is not None and op:
            gap = (m - t) if op == ">=" else (t - m)  # positive = margin, negative = short
            unit = c.get("unit") or ""
            fmt = (lambda x: f"{x:.2f}") if unit == "px" else (lambda x: f"{x:.0f}")
            sep = "" if unit in ("%", "") else " "
            if gap >= 0:
                gap_text = f"+{fmt(gap)}{sep}{unit} margin"
            else:
                pct = f" ({abs(gap) / t * 100:.0f}% below)" if t else ""
                gap_text = f"{fmt(abs(gap))}{sep}{unit} short{pct}"
        rows.append({**c, "gap": gap, "gap_text": gap_text})
    return rows


def wait_for_write(run_id, filename):
    future = pending_writes.pop((run_id, filename), None)
    if future is not None:
        future.result()


@app.post("/api/verdict")
def reverdict():
    """Re-judge a finished run against another standard (no re-decoding)."""
    payload = request.get_json(silent=True) or {}
    record = runs.get(payload.get("run_id"))
    if record is None or "quality" not in record:
        return jsonify(error="Run not found."), 404
    record["standard"] = payload.get("standard") or quality.DEFAULT_STANDARD
    record["verdict"] = quality.build_verdict(record["quality"], record["summary"], record["standard"])
    save_run(record)
    return jsonify(verdict=record["verdict"])


@app.get("/api/report/<run_id>")
def report(run_id):
    """One-page, print-ready report of a run."""
    record = runs.get(run_id)
    if record is None or "verdict" not in record:
        return "Run not found. Analyse the region again, then export.", 404
    wait_for_write(run_id, "roi.png")
    roi_png = ""
    roi_path = record["output_dir"] / "roi.png"
    if roi_path.exists():
        import base64
        roi_png = base64.b64encode(roi_path.read_bytes()).decode("ascii")
    regions = []
    for rec in runs.values():
        if rec.get("image_id") == record.get("image_id") and rec.get("region_id", rec["id"]) not in regions:
            regions.append(rec.get("region_id", rec["id"]))
    order = regions.index(record.get("region_id", run_id)) + 1
    return render_template("report.html", r=record, v=record["verdict"], q=record["quality"],
                           roi_png=roi_png, region_no=order, gaps=report_gaps(record["verdict"]),
                           format_label=BARCODE_FORMATS.get(record["barcode_format"], record["barcode_format"]),
                           settings=settings_label(record),
                           rot_text=(f"1 straightened pass (turned {record.get('straighten_deg') or 0:g}°)"
                                     if record.get("orientation") == "straighten" else "4 rotations"))


@app.post("/api/download")
def download():
    payload = request.get_json(silent=True) or {}
    requested_ids = [str(i) for i in payload.get("run_ids", [])][:50]
    only = payload.get("only") or ("success" if payload.get("successful_only") else "all")
    name = str(payload.get("name") or "barcode_cutouts")[:80]
    memory = BytesIO()
    count = 0
    with zipfile.ZipFile(memory, "w", zipfile.ZIP_DEFLATED) as archive:
        for index, run_id in enumerate(requested_ids, 1):
            record = runs.get(run_id)
            if record is None:
                continue
            for attempt in record["attempts"]:
                if (only == "success" and not attempt["success"]) or (only == "failed" and attempt["success"]):
                    continue
                wait_for_write(run_id, attempt["filename"])
                source = record["output_dir"] / attempt["filename"]
                if source.exists():
                    arcname = attempt["filename"] if len(requested_ids) == 1 else f"run_{index:02d}/{attempt['filename']}"
                    archive.write(source, arcname)
                    count += 1
    if count == 0:
        return jsonify(error="There are no matching cutouts to save."), 400
    memory.seek(0)
    return send_file(memory, mimetype="application/zip", as_attachment=True, download_name=f"{engine.safe_name(name)}.zip")


@app.post("/api/reset")
def reset():
    payload = request.get_json(silent=True) or {}
    for run_id in payload.get("run_ids", []):
        record = runs.pop(run_id, None)
        for key in [k for k in pending_writes if k[0] == run_id]:
            wait_for_write(*key)
        if record:
            shutil.rmtree(record["output_dir"], ignore_errors=True)
    return jsonify(ok=True)


load_history()
prune_old_runs()


if __name__ == "__main__":
    url = "http://127.0.0.1:5000"
    if os.environ.get("OPEN_BROWSER") == "1":
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    app.run(host="127.0.0.1", port=5000, debug=False)
