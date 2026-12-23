import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
import pre_commit_audit as pca  # noqa: E402

PLIST_OK = """<plist><dict>
<key>UIRequiresFullScreen</key><true />
<key>UILaunchStoryboardName</key><string>LaunchScreen</string>
</dict></plist>"""

PORTRAIT = "<string>UIInterfaceOrientationPortrait</string>"
LANDSCAPE = "<string>UIInterfaceOrientationLandscapeLeft</string><string>UIInterfaceOrientationLandscapeRight</string>"
PLIST_PORTRAIT = f"<plist><dict><key>UISupportedInterfaceOrientations</key><array>{PORTRAIT}</array></dict></plist>"
PLIST_PER_DEVICE = """<plist><dict>
<key>UISupportedInterfaceOrientations</key>
<array>%s</array>
<key>UISupportedInterfaceOrientations~ipad</key>
<array>%s</array>
</dict></plist>"""

PBXPROJ = "ios/Runner.xcodeproj/project.pbxproj"
IPHONE_ONLY = "TARGETED_DEVICE_FAMILY = 1;\nTARGETED_DEVICE_FAMILY = 1;\n"
RUNNER_PROJECT = """buildSettings = {
  INFOPLIST_FILE = Runner/Info.plist;
  HEADER_SEARCH_PATHS = "$(SRCROOT)/Vendor/**";
  TARGETED_DEVICE_FAMILY = %s;
};
buildSettings = {
  TARGETED_DEVICE_FAMILY = %s;
};
"""

PAYWALL_OK = """import 'package:url_launcher/url_launcher.dart';
Widget build(BuildContext context) => Column(children: [
  TextButton(onPressed: () => launchUrl(eula), child: Text('Terms of Use')),
  TextButton(onPressed: () => launchUrl(policy), child: Text('Privacy Policy')),
]);
"""

GATED_BUTTON = "final b = ElevatedButton(onPressed: ctrl.text.isEmpty ? null : go);\n"

CLEAN = {
    "pubspec.yaml": "name: demo\ndependencies:\n  flutter:\n    sdk: flutter\n",
    "ios/Runner/Info.plist": PLIST_OK,
    "lib/main.dart": "void main() {}\n",
    "lib/paywall_screen.dart": PAYWALL_OK,
}

