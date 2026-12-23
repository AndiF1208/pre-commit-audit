#!/usr/bin/env python3
"""pre-commit-audit: block known App Store review-rejection patterns in a
Flutter iOS app before they are committed.

Usage:
    pre_commit_audit.py [path]      # path defaults to the current directory

Exit code 0 = clean (or not a Flutter project). Exit code 1 = at least one
blocker; fix it, or skip once with `git commit --no-verify`.
"""

import os
import re
import sys
from pathlib import Path

GREEN = "\033[32m"
RED = "\033[31m"
YELLOW = "\033[33m"
DIM = "\033[2m"
RESET = "\033[0m"


def _printable(text) -> str:
    return "".join(c if c.isprintable() else "?" for c in str(text))


def _details(items) -> None:
    for item in items:
        print(f"    {DIM}{_printable(item)}{RESET}")


def fail(reason: str, fix: str = "", details=()) -> int:
    print(f"{RED}✗{RESET} {_printable(reason)}")
    if fix:
        print(f"  {DIM}{fix}{RESET}")
    _details(details)
    return 1


def ok(reason: str) -> int:
    print(f"{GREEN}✓{RESET} {reason}")
    return 0


def warn(reason: str, details=()) -> None:
    print(f"{YELLOW}!{RESET} {reason}")
    _details(details)


def _read(p: Path) -> str:
    try:
        return p.read_text(errors="ignore")
    except OSError:
        return ""


def _line(text: str, pos: int) -> int:
    return text[:pos].count("\n") + 1


def _balanced(text: str, start: int) -> str:
    """The bracketed text opening at start; brackets in strings and comments don't count."""
    depth = 0
    token = re.compile(r"""'''[\s\S]*?'''|(['"])(?:\\.|(?!\1)[^\\\n])*\1|//.*|[(\[{)\]}]""")
    for m in token.finditer(text, start):
        depth += (m.group() in "([{") - (m.group() in ")]}")
        if depth == 0:
            return text[start : m.end()]
    return text[start:]


def check_share_position_origin(root: Path) -> int:
    """Every Share.share / Share.shareXFiles / SharePlus.share call needs a
    sharePositionOrigin, or the share sheet crashes on iPad (Guideline 2.1)."""
    bad = []
    for dart in root.glob("lib/**/*.dart"):
        text = _read(dart)
        for m in re.finditer(r"(?:SharePlus\.(?:instance\.)?share|Share\.share(?:XFiles)?)\s*\(", text):
            args = _balanced(text, m.end() - 1)
            var = re.fullmatch(r"\(\s*(\w+)\s*,?\s*\)", args)
            if var:
                init = rf"(?s).*\b{var.group(1)}\s*=\s*(?:const\s+)?ShareParams\("
                found = re.match(init, text[: m.start()]) or re.match(init, text)
                args = _balanced(text, found.end() - 1) if found else ""
            if "sharePositionOrigin" not in args:
                bad.append(f"{dart.relative_to(root)}:{_line(text, m.start())}")
    if bad:
        return fail(
            "Share call without sharePositionOrigin (crashes on iPad, Guideline 2.1)",
            "Pass sharePositionOrigin: <the button's Rect> to every share call",
            bad[:5],
        )
    return ok("Share calls have sharePositionOrigin")


def check_iap_dedupe_guard(root: Path) -> int:
    """The IAP dedupe ledger must be keyed by the real purchase id. Falling back
    to the product id or a synthetic key lets restores grant twice."""
    candidates = {*root.glob("lib/**/iap/*.dart"), *root.glob("lib/**/controllers/*purchase*.dart")}
    purchase = r"(?:[Pp]urchase|[Tt]x|[Tt]ransaction)I[dD]\b"
    product = r"[\w.]*[Pp]roductI[dD]\b"
    fallback_re = re.compile(
        rf"{purchase}!?\s*\?\?\s*{product}"
        rf"|{purchase}[^;,{{}}]*\s\?\s(?:[^;?,]*:\s*)?(?:{product}|'[^'\s]*\$\{{)"
        r"|'noTxId'"
    )
    bad = []
    for dart in candidates:
        text = _read(dart)
        smells = fallback_re.findall(text)
        if smells and re.search("markProcessed|addProcessedPurchase|recordProcessedPurchase", text):
            bad.append(f"{dart.relative_to(root)}: {smells[:2]}")
    if bad:
        return fail(
            "IAP grant uses a synthetic-key fallback for the dedupe ledger (double grants, Guideline 3.1.1)",
            "Reject the grant when purchaseId is null/empty; never fall back to productId or a synthetic key",
            bad[:3],
        )
    return ok("IAP grant code has no synthetic-key fallbacks") if candidates else 0


