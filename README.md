<div align="center">

# 🎭 LucidCam

**Real-Time AI Webcam Restyler & Character Replacer for Zoom, OBS, Teams, and Discord**

[![Release](https://img.shields.io/badge/release-v1.5.0-blue.svg?style=for-the-badge)](https://github.com/gunther-svg/lucidcam/releases/tag/v1.5.0)
[![Status](https://img.shields.io/badge/status-on%20hiatus-orange.svg?style=for-the-badge)](#-news--project-status)
[![Python](https://img.shields.io/badge/python-3.10%2B-3776AB.svg?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![License](https://img.shields.io/badge/license-MIT-green.svg?style=for-the-badge)](LICENSE)
[![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20Linux%20%7C%20macOS-lightgrey.svg?style=for-the-badge)](#-prerequisites--drivers)
[![Issues](https://img.shields.io/github/issues/gunther-svg/lucidcam?style=for-the-badge)](https://github.com/gunther-svg/lucidcam/issues)

Published by **greatware** · [Download v1.5.0](https://github.com/gunther-svg/lucidcam/releases/tag/v1.5.0) · [Report an Issue](https://github.com/gunther-svg/lucidcam/issues/new) · [Decart Platform](https://platform.decart.ai/)

---

**Quick Navigation:**
[📢 News & Status](#-news--project-status) ·
[🎬 Decart Samples](#-decart-ai-examples--samples) ·
[✨ Features](#-key-features) ·
[📥 Install](#-downloads--installation) ·
[🛠️ Drivers](#️-prerequisites--drivers) ·
[💡 Usage](#-how-to-use) ·
[🔍 Diagnostics](#-diagnostic--troubleshooting) ·
[🤓 Architecture](#-technical-architecture)

</div>

---

## 📢 News & Project Status

> [!WARNING]
> **Development Suspended & Decart Account Deactivated**
>
> My **Decart AI account has been deactivated**, so I am currently unable to run live inference tests against Decart's servers. As a result, **my latest build and recent changes have not been live-tested**, and **active development is suspended for now** (until the LORD wills it).
>
> I may consider adding **multi-API provider support** in the future so LucidCam isn't tied to a single backend. In the meantime, pull requests, forks, and community fixes are always welcome!

### 🆕 Other Recent Changes & Unreleased Updates

* **📹 Camera Input & macOS Black-Screen Fix ([Issue #4](https://github.com/gunther-svg/lucidcam/issues/4)):**
  * `CameraThread` in [`video_pipeline.py`](video_pipeline.py) now prefers `CAP_AVFOUNDATION` on macOS (and `CAP_DSHOW` on Windows), skips `CAP_PROP_BUFFERSIZE` on macOS, verifies frame delivery after applying resolution/FPS hints, and automatically falls back to camera-default parameters if a driver rejects hinted settings.
  * `list_available_cameras()` now verifies a readable frame before listing a camera index, and [`app.py`](app.py) selects a working camera automatically when a saved index is unavailable.
  * Added automatic stream recovery on stalled camera reads and expanded [`diagnostics.py`](diagnostics.py) to probe indices `0`–`3` and warn on all-black frames.
* **⚡ Threaded Video Pipeline & PiP Canvas:** Rebuilt frame capture, LiveKit WebRTC bridging, and `pyvirtualcam` output into dedicated non-blocking threads (`CameraThread`, `LiveKitCameraSource`, `VirtualCameraWorker`) paired with a custom [`VideoCanvasWidget`](ui_widgets.py) featuring a draggable Picture-in-Picture (PiP) preview and live FPS HUD.
* **🖼️ Smart Reference Preprocessor & History:** Added [`image_preprocessor.py`](image_preprocessor.py) (smart face/subject cropping, optional webcam lighting matching, and compression) and [`ref_store.py`](ref_store.py) for recent reference image persistence.
* **👁️ AI Vision Auto-Describer:** Added [`vision_describer.py`](vision_describer.py) supporting **Gemini** and **OpenAI-compatible** endpoints to automatically extract identity anchor descriptions from reference images.
* **🧠 Expanded Model & Prompt Support:** Added support for `lucy-2.6`, `lucy-latest`, `lucy-2.5`, and `lucy-restyle-2` with an updated [`prompt_handler.py`](prompt_handler.py) and automated test suite.

---

## 🎬 Decart AI Examples & Samples

LucidCam streams your webcam to Decart's **Lucy** real-time video models via WebRTC. Below are official **Decart AI** sample outputs from [DecartAI/Lucy-Edit-ComfyUI](https://github.com/DecartAI/Lucy-Edit-ComfyUI) demonstrating the types of character replacements, wardrobe edits, and scene transformations powered by Lucy:

<div align="center">

<table>
<tr>
<td align="center" width="33%">
  <video src="https://github.com/user-attachments/assets/0ac94178-ce03-4e9d-9326-676fe6146bc6" width="100%" controls>
    Your browser does not support the video tag.
  </video>
  <br/>
  <sub><em>"Replace the man with an alien wearing the same leather jacket."</em></sub>
</td>
<td align="center" width="33%">
  <video src="https://github.com/user-attachments/assets/78275b81-04b4-4ee7-afa2-79fdcf54b688" width="100%" controls>
    Your browser does not support the video tag.
  </video>
  <br/>
  <sub><em>"Replace the man with a polar bear."</em></sub>
</td>
<td align="center" width="33%">
  <video src="https://github.com/user-attachments/assets/3ad89caa-8b89-4322-a1ef-e92df45c907a" width="100%" controls>
    Your browser does not support the video tag.
  </video>
  <br/>
  <sub><em>"Make it snow."</em></sub>
</td>
</tr>
<tr>
<td align="center" width="33%">
  <video src="https://github.com/user-attachments/assets/5084db41-be23-4e9d-97a2-4f6bf7229809" width="100%" controls>
    Your browser does not support the video tag.
  </video>
  <br/>
  <sub><em>"Put the woman in gothic black jeans and leather jacket..."</em></sub>
</td>
<td align="center" width="33%">
  <video src="https://github.com/user-attachments/assets/f72e58e1-f00b-45a7-a2d4-28bea2aad11c" width="100%" controls>
    Your browser does not support the video tag.
  </video>
  <br/>
  <sub><em>"Put her in a clown outfit."</em></sub>
</td>
<td align="center" width="33%">
  <video src="https://github.com/user-attachments/assets/443c36a8-dfc9-4a11-8873-4ed4985753ee" width="100%" controls>
    Your browser does not support the video tag.
  </video>
  <br/>
  <sub><em>"Replace the woman with Harley Quinn..."</em></sub>
</td>
</tr>
</table>

</div>

### 🔗 More Official Decart Sample Repositories
* 📱 [DecartAI/decart-example-expo-realtime](https://github.com/DecartAI/decart-example-expo-realtime) — React Native / Expo live camera restyling (`lucy-restyle-2` & `lucy-latest`).
* 🤖 [DecartAI/decart-example-android-realtime](https://github.com/DecartAI/decart-example-android-realtime) — Native Android WebRTC realtime video restyling app.
* 🧩 [DecartAI/Lucy-Edit-ComfyUI](https://github.com/DecartAI/Lucy-Edit-ComfyUI) — ComfyUI workflows and sample video transformations.
* 📖 [Decart Platform Documentation](https://platform.decart.ai/) — Official API keys, SDKs, and model specs.

---

## ✨ Key Features

| Feature | Description | Source |
| :--- | :--- | :--- |
| ⚡ **Real-Time AI Inference** | Ultra-low latency WebRTC video restyling using Decart Lucy models (`lucy-2.6`, `lucy-latest`, `lucy-2.5`, `lucy-restyle-2`). | [`app.py`](app.py) |
| 🧙 **GTK/GNOME Adwaita Setup Wizard** | Interactive 5-screen onboarding wizard with dependency checking and status badges. | [`setup_wizard.py`](setup_wizard.py) |
| 🧠 **Prompting Engine** | Built-in prompt optimizer for character replacement, attribute edits, scene restyling, and Decart prompt enhancement. | [`prompt_handler.py`](prompt_handler.py) |
| 🖼️ **Smart Reference & Identity Anchors** | Drag-and-drop reference images with smart cropping, optional lighting matching, recent history, and optional AI vision auto-description. | [`image_preprocessor.py`](image_preprocessor.py), [`ref_store.py`](ref_store.py), [`vision_describer.py`](vision_describer.py) |
| 🎥 **Virtual Camera Output** | Dedicated background thread pushing frames to OBS Virtual Camera / `v4l2loopback` for Zoom, Teams, Discord, and Meet. | [`video_pipeline.py`](video_pipeline.py) |
| 🎨 **Custom Video Canvas & PiP** | Responsive PyQt6 dark UI with draggable Picture-in-Picture local preview and live FPS HUD. | [`ui_widgets.py`](ui_widgets.py) |
| 🔑 **Secure Credential Storage** | Stores API keys securely in your OS-native keyring/keychain. | [`app.py`](app.py) |
| 🔄 **Auto-Update Checker** | Checks [`version.txt`](version.txt) against GitHub releases. | [`app.py`](app.py) |

---

## 📥 Downloads & Installation

> [!NOTE]
> Automated builds for **v1.5.0** (Windows, macOS, and Linux) are generated via [GitHub Actions](.github/workflows/build-release.yml) and attached to [GitHub Releases](https://github.com/gunther-svg/lucidcam/releases/tag/v1.5.0).

<details open>
<summary><b>Option 1: Windows Standalone Installer (v1.5.0)</b></summary>

1. Download **`LucidCam_Setup_v1.5.0.exe`** (if available) from the [v1.5.0 GitHub Release](https://github.com/gunther-svg/lucidcam/releases/tag/v1.5.0).
2. Run the installer and follow the setup wizard.
3. Launch **LucidCam** from your Start Menu or Desktop shortcut.

</details>

<details>
<summary><b>Option 2: Portable Zip Package (v1.5.0 — Windows / macOS / Linux)</b></summary>

1. Download the **`LucidCam-v1.5.0-...`** archive for your OS from [Releases](https://github.com/gunther-svg/lucidcam/releases/tag/v1.5.0).
2. Extract the archive to any directory.
3. Launch **`LucidCam.exe`** (Windows) or **`LucidCam`** (macOS / Linux) inside the extracted folder.

</details>

<details>
<summary><b>Option 3: Run from Source (Latest Code — Windows / macOS / Linux)</b></summary>

```bash
# Clone the repository
git clone https://github.com/gunther-svg/lucidcam.git
cd lucidcam

# Run the automated setup and launcher
run.bat    # Windows
# OR
./run.sh   # Linux / macOS
```

Or launch directly in an existing Python 3.10+ environment:

```bash
pip install -r requirements.txt
python app.py
```

</details>

---

## 🛠️ Prerequisites & Drivers

LucidCam requires a Virtual Camera driver to route the AI feed to video conferencing software:

| OS | Driver Requirement | Installation Link / Command |
| :--- | :--- | :--- |
| **Windows** | OBS Virtual Camera | Included automatically in [OBS Studio](https://obsproject.com/) |
| **Linux** | `v4l2loopback` | `sudo apt install v4l2loopback-dkms` |
| **macOS** | OBS Virtual Camera | Included automatically in [OBS Studio](https://obsproject.com/) |

---

## 💡 How to Use

1. **Launch LucidCam** via shortcut, `LucidCam.exe`, `run.bat`, `./run.sh`, or `python app.py`.
2. **API Key Setup:** Enter your Decart API key and click **Save Key** (stored in your OS keyring).
3. **Select Camera & Model:** Pick your webcam from the camera dropdown (and optionally toggle **Mirror** or **PiP**).
4. **Connect Feed:** Click **Connect** to start the WebRTC session.
5. **Apply Restyling & Prompts:**
   * **Custom Prompt:** e.g. *"Replace the character in the video with an astronaut in a detailed sci-fi suit."*
   * **Reference Image:** Drag & drop or browse an image to lock character identity features (*"short curly hair, green leather jacket"*), or use the optional Vision Describer to generate anchors automatically.
   * **Presets:** Click any preset button (*Reference Replacer*, *Albert Einstein*, *Tuxedo*, *Cyberpunk*).
6. **Stream to Apps:** In Zoom, Teams, Discord, or OBS Studio, go to **Video Settings** and select **"OBS Virtual Camera"** (or **`pyvirtualcam`**).

---

## 🔍 Diagnostic & Troubleshooting

If you encounter black camera feeds, permission errors, or virtual camera driver issues:

```bash
python diagnostics.py
```

The diagnostic tool checks:
* **Physical Cameras (indices 0–3):** Confirms which indices open, deliver non-empty frames, and flags all-black frames (e.g., macOS camera permissions or privacy shutters).
* **Virtual Camera Driver:** Verifies `pyvirtualcam` / OBS Virtual Camera / `v4l2loopback`.
* **Decart SDK & Network:** Confirms `decart` is installed and `https://api.decart.ai` is reachable.
* **OS Keyring:** Checks credential storage availability.

<details>
<summary><b>macOS Camera Troubleshooting Checklist</b></summary>

1. Open **System Settings → Privacy & Security → Camera** and ensure your terminal / Python / LucidCam app is allowed.
2. If you have Continuity Camera or OBS Virtual Camera installed, try switching between camera indices in the LucidCam dropdown.
3. Run `python diagnostics.py` to see which camera index (`0`–`3`) produces a valid, non-black frame.

</details>

---

## 🏗️ Building Executable & Package Bundles

<details>
<summary><b>Build standalone executable, portable ZIP, and Windows installer</b></summary>

```bash
python build.py
```

`build.py` generates:
1. **PyInstaller Application Folder:** `dist/LucidCam/LucidCam.exe`
2. **Portable ZIP Archive:** `dist/LucidCam-v<version>-portable.zip`
3. **Windows Setup Installer:** `installer_output/LucidCam_Setup_v<version>.exe` *(requires Inno Setup)*

</details>

---

## 🤓 Technical Architecture

<details>
<summary><b>Module Map & Pipeline Overview</b></summary>

* **[`app.py`](app.py):** Main PyQt6 application window, settings persistence, model selection, and `qasync` WebRTC session lifecycle.
* **[`video_pipeline.py`](video_pipeline.py):** Thread-safe `CameraThread` (with aspect-preserving `crop_and_resize`, backend fallback, and stall recovery), `LiveKitCameraSource`, `VirtualCameraWorker`, and `FrameEmitter`.
* **[`ui_widgets.py`](ui_widgets.py):** `VideoCanvasWidget` with `QPainter` rendering, draggable 16:9 PiP overlay, drag-and-drop image loading, and live HUD pill.
* **[`prompt_handler.py`](prompt_handler.py):** Lucy prompt builder and optimizer.
* **[`image_preprocessor.py`](image_preprocessor.py) & [`ref_store.py`](ref_store.py):** Reference image validation, smart cropping, lighting matching, and recent-reference history.
* **[`vision_describer.py`](vision_describer.py):** Optional Gemini / OpenAI-compatible vision API client for automatic identity anchor extraction.
* **[`setup_wizard.py`](setup_wizard.py):** GTK/GNOME Adwaita dark-themed 5-screen onboarding wizard.
* **[`diagnostics.py`](diagnostics.py):** CLI environment & hardware diagnostic utility.

</details>

### 🧪 Running Tests

```bash
python -m pytest -q
```

---

## 📄 License

Distributed under the **MIT License**. See [`LICENSE`](LICENSE) for more information.