RED = {
    "share": {"lib/share.dart": "void f() { Share.share('hi'); }\n"},
    "iap_fallback": {"lib/iap/store.dart": "void g() { markProcessed(p.purchaseID ?? p.productID); }\n"},
    "clearall": {
        "lib/storage.dart": "Future<void> clearAll() async {\n  await prefs.remove(_kProcessedTxIds);\n}\n"
    },
    "paywall": {"lib/paywall_screen.dart": "Widget build(BuildContext context) => Text('Subscribe');\n"},
    "plist": {"ios/Runner/Info.plist": "<plist><dict></dict></plist>"},
    "sdk": {"pubspec.yaml": "name: demo\ndependencies:\n  firebase_analytics: ^11.0.0\n"},
    "placeholder": {"lib/links.dart": "const s = 'https://example.com/support';\n"},
    "controller_gate": {"lib/form.dart": GATED_BUTTON},
    "recognizer": {
        "lib/legal.dart": "class L extends StatelessWidget {\n  x() => TextSpan(recognizer: TapGestureRecognizer());\n}\n"
    },
    "dedupe_order": {
        "lib/purchase_controller.dart": "Future<void> grant() async {\n  await writeEntitlement(e);\n"
        "  await addProcessedPurchaseId(id);\n}\n"
    },
    **{
        f"sdk_{name}": {"pubspec.yaml": f"name: demo\ndependencies:\n  {name}: ^1.0.0\n"}
        for name in ("mixpanel_flutter", "amplitude_flutter", "segment_analytics", "posthog_flutter", "appsflyer_sdk")
    },
    "iap_fallback_other_spelling": {
        "lib/iap/store.dart": "void g() { markProcessed(p.purchaseID ?? p.productId); }\n"
    },
    "iap_ternary_product_id": {
        "lib/controllers/purchase_flow.dart": "void g() {\n"
        "  final id = p.purchaseID != null ? p.purchaseID! : p.productID;\n  markProcessed(id);\n}\n"
    },
    "iap_ternary_synthetic": {
        "lib/iap/store.dart": "void g() {\n"
        "  final id = p.purchaseID == null ? 'tx_${p.transactionDate}' : p.purchaseID!;\n  markProcessed(id);\n}\n"
    },
    "iap_no_tx_id": {"lib/iap/store.dart": "void g() { markProcessed(p.purchaseID ?? 'noTxId'); }\n"},
    "paywall_links_not_tappable": {
        "lib/paywall_screen.dart": "void open() => launchUrl(eula);\n"
        "Widget build(BuildContext context) => Text('Terms of Use and Privacy Policy');\n"
    },
    "plist_universal": {
        "ios/Runner/Info.plist": PLIST_PORTRAIT,
        PBXPROJ: 'TARGETED_DEVICE_FAMILY = 1;\nTARGETED_DEVICE_FAMILY = "1,2";\n',
    },
    "plist_runner_universal_override": {
        "ios/Runner/Info.plist": PLIST_PORTRAIT, PBXPROJ: RUNNER_PROJECT % ('"1,2"', "1"),
    },
    "plist_ipad_portrait": {"ios/Runner/Info.plist": PLIST_PER_DEVICE % (LANDSCAPE, PORTRAIT)},
    "plist_iphone_only_storyboard": {
        "ios/Runner/Info.plist": PLIST_OK.replace("LaunchScreen", "LaunchScreen.storyboard"),
        PBXPROJ: IPHONE_ONLY,
    },
    "controller_gate_without_setstate": {
        "lib/form.dart": GATED_BUTTON + "final f = TextField(controller: ctrl, onChanged: (v) { save(v); });\n"
    },
    "controller_gate_other_field": {
        "lib/form.dart": GATED_BUTTON + "final f = [\n  TextField(controller: ctrl),\n"
        "  TextField(controller: other, onChanged: (_) => setState(() {})),\n];\n"
    },
    "share_later_call_has_origin": {
        "lib/share.dart": "void f() {\n  Share.share('a');\n  Share.share('b', sharePositionOrigin: rect);\n}\n"
    },
    "share_params_variable": {
        "lib/share.dart": "void f() {\n  final params = ShareParams(text: 'hi');\n"
        "  SharePlus.instance.share(params);\n}\n"
    },
    "clearall_after_nested_block": {
        "lib/storage.dart": "class S {\n  Future<void> clearAll() async {\n    if (full) {\n"
        "      await prefs.remove('score');\n    }\n    await prefs.remove(_kProcessedTxIds);\n  }\n}\n"
    },
    "clearall_whole_store": {
        "lib/storage.dart": "const _kProcessedTxIds = 'processed_tx_ids';\n"
        "Future<void> clearAll() async {\n  await prefs.clear();\n}\n"
    },
    "clearall_ledger_write_before_clear": {
        "lib/storage.dart": "const _kProcessedTxIds = 'processed_tx_ids';\n"
        "Future<void> clearAll() async {\n  final ids = prefs.getStringList(_kProcessedTxIds) ?? [];\n"
        "  await prefs.setStringList(_kProcessedTxIds, ids);\n  await prefs.clear();\n}\n"
    },
    "dedupe_order_early_return": {
        "lib/purchase_controller.dart": "Future<void> grant() async {\n"
        "  if (await isPurchaseProcessed(id)) return;\n"
        "  await writeEntitlement(e);\n  await addProcessedPurchaseId(id);\n}\n"
    },
    "dedupe_order_purchased_or_restored": {
        "lib/purchase_controller.dart": "Future<void> grant() async {\n"
        "  if (p.status == PurchaseStatus.purchased || p.status == PurchaseStatus.restored) {\n"
        "    await writeEntitlement(e);\n    await addProcessedPurchaseId(id);\n  }\n}\n"
    },
    "dedupe_order_record_in_sibling": {
        "lib/purchase_controller.dart": "Future<void> grant() async {\n"
        "  if (coins) {\n    await markProcessed(id);\n  } else {\n"
        "    await writeEntitlement(e);\n    await markProcessed(id);\n  }\n}\n"
    },
    "dedupe_order_after_arrow_method": {
        "lib/purchase_controller.dart": "class Purchases {\n"
        "  Future<void> remember(String id) => _ledger.markProcessed(id);\n"
        "  Future<void> grant() async {\n    await writeEntitlement(e);\n"
        "    await markProcessed(id);\n  }\n}\n"
    },
    "email": {"lib/links.dart": "const s = 'support" "@example.com';\n"},
}

