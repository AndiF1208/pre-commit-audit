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
from bisect import bisect_left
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


# Skip single-line and triple-quoted strings, line comments, and block comments.
_DART_IGNORED = r"""r?(?:('''|\"\"\")(?:\\[\s\S]|(?!\1)[^\\])*\1|(['"])(?:\\.|(?!\2)[^\\\n])*\2)|//[^\n]*|/\*[\s\S]*?\*/"""


def _balanced(text: str, start: int) -> str:
    """The bracketed text opening at start; brackets in strings and comments don't count."""
    depth = 0
    for m in re.compile(_DART_IGNORED + r"|[(\[{)\]}]").finditer(text, start):
        depth += (m.group() in "([{") - (m.group() in ")]}")
        if depth == 0:
            return text[start : m.end()]
    return text[start:]


def check_share_position_origin(root: Path) -> int:
    """Every Share.share / Share.shareXFiles / SharePlus.share call needs a
    sharePositionOrigin, or the share sheet crashes on iPad (Guideline 2.1)."""
    share = r"(?:SharePlus\.(?:instance\.)?share|Share\.share(?:XFiles)?)\s*\("
    bad = []
    for dart in root.glob("lib/**/*.dart"):
        if not re.search(share, text := _read(dart)):
            continue
        code = re.sub(_DART_IGNORED, lambda m: re.sub(r"[^\n]", " ", m[0]), text)
        getters = {g[1]: g.end() for g in re.finditer(r"\bget\s+(\w+)\s*=>\s*ShareParams\s*\(", code)}
        method_ends = [-1] + [m.start() for m in re.finditer(r"(?m)^ {0,2}\}[ \t]*$", code)]
        assignments = {}
        for a in re.finditer(r"\b([a-zA-Z_]\w*)\s*=(?!=|>)\s*(ShareParams\s*\()?", code):
            assignments.setdefault(a[1], []).append((a.start(), a.end() if a[2] else 0))
        for m in re.finditer(share, text):
            start = m.end() - 1
            args = _balanced(text, start)
            if name := re.fullmatch(r"\(\s*([a-zA-Z_]\w*)\s*,?\s*\)", code[start:start + len(args)]):
                prior = assignments.get(name[1], ())
                last = bisect_left(prior, (m.start(),)) - 1
                boundary = method_ends[bisect_left(method_ends, m.start()) - 1]
                end = prior[last][1] if last >= 0 and prior[last][0] > boundary else 0
                end = end or getters.get(name[1], 0)
                args = _balanced(text, end - 1) if end else text[m.start():m.start() + 1500]
            elif m[0].startswith("SharePlus.") and not re.search(r"\bShareParams\s*\(", args):
                args = text[m.start():m.start() + 1500]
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
    bad = []
    for dart in candidates:
        if not re.search("markProcessed|addProcessedPurchase|recordProcessedPurchase", text := _read(dart)):
            continue
        # Match ID fallbacks, noTxId, or a line outside logging that builds a key from a product ID and ${...}.
        if (re.search(r"\b\w*(?:id|Id|ID)\b(?:\s*!|\s*\??\.\w+\s*\([^()]*\))*"
                      r"\s*\?\?\s*[\w.]*[Pp]roductI[dD]\b|'noTxId'", text)
            or any(re.search(r"productI[dD]", line.rpartition("${")[0].rpartition(":")[0])
                   and not re.search(r"\b(?:print|debugPrint|_?[lL]og(?:ger)?(?:\.\w+)?)\(", line) for line in text.splitlines())):
            bad.append(dart.relative_to(root))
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
    # Match the processed purchase or transaction keys passed to remove.
    remove = re.compile(r"remove\([^)]*(?:processed_?(?:purchase|tx)_?[iI]ds?|_kProcessedPurchases?"
                        r"|StorageKeys\.processedPurchaseIds|_kProcessedTxIds)")
    # Match an inline body or stop at the brace aligned with clearAll's declaration.
    body = re.compile(r"(?m)^([ \t]*)(?![ \t]).*\bclearAll\s*\(\s*\)\s*async\s*\{(.*\}$|[\s\S]*?^\1\})")
    bad = [dart.relative_to(root) for dart in root.glob("lib/**/*.dart")
           if (m := body.search(_read(dart))) and remove.search(m[2])]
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
    paywalls = [(f, text) for f in _paywall_files(root / "lib") if re.search(r"\b(?:Widget|BuildContext)\b", text := _read(f))]
    # Links may be opened through a shared helper (openLegalUrl, LegalLinks)
    # whose launchUrl lives in another file; accept that only if some file in
    # lib/ really launches URLs.
    launch_re = re.compile("url_launcher|launchUrl")
    repo_has_launch = bool(paywalls) and any(launch_re.search(_read(p)) for p in root.glob("lib/**/*.dart"))
    wrapper_re = re.compile(r"open(?:Legal|Terms|Privacy)Url|LegalLinks|openLegal\b")
    bad = []
    for f, text in paywalls:
        found = {
            "url_launcher": bool(launch_re.search(text) or wrapper_re.search(text) and repo_has_launch),
            "terms": "stdeula" in text or re.search(r"(?i)terms", text) is not None,
            "privacy": re.search(r"(?i)privacy", text) is not None,
            "tap": any(w in text for w in ("TapGestureRecognizer", "TextButton", "InkWell", "GestureDetector",
                                           "CupertinoButton", "ListTile")),
        }
        if not all(found.values()):
            bad.append(f"{f.relative_to(root)}: {found}")
    if bad:
        return fail(
            "Paywall is missing a tappable Terms of Use / Privacy Policy link (Guideline 3.1.2)",
            "Add tappable Terms of Use and Privacy Policy links that open via url_launcher",
            bad[:3],
        )
    return ok(f"All {len(paywalls)} paywall file(s) have Terms+Privacy tappable links") if paywalls else 0