def check_clearall_preserves_ledger(root: Path) -> int:
    """A "clear all data" action must keep the processed-purchase ledger, or
    a restore after clearing grants consumables again."""
    ledger_key = r"[pP]rocessed_?(?:[pP]urchase|[tT]x)\w*\b(?!\()"
    store_clear = r"(?:[pP]ref(?:erence)?s|[sS]torage)(?:\.getInstance\(\)\))?[!?]?\.{1,2}(?:clear|deleteAll)\(\s*\)"
    bad = []
    for dart in root.glob("lib/**/*.dart"):
        text = _read(dart)
        m = re.search(r"(?m)^([ \t]*).*\bclearAll\s*\(\s*\)\s*async\s*\{(.*\}$|[\s\S]*?^\1\})", text)
        body = m.group(2) if m else ""
        clears = list(re.finditer(store_clear, body))
        if re.search(rf"remove\([^)]*{ledger_key}", body) or (
            clears and re.search(ledger_key, text)
            and not re.search(r"[pP]rocessed_?(?:[pP]urchase|[tT]x)", body[clears[-1].end():])
        ):
            bad.append(dart.relative_to(root))
    if bad:
        return fail(
            "clearAll() deletes the IAP dedupe ledger (re-grant after clearing data)",
            "Keep the processed-purchase-ids key in clearAll(); delete only user/gameplay data",
            bad[:3],
        )
    return ok("clearAll() preserves IAP dedupe ledger")


def _paywall_files(lib: Path) -> list:
    """Purchase surfaces: *paywall*, *shop_screen* (not workshop), *purchase_sheet*.
    Presentational widgets under a brand/ folder are not purchase surfaces."""
    files = [p for p in lib.rglob("*paywall*.dart") if "brand" not in p.relative_to(lib).as_posix()]
    files += [p for p in lib.rglob("*shop_screen*.dart") if "workshop" not in p.name.lower()]
    files += list(lib.rglob("*purchase_sheet*.dart"))
    return files


def check_paywall_terms_privacy(root: Path) -> int:
    """Every paywall needs tappable Terms of Use (EULA) and Privacy Policy
    links (Guideline 3.1.2)."""
    paywalls = [f for f in _paywall_files(root / "lib") if "Widget build(" in _read(f)]
    if not paywalls:
        return 0
    # Links may be opened through a shared helper (openLegalUrl, LegalLinks)
    # whose launchUrl lives in another file; accept that only if some file in
    # lib/ really launches URLs.
    launch_re = re.compile("url_launcher|launchUrl")
    repo_has_launch = any(launch_re.search(_read(p)) for p in root.glob("lib/**/*.dart"))
    wrapper_re = re.compile(r"open(?:Legal|Terms|Privacy)Url|LegalLinks|openLegal\b")
    bad = []
    for f in paywalls:
        text = _read(f)
        found = {
            "url_launcher": bool(launch_re.search(text) or wrapper_re.search(text) and repo_has_launch),
            "terms": "stdeula" in text or re.search(r"(?i)terms", text) is not None,
            "privacy": re.search(r"(?i)privacy", text) is not None,
            "tap": re.search(r"\bon(?:Tap|Pressed)\b", text) is not None,
        }
        if not all(found.values()):
            bad.append(f"{f.relative_to(root)}: {found}")
    if bad:
        return fail(
            "Paywall is missing a tappable Terms of Use / Privacy Policy link (Guideline 3.1.2)",
            "Add tappable Terms of Use and Privacy Policy links that open via url_launcher",
            bad[:3],
        )
    return ok(f"All {len(paywalls)} paywall file(s) have Terms+Privacy tappable links")