GREEN = {
    "sdk_browser_wrapper": {"pubspec.yaml": "name: demo\ndependencies:\n  mixpanel: ^1.0.0\n"},
    "iap_log_line": {
        "lib/iap/store.dart": "void g() {\n  debugPrint('productId: ${p.productID}');\n"
        "  markProcessed(p.purchaseID!);\n}\n"
    },
    "iap_display_title": {
        "lib/iap/store.dart": "void g() {\n  final label = title ?? p.productId;\n"
        "  markProcessed(p.purchaseID!);\n}\n"
    },
    "paywall_cupertino_button": {
        "lib/paywall_screen.dart": "Widget build(BuildContext context) => Column(children: [\n"
        "  CupertinoButton(onPressed: () => launchUrl(eula), child: Text(l10n.termsOfUse)),\n"
        "  CupertinoButton(onPressed: () => launchUrl(policy), child: Text(l10n.privacyPolicy)),\n]);\n"
    },
    "paywall_list_tile": {
        "lib/paywall_screen.dart": "Widget build(BuildContext context) => Column(children: [\n"
        "  ListTile(onTap: () => launchUrl(kTermsUrl)),\n  ListTile(onTap: () => launchUrl(kPrivacyUrl)),\n]);\n"
    },
    "paywall_without_widget": {"lib/paywall_controller.dart": "class PaywallController {}\n"},
    "plist_iphone_only": {"ios/Runner/Info.plist": PLIST_PORTRAIT, PBXPROJ: IPHONE_ONLY},
    "plist_runner_iphone_override": {
        "ios/Runner/Info.plist": PLIST_PORTRAIT, PBXPROJ: RUNNER_PROJECT % ("1", '"1,2"'),
    },
    "plist_ipad_landscape": {"ios/Runner/Info.plist": PLIST_PER_DEVICE % (PORTRAIT, LANDSCAPE)},
    "controller_gate_arrow_after": {
        "lib/form.dart": GATED_BUTTON + "final f = TextField(controller: ctrl, onChanged: (_) => setState(() {}));\n"
    },
    "controller_gate_search_bar": {
        "lib/form.dart": GATED_BUTTON + "final f = SearchBar(controller: ctrl, onChanged: (_) => setState(() {}));\n"
    },
    "controller_gate_arrow_before": {
        "lib/form.dart": GATED_BUTTON + "final f = TextField(onChanged: (_) => setState(() {}), controller: ctrl);\n"
    },
    "controller_gate_block_after": {
        "lib/form.dart": GATED_BUTTON + "final f = TextField(controller: ctrl, onChanged: (v) { setState(() {}); });\n"
    },
    "controller_gate_block_before": {
        "lib/form.dart": GATED_BUTTON + "final f = TextField(onChanged: (v) { setState(() {}); }, controller: ctrl);\n"
    },
    "controller_gate_listener": {
        "lib/form.dart": GATED_BUTTON + "void initState() { ctrl.addListener(() => setState(() {})); }\n"
    },
    "controller_gate_listenable_builder": {
        "lib/form.dart": "final f = ValueListenableBuilder(\n  valueListenable: ctrl,\n"
        "  builder: (_, v, w) => ElevatedButton(onPressed: ctrl.text.isEmpty ? null : go),\n);\n"
    },
    "share_with_origin": {
        "lib/share.dart": "void f() { Share.share(text(), sharePositionOrigin: rect); }\n"
    },
    "share_params_variable": {
        "lib/share.dart": "void f() {\n  final params = ShareParams(text: text(), sharePositionOrigin: rect);\n"
        "  SharePlus.instance.share(params);\n}\n"
    },
    "clearall_list_clear": {
        "lib/storage.dart": "const _kProcessedTxIds = 'processed_tx_ids';\n"
        "Future<void> clearAll() async {\n  scores.clear();\n  await prefs.remove('score');\n}\n"
    },
    "clearall_ledger_write_after_clear": {
        "lib/storage.dart": "const _kProcessedTxIds = 'processed_tx_ids';\n"
        "Future<void> clearAll() async {\n  final ids = prefs.getStringList(_kProcessedTxIds) ?? [];\n"
        "  await prefs.clear();\n  await prefs.setStringList(_kProcessedTxIds, ids);\n}\n"
    },
    "clearall_ledger_class_key_after_clear": {
        "lib/storage.dart": "Future<void> clearAll() async {\n  await prefs.clear();\n"
        "  await prefs.setStringList(StorageKeys.processedPurchaseIds, ids);\n}\n"
    },
    "clearall_ledger_helper_after_clear": {
        "lib/storage.dart": "Future<void> clearAll() async {\n  await prefs.clear();\n"
        "  await _saveProcessedPurchaseIds(ids);\n}\n"
    },
    "clearall_remove_in_next_method": {
        "lib/storage.dart": "class S {\n  Future<void> clearAll() async {\n    await prefs.remove('score');\n  }\n\n"
        "  Future<void> resetLedger() async {\n    await prefs.remove(_kProcessedTxIds);\n  }\n}\n"
    },
    "dedupe_order_helper_declarations": {
        "lib/purchase_controller.dart": "Future<void> grant() async {\n"
        "  await markProcessed(id);\n  await writeEntitlement(e);\n}\n"
        "Future<void> writeEntitlement(E e) async {}\nFuture<void> markProcessed(String id) async {}\n"
    },
    "dedupe_order_record_in_enclosing_block": {
        "lib/purchase_controller.dart": "Future<void> grant() async {\n"
        "  await markProcessed(id);\n  if (pro) {\n"
        "    await writeEntitlement(e);\n    await markProcessed(otherId);\n  }\n}\n"
    },
    "dedupe_order_record_before_try": {
        "lib/purchase_controller.dart": "class Purchases {\n  Future<void> grant() async {\n"
        "    await markProcessed(id);\n    try {\n      await writeEntitlement(e);\n"
        "    } catch (e) {\n      rethrow;\n    }\n  }\n"
        "  Future<void> remember(String id) async {\n    await markProcessed(id);\n  }\n}\n"
    },
    "dedupe_order_already_processed": {
        "lib/purchase_controller.dart": "Future<void> grant() async {\n"
        "  if (await isPurchaseProcessed(id)) {\n    await writeEntitlement(e);\n    return;\n  }\n"
        "  await addProcessedPurchaseId(id);\n  await writeEntitlement(e);\n}\n"
    },
    "dedupe_order_restored": {
        "lib/purchase_controller.dart": "Future<void> grant() async {\n"
        "  if (p.status == PurchaseStatus.restored) {\n    await writeEntitlement(e);\n  } else {\n"
        "    await addProcessedPurchaseId(id);\n    await writeEntitlement(e);\n  }\n}\n"
    },
}


