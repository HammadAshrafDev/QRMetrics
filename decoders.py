"""Barcode decoder libraries QRMetrics can compare.

Each decoder takes a grayscale or BGR image and returns a list of plain dicts:
    {"text", "format", "format_key", "raw_hex", "raw_repr", "orientation"}
Every library is optional except zxing-cpp: one that is not installed shows as unavailable.
"""

import os
import threading

import cv2
import numpy as np

# Our own format keys (the same as the app's barcode type menu) -> what each library calls them.
LINEAR = {"Code128", "Code39", "Code93", "Codabar", "ITF", "ITF14", "EAN13", "EAN8", "UPCA", "UPCE", "DataBar"}
FORMAT_LABELS = {
    "DataMatrix": "Data Matrix", "QRCode": "QR Code", "MicroQRCode": "Micro QR Code", "RMQRCode": "rMQR Code",
    "Aztec": "Aztec", "MaxiCode": "MaxiCode", "PDF417": "PDF417", "CompactPDF417": "Compact PDF417",
    "MicroPDF417": "MicroPDF417", "Code128": "Code 128", "Code39": "Code 39", "Code93": "Code 93",
    "Codabar": "Codabar", "ITF": "ITF", "ITF14": "ITF-14", "EAN13": "EAN-13", "EAN8": "EAN-8",
    "UPCA": "UPC-A", "UPCE": "UPC-E", "DataBar": "DataBar",
}
LABEL_TO_KEY = {v: k for k, v in FORMAT_LABELS.items()}


def gray(image):
    return cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image


def to_bytes(text):
    return text.encode("utf-8", "replace") if isinstance(text, str) else bytes(text or b"")


def result(text, fmt_key, raw=None, orientation=0, fmt_label=None):
    raw = to_bytes(text) if raw is None else raw
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    return {
        "text": text, "format": fmt_label or FORMAT_LABELS.get(fmt_key, fmt_key or "Unknown"),
        "format_key": fmt_key, "raw_hex": raw.hex(" "), "raw_repr": repr(raw), "orientation": orientation,
    }


class Decoder:
    key = ""
    label = ""
    url = ""
    license = ""
    formats = None          # None = every format; otherwise a set of our format keys
    note = ""
    _avail = None

    def available(self):
        """(ok, reason). Checked once."""
        if self._avail is None:
            try:
                self.load()
                self._avail = (True, "")
            except Exception as error:  # missing package or system library
                self._avail = (False, f"{type(error).__name__}: {error}"[:200])
        return self._avail

    def load(self):
        pass

    def supports(self, format_key):
        return format_key == "auto" or self.formats is None or format_key in self.formats

    def info(self):
        ok, reason = self.available()
        return {"key": self.key, "label": self.label, "available": ok, "reason": reason, "url": self.url,
                "license": self.license, "note": self.note,
                "formats": "all ZXing formats" if self.formats is None else
                ", ".join(FORMAT_LABELS[k] for k in sorted(self.formats))}


class ZXingCpp(Decoder):
    key, label = "zxingcpp", "ZXing-C++"
    url, license = "https://github.com/zxing-cpp/zxing-cpp", "Apache-2.0"
    note = "Default. Reads every format; the only library that uses Try harder and Pure barcode."

    def load(self):
        import zxingcpp  # noqa: F401

    def decode(self, image, format_key, try_harder=True, is_pure=False, auto_rotate=False, all_types=False):
        import barcode_bbox_tester as engine
        items = engine.read_barcodes(image, all_types=all_types or format_key == "auto", auto_rotate=auto_rotate,
                                     barcode_format=None if format_key == "auto" else format_key,
                                     is_pure=is_pure, try_harder=try_harder)
        return [result(i.text, LABEL_TO_KEY.get(str(i.format)), bytes(i.bytes), i.orientation, str(i.format))
                for i in items]