def check_info_plist_ipad_requires_fullscreen(root: Path) -> int:
    """A portrait-only universal app must set UIRequiresFullScreen, and
    UILaunchStoryboardName must be 'LaunchScreen' without an extension."""
    plist = root / "ios" / "Runner" / "Info.plist"
    if not plist.exists():
        return 0
    text = _read(plist)
    ipad = re.search(r"(?s)Orientations~ipad</key>\s*(<array\s*/>|<array>.*?</array>)", text)
    orientations = ipad.group(1) if ipad else text
    has_landscape = all(f"UIInterfaceOrientationLandscape{side}" in orientations for side in ("Left", "Right"))
    has_fullscreen = re.search(r"<key>UIRequiresFullScreen</key>\s*<true\s*/>", text) is not None
    project = _read(root / "ios" / "Runner.xcodeproj" / "project.pbxproj")
    runner = "\n".join(b for b in re.findall(r"(?ms)buildSettings = \{(.*?)^[ \t]*\};[ \t]*$", project)
                       if re.search(r'INFOPLIST_FILE\s*=\s*"?Runner/Info\.plist"?\s*;', b))
    family = r'TARGETED_DEVICE_FAMILY(?:\[.*?\]")?\s*=\s*"?([\d, ]*\d)'
    families = re.findall(family, runner) or re.findall(family, project)
    if set(families) != {"1"} and not has_landscape and not has_fullscreen:
        return fail(
            "Info.plist: portrait-only universal app without UIRequiresFullScreen=true (upload validation fails)",
            "plutil -insert UIRequiresFullScreen -bool YES ios/Runner/Info.plist",
        )
    if "UILaunchStoryboardName" in text and not re.search(
        r"<key>UILaunchStoryboardName</key>\s*<string>LaunchScreen</string>", text
    ):
        return fail(
            "Info.plist: UILaunchStoryboardName must be 'LaunchScreen' (no .storyboard suffix)",
            "plutil -replace UILaunchStoryboardName -string LaunchScreen ios/Runner/Info.plist",
        )
    return ok("Info.plist iPad orientation settings OK")


TRACKING_SDKS = [
    "firebase_analytics", "mixpanel_flutter", "amplitude_flutter", "segment_analytics",
    "posthog_flutter", "appsflyer_sdk", "adjust_sdk", "google_mobile_ads", "applovin_max",
    "firebase_crashlytics", "sentry_flutter",
]


def check_tracking_sdks(root: Path) -> int:
    """Block analytics, ad and crash-reporting SDKs for privacy-first apps
    whose App Privacy label says "Data Not Collected". Allow specific packages
    with PCA_ALLOW_SDKS=pkg1,pkg2."""
    pubspec = root / "pubspec.yaml"
    if not pubspec.exists():
        return 0
    text = _read(pubspec)
    allowed = {s.strip() for s in os.environ.get("PCA_ALLOW_SDKS", "").split(",") if s.strip()}
    hit = [
        pkg for pkg in TRACKING_SDKS
        if pkg not in allowed and re.search(rf"^\s+{re.escape(pkg)}\s*:", text, re.MULTILINE)
    ]
    if hit:
        return fail(
            f"Tracking/ads/crash SDKs in pubspec.yaml: {', '.join(hit)}",
            "Remove them, or allow on purpose with PCA_ALLOW_SDKS=" + ",".join(hit)
            + " (then declare the data in App Privacy)",
        )
    return ok("No tracking/ads/crash SDKs in pubspec")


PLACEHOLDER_HOSTS = [
    "example.com", "yourcompany.com", "yourapp.com", "your-app.com",
    "your-domain.com", "your-website.com", "TODO.com",
]


