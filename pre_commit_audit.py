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


def fail(reason: str, fix: str = "") -> None:
    print(f"{RED}✗{RESET} {reason}")
    if fix:
        print(f"  {DIM}{fix}{RESET}")


def ok(reason: str) -> None:
    print(f"{GREEN}✓{RESET} {reason}")


def warn(reason: str) -> None:
    print(f"{YELLOW}!{RESET} {reason}")


def _read(p: Path) -> str:
    try:
        return p.read_text(errors="ignore")
    except OSError:
        return ""


def _line(text: str, pos: int) -> int:
    return text[:pos].count("\n") + 1


def check_share_position_origin(root: Path) -> int:
    """Every Share.share / Share.shareXFiles / SharePlus.share call needs a
    sharePositionOrigin, or the share sheet crashes on iPad (Guideline 2.1)."""
    lib = root / "lib"
    if not lib.exists():
        return 0
    bad = []
    for dart in lib.rglob("*.dart"):
        text = _read(dart)
        for m in re.finditer(
            r"(?:SharePlus\.(?:instance\.)?share|Share\.share(?:XFiles)?)\s*\(", text
        ):
            if "sharePositionOrigin" not in text[m.start() : m.start() + 1500]:
                bad.append(f"{dart.relative_to(root)}:{_line(text, m.start())}")
    if bad:
        fail(
            "Share call without sharePositionOrigin (crashes on iPad, Guideline 2.1)",
            "Pass sharePositionOrigin: <the button's Rect> to every share call",
        )
        for b in bad[:5]:
            print(f"    {DIM}{b}{RESET}")
        return 1
    ok("Share calls have sharePositionOrigin")
    return 0


def check_iap_dedupe_guard(root: Path) -> int:
    """The IAP dedupe ledger must be keyed by the real purchase id. Falling back
    to the product id or a synthetic key lets restores grant twice."""
    lib = root / "lib"
    if not lib.exists():
        return 0
    candidates = (
        list(lib.rglob("**/iap/*.dart"))
        + list(lib.rglob("**/controllers/*purchase*.dart"))
        + list(lib.rglob("**/iap/*purchase*.dart"))
    )
    bad = []
    for dart in set(candidates):
        text = _read(dart)
        if not any(k in text for k in ("markProcessed", "addProcessedPurchase", "recordProcessedPurchase")):
            continue
        smells = re.findall(r"(\?\?\s*[\w.]*[Pp]roductId|'noTxId'|productId.*:.*\$\{)", text)
        if smells:
            bad.append((dart.relative_to(root), smells[:2]))
    if bad:
        fail(
            "IAP grant uses a synthetic-key fallback for the dedupe ledger (double grants, Guideline 3.1.1)",
            "Reject the grant when purchaseId is null/empty; never fall back to productId or a synthetic key",
        )
        for path, smells in bad[:3]:
            print(f"    {DIM}{path}: {smells}{RESET}")
        return 1
    if candidates:
        ok("IAP grant code has no synthetic-key fallbacks")
    return 0


def check_clearall_preserves_ledger(root: Path) -> int:
    """A "clear all data" action must keep the processed-purchase ledger, or
    a restore after clearing grants consumables again."""
    lib = root / "lib"
    if not lib.exists():
        return 0
    bad = []
    for dart in lib.rglob("*.dart"):
        text = _read(dart)
        if "clearAll" not in text:
            continue
        m = re.search(r"clearAll\s*\(\s*\)\s*async\s*\{(.*?)\n\s*\}", text, re.DOTALL)
        if m and re.search(
            r"remove\([^)]*(?:processed_?(?:purchase|tx)_?[iI]ds?|_kProcessedPurchases?"
            r"|StorageKeys\.processedPurchaseIds|_kProcessedTxIds)",
            m.group(1),
        ):
            bad.append(dart.relative_to(root))
    if bad:
        fail(
            "clearAll() deletes the IAP dedupe ledger (re-grant after clearing data)",
            "Keep the processed-purchase-ids key in clearAll(); delete only user/gameplay data",
        )
        for b in bad[:3]:
            print(f"    {DIM}{b}{RESET}")
        return 1
    ok("clearAll() preserves IAP dedupe ledger")
    return 0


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
    lib = root / "lib"
    if not lib.exists():
        return 0
    paywalls = _paywall_files(lib)
    if not paywalls:
        return 0
    # Links may be opened through a shared helper (openLegalUrl, LegalLinks)
    # whose launchUrl lives in another file; accept that only if some file in
    # lib/ really launches URLs.
    repo_has_launch = any(
        "url_launcher" in t or "launchUrl" in t for t in (_read(p) for p in lib.rglob("*.dart"))
    )
    wrapper_re = re.compile(r"open(?:Legal|Terms|Privacy)Url|LegalLinks|openLegal\b")
    bad = []
    for f in paywalls:
        text = _read(f)
        found = {
            "url_launcher": "url_launcher" in text
            or "launchUrl" in text
            or (bool(wrapper_re.search(text)) and repo_has_launch),
            "terms": "stdeula" in text or re.search(r"(?i)terms\b", text) is not None,
            "privacy": re.search(r"(?i)privacy", text) is not None,
            "tap": any(w in text for w in ("TapGestureRecognizer", "TextButton", "InkWell", "GestureDetector")),
        }
        if not all(found.values()):
            bad.append((f.relative_to(root), found))
    if bad:
        fail(
            "Paywall is missing a tappable Terms of Use / Privacy Policy link (Guideline 3.1.2)",
            "Add tappable Terms of Use and Privacy Policy links that open via url_launcher",
        )
        for path, found in bad[:3]:
            print(f"    {DIM}{path}: {found}{RESET}")
        return 1
    ok(f"All {len(paywalls)} paywall file(s) have Terms+Privacy tappable links")
    return 0


