# Third-party notices / 第三方声明

Japanese Novel Translator itself is distributed under **GPL-3.0-or-later**;
see [`LICENSE`](LICENSE). Third-party components remain under their own
licenses. This file summarizes direct dependencies and adapted UI assets; the
complete transitive dependency versions are pinned in [`uv.lock`](uv.lock) and
their license metadata is shipped in the installed packages.

## Author's UI projects and inspiration

- **Godot4GUI** and **DeepScribe** — projects by the same author
  (distanrive), MIT, Copyright (c) 2026 distanrive. Adapted files and the full MIT text are listed in
  [`godot_gui/THIRD_PARTY_NOTICES.md`](godot_gui/THIRD_PARTY_NOTICES.md).
- **manga-translator** (read-only reference archive version 3.0.4) — GPL-3.0.
  Only design ideas and engineering comparisons were used; no source code was
  copied. Its license was used as the compatibility basis for this project's
  GPL-3.0-or-later choice.
- OCR vertical-layout, ruby stripping and quality-review ideas were informed
  by `Japanese-novel-translator` and by a separate reference project, Katiros'
  `jp-ln-ocr-epub-skill`. The latter has **no LICENSE file**. Early versions
  of this project shared adapted code with it; in 2.1.0 (2026-12-28)
  `novel_translator/ocr_engine.py`, `quality.py`, the correction rules in
  `text_processing.py` and the audit helpers in `audit.py` were independently
  rewritten or re-expressed. An independent similarity review of the current
  working tree's shipping Python found no remaining non-trivial identical
  fragments. This disclosure does not grant rights to historical commits or old
  releases, which still contain earlier code and would need authorization or
  history cleanup before redistribution.

## Direct runtime dependencies

| Component | License | Project |
|---|---|---|
| Godot Engine 4.7.2 (separate executable, not bundled in this repository) | MIT | https://godotengine.org/license |
| NDLOCR-Lite 2.0.0 (only local OCR detector/layout, installed into a separate managed venv, not vendored) | CC BY 4.0 | https://github.com/ndl-lab/ndlocr-lite |
| ONNX Runtime and other NDLOCR-Lite transitive dependencies | MIT / Apache-2.0 / BSD and other licenses listed by the upstream package | https://github.com/microsoft/onnxruntime |
| manga-image-translator 48px OCR code (downloaded at install time into a separate managed cache, not vendored) | GPL-3.0 | https://github.com/zyddnys/manga-image-translator |
| manga-image-translator 48px OCR model weights (`ocr_ar_48px.ckpt`, downloaded, not bundled) | Modified MIT (upstream model license) | https://github.com/zyddnys/manga-image-translator/issues/444 |
| PyTorch (isolated OCR venv only, CUDA 12.6 or CPU build) | BSD-style | https://pytorch.org/ |
| httpx | BSD-3-Clause | https://github.com/encode/httpx |
| Pillow | MIT-CMU (HPND) | https://github.com/python-pillow/Pillow |
| NumPy | BSD-3-Clause (bundled OpenBLAS/LAPACK notices in package) | https://numpy.org/ |
| websockets | BSD-3-Clause | https://github.com/python-websockets/websockets |
| python-dotenv | BSD-3-Clause | https://github.com/theskumar/python-dotenv |

Development-only: **uv** (Apache-2.0/MIT), **ruff** (MIT) and **setuptools**
(MIT). PaddleOCR / PaddlePaddle-GPU / PaddleX were removed from the project
dependencies in 2.0.0; they are no longer installed by the main environment.

## Models and model hosts

The NDLOCR-Lite detector downloads its ONNX model file from the National Diet
Library of Japan (`https://lab.ndl.go.jp/dataset/ndlocr-lite/onnx/v2/`) on
first use into `%LOCALAPPDATA%\ndlocr-lite\models\v2` (only
`deim-s-1024x1024-261124.onnx` is needed by 2.0.0; the three legacy 24px
PARSeq recognition models were removed). NDLOCR-Lite is published by the
National Diet Library under CC BY 4.0. Its layout model uses a
DINOv3-distilled ViT-Tiny backbone; use of the bundled layout weights is also
subject to the DINOv3 License at
https://github.com/facebookresearch/dinov3/blob/main/LICENSE.md. No NDLOCR-Lite
code or model weights are bundled in this repository.

The only `ndlocr48` backend uses NDLOCR-Lite for page detection/layout and
downloads the 48px AR OCR model from `manga-image-translator` (release
`beta-0.3`, checkpoint `ocr_ar_48px.ckpt` / dictionary `alphabet-all-v7.txt`).
The model files and the pinned upstream source files are downloaded into the
user's local `.cache/ocr48-models` / `.cache/ocr48-upstream` by
`scripts/install_ndlocr48.py`, with SHA-256 checks; they are not included in
this repository. The upstream code is GPL-3.0 and is kept as a separate
download/cache, not copied into this project. The model weights are the
upstream modified MIT model license; see the upstream repository and issue
#444 for the author's notice. PyTorch is installed only in the isolated
`.cache/ndlocr48-venv`, not in the main application environment.

## API services

DeepSeek, OpenAI, Anthropic, Google Gemini, OpenRouter, Silicon Cloud,
Moonshot, Zhipu, DashScope, Ollama and custom endpoints are optional external
services. Their terms, privacy policies and billing are separate from this
software; no API credentials are bundled.

## License texts

- GPL-3.0: [`LICENSE`](LICENSE).
- MIT for adapted Godot UI: [`godot_gui/THIRD_PARTY_NOTICES.md`](godot_gui/THIRD_PARTY_NOTICES.md).
- Godot Engine's license file is installed with the Godot executable and is
  available at https://godotengine.org/license.
