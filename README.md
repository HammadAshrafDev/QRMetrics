# QRMetrics

[![CI](https://github.com/HammadAshrafDev/QRMetrics/actions/workflows/ci.yml/badge.svg)](https://github.com/HammadAshrafDev/QRMetrics/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

**Find out why a barcode does or does not decode, and which library reads it best.**

QRMetrics is a visual workbench for barcode and QR code images from cameras and scanners. You draw a box
around a code, and QRMetrics:

- gives a plain verdict: **Decodes**, **Decodes only after image processing** or **Does not decode**
- measures the image: pixels per module, blur, contrast, lighting, narrow-space contrast, quiet zone,
  glare and rotation, and says what to change on site
- runs the region through about 30 image treatments × 4 rotations with one or more **decoder libraries**,
  and compares them side by side
- judges the result against a **standard** you define, for example "EAN-13, reads exactly 0275463030325,
  at least 2.5 px per module"
- exports a **one-page report** with the gap to the standard for every check

> QRMetrics shows what works on *your* images and hardware. It does not claim one recipe or library
> is best everywhere.

## Quick start

QRMetrics is tested on Ubuntu/Linux with Python 3.12.

```bash
git clone https://github.com/HammadAshrafDev/QRMetrics.git
cd QRMetrics
./start.sh
```

The first launch creates `.venv`, installs the dependencies and opens
[http://127.0.0.1:5000](http://127.0.0.1:5000).

For the optional ZBar and libdmtx decoders, install their system libraries:

```bash
sudo apt install libzbar0 libdmtx0b      # Ubuntu 24.04+: libzbar0t64 libdmtx0t64
```

Libraries that are not installed show as unavailable in the **Libraries** menu. Everything else still works.

## How to use it

1. **Open an image**, or drop one anywhere on the page.
2. Pick the **Barcode type** (Auto detect by default), the **Libraries** to compare, **Turns**
   (4 rotations, or Straighten only) and the reader options at the top.
3. Drag a **Box** around the code with a little white margin, or click the four corners in **Polygon** mode.
4. Read the verdict and the checks. Open **How this result was decided** to see every rule.
5. Change a setting and press **↻ Run again** to test the same box again. Every run is kept under its
   region and in **History**.
6. Press **Export report** for a one-page A4 report you can print or save as PDF.

Press **?** in the app for a plain-language guide to every measurement.

## Decoder libraries

| Library | Reads | License | Notes |
|---|---|---|---|
| [ZXing-C++](https://github.com/zxing-cpp/zxing-cpp) | All common 1D and 2D formats | Apache-2.0 | Default. Try harder and Pure barcode apply only here. |
| [ZBar](https://github.com/mchehab/zbar) via [pyzbar](https://github.com/NaturalHistoryMuseum/pyzbar) | EAN/UPC, Code 128/39/93, Codabar, ITF, DataBar, QR | LGPL-2.1 / MIT | Needs `libzbar0`. |
| [OpenCV](https://opencv.org/) barcode | EAN/UPC, Code 128, Code 39 | Apache-2.0 | Reports an EAN-13 that starts with 0 as a 12-digit UPC-A. |
| OpenCV QR | QR Code | Apache-2.0 | Built into OpenCV. |
| [libdmtx](https://github.com/dmtx/libdmtx) via [pylibdmtx](https://github.com/NaturalHistoryMuseum/pylibdmtx) | Data Matrix | BSD-2 / MIT | Needs `libdmtx0b`. Slower: each test stops after 150 ms. |

Libraries that can't read the selected barcode type are skipped, and the result says so. Want another
library? [Propose it](https://github.com/HammadAshrafDev/QRMetrics/issues/new?template=decoder_request.yml).

## What the checks mean

| Check | What it is | Typical target |
|---|---|---|
| Pixels per module | Camera pixels across the thinnest bar or one 2D square | ≥ 2–3 px |
| Blur sigma | How far each edge is smeared (edge width = 2.563 × sigma) | depends on module size |
| Contrast | Dark vs light difference | ≥ 40% |
| Lighting | Brightness of the white label (0–255) | 180–230 |
| Narrow spaces | How light the thinnest gaps stay | ≥ 50% of full contrast |
| Quiet zone | White margin each side, in modules | EAN: ≥ 7 |
| Read / Content | Any code decoded, or exactly the expected value | your standard |

1D targets come from the Job 13 / ABPEL investigation (options A/B/C). QR Code and Data Matrix targets come
from a simulation with zxing-cpp 3.1. [HOW_IT_WORKS.md](HOW_IT_WORKS.md) has the full pipeline.

## Standards

The **Standard** button opens the standards manager. Auto and Job 13 A/B/C are built in. You can add your
own with a name, notes, the expected code type and content, and minimum image quality. Standards are saved
in `.web_data/standards.json`.

A region **meets the standard** only when every check is PASS. A **pass** means it reads exactly the
expected content, or, when that field is empty, that any code was decoded.

## Hosting it

QRMetrics can run on the internet behind a password, with rate limits, upload limits and strict security
headers. See [DEPLOY.md](DEPLOY.md) for Docker and Fly.io (about $7 a month).

## Development

```bash
pip install -r requirements.txt pytest
python -m pytest
```

| File | What it does |
|---|---|
| `app.py` | Flask server: uploads, decode runs, history, standards, report |
| `quality.py` | Image measurements, verdict, standards and rules |
| `decoders.py` | Decoder library adapters |
| `barcode_bbox_tester.py` | Image treatments and the original OpenCV desktop tester |
| `security.py` | Login, rate limits and security headers for hosting |
| `templates/`, `static/` | The web page, help, report and login |

## Roadmap

Ideas we'd welcome help with:

- An "expected code" input, so the model fit works on frames that don't decode
- Batch mode: run a whole folder of frames and chart the pass rate
- Per-user logins and history when hosted
- More libraries, for example BoofCV and the WeChat QR detector
- Windows and macOS start scripts

[Suggest a feature](https://github.com/HammadAshrafDev/QRMetrics/issues/new?template=feature_request.yml) ·
[Report a bug](https://github.com/HammadAshrafDev/QRMetrics/issues/new?template=bug_report.yml)

## Contributing

Contributions are welcome! Start with [CONTRIBUTING.md](CONTRIBUTING.md) and the
[code of conduct](CODE_OF_CONDUCT.md). Maintainers are listed in [MAINTAINERS.md](MAINTAINERS.md),
including how to become one. Please report security problems privately, as described in
[SECURITY.md](SECURITY.md). Changes are listed in [CHANGELOG.md](CHANGELOG.md).

## License

QRMetrics is available under the [MIT License](LICENSE). The decoder libraries and other dependencies
keep their own licenses.