def check_info_plist_ipad_requires_fullscreen(root: Path) -> int:
    """A portrait-only universal app must set UIRequiresFullScreen, and
    UILaunchStoryboardName must be 'LaunchScreen' without an extension."""
    plist = root / "ios" / "Runner" / "Info.plist"
    if not plist.exists():
        return 0
    text = _read(plist)
    has_landscape = "UIInterfaceOrientationLandscapeLeft" in text and "UIInterfaceOrientationLandscapeRight" in text
    has_fullscreen = re.search(r"<key>UIRequiresFullScreen</key>\s*<true\s*/>", text) is not None
    if not has_landscape and not has_fullscreen:
        fail(
            "Info.plist: portrait-only universal app without UIRequiresFullScreen=true (upload validation fails)",
            "plutil -insert UIRequiresFullScreen -bool YES ios/Runner/Info.plist",
        )
        return 1
    if "UILaunchStoryboardName" in text and not re.search(
        r"<key>UILaunchStoryboardName</key>\s*<string>LaunchScreen</string>", text
    ):
        fail(
            "Info.plist: UILaunchStoryboardName must be 'LaunchScreen' (no .storyboard suffix)",
            "plutil -replace UILaunchStoryboardName -string LaunchScreen ios/Runner/Info.plist",
        )
        return 1
    ok("Info.plist iPad orientation settings OK")
    return 0