def check_placeholder_urls_and_emails(root: Path) -> int:
    """Placeholder URLs or emails in lib/ mean a broken support/privacy link
    (Guideline 1.5 / 5.1.1)."""
    bad = []
    for dart in root.glob("lib/**/*.dart"):
        text = _read(dart)
        for host in PLACEHOLDER_HOSTS:
            host = re.escape(host)
            pattern = rf"https?://[^\"'\s]*{host}[^\"'\s]*|(?<![a-zA-Z0-9._+-])[a-zA-Z0-9._+-]+@{host}"
            for m in re.finditer(pattern, text):
                bad.append(f"{dart.relative_to(root)}:{_line(text, m.start())}  {m.group(0)}")
    if bad:
        return fail(
            "Placeholder URLs / emails in lib/",
            "Replace them with your real support URL, privacy policy URL and contact email",
            bad[:5],
        )
    ok("No placeholder URLs / emails in lib/")
    return 0


def _rebuilds(text: str, start: int) -> bool:
    depth = 1
    while start and depth:
        start -= 1
        depth += (text[start] == ")") - (text[start] == "(")
    field = _balanced(text, start) if depth == 0 else ""
    m = re.search(r"onChanged:\s*\([^)]*\)\s*(?:=>\s*setState\(|(?:async\s*)?(\{))", field)
    return bool(m) and (not m.group(1) or "setState(" in _balanced(field, m.start(1)))


def check_controller_gated_button_has_listener(root: Path) -> int:
    """`onPressed: ctrl.text.isEmpty ? ...` is only evaluated at build time. Without
    a TextField `onChanged: (_) => setState(...)` on the same controller, pasting
    text never enables the button (Guideline 2.1 rejection on iPad)."""
    bad = []
    for dart in root.glob("lib/**/*.dart"):
        text = _read(dart)
        for m in re.finditer(r"onPressed:\s*([_a-zA-Z]\w*)\.text\.(?:trim|length|isEmpty|isNotEmpty)", text):
            ctrl = re.escape(m.group(1))
            if re.search(rf"\b{ctrl}\.addListener\(|valueListenable:\s*{ctrl}\s*[,)]", text):
                continue
            fields = re.finditer(rf"controller:\s*{ctrl}\s*[,)]", text)
            if not any(_rebuilds(text, f.start()) for f in fields):
                bad.append(f"{dart.relative_to(root)}:{_line(text, m.start())}  (add TextField onChanged)")
    if bad:
        return fail(
            "Button onPressed gated on controller.text without a rebuild trigger (Guideline 2.1)",
            "Add onChanged: (_) => setState(() {}) to the TextField, or validate inside the handler",
            bad[:3],
        )
    return ok("Controller-gated buttons have rebuild triggers")


def check_subscription_disclosure_uses_live_price(root: Path) -> int:
    """Warn (never block) on hard-coded subscription prices in paywall copy;
    use the localized store price instead."""
    bad = []
    for f in _paywall_files(root / "lib"):
        text = _read(f)
        for m in re.finditer(r"\\?\$\d+\.\d{2}.*?(?:per month|monthly|/month|/mo)", text, re.IGNORECASE):
            bad.append(f"{f.relative_to(root)}:{_line(text, m.start())}")
    if bad:
        warn("Hard-coded subscription price in paywall copy; use the store's localized price", bad[:3])
    return 0


def check_tap_recognizer_in_stateless(root: Path) -> int:
    """A TapGestureRecognizer created in StatelessWidget.build() is never
    disposed and leaks on every rebuild."""
    lib = root / "lib"
    if not lib.exists():
        return 0
    failures = 0
    for dart in lib.rglob("*.dart"):
        text = _read(dart)
        if "recognizer: TapGestureRecognizer()" not in text:
            continue
        in_stateless = False
        for line in text.split("\n"):
            if re.search(r"\bclass\s+\w+\s+extends\s+StatelessWidget\b", line):
                in_stateless = True
            elif re.search(r"\bclass\s+\w+\s+extends\s+(StatefulWidget|State<)", line):
                in_stateless = False
            elif "recognizer: TapGestureRecognizer()" in line and in_stateless:
                failures += fail(
                    f"TapGestureRecognizer created in StatelessWidget.build() (leak): {dart.relative_to(root)}",
                    "Use a StatefulWidget: create the recognizer in initState, dispose it in dispose()",
                )
                break
    if failures == 0:
        ok("No TapGestureRecognizer leaks in StatelessWidgets")
    return failures


