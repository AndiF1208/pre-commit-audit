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
PLIST_PER_DEVICE = "<plist><dict><key>UISupportedInterfaceOrientations</key><array>%s</array>\n%s</dict></plist>"
IPAD_ORIENTATIONS = "<key>UISupportedInterfaceOrientations~ipad</key><array>%s</array>\n"

PBXPROJ = "ios/Runner.xcodeproj/project.pbxproj"
IPHONE_ONLY = "buildSettings = {\n  INFOPLIST_FILE = Runner/Info.plist;\n  TARGETED_DEVICE_FAMILY = 1;\n};\n" * 2
NAMED_IPHONE_ONLY = "buildSettings = {\n  INFOPLIST_FILE = Runner/Info.plist;\n  TARGETED_DEVICE_FAMILY = 1;\n};\nname = %s;\n"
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
SHARE_PARAMS_CALL = "void f() {\n  SharePlus.instance.share(params);\n}\n"

CLEAN = {
    "pubspec.yaml": "name: demo\ndependencies:\n  flutter:\n    sdk: flutter\n",
    "ios/Runner/Info.plist": PLIST_OK,
    "lib/main.dart": "void main() {}\n",
    "lib/paywall_screen.dart": PAYWALL_OK,
}

RED = {
    "share": {"lib/share.dart": "void f() { Share.share('hi'); }\n"},
    "clearall": {
        "lib/storage.dart": "Future<void> clearAll() async {\n  await prefs.remove(_kProcessedTxIds);\n}\n"
    },
    "plist": {"ios/Runner/Info.plist": "<plist><dict></dict></plist>"},
    "sdk": {"pubspec.yaml": "name: demo\ndependencies:\n  firebase_analytics: ^11.0.0\n"},
    "placeholder": {"lib/links.dart": "const s = 'https://example.com/support';\n"},
    "controller_gate": {"lib/form.dart": GATED_BUTTON},
    "recognizer": {
        "lib/legal.dart": "class L extends StatelessWidget {\n  x() => TextSpan(recognizer: TapGestureRecognizer());\n}\n"
    },
    "dedupe_order_retry": {
        "lib/purchase_controller.dart": "Future<void> grant() async {\n  await writeEntitlement(e);\n"
        "  await _retry<void>(() => markProcessed(id));\n}\n"
    },
    **{
        f"sdk_{name}": {"pubspec.yaml": f"name: demo\ndependencies:\n  {name}: ^1.0.0\n"}
        for name in ("mixpanel_flutter", "amplitude_flutter", "segment_analytics", "posthog_flutter", "appsflyer_sdk")
    },
    **{
        f"iap_fallback_{name}": {"lib/iap/store.dart": f"void g() {{ markProcessed({expr}); }}\n"}
        for name, expr in (
            ("productID", "p.purchaseID ?? p.productID"), ("productId", "p.purchaseID ?? p.productId"),
            ("raw_id", "rawId ?? p.productId"), ("trimmed_id", "p.purchaseID?.trim() ?? p.productId"),
            ("identifier", "p.transactionIdentifier ?? p.productId"),
        )
    },
    "iap_default_param": {
        "lib/iap/a.dart": "void g({bool b = false}) { final key = id == null ? '${p.productId}:${date}' : id; markProcessed(key); }\n"
    },
    "iap_else_branch": {
        "lib/iap/store.dart": "final key = id != null\n  ? id\n  : '${p.productId}:${date}';\nvoid g() => markProcessed(key);\n"
    },
    "controller_gate_prior_field": {
        "lib/form.dart": GATED_BUTTON + "final f = [TextField(onChanged: (_) => setState(() {})), _PasswordField(controller: ctrl)];\n"
    },
    "iap_no_tx_id": {"lib/iap/store.dart": "void g() { markProcessed(p.purchaseID ?? 'noTxId'); }\n"},
    "paywall_builder": {"lib/paywall_screen.dart": "Widget buildPaywall() => Text('Subscribe');\n"},
    "paywall_narrow_builder": {"lib/paywall_screen.dart": "Text buildPaywall() => Text('Subscribe');\n"},
    "paywall_narrow_build": {"lib/paywall_screen.dart": "Text build(BuildContext c) => Text('Subscribe');\n"},
    "paywall_children_only": {"lib/paywall_screen.dart": "Column buildPaywall() => Column(children: [BuyButton()]);\n"},
    "paywall_flutter_import": {
        "lib/paywall_screen.dart": "import 'package:flutter/material.dart';\nBuyPage buildPaywall() => BuyPage();\n"
    },
    "paywall_without_ui_signs": {"lib/paywall_screen.dart": "BuyPage buildPaywall() => BuyPage();\n"},
    "paywall_space_before_colon": {
        "lib/paywall_controller.dart": "Column buildPaywall() => Column(children : [BuyButton()]);\n"
    },
    "paywall_links_not_tappable": {
        "lib/paywall_screen.dart": "Widget build(BuildContext c) => Column(children: [\n"
        "  Text('Terms and Privacy'),\n  IconButton(onPressed: () => launchUrl(home), icon: icon),\n]);\n"
    },
    "plist_universal": {
        "ios/Runner/Info.plist": PLIST_PORTRAIT,
        PBXPROJ: 'TARGETED_DEVICE_FAMILY = 1;\nTARGETED_DEVICE_FAMILY = "1,2";\n',
    },
    "plist_runner_universal_override": {
        "ios/Runner/Info.plist": PLIST_PORTRAIT, PBXPROJ: RUNNER_PROJECT % ('"1,2"', "1"),
    },
    "plist_runner_inherits_universal": {
        "ios/Runner/Info.plist": PLIST_PORTRAIT,
        PBXPROJ: RUNNER_PROJECT % ("1", '"1,2"') + "buildSettings = {\n  INFOPLIST_FILE = Runner/Info.plist;\n};\n",
    },
    "plist_runner_family_in_one_block": {
        "ios/Runner/Info.plist": PLIST_PORTRAIT,
        PBXPROJ: IPHONE_ONLY.replace("  TARGETED_DEVICE_FAMILY = 1;\n", "", 1),
    },
    "plist_project_level_family": {
        "ios/Runner/Info.plist": PLIST_PORTRAIT,
        PBXPROJ: "buildSettings = {\n  INFOPLIST_FILE = Runner/Info.plist;\n};\n"
        "buildSettings = {\n  TARGETED_DEVICE_FAMILY = 1;\n};\n",
    },
    "plist_release_inherits_settings": {
        "ios/Runner/Info.plist": PLIST_PORTRAIT,
        PBXPROJ: NAMED_IPHONE_ONLY % "Debug" + "buildSettings = {\n  PRODUCT_NAME = Demo;\n};\nname = Release;\n",
    },
    "plist_release_empty_settings": {
        "ios/Runner/Info.plist": PLIST_PORTRAIT,
        PBXPROJ: NAMED_IPHONE_ONLY % "Debug" + "buildSettings = {};\nname = Release;\n",
    },
    "plist_release_without_runner_block": {
        "ios/Runner/Info.plist": PLIST_PORTRAIT,
        PBXPROJ: NAMED_IPHONE_ONLY % "Debug" * 2 + "buildSettings = {\n  PRODUCT_NAME = Demo;\n};\nname = Release;\n",
    },
    "plist_ipad_portrait": {"ios/Runner/Info.plist": PLIST_PER_DEVICE % (LANDSCAPE, IPAD_ORIENTATIONS % PORTRAIT)},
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
    **{
        f"controller_gate_checkbox_{name}": {"lib/form.dart": GATED_BUTTON + f"final f = [{widgets}];\n"}
        for name, widgets in (
            ("arrow", "TextField(controller: ctrl), Checkbox(onChanged: (_) => setState(() {}))"),
            ("after_comma", "TextField(controller: ctrl, maxLines: 1), Checkbox(onChanged: (_) => setState(() {}))"),
            ("block", "TextField(controller: ctrl, maxLines: 1), Checkbox(onChanged: (_) { setState(() {}); })"),
            ("nested_arrow", "TextField(controller: ctrl, decoration: InputDecoration(\n"
             "  suffix: Checkbox(onChanged: (_) => setState(() {}))))"),
            ("nested_block", "TextField(controller: ctrl, decoration: InputDecoration(\n"
             "  suffix: Checkbox(onChanged: (_) { setState(() {}); })))"),
            ("nested_before", "TextField(decoration: InputDecoration(\n"
             "  suffix: Checkbox(onChanged: (_) => setState(() {}))), controller: ctrl)"),
        )
    },
    "controller_gate_listener_no_rebuild": {
        "lib/form.dart": GATED_BUTTON + "void initState() => ctrl.addListener(() => save());\n"
    },
    "controller_gate_nested_comment": {
        "lib/form.dart": GATED_BUTTON + "/* a /* b /* c */ */ ctrl.addListener(() => setState(() {})); */\n"
    },
    "controller_gate_open_comment": {"lib/form.dart": GATED_BUTTON + "/* ctrl.addListener(() => setState(() {}));\n"},
    "controller_gate_unrelated_builder": {
        "lib/form.dart": GATED_BUTTON + "final f = ValueListenableBuilder(valueListenable: ctrl, builder: buildText);\n"
    },
    "controller_gate_nested_builder": {
        "lib/form.dart": "final f = ValueListenableBuilder(\n  valueListenable: other,\n"
        "  builder: (_, v, w) => Column(children: [\n"
        "    ValueListenableBuilder(valueListenable: ctrl, builder: buildText),\n"
        "    ElevatedButton(onPressed: ctrl.text.isEmpty ? null : go),\n  ]),\n);\n"
    },
    "share_later_call_has_origin": {
        "lib/share.dart": "void f() {\n  Share.share('a');\n  Share.share('b', sharePositionOrigin: rect);\n}\n"
    },
    "share_params_stale_assignment": {
        "lib/share.dart": "void f() {\n  var params = ShareParams(text: 'hi', sharePositionOrigin: rect);\n"
        "  params = fromText();\n  SharePlus.instance.share(params);\n}\n"
    },
    "share_params_out_of_scope": {
        "lib/share.dart": "void g() {\n  final params = ShareParams(text: 'hi', sharePositionOrigin: rect);\n}\n"
        + SHARE_PARAMS_CALL + "ShareParams get params => ShareParams(text: 'hi');\n"
    },
    "share_params_inner_block": {
        "lib/share.dart": "class S {\n  void f() {\n    if (a) {\n"
        "      final params = ShareParams(text: 'hi', sharePositionOrigin: rect);\n"
        "    }\n    SharePlus.instance.share(params);\n  }\n}\n"
    },
    "share_params_for_loop": {
        "lib/share.dart": "void f() {\n  for (var params = ShareParams(text: 'hi', sharePositionOrigin: rect); a;) {\n"
        "    log(params);\n  }\n  SharePlus.instance.share(params);\n}\n"
    },
    "share_params_getter_other_class": {
        "lib/share.dart": "class A {\n  ShareParams get params => ShareParams(text: 'hi');\n"
        "  void f() => SharePlus.instance.share(params);\n}\n" + "\n" * 1500
        + "class B {\n  ShareParams get params => ShareParams(text: 'hi', sharePositionOrigin: rect);\n}\n"
    },
    "share_params_getter_next_class": {
        "lib/share.dart": "class A {\n  ShareParams get params => ShareParams(text: 'hi');\n"
        "  void f() => SharePlus.instance.share(params);\n}\n"
        "class B {\n  ShareParams get params => ShareParams(text: 'hi', sharePositionOrigin: rect);\n}\n"
    },
    "share_params_block_getter_next_class": {
        "lib/share.dart": "class A {\n  ShareParams get params { return ShareParams(text: 'hi'); }\n"
        "  void f() => SharePlus.instance.share(params);\n}\n"
        "class B {\n  ShareParams get params { return ShareParams(text: 'hi', sharePositionOrigin: rect); }\n}\n"
    },
    "clearall_after_nested_block": {
        "lib/storage.dart": "class S {\n  Future<void> clearAll() async {\n    if (full) {\n"
        "      await prefs.remove('score');\n    }\n    await prefs.remove(_kProcessedTxIds);\n  }\n}\n"
    },
    "clearall_ledger_key_call": {
        "lib/storage.dart": "Future<void> clearAll() async {\n  await prefs.remove(StorageKeys.processedPurchaseIds());\n}\n"
    },
    "dedupe_order_other_purchase": {
        "lib/purchase_controller.dart": "Future<void> grant() async {\n  await markProcessed(otherId);\n"
        "  await writeEntitlement(e);\n  await markProcessed(id);\n}\n"
    },
    "dedupe_order_conditional_record": {
        "lib/purchase_controller.dart": "Future<void> grant() async {\n  if (pro) await markProcessed(id);\n"
        "  await writeEntitlement(e);\n  await markProcessed(id);\n}\n"
    },
    "email": {"lib/links.dart": "const s = 'support" "@example.com';\n"},
}