TRACKING_SDKS = [
    "firebase_analytics", "mixpanel", "amplitude", "segment_analytics_flutter",
    "posthog", "appsflyer", "adjust_sdk", "google_mobile_ads", "applovin_max",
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
        fail(
            f"Tracking/ads/crash SDKs in pubspec.yaml: {', '.join(hit)}",
            "Remove them, or allow on purpose with PCA_ALLOW_SDKS=" + ",".join(hit)
            + " (then declare the data in App Privacy)",
        )
        return 1
    ok("No tracking/ads/crash SDKs in pubspec")
    return 0


PLACEHOLDER_HOSTS = [
    "example.com", "yourcompany.com", "yourapp.com", "your-app.com",
    "your-domain.com", "your-website.com", "TODO.com",
]


def check_placeholder_urls_and_emails(root: Path) -> int:
    """Placeholder URLs or emails in lib/ mean a broken support/privacy link
    (Guideline 1.5 / 5.1.1)."""
    lib = root / "lib"
    if not lib.exists():
        return 0
    bad = []
    for dart in lib.rglob("*.dart"):
        text = _read(dart)
        for host in PLACEHOLDER_HOSTS:
            pattern = rf"https?://[^\"'\s]*{re.escape(host)}[^\"'\s]*|[a-zA-Z0-9._+-]+@{re.escape(host)}"
            for m in re.finditer(pattern, text):
                bad.append(f"{dart.relative_to(root)}:{_line(text, m.start())}  {m.group(0)}")
    if bad:
        fail(
            "Placeholder URLs / emails in lib/",
            "Replace them with your real support URL, privacy policy URL and contact email",
        )
        for b in bad[:5]:
            print(f"    {DIM}{b}{RESET}")
        return 1
    ok("No placeholder URLs / emails in lib/")
    return 0


def check_controller_gated_button_has_listener(root: Path) -> int:
    """`onPressed: ctrl.text.isEmpty ? ...` is only evaluated at build time. Without
    a TextField `onChanged: (_) => setState(...)` on the same controller, pasting
    text never enables the button (Guideline 2.1 rejection on iPad)."""
    lib = root / "lib"
    if not lib.exists():
        return 0
    bad = []
    for dart in lib.rglob("*.dart"):
        text = _read(dart)
        for m in re.finditer(
            r"onPressed:\s*([_a-zA-Z][a-zA-Z0-9_]*)\.text\.(?:trim|length|isEmpty|isNotEmpty)", text
        ):
            ctrl = re.escape(m.group(1))
            if re.search(
                rf"controller:\s*{ctrl}\s*,[^}}]*onChanged:\s*\([^)]*\)\s*=>\s*setState", text, re.DOTALL
            ):
                continue
            hint = "add TextField onChanged"
            if re.search(rf"{ctrl}\.addListener\(", text):
                hint = "addListener found; verify it calls setState on every change"
            bad.append(f"{dart.relative_to(root)}:{_line(text, m.start())}  ({hint})")
    if bad:
        fail(
            "Button onPressed gated on controller.text without a rebuild trigger (Guideline 2.1)",
            "Add onChanged: (_) => setState(() {}) to the TextField, or validate inside the handler",
        )
        for b in bad[:3]:
            print(f"    {DIM}{b}{RESET}")
        return 1
    ok("Controller-gated buttons have rebuild triggers")
    return 0


def check_subscription_disclosure_uses_live_price(root: Path) -> int:
    """Warn (never block) on hard-coded subscription prices in paywall copy;
    use the localized store price instead."""
    lib = root / "lib"
    if not lib.exists():
        return 0
    bad = []
    for f in _paywall_files(lib):
        text = _read(f)
        for m in re.finditer(r"\\?\$\d+\.\d{2}.*?(?:per month|monthly|/month|/mo)", text, re.IGNORECASE):
            bad.append(f"{f.relative_to(root)}:{_line(text, m.start())}")
    if bad:
        warn("Hard-coded subscription price in paywall copy; use the store's localized price")
        for b in bad[:3]:
            print(f"    {DIM}{b}{RESET}")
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
                fail(
                    f"TapGestureRecognizer created in StatelessWidget.build() (leak): {dart.relative_to(root)}",
                    "Use a StatefulWidget: create the recognizer in initState, dispose it in dispose()",
                )
                failures += 1
                break
    if failures == 0:
        ok("No TapGestureRecognizer leaks in StatelessWidgets")
    return failures


def check_iap_dedupe_before_entitlement(root: Path) -> int:
    """Record the purchase id BEFORE writing the entitlement; a crash between
    the two awaits otherwise grants twice on the next restore."""
    lib = root / "lib"
    if not lib.exists():
        return 0
    failures = 0
    seen = False
    for f in lib.rglob("purchase_controller.dart"):
        lines = _read(f).split("\n")
        we_lines = [i for i, line in enumerate(lines) if "writeEntitlement(" in line]
        seen = seen or bool(we_lines)
        pp_lines = [
            i for i, line in enumerate(lines)
            if re.search(r"\b(addProcessedPurchaseId|markPurchaseProcessed|markProcessed)\(", line)
        ]
        for w in we_lines:
            if not any(w < p <= w + 15 for p in pp_lines):
                continue
            # writeEntitlement inside the "already processed / restored" branch is legitimate.
            look_back = "\n".join(lines[max(0, w - 40) : w])
            if any(k in look_back for k in ("isPurchaseProcessed", "isProcessed(", "PurchaseStatus.restored")):
                continue
            fail(
                f"IAP grant writes the entitlement before the dedupe record: {f.relative_to(root)} line {w + 1}",
                "Await addProcessedPurchaseId(txId) BEFORE await writeEntitlement()",
            )
            failures += 1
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
    print(f"{DIM}pre-commit-audit @ {root}{RESET}\n")
    failures = sum(check(root) for check in CHECKS)
    print()
    if failures:
        print(f"{RED}{failures} blocker(s); fix before commit (or `git commit --no-verify` to skip){RESET}")
        return 1
    print(f"{GREEN}all App Store rejection-pattern checks pass{RESET}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