def check_info_plist_ipad_requires_fullscreen(root: Path) -> int:
    """A portrait-only universal app must set UIRequiresFullScreen, and
    UILaunchStoryboardName must be 'LaunchScreen' without an extension."""
    plist = root / "ios" / "Runner" / "Info.plist"
    if not plist.exists():
        return 0
    text = re.sub(r"(?s)<!--.*?-->", "", _read(plist))
    ipad = re.search(r"(?s)Orientations~ipad</key>\s*(<array\s*/>|<array>.*?</array>)", text)
    orientations = ipad.group(1) if ipad else text
    landscape = all(f"UIInterfaceOrientationLandscape{side}" in orientations for side in ("Left", "Right"))
    project = _read(root / "ios" / "Runner.xcodeproj" / "project.pbxproj")
    family = r'TARGETED_DEVICE_FAMILY(?:\[.*?\]")?\s*=\s*"?([\d, ]*\d)'
    # Match complete build settings blocks and collect the families from Runner.
    blocks = re.findall(r"(?ms)buildSettings = \{((?:(?!buildSettings = \{).)*?)^[ \t]*\};[ \t]*$", project)
    runner = [re.findall(family, b) for b in blocks if re.search(r'INFOPLIST_FILE\s*=\s*"?Runner/Info\.plist"?\s*;', b)]
    families = {value for values in runner for value in values} if runner and all(runner) else set(re.findall(family, project))
    if families != {"1"} and not landscape and not re.search(r"<key>UIRequiresFullScreen</key>\s*<true\s*/>", text):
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


def check_controller_gated_button_has_listener(root: Path) -> int:
    """Pasting into a controller must rebuild its gated button, or the button
    may stay disabled (Guideline 2.1 rejection on iPad)."""
    gate = r"onPressed:\s*([_a-zA-Z]\w*)\.text\.(?:trim|length|isEmpty|isNotEmpty)"
    # Match an arrow or block callback that calls setState.
    closure = r"\([^)]*\)\s*(?:async\s*)?(?:=>\s*|\{(?:[^{}]*\{[^{}]*\})*[^}]*?)\bsetState\s*\("
    changed, field = rf"\bonChanged:\s*{closure}", r"\bcontroller:\s*(\w+)\s*[,)]"
    gap = r"(?:(?!\b(?:controller|onChanged)\s*:)[\s\S])*?"
    before = r"(?:(?!\b(?:controller|onChanged)\s*:|[\w>]\()[\s\S])*?"
    # Match callbacks beside a controller, stopping preceding callbacks at the next call.
    trigger = rf"(?={field}{gap}{changed}|{changed}{before}{field})|\b(\w+)\.addListener\(\s*{closure}"
    bad = []
    for dart in root.glob("lib/**/*.dart"):
        if not re.search(gate, text := _read(dart)):
            continue
        code = re.sub(_DART_IGNORED, lambda m: " " * len(m[0]), text)
        inside_builder, builder_end = set(), 0
        for b in re.finditer(r"\bValueListenableBuilder(?:<[^>\n]*>)?\s*\(", code):
            if b.start() < builder_end:
                continue
            args = _balanced(code, b.end() - 1)
            builder_end = b.end() - 1 + len(args)
            controllers = re.findall(r"\bvalueListenable:\s*(\w+)\s*[,)]", args)
            inside_builder.update(b.end() - 1 + m.start() for m in re.finditer(gate, args) if m[1] in controllers)
        rebuilds = {name for hit in re.finditer(trigger, code) for name in hit.groups() if name}
        for m in re.finditer(gate, code):
            if m[1] not in rebuilds and m.start() not in inside_builder:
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
        # The lookbehinds skip void and generic return-type declarations.
        record = r"(?<!void )(?<![\w>]> )\b(?:addProcessedPurchaseId|markPurchaseProcessed|markProcessed)\("
        for w in (i for i, line in enumerate(lines) if "writeEntitlement(" in line):
            seen = True
            if not any(re.search(record, p) for p in lines[w + 1:w + 16]):
                continue
            # An already-processed or restored purchase may update the entitlement.
            look_back = "\n".join(lines[max(0, w - 40):w])
            if not any(k in look_back for k in ("isPurchaseProcessed", "isProcessed(", "PurchaseStatus.restored")):
                failures += fail(
                    "IAP grant writes the entitlement before the dedupe record: "
                    f"{f.relative_to(root)} line {w + 1}",
                    "Await addProcessedPurchaseId(txId) BEFORE await writeEntitlement()",
                )
    return failures or (ok("IAP grant records dedupe before entitlement") if seen else 0)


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
