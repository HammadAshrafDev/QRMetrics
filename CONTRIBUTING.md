# Contributing to QRMetrics

Thank you for helping make barcode benchmarks more useful and reproducible.

## Before you start

- Keep changes focused and easy to review.
- Do not commit private barcode images, customer data, generated cutouts, `.web_data`,
  virtual environments, or secrets.
- Use only test images that you created or are licensed to redistribute, and document
  their source.
- Preserve the simple local setup (`./start.sh`, no login) unless a change has a clear migration path.

For a substantial feature or new decoder backend, discuss the design before investing
in a large implementation.

## Local setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python app.py
```

Open `http://127.0.0.1:5000` and test the affected workflow with both a successful and
failed barcode image.

## Adding a decoder library

Decoder libraries live in `decoders.py`. Each one is a small class with:

1. `key`, `label`, `url`, `license`, and `formats` (the set of format keys it can read, or `None` for all).
2. `load()`, which imports the library and raises if it or its system library is missing. The library
   then shows as "not installed" instead of breaking the app.
3. `decode(image, format_key, **options)`, which returns plain dicts made with `result(...)`.

Add the class to `ALL`, add the package to `requirements.txt` and `requirements-server.txt`, add any
system package to the `Dockerfile` and the CI workflow, and extend `tests/test_app.py`. Only free,
open-source libraries are bundled. Keep library-specific options explicit: Try harder and Pure barcode
only apply to ZXing-C++, and the UI says so.

## Benchmark integrity

- Do not rank partial detections above more complete detections solely because they are
  faster.
- Keep raw and preprocessed results available for visual inspection.
- Record relevant versions and configuration flags.
- Avoid claiming general performance improvements from one image or machine.
- Explain measurement limitations, especially around RSS and warm/cold execution.

## Submitting a change

1. Create a branch from `main`.
2. Make the smallest coherent change.
3. Run `python -m pytest`.
4. Exercise the changed browser or OpenCV workflow.
5. Update documentation when behavior or setup changes.
6. Open a pull request describing the problem, approach, verification, and any benchmark
   limitations.

By contributing, you agree that your contribution will be licensed under the MIT
License.