class ZBar(Decoder):
    key, label = "zbar", "ZBar (pyzbar)"
    url, license = "https://github.com/NaturalHistoryMuseum/pyzbar", "MIT (ZBar: LGPL-2.1)"
    formats = {"EAN13", "EAN8", "UPCA", "UPCE", "Code128", "Code39", "Code93", "Codabar", "ITF", "DataBar", "QRCode"}
    note = "Classic open-source reader for 1D codes and QR. No Data Matrix."
    MAP = {"EAN13": "EAN13", "EAN8": "EAN8", "UPCA": "UPCA", "UPCE": "UPCE", "CODE128": "Code128",
           "CODE39": "Code39", "CODE93": "Code93", "CODABAR": "Codabar", "I25": "ITF", "DATABAR": "DataBar",
           "DATABAR_EXP": "DataBar", "QRCODE": "QRCode"}

    def load(self):
        from pyzbar import pyzbar
        self.lib = pyzbar

    def decode(self, image, format_key, **_):
        symbols = None
        if format_key != "auto":
            want = [k for k, v in self.MAP.items() if v == format_key]
            symbols = [getattr(self.lib.ZBarSymbol, k) for k in want if hasattr(self.lib.ZBarSymbol, k)]
        g = np.ascontiguousarray(gray(image))
        found = self.lib.decode(g, symbols=symbols) if symbols else self.lib.decode(g)
        return [result(f.data.decode("utf-8", "replace"), self.MAP.get(f.type), f.data,
                       fmt_label=FORMAT_LABELS.get(self.MAP.get(f.type), f.type)) for f in found]


class OpenCVQR(Decoder):
    key, label = "opencv_qr", "OpenCV QR"
    url, license = "https://docs.opencv.org/", "Apache-2.0"
    formats = {"QRCode"}
    note = "OpenCV's built-in QR detector and decoder. QR only."

    def load(self):
        self.local = threading.local()
        cv2.QRCodeDetector()

    def decode(self, image, format_key, **_):
        det = getattr(self.local, "det", None)
        if det is None:
            det = self.local.det = cv2.QRCodeDetector()
        try:
            ok, texts, _, _ = det.detectAndDecodeMulti(gray(image))
        except cv2.error:
            return []
        return [result(t, "QRCode") for t in (texts if ok else []) if t]


class OpenCVBarcode(Decoder):
    key, label = "opencv_barcode", "OpenCV barcode"
    url, license = "https://docs.opencv.org/", "Apache-2.0"
    formats = {"EAN13", "EAN8", "UPCA", "UPCE", "Code128", "Code39"}
    note = "OpenCV's 1D barcode detector (EAN, UPC, Code 128, Code 39). No 2D codes."
    MAP = {"EAN_13": "EAN13", "EAN_8": "EAN8", "UPC_A": "UPCA", "UPC_E": "UPCE", "CODE128": "Code128",
           "CODE39": "Code39"}

    def load(self):
        self.local = threading.local()
        self.make()

    def make(self):
        return cv2.barcode.BarcodeDetector() if hasattr(cv2, "barcode") else cv2.barcode_BarcodeDetector()

    def decode(self, image, format_key, **_):
        det = getattr(self.local, "det", None)
        if det is None:
            det = self.local.det = self.make()
        try:
            out = det.detectAndDecodeWithType(gray(image))
        except cv2.error:
            return []
        ok, texts, types = out[0], out[1], out[2]
        found = []
        for t, kind in zip(texts if ok else [], types if ok else []):
            if not t:
                continue
            key = self.MAP.get(str(kind).upper().replace("-", "_"), None)
            found.append(result(t, key, fmt_label=FORMAT_LABELS.get(key, str(kind))))
        return found


class LibDmtx(Decoder):
    key, label = "libdmtx", "libdmtx (pylibdmtx)"
    url, license = "https://github.com/NaturalHistoryMuseum/pylibdmtx", "MIT (libdmtx: BSD-2-Clause)"
    formats = {"DataMatrix"}
    note = "Dedicated Data Matrix reader. Slower; each test stops after 150 ms."
    TIMEOUT_MS = int(os.environ.get("QRMETRICS_DMTX_TIMEOUT_MS", "150"))

    def load(self):
        from pylibdmtx import pylibdmtx
        self.lib = pylibdmtx

    def decode(self, image, format_key, **_):
        g = np.ascontiguousarray(gray(image))
        found = self.lib.decode(g, timeout=self.TIMEOUT_MS, max_count=4)
        return [result(f.data.decode("utf-8", "replace"), "DataMatrix", f.data) for f in found]


ALL = [ZXingCpp(), ZBar(), OpenCVBarcode(), OpenCVQR(), LibDmtx()]
BY_KEY = {d.key: d for d in ALL}
DEFAULT = ["zxingcpp"]


def catalog():
    return [d.info() for d in ALL]


def pick(keys):
    """The requested decoders that exist and are installed, in a stable order. Always at least ZXing-C++."""
    keys = [k for k in (keys or DEFAULT) if k in BY_KEY and BY_KEY[k].available()[0]]
    return [d for d in ALL if d.key in keys] or [BY_KEY["zxingcpp"]]
