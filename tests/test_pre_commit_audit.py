import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import pre_commit_audit as pca  # noqa: E402

PLIST_OK = """<plist><dict>
<key>UIRequiresFullScreen</key><true />
<key>UILaunchStoryboardName</key><string>LaunchScreen</string>
</dict></plist>"""

PAYWALL_OK = """import 'package:url_launcher/url_launcher.dart';
final terms = TextButton(onPressed: () => launchUrl(eula), child: Text('Terms of Use'));
final privacy = TextButton(onPressed: () => launchUrl(policy), child: Text('Privacy Policy'));
"""

CLEAN = {
    "pubspec.yaml": "name: demo\ndependencies:\n  flutter:\n    sdk: flutter\n",
    "ios/Runner/Info.plist": PLIST_OK,
    "lib/main.dart": "void main() {}\n",
    "lib/paywall_screen.dart": PAYWALL_OK,
}

RED = {
    "share": {"lib/share.dart": "void f() { Share.share('hi'); }\n"},
    "iap_fallback": {"lib/iap/store.dart": "void g() { markProcessed(p.purchaseID ?? p.productId); }\n"},
    "clearall": {
        "lib/storage.dart": "Future<void> clearAll() async {\n  await prefs.remove(_kProcessedTxIds);\n}\n"
    },
    "paywall": {"lib/paywall_screen.dart": "final a = Text('Subscribe');\n"},
    "plist": {"ios/Runner/Info.plist": "<plist><dict></dict></plist>"},
    "sdk": {"pubspec.yaml": "name: demo\ndependencies:\n  firebase_analytics: ^11.0.0\n"},
    "placeholder": {"lib/links.dart": "const s = 'https://example.com/support';\n"},
    "controller_gate": {
        "lib/form.dart": "final b = ElevatedButton(onPressed: ctrl.text.isEmpty ? null : go);\n"
    },
    "recognizer": {
        "lib/legal.dart": "class L extends StatelessWidget {\n  x() => TextSpan(recognizer: TapGestureRecognizer());\n}\n"
    },
    "dedupe_order": {
        "lib/purchase_controller.dart": "Future<void> grant() async {\n  await writeEntitlement(e);\n"
        "  await addProcessedPurchaseId(id);\n}\n"
    },
}


def make_app(tmp: Path, overrides: dict) -> Path:
    for rel, content in {**CLEAN, **overrides}.items():
        p = tmp / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
    return tmp


def run(path: Path) -> int:
    with contextlib.redirect_stdout(io.StringIO()):
        return pca.main([str(path)])


class AuditTest(unittest.TestCase):
    def test_clean_app_passes(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(run(make_app(Path(d), {})), 0)

    def test_each_blocking_pattern_fails(self):
        for name, overrides in RED.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as d:
                self.assertEqual(run(make_app(Path(d), overrides)), 1)

    def test_non_flutter_dir_is_skipped(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(run(Path(d)), 0)

    def test_allowed_sdk_passes(self):
        os.environ["PCA_ALLOW_SDKS"] = "firebase_analytics"
        try:
            with tempfile.TemporaryDirectory() as d:
                self.assertEqual(run(make_app(Path(d), RED["sdk"])), 0)
        finally:
            del os.environ["PCA_ALLOW_SDKS"]


if __name__ == "__main__":
    unittest.main()