def make_app(tmp: Path, overrides: dict) -> Path:
    for rel, content in {**CLEAN, **overrides}.items():
        p = tmp / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
    return tmp


def run(path: Path, out=None) -> int:
    with contextlib.redirect_stdout(out or io.StringIO()):
        return pca.main([str(path)])


class AuditTest(unittest.TestCase):
    def test_clean_app_passes(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(run(make_app(Path(d), {})), 0)

    def test_each_blocking_pattern_fails(self):
        for name, overrides in RED.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as d:
                self.assertEqual(run(make_app(Path(d), overrides)), 1)

    def test_each_allowed_pattern_passes(self):
        for name, overrides in GREEN.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as d:
                self.assertEqual(run(make_app(Path(d), overrides)), 0)

    def test_hard_coded_price_only_warns(self):
        out = io.StringIO()
        paywall = PAYWALL_OK + "final price = Text('\\$4.99 per month');\n"
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(run(make_app(Path(d), {"lib/paywall_screen.dart": paywall}), out), 0)
        self.assertIn("Hard-coded subscription price", out.getvalue())

    def test_control_characters_are_not_printed(self):
        out = io.StringIO()
        overrides = {"lib/a\x1b[2J\nb.dart": "const s = 'https://example.com/\x1b]0;title\x07';\n"}
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(run(make_app(Path(d), overrides), out), 1)
        for raw in ("\x1b[2J", "\nb.dart", "\x1b]0;", "\x07"):
            self.assertNotIn(raw, out.getvalue())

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

    def test_installer(self):
        env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
        with tempfile.TemporaryDirectory() as d:
            app = make_app(Path(d), {})
            install = [str(REPO / "install_hook.sh"), d]
            subprocess.run(["git", "init", "-q", d], env=env, check=True)
            subprocess.run(["git", "-C", d, "config", "core.hooksPath", "shared"], env=env, check=True)
            refused = subprocess.run(install, env=env, capture_output=True, text=True)
            self.assertEqual(refused.returncode, 1)
            self.assertEqual(len(refused.stderr.splitlines()), 1)
            self.assertFalse((app / "shared").exists())

            subprocess.run(["git", "-C", d, "config", "--unset", "core.hooksPath"], env=env, check=True)
            subprocess.run(install, env=env, capture_output=True, check=True)
            self.assertEqual((app / ".git/hooks/pre-commit").resolve(), REPO / "pre_commit_audit.py")


if __name__ == "__main__":
    unittest.main()
