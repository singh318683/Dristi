"""iOS push setup: prepare_xcode.py adds the entitlement, build setting and AppDelegate callbacks."""
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "ios" / "scripts"))
import prepare_xcode  # noqa: E402


def test_push_plugin_is_declared():
    deps = json.loads((ROOT / "ios" / "package.json").read_text())["dependencies"]
    assert deps["@capacitor/push-notifications"].startswith("6.")
    config = json.loads((ROOT / "ios" / "capacitor.config.json").read_text())
    assert "alert" in config["plugins"]["PushNotifications"]["presentationOptions"]


def test_prepare_adds_entitlement_build_setting_and_callbacks_once(tmp_path):
    (tmp_path / "App").mkdir()
    (tmp_path / "App" / "AppDelegate.swift").write_text("import UIKit\nclass AppDelegate {\n}\n")
    project = "\t\t\tbuildSettings = {\n\t\t\t\tPRODUCT_BUNDLE_IDENTIFIER = com.ikshana.drishti;\n\t\t\t};\n"
    once = prepare_xcode.add_push(str(tmp_path), project)
    twice = prepare_xcode.add_push(str(tmp_path), once)
    assert once == twice and once.count("CODE_SIGN_ENTITLEMENTS = App/App.entitlements;") == 1
    assert "aps-environment" in (tmp_path / "App" / "App.entitlements").read_text()
    swift = (tmp_path / "App" / "AppDelegate.swift").read_text()
    assert swift.count("didRegisterForRemoteNotificationsWithDeviceToken") == 1
    assert "capacitorDidFailToRegisterForRemoteNotifications" in swift and swift.rstrip().endswith("}")