def check_iap_dedupe_before_entitlement(root: Path) -> int:
    """Record the purchase id BEFORE writing the entitlement; a crash between
    the two awaits otherwise grants twice on the next restore."""
    failures = 0
    seen = False
    for f in root.glob("lib/**/purchase_controller.dart"):
        lines = _read(f).split("\n")
        # The lookbehinds skip declarations such as "Future<void> writeEntitlement(".
        call = r"(?<!void )(?<![\w>]> )\b(?:%s)\("
        record = call % "addProcessedPurchaseId|markPurchaseProcessed|markProcessed"
        for w in (i for i, line in enumerate(lines) if re.search(call % r"\w*writeEntitlement", line)):
            seen = True
            if not any(re.search(record, p) for p in lines[w + 1:w + 16]):
                continue
            look_back = "\n".join(lines[max(0, w - 40) : w + 1]).rpartition("writeEntitlement(")[0]
            method = re.split(r"(?m)^(?:  )?(?!(?:\}[ \t]+)?(?:if|else|for|while|do|switch|try|catch|finally)\b)"
                              r"\S[^\n]*\{[ \t]*$", look_back)[-1]
            while re.search(r"\{[^{}]*\}", method):
                method = re.sub(r"\{[^{}]*\}", "", method)
            if re.search(record, method):
                continue
            # writeEntitlement inside the "already processed / restored" branch is legitimate, but an
            # early-return guard or "purchased || restored" does not prove that branch.
            look_back = re.sub(
                r"if \([^;{}]*\bis(?:Purchase)?Processed\([^;{}]*\)\s*\{?\s*(?:return|continue);"
                r"|PurchaseStatus\.purchased\b[^|&;{}]*\|\|[^|&;{}]*PurchaseStatus\.restored"
                r"|PurchaseStatus\.restored\b[^|&;{}]*\|\|[^|&;{}]*PurchaseStatus\.purchased",
                "", look_back,
            )
            if not any(k in look_back for k in ("isPurchaseProcessed", "isProcessed(", "PurchaseStatus.restored")):
                failures += fail(
                    "IAP grant writes the entitlement before the dedupe record: "
                    f"{f.relative_to(root)} line {w + 1}",
                    "Await addProcessedPurchaseId(txId) BEFORE await writeEntitlement()",
                )
    if failures == 0 and seen:
        ok("IAP grant records dedupe before entitlement")
    return failures


CHECKS = [
    check_share_position_origin,
    check_iap_dedupe_guard,
    check_clearall_preserves_ledger,
    check_paywall_terms_privacy,
    check_info_plist_ipad_requires_fullscreen,
    check_tracking_sdks,
    check_placeholder_urls_and_emails,
    check_controller_gated_button_has_listener,
    check_subscription_disclosure_uses_live_price,
    check_tap_recognizer_in_stateless,
    check_iap_dedupe_before_entitlement,
]


def find_flutter_root(start: Path):
    for d in [start, *start.parents]:
        if (d / "pubspec.yaml").exists():
            return d
    return None


def main(argv=None) -> int:
    args = sys.argv[1:] if argv is None else argv
    start = Path(args[0] if args else ".").resolve()
    root = find_flutter_root(start)
    if root is None:
        print("not a Flutter project; pre-commit-audit skipped")
        return 0
    print(f"{DIM}pre-commit-audit @ {_printable(root)}{RESET}\n")
    failures = sum(check(root) for check in CHECKS)
    print()
    if failures:
        print(f"{RED}{failures} blocker(s); fix before commit (or `git commit --no-verify` to skip){RESET}")
        return 1
    print(f"{GREEN}all App Store rejection-pattern checks pass{RESET}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
