# Changelog

All notable changes to QRMetrics are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [0.4.0] - 2026-12-14

### Added
- **Decoder library comparison:** choose any of ZXing-C++, ZBar (pyzbar), OpenCV barcode, OpenCV QR and
  libdmtx (pylibdmtx). Every library runs the same tests, and a comparison table shows tests passed,
  whether the untouched image was read, decode times and the values read. The report includes it.
- **Image quality check:** a verdict first (Decodes / Decodes only after image processing / Does not
  decode), with pixels per module, blur sigma, contrast, lighting, narrow-space contrast, quiet zone,
  glare and rotation, plus what to change on site.
- **Standards:** named standards saved on disk, with code type, expected content and image quality limits.
  A code passes when it reads exactly the expected content, or, if none is set, when any code decodes.
- "How this result was decided" explains every rule behind a verdict.
- **One-page A4 report** with the gap to the standard for every check.
- **Run again** with different settings (including "Straighten only"), and a History that survives restarts.
- Per-image downloads and "download all" for successful and failed attempts.
- A "?" help page that explains every measurement in plain words.
- **Hosting:** optional password login, rate limits, upload limits, Content-Security-Policy and other
  security headers, Dockerfile, Fly.io config and DEPLOY.md.
- Tests, CI, issue and pull request templates, SECURITY.md and MAINTAINERS.md.

### Changed
- The default barcode type is Auto detect.
- An image dropped anywhere on the page loads it.
- The UI was redesigned: dark Slate & Blue, Atkinson Hyperlegible.
- The Save found and Download all toolbar buttons and their S/D shortcuts are replaced by per-section downloads.
- Cut-out images are written in the background, so results appear sooner.

### Fixed
- With Pure barcode on, zxing-cpp's empty placeholder result was counted as a successful read, so every
  test passed. Only real reads count now.

## [0.1.0] - 2026-09-15

- First version: ZXing-C++ preprocessing and rotation benchmark for a selected region.
