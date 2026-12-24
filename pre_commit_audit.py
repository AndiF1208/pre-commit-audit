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


def _balanced_end(code: str, start: int, marks: str = r"[(\[{)\]}]") -> int:
    """The position after the mark that closes the one at start, or the end of the code."""
    depth = 0
    for m in re.compile(marks).finditer(code, start):
        depth += 1 if m[0] in ("(", "[", "{", "/*") else -1
        if depth == 0:
            return m.end()
    return len(code)


def _dart_code(text: str) -> str:
    """The text with strings and comments blanked, same length and line breaks. Block comments nest."""
    # Match an escaped character, a single-line or triple-quoted string, a line comment or the start of a block comment.
    ignored = re.compile(r"""\\.|r?(?:('''|\"\"\")(?:\\[\s\S]|(?!\1)[^\\])*\1|(['"])(?:\\.|(?!\2)[^\\\n])*\2)|//[^\n]*|/\*""")
    parts, pos = [], 0
    while m := ignored.search(text, pos):
        end = _balanced_end(text, m.start(), r"/\*|\*/") if m[0] == "/*" else m.end()
        parts += text[pos:m.start()], re.sub(r"[^\n]", " ", text[m.start():end])
        pos = end
    return "".join(parts) + text[pos:]


def check_share_position_origin(root: Path) -> int:
    """Every Share.share / Share.shareXFiles / SharePlus.share call needs a
    sharePositionOrigin, or the share sheet crashes on iPad (Guideline 2.1)."""
    share = r"(?:SharePlus\.(?:instance\.)?share|Share\.share(?:XFiles)?)\s*\("
    bad = []
    for dart in root.glob("lib/**/*.dart"):
        if not re.search(share, text := _read(dart)):
            continue
        code = _dart_code(text)
        getters, assignments, by_depth, depth, none = {}, {}, {}, 0, (-1, 0, 0, 0)
        for g in re.finditer(r"\bget\s+(\w+)(\s*=>\s*ShareParams\s*(?=\())?", code):
            args = text[g.end():_balanced_end(code, g.end())] if g[2] else ""
            # For getters with the same name, another form wins over a missing origin, and that over a present one.
            getters[g[1]] = min(getters.get(g[1], args), args, key=lambda a: (a != "", "sharePositionOrigin" in a))
        for a in re.finditer(r"[(\[{)\]}]|\b([a-zA-Z_]\w*)\s*=(?!=|>)\s*(ShareParams\s*(?=\())?", code):
            depth += (a[0] in "([{") - (a[0] in ")]}")
            by_depth.setdefault(depth, []).append(a.start())
            if a[1]:
                assignments.setdefault(a[1], [none]).append((a.start(), a.end() if a[2] else 0, depth, len(by_depth.get(depth - 1, []))))
        for m in re.finditer(share, text):
            args = text[m.end():_balanced_end(code, m.end() - 1)]
            if name := re.fullmatch(r"\s*([a-zA-Z_]\w*)\s*,?\s*\)", code[m.end():m.end() + len(args)]):
                prior = assignments.get(name[1], [none])
                _, start, depth, outside = prior[bisect_left(prior, (m.start(),)) - 1]
                # The assignment counts only if its brackets or block still enclose the call.
                enclosed = start and bisect_left(by_depth.get(depth - 1, []), m.start()) == outside
                args = text[start:_balanced_end(code, start)] if enclosed else getters.get(name[1])
            elif m[0].startswith("SharePlus.") and not re.search(r"\bShareParams\s*\(", args):
                args = ""
            if "sharePositionOrigin" not in (args or text[m.start():m.start() + 1500]):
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
    fallback = r"\b\w*(?:id|Id|ID|[iI]dentifier)\b(?:\s*!|\s*\??\.\w+\s*\([^()]*\))*\s*\?\?\s*[\w.]*[Pp]roduct"
    record = r"(?:markProcessed|(?:add|record)ProcessedPurchase\w*)\("
    bad = []
    for dart in candidates:
        if not re.search("markProcessed|addProcessedPurchase|recordProcessedPurchase", text := _read(dart)):
            continue
        # A productID fallback counts only inside a record call or in a variable that is passed to one later.
        keys = {a[1]: a.start() for a in reversed([*re.finditer(rf"\b(\w+)\s*=(?:\s*\()?[\s\w.?!]*{fallback}ID\b", text)])}
        passed = any(call.start() > keys.get(name, len(text))
                     for call in re.finditer(rf"{record}(?:[^()]|\([^()]*\))*", text)
                     for name in re.findall(r"(?<![\w.])(?<!\w )\w+\b(?!:)", call[0]))
        # Match ID fallbacks, noTxId, or a non-log line building a key from a product ID and ${...}.
        if (passed or re.search(rf"{fallback}Id\b|{record}[^;)\n]{{0,200}}{fallback}ID\b|'noTxId'", text)
            or any(re.search("productId", line.rpartition("${")[0].rpartition(":")[0])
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
    ui = r"\b(?:Widget\b|BuildContext\b|Text\(|child(?:ren)?:|package:flutter/(?:material|cupertino|widgets)\.dart)"
    paywalls = [(f, text) for f in _paywall_files(root / "lib") if re.search(ui, text := _read(f))]
    # Links may be opened through a shared helper (openLegalUrl, LegalLinks) whose launchUrl
    # lives in another file; accept that only if some file in lib/ really launches URLs.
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
    family = r'TARGETED_DEVICE_FAMILY(?:\[[^][\n]*\])*"?\s*=\s*"?([^";\n]*)'
    # Match build settings blocks and configuration names; each configuration needs a Runner block with only iPhone.
    blocks = re.findall(r"(?ms)buildSettings = \{((?:(?!buildSettings = \{).)*?)^[ \t]*\};[ \t]*$(?:\s*name = ([^;\n]+);)?", project)
    runner = [set(re.findall(family, b)) == {"1"} for b, _ in blocks if re.search(r'INFOPLIST_FILE\s*=\s*"?Runner/Info\.plist"?\s*;', b)]
    names = {name for _, name in blocks if name}
    if not (runner and all(runner) and len(runner) >= len(names)) and not landscape and not re.search(r"<key>UIRequiresFullScreen</key>\s*<true\s*/>", text):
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
    changed, field = rf"\bonChanged:\s*{closure}", r"\bcontroller:\s*(\w+)\s*(?=[,)])"
    before = r"(?:(?!\b(?:controller|onChanged)\s*:|[\w>]\()[\s\S])*?"
    # Match an onChanged before a controller with no other call between, or an inline listener.
    trigger = rf"(?={changed}{before}{field})|\b(\w+)\.addListener\(\s*{closure}"
    bad = []
    for dart in root.glob("lib/**/*.dart"):
        if not re.search(gate, text := _read(dart)):
            continue
        code = _dart_code(text)
        rebuilds, owner, depth = {hit[1] or hit[2] for hit in re.finditer(trigger, code)}, {}, 0
        # An onChanged after a controller counts only as an argument of the same call.
        for part in re.finditer(rf"([(\[{{])|([)\]}}])|{field}|(?={changed})", code):
            depth += bool(part[1]) - bool(part[2])
            owner[depth] = part[3] or ("" if part[1] else owner.get(depth))
            if not part[0]:
                rebuilds.add(owner[depth])
        pending, covered = set(re.findall(gate, code)) - rebuilds, {}
        for m in re.finditer(rf"\bValueListenableBuilder(?:<[^>\n]*>)?\s*(\()\s*valueListenable:\s*(\w+)\s*[,)]|{gate}", code):
            if (name := m[2] or m[3]) in pending and m.start() >= covered.get(name, 0):
                if m[3]:
                    bad.append(f"{dart.relative_to(root)}:{_line(text, m.start())}  (add TextField onChanged)")
                else:
                    covered[name] = _balanced_end(code, m.start(1))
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
    failures = 0
    for dart in root.glob("lib/**/*.dart"):
        in_stateless = False
        for line in _read(dart).split("\n"):
            if widget := re.search(r"\bclass\s+\w+\s+extends\s+(?:(StatelessWidget)\b|StatefulWidget|State<)", line):
                in_stateless = bool(widget[1])
            elif in_stateless and "recognizer: TapGestureRecognizer()" in line:
                failures += fail(
                    f"TapGestureRecognizer created in StatelessWidget.build() (leak): {dart.relative_to(root)}",
                    "Use a StatefulWidget: create the recognizer in initState, dispose it in dispose()",
                )
                break
    return failures or ok("No TapGestureRecognizer leaks in StatelessWidgets")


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
            recorded_after = any(re.search(record, p) for p in lines[w + 1:w + 16])
            # An already-processed or restored purchase may update the entitlement.
            look_back = "\n".join(lines[max(0, w - 40):w])
            if recorded_after and not any(k in look_back for k in ("isPurchaseProcessed", "isProcessed(", "PurchaseStatus.restored")):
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


def main(argv=None) -> int:
    args = sys.argv[1:] if argv is None else argv
    start = Path(args[0] if args else ".").resolve()
    root = next((d for d in [start, *start.parents] if (d / "pubspec.yaml").exists()), None)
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
