"""Checks a built Release app for what an App Store upload needs. Usage: check_app_store_build.py APP

https://developer.apple.com/news/upcoming-requirements/
https://developer.apple.com/documentation/bundleresources/describing-use-of-required-reason-api
https://developer.apple.com/documentation/security/complying-with-encryption-export-regulations
"""

import pathlib
import plistlib
import re
import sys

MINIMUM_SDK = 26


def read(path: pathlib.Path) -> dict:
    if not path.is_file():
        return {}
    with path.open("rb") as file:
        return plistlib.load(file)


def main() -> None:
    app = pathlib.Path(sys.argv[1])
    info = read(app / "Info.plist")
    widget = read(app / "PlugIns/VoiceForTerminalWidget.appex/Info.plist")
    privacy = read(app / "PrivacyInfo.xcprivacy")
    reasons = {
        entry["NSPrivacyAccessedAPIType"]: entry["NSPrivacyAccessedAPITypeReasons"]
        for entry in privacy.get("NSPrivacyAccessedAPITypes", [])
    }
    sdk = info.get("DTSDKName", "")
    sdk_major = re.search(r"\d+", sdk)
    version = (info.get("CFBundleShortVersionString"), info.get("CFBundleVersion"))
    binary = (app / info.get("CFBundleExecutable", "")).read_bytes()

    # What the app uses today. Change it together with the app.
    checks = {
        f"built with the iOS {MINIMUM_SDK} SDK or later ({sdk})": bool(sdk_major) and int(sdk_major[0]) >= MINIMUM_SDK,
        "iPhone only, so no iPad pictures": info.get("UIDeviceFamily") == widget.get("UIDeviceFamily") == [1],
        "privacy manifest: no tracking, no collected data": privacy.get("NSPrivacyTracking") is False
        and privacy.get("NSPrivacyCollectedDataTypes") == [],
        "privacy manifest: UserDefaults reason": reasons == {"NSPrivacyAccessedAPICategoryUserDefaults": ["CA92.1"]},
        "only exempt encryption declared": info.get("ITSAppUsesNonExemptEncryption") is False,
        "background audio only": info.get("UIBackgroundModes") == ["audio"],
        "launch screen": "UILaunchScreen" in info,
        "app icon": bool(info.get("CFBundleIcons", {}).get("CFBundlePrimaryIcon", {}).get("CFBundleIconName")),
        f"version {version[0]}, build {version[1]}, same in the widget": all(
            re.fullmatch(r"\d+(\.\d+){0,2}", part or "") for part in version
        )
        and version == (widget.get("CFBundleShortVersionString"), widget.get("CFBundleVersion")),
        "no test launch modes in the Release build": b"VOICE_FOR_TERMINAL_TEST_" not in binary
        and b"VOICE_FOR_TERMINAL_SAMPLE_CLIP_PATH" not in binary,
    }
    for key in ("NSMicrophoneUsageDescription", "NSCameraUsageDescription", "NSLocalNetworkUsageDescription"):
        checks[key] = bool(info.get(key, "").strip())

    for name, passed in checks.items():
        print("ok     " if passed else "FAILED ", name)
    if not all(checks.values()):
        sys.exit(1)


if __name__ == "__main__":
    main()
