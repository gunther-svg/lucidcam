"""LucidCam diagnostic utility for checking camera, virtual cam, keyring, and Decart API."""

import platform
import urllib.request

import cv2
import pyvirtualcam


def _open_capture(index: int):
    system = platform.system()
    if system == "Windows":
        cap = cv2.VideoCapture(index, cv2.CAP_DSHOW)
        if cap.isOpened():
            return cap
        cap.release()
    elif system == "Darwin" and hasattr(cv2, "CAP_AVFOUNDATION"):
        cap = cv2.VideoCapture(index, cv2.CAP_AVFOUNDATION)
        if cap.isOpened():
            return cap
        cap.release()
    return cv2.VideoCapture(index)


def check_camera():
    print("--- 1. Checking Physical Webcam ---")
    working_found = False
    for idx in range(4):
        cap = _open_capture(idx)
        try:
            if not cap.isOpened():
                continue
            ret, frame = cap.read()
            if ret and frame is not None and getattr(frame, "size", 0) > 0:
                w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
                h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
                fps = cap.get(cv2.CAP_PROP_FPS)
                if frame.max() == 0:
                    print(
                        f"[WARN] Camera {idx}: Found ({w}x{h} @ {fps:.0f}fps), "
                        "but frame is completely black (check camera permission or privacy cover)."
                    )
                else:
                    print(f"[OK] Physical Webcam (Cam {idx}): Found ({w}x{h} @ {fps:.0f}fps).")
                    working_found = True
            else:
                print(f"[WARN] Camera {idx}: Opened, but failed to capture a frame (is it in use or inactive?).")
        finally:
            cap.release()

    if not working_found:
        print("[FAIL] Physical Webcam: No working camera found in indices 0-3.")
        if platform.system() == "Darwin":
            print("   Hint: On macOS, check System Settings -> Privacy & Security -> Camera.")
    return working_found


def check_virtual_cam():
    print("\n--- 2. Checking Virtual Camera Driver ---")
    try:
        with pyvirtualcam.Camera(width=640, height=480, fps=20) as cam:
            print(f"[OK] Virtual Camera: Driver is working ({cam.device}).")
            return True
    except Exception as exc:
        print(f"[FAIL] Virtual Camera: Driver NOT found or failed. Error: {exc}")
        if platform.system() == "Windows":
            print("   Hint: Install OBS Studio to get the Virtual Camera driver.")
        else:
            print("   Hint: Ensure v4l2loopback is installed and modprobed.")
        return False


def check_decart():
    print("\n--- 3. Checking Decart SDK & Connectivity ---")
    try:
        import importlib.metadata
        import decart  # noqa: F401

        ver = importlib.metadata.version("decart")
        print(f"[OK] Decart SDK: Installed (v{ver}).")
    except ImportError:
        print("[FAIL] Decart SDK: Library not installed.")
        return False

    try:
        req = urllib.request.Request("https://api.decart.ai", method="HEAD")
        with urllib.request.urlopen(req, timeout=5):
            pass
        print("[OK] Network: api.decart.ai is reachable.")
        return True
    except urllib.error.HTTPError as exc:
        # An HTTP error (e.g., 401/404/405) still confirms TLS connectivity to the server
        print(f"[OK] Network: api.decart.ai is reachable (HTTP {exc.code}).")
        return True
    except Exception as exc:
        print(f"[FAIL] Network: Could not reach api.decart.ai ({exc}).")
        return False


def check_keyring():
    print("\n--- 4. Checking OS Keyring ---")
    try:
        import keyring

        backend = keyring.get_keyring()
        print(f"[OK] Keyring backend: {backend.__class__.__name__}")
        return True
    except Exception as exc:
        print(f"[WARN] Keyring unavailable ({exc}). App will fall back to local settings.")
        return True


if __name__ == "__main__":
    print("=== LucidCam Diagnostic Tool ===\n")
    cam_ok = check_camera()
    vcam_ok = check_virtual_cam()
    decart_ok = check_decart()
    check_keyring()

    print("\n" + "=" * 40)
    if cam_ok and vcam_ok and decart_ok:
        print("STATUS: ALL SYSTEMS GO!")
    else:
        print("STATUS: ISSUES DETECTED")
        print("Please fix the errors above before launching.")
    print("=" * 40)
    input("\nPress Enter to exit...")