GREEN = {
    "sdk_browser_wrapper": {"pubspec.yaml": "name: demo\ndependencies:\n  mixpanel: ^1.0.0\n"},
    "iap_log_line": {
        "lib/iap/store.dart": "void g() {\n  debugPrint('productId: ${p.productID}');\n"
        "  markProcessed(p.purchaseID!);\n}\n"
    },
    "iap_log_line_ternary": {
        "lib/iap/store.dart": "void g() {\n  debugPrint('productID: ${p.productID} ok: ${ok ? 1 : 0}');\n"
        "  markProcessed(p.purchaseID!);\n}\n"
    },
    "iap_log_wrapped": {
        "lib/iap/store.dart": "void g() {\n  debugPrint(\n    'productID: ${p.productID}',\n  );\n"
        "  markProcessed(p.purchaseID!);\n}\n"
    },
    "iap_error_text": {
        "lib/iap/store.dart": "void g() {\n  showError('Purchase of ${purchase.productID} failed: ${purchase.error}');\n"
        "  markProcessed(purchase.purchaseID!);\n}\n"
    },
    "iap_display_title": {
        "lib/iap/store.dart": "void g() {\n  final label = title ?? p.productId;\n"
        "  markProcessed(p.purchaseID!);\n}\n"
    },
    "iap_display_product_id": {
        "lib/iap/store.dart": "void g() {\n  final label = p.purchaseID ?? p.productID;\n"
        "  markProcessed(p.purchaseID!);\n}\n"
    },
    **{
        f"iap_display_id_{name}": {
            "lib/iap/store.dart": f"void g() {{\n  final displayId = {expr};\n  markProcessed(p.purchaseID!);\n}}\n"
        }
        for name, expr in (
            ("plain", "p.purchaseID ?? p.productID"), ("ternary", "(p.isOk?p.purchaseID ?? p.productID:'')"),
        )
    },
    "iap_display_id_other_scope": {
        "lib/iap/store.dart": "void show() {\n  final id = ok ? p.purchaseID ?? p.productID : '';\n  print(id);\n}\n"
        "void save(String id) {\n  markProcessed(id);\n}\n"
    },
    "share_params_helper": {
        "lib/share.dart": "void f() { SharePlus.instance.share(_params(context)); }\n"
        "ShareParams _params(context) => ShareParams(text: 'hi', sharePositionOrigin: rect);\n"
    },
    "paywall_gesture_tap_up": {
        "lib/paywall_screen.dart": PAYWALL_OK.replace("TextButton(onPressed: ()", "GestureDetector(onTapUp: (_)")
    },
    "paywall_cupertino_button": {
        "lib/paywall_screen.dart": "Widget build(BuildContext context) => Column(children: [\n"
        "  CupertinoButton(onPressed: () => launchUrl(eula), child: Text(l10n.termsOfUse)),\n"
        "  CupertinoButton(onPressed: () => launchUrl(policy), child: Text(l10n.privacyPolicy)),\n]);\n"
    },
    "paywall_list_tile": {
        "lib/paywall_screen.dart": PAYWALL_OK.replace("TextButton(onPressed:", "ListTile(onTap:").replace("child:", "title:")
    },
    "paywall_without_widget": {"lib/paywall_controller.dart": "class PaywallController {}\n"},
    "plist_iphone_only": {"ios/Runner/Info.plist": PLIST_PORTRAIT, PBXPROJ: IPHONE_ONLY},
    "plist_iphone_only_named": {
        "ios/Runner/Info.plist": PLIST_PORTRAIT,
        PBXPROJ: "".join(NAMED_IPHONE_ONLY % n + f"buildSettings = {{\n  PRODUCT_NAME = Demo;\n}};\nname = {n};\n"
                         for n in ("Debug", "Release", "Profile")),
    },
    "plist_runner_iphone_override": {
        "ios/Runner/Info.plist": PLIST_PORTRAIT, PBXPROJ: RUNNER_PROJECT % ("1", '"1,2"'),
    },
    "plist_ipad_landscape": {"ios/Runner/Info.plist": PLIST_PER_DEVICE % (PORTRAIT, IPAD_ORIENTATIONS % LANDSCAPE)},
    "plist_commented_ipad_override": {
        "ios/Runner/Info.plist": PLIST_PER_DEVICE % (LANDSCAPE, f"<!-- {IPAD_ORIENTATIONS % PORTRAIT} -->\n"),
    },
    **{
        f"controller_gate_{name}": {"lib/form.dart": GATED_BUTTON + f"final f = {field};\n"}
        for name, field in (
            ("arrow_after", "TextField(controller: ctrl, onChanged: (_) => setState(() {}))"),
            ("search_bar", "SearchBar(controller: ctrl, onChanged: (_) => setState(() {}))"),
            ("arrow_before", "TextField(onChanged: (_) => setState(() {}), controller: ctrl)"),
            ("block_after", "TextField(controller: ctrl, onChanged: (v) { setState(() {}); })"),
            ("block_before", "TextField(onChanged: (v) { setState(() {}); }, controller: ctrl)"),
            ("parenthesis_in_hint", "TextField(decoration: InputDecoration(hintText: ')'),\n"
             "  controller: ctrl, onChanged: (_) => setState(() {}))"),
            ("decoration_between", "TextField(controller: ctrl, decoration: InputDecoration(suffix: Icon(a)),\n"
             "  onChanged: (_) => setState(() {}))"),
            ("decoration_before_controller", "TextField(onChanged: (_) => setState(() {}),\n"
             "  decoration: InputDecoration(), controller: ctrl)"),
        )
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
    "share_block_comment": {"lib/share.dart": "void f() { Share.share('hi', /* ) */ sharePositionOrigin: rect); }\n"},
    "share_nested_comment": {
        "lib/share.dart": "void f() { Share.share('hi', /* a /* b */ ) */ sharePositionOrigin: rect); }\n"
    },
    "share_deeply_nested_comment": {
        "lib/share.dart": "void f() { Share.share('hi', /* a /* b /* c */ */ ) */ sharePositionOrigin: rect); }\n"
    },
    "share_triple_quotes": {"lib/share.dart": 'void f() { Share.share("""hi\n)\nthere""", sharePositionOrigin: rect); }\n'},
    "share_params_variable": {
        "lib/share.dart": "void f() {\n  final params = ShareParams(text: text(), sharePositionOrigin: rect);\n"
        "  SharePlus.instance.share(params);\n}\n"
    },
    "share_params_getter": {
        "lib/share.dart": SHARE_PARAMS_CALL + "ShareParams get params => ShareParams(text: 'hi', sharePositionOrigin: rect);\n"
    },
    "share_params_getters_with_origin": {
        "lib/share.dart": "class A {\n  ShareParams get params => ShareParams(text: 'hi', sharePositionOrigin: rect);\n"
        "  void f() => SharePlus.instance.share(params);\n}\n" + "\n" * 1500
        + "class B {\n  ShareParams get params => ShareParams(text: 'hi', sharePositionOrigin: rect);\n}\n"
    },
    "clearall_unrelated_store": {
        "lib/storage.dart": "const ledger = 'processed_tx_ids';\n"
        "Future<void> clearAll() async {\n  await uiPrefs.clear();\n}\n"
    },
    "clearall_restore_aliased_key": {
        "lib/storage.dart": "const _kLedger = 'processed_purchase_ids';\n"
        "Future<void> clearAll() async {\n  final ids = prefs.getStringList(_kLedger) ?? [];\n"
        "  await prefs.clear();\n  await prefs.setStringList(_kLedger, ids);\n}\n"
    },
    "clearall_cache_key": {
        "lib/storage.dart": "Future<void> clearAll() async {\n  await prefs.remove(StorageKeys.processedPurchaseCache);\n}\n"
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
    "dedupe_order_skip_unprocessed": {
        "lib/purchase_controller.dart": "Future<void> grant() async {\n  if (!await isPurchaseProcessed(id)) return;\n"
        "  await writeEntitlement(e);\n}\nFuture<void> remember(id) async => markProcessed(id);\n"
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

            hook, backup = app / ".git/hooks/pre-commit", app / ".git/hooks/pre-commit.bak"
            script, folder = app / "old_clone/pre_commit_audit.py", app / "other_tool/pre_commit_audit.py"
            for target, file in ((script, script), (folder, folder / "pre_commit_audit.py")):
                file.parent.mkdir(parents=True)
                file.write_text("old\n")
                for code, linked in ((0, REPO / "pre_commit_audit.py"), (1, target)):
                    hook.unlink()
                    hook.symlink_to(target)
                    self.assertEqual(subprocess.run(install, env=env, capture_output=True).returncode, code)
                    self.assertEqual(os.readlink(hook), str(linked))
                    self.assertEqual(os.readlink(backup), str(target))
                    self.assertEqual(file.read_text(), "old\n")
                backup.unlink()


if __name__ == "__main__":
    unittest.main()
