# Third-party notices

Lumina Lite includes third-party software. Each component remains under its own license; nothing in the Lumina Lite AGPL grant replaces those terms. The release build generates `THIRD_PARTY_INVENTORY.json` from the exact installed dependency graph and copies the corresponding license and notice files into `third-party-licenses/`. A release fails if that evidence cannot be produced.

The direct runtime dependencies declared in `requirements-lite.txt` are:

| Component | Pinned version | License boundary |
| --- | --- | --- |
| PySide6 / Qt for Python | 6.11.1 | `LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only`; Lumina Lite's GPL release selects `GPL-3.0-only`. |
| tomli | 2.2.1 on Python earlier than 3.11 | MIT |
| edge-tts | 7.2.8 | LGPL-3.0 for the main package, with the separately identified MIT-licensed file preserved in its license evidence. |
| NumPy | 2.2.6 | BSD-3-Clause; the wheel's complete notice also covers its bundled numerical and compiler runtimes. |
| sounddevice | 0.5.5 | MIT |
| soundfile | 0.14.0 | BSD-3-Clause; the wheel's copied `license_notes.md` and `COPYING` cover bundled libsndfile and codec libraries. |
| webrtcvad-wheels | 2.0.14 | MIT |
| sherpa-onnx / sherpa-onnx-core | 1.13.3 | Apache-2.0 |

The packaged CPython runtime is recorded separately with its Python license. The embedded Lumina CLI runtime must carry its own `LICENSE` and `THIRD_PARTY_NOTICES.md`; the Lite build verifies both files and records their hashes. Source and license links in generated metadata come from the installed distributions and are evidence about the built artifact, not a substitute for the copied license texts.

