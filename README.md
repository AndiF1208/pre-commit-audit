# pre-commit-audit

[![CI](https://github.com/AndiF1208/pre-commit-audit/actions/workflows/ci.yml/badge.svg)](https://github.com/AndiF1208/pre-commit-audit/actions/workflows/ci.yml)

pre-commit-audit is a Git pre-commit hook for developers of Flutter iOS apps. It helps you avoid a Flutter App Store rejection by blocking commits that contain known rejection patterns, such as missing paywall links or a share sheet call that can crash on iPad. It is a single Python 3.9+ file with no third-party dependencies.

```bash
git clone https://github.com/AndiF1208/pre-commit-audit.git && ./pre-commit-audit/install_hook.sh /path/to/flutter_app
```

## What it checks

`pre_commit_audit.py` checks Dart, plist, and YAML text for the patterns below. All checks block commits except the subscription-price warning.

| Check | Why Apple rejects or what breaks | Fix |
| --- | --- | --- |
| `Share.share`, `Share.shareXFiles`, or `SharePlus.share` without `sharePositionOrigin` | With older `share_plus` versions the share sheet can crash on iPad, an App Review issue under Guideline 2.1. | Pass a valid `sharePositionOrigin` to the share call. |
| In-app purchase dedupe key that falls back to a product ID or synthetic string | Restoring purchases can grant the same purchase more than once. Checks Dart files in an `iap` folder and `*purchase*.dart` files in a `controllers` folder. A `?? productID` fallback counts only when it is written inside a record call such as `markProcessed(...)`, on the same line. | Key the processed-purchase ledger by the real purchase ID. |
| `clearAll()` calls `remove(...)` with a processed-purchase ledger key | Clearing data can allow previously processed purchases to be granted again. | Preserve the processed-purchase ledger when clearing other data. |
| Paywall files without tappable Terms of Use (EULA) and Privacy Policy links | Missing subscription links are an App Review issue under Guideline 3.1.2. Checks Dart files matching `*paywall*`, `*shop_screen*`, and `*purchase_sheet*`. It skips such a file only if its name ends in `_controller.dart`, `_service.dart`, `_repository.dart`, `_model.dart`, `_state.dart`, `_provider.dart`, `_bloc.dart`, or `_cubit.dart` and it has none of these: the word `Widget` or `BuildContext`, a `Text(...)` call, a `child:` or `children:` argument, or an import of Flutter's `material.dart`, `cupertino.dart`, or `widgets.dart`. | Add both links and open them through `url_launcher`. |
| Incorrect settings in `ios/Runner/Info.plist` | Flags a portrait-only universal app without `UIRequiresFullScreen=true`, or a `UILaunchStoryboardName` value other than exactly `LaunchScreen`. It ignores XML comments. It skips the orientation rule only if every Runner block in `project.pbxproj` sets `TARGETED_DEVICE_FAMILY` to iPhone only, and these blocks cover all configuration names in the file. A Runner block is one that sets `INFOPLIST_FILE` to `Runner/Info.plist`. A value set only at project level or in an `.xcconfig` file does not count. | Set `UIRequiresFullScreen` to `true` for a portrait-only universal app, and set `UILaunchStoryboardName` to `LaunchScreen`. Apple has deprecated `UIRequiresFullScreen` since iPadOS 26; supporting all orientations and resizing is the lasting fix. |
| Analytics, advertising, or crash reporting SDKs in `pubspec.yaml` | These dependencies conflict with the privacy-first app policy enforced by this check. | Remove the flagged dependencies or allow selected packages with `PCA_ALLOW_SDKS`. |
| Placeholder URLs or email addresses in `lib/` | App code still contains placeholder links or contact details. | Replace placeholders with the app's actual URLs and contact email addresses. |
| Button `onPressed` gated on `controller.text` without a rebuild trigger | Pasted text may leave the button disabled, causing a functional issue under Guideline 2.1. | Call `setState` from `TextField.onChanged` or an inline `addListener` callback for the same controller. The `onChanged` counts only as a direct argument of the same call as `controller:`, in either order. You can also put the button inside a `ValueListenableBuilder` whose first argument is `valueListenable:` with that controller. |
| `TapGestureRecognizer` created inside `StatelessWidget.build` | The recognizer is never disposed, causing a leak. | Move recognizer ownership out of `build` and dispose it when no longer needed. |
| `purchase_controller.dart` writes the entitlement before recording the purchase ID | A crash between those writes can result in a duplicate grant. | Record the purchase ID before writing the entitlement. |
| **Warning only:** hard-coded subscription prices in paywall copy, such as `$4.99/month` | A literal price can differ from the actual subscription price. This warning never blocks a commit. | Use the product's current price instead of a hard-coded price string. |

The placeholder check looks for `example.com`, `yourcompany.com`, `yourapp.com`, `your-app.com`, `your-domain.com`, `your-website.com`, and `TODO.com`.

## Quick start

You need Git and Python 3.9+. The audit script has no third-party Python dependencies. Choose one installation option.

### Option A: Plain Git hook

Run the install line at the top of this page with the path to your Flutter app. Keep the clone in place, because the hook is a symlink into it and Git skips a broken link without a message. If you move the clone, run `install_hook.sh` again from the new location with the path to your app. The old link then goes to `pre-commit.bak`. If a `pre-commit.bak` already exists, delete the old link `.git/hooks/pre-commit` first.

The installer:

- Symlinks `pre_commit_audit.py` as the app repository's `.git/hooks/pre-commit`.
- Moves any other existing hook to `.git/hooks/pre-commit.bak` (that hook no longer runs), and refuses if a `.bak` already exists.
- Requires the Flutter app to be the root of its Git repository.
- Refuses to install when `core.hooksPath` is set, because other repositories may use the same hooks.
- Is idempotent, so it can be run again without duplicating the installation.

### Option B: pre-commit framework

With the pre-commit framework installed, add this entry to your Flutter app's `.pre-commit-config.yaml`:

```yaml
repos:
  - repo: https://github.com/AndiF1208/pre-commit-audit
    rev: v1.0.1
    hooks:
      - id: flutter-app-store-audit
```

Then install the hook from the Flutter app repository:

```bash
pre-commit install
```

The framework hides the output of a passing hook. Add `verbose: true` to the hook entry to see the price warning.

## Usage and exit codes

The script accepts an optional path:

```text
pre_commit_audit.py [path]
```

The path defaults to the current directory. The script walks upward to the nearest `pubspec.yaml` to locate the Flutter project.

For a manual run, execute this from the cloned `pre-commit-audit` directory:

```bash
python3 pre_commit_audit.py /path/to/app
```

Use the same command in CI and use its exit code as the result:

| Exit code | Meaning |
| --- | --- |
| `0` | No blockers found, or the audit was skipped because the directory is not a Flutter project. Warning-only results also exit `0`. |
| `1` | At least one blocking finding. |

Because a skipped run also exits `0`, point the CI command at the intended Flutter app.

To skip the pre-commit hook for one commit:

```bash
git commit --no-verify
```

## Configuration

### Allow selected SDKs with `PCA_ALLOW_SDKS`

The privacy-first SDK check flags these packages in `pubspec.yaml`:

```text
firebase_analytics
mixpanel_flutter
amplitude_flutter
segment_analytics
posthog_flutter
appsflyer_sdk
adjust_sdk
google_mobile_ads
applovin_max
firebase_crashlytics
sentry_flutter
```

Allow specific packages by setting `PCA_ALLOW_SDKS` to a comma-separated list:

```bash
PCA_ALLOW_SDKS=firebase_analytics,sentry_flutter \
  python3 pre_commit_audit.py /path/to/app
```

For a Git hook run, pass the variable to the commit command:

```bash
PCA_ALLOW_SDKS=firebase_analytics,sentry_flutter \
  git commit -m "Update app"
```

This setting allows the named packages through the SDK check. The other checks still apply.

## Limitations

- Checks use regular expressions over Dart, plist, and YAML text. The paywall check looks for Terms, Privacy, signs that a URL is opened, and a supported tap widget or recognizer anywhere in the file. The share check looks for `sharePositionOrigin` in the call or the `ShareParams` passed to it. If the passed name belongs to several getters that return `ShareParams(...)` with an arrow or a single `return`, each of them must contain it. The check scans 1,500 characters from the call only for `SharePlus` calls and plain-name arguments that do not resolve to `ShareParams`. A `Share.share` or `Share.shareXFiles` call with its arguments written out is checked only inside its own brackets. The `clearAll()` check does not see a `clear()` of the whole store. The entitlement check skips a write when it sees an already-processed or restored check in the 40 lines before it.
- The script reads files from the working tree, not the Git index. With a plain Git hook, unstaged edits are included; the pre-commit framework stashes unstaged changes before running hooks.
- When run without a path, the hook starts at the repository root, so the Flutter app must be at the root. For a Flutter app in a subfolder, add `args: [path/to/app]` to the pre-commit framework hook entry, or run `python3 pre_commit_audit.py path/to/app` yourself or in CI.
- `*paywall*` files are skipped when their path under `lib/` contains `brand`, and `*shop_screen*` files when their name contains `workshop`.
- False positives are possible. Inspect flagged code before deciding whether to fix it or use `git commit --no-verify` for one commit.
- A clean audit does not guarantee App Store approval or detect every possible runtime problem.
- The SDK check enforces a privacy-first project policy. It does not mean Apple prohibits every listed SDK.

## FAQ

### Is there a pre-commit hook that checks a Flutter app for App Store rejection reasons?

Yes, this one. It checks the patterns listed under [What it checks](#what-it-checks) before each commit and blocks the commit when it finds one, except for the price warning.

### Why does the share sheet crash on iPad (`sharePositionOrigin`)?

On iPad the share sheet is a popover that needs an anchor. The [share_plus documentation](https://pub.dev/packages/share_plus) says that leaving out `sharePositionOrigin` could cause a crash in earlier versions, while current versions anchor the popover at the center of the screen.

### Are the Terms of Use and Privacy Policy links on the paywall?

The audit blocks the commit if a paywall file has no sign of tappable Terms and Privacy links. Apple [requires both links](https://developer.apple.com/app-store/subscriptions/) in apps with subscriptions and in their App Store metadata, and the audit does not check the metadata.

### Did I leave dummy links or contact details in the app?

The audit finds URLs and email addresses in `lib/` that use one of the domains listed above. It does not open links or look for other unfinished text.

### Can it check in-app purchases?

It looks for product ID or synthetic dedupe fallbacks, ledger keys removed by `clearAll()`, and entitlement writes followed by a purchase record call within 15 lines. It does not make test purchases or look for a Restore Purchases button.

### Are Flutter apps often rejected by Apple?

This project has no rejection figures for Flutter apps. Apple reviews apps against its [App Review Guidelines](https://developer.apple.com/app-store/review/guidelines/), and this hook covers only a few of them.

### Does it work with the pre-commit framework?

Yes. Use the `flutter-app-store-audit` hook as shown in [Option B](#option-b-pre-commit-framework).

### How do I skip it once?

Run `git commit --no-verify`.

### Can I run Flutter App Store checks in CI?

Yes. Run the script with the path to your app and use its [exit code](#usage-and-exit-codes).

### Does it upload my code anywhere?

No. The audit runs locally, works offline, and makes no network requests.

### What does it not check?

It does not check the privacy manifest, usage descriptions, account deletion, Sign in with Apple, a Restore Purchases button, or metadata and screenshots. A clean audit does not guarantee App Store approval.

## Contributing

Open an issue or pull request with a failing fixture that reproduces a missed pattern or false positive. Include the expected result.

Run the tests from the repository root:

```bash
python3 -m unittest discover -s tests -v
```

The tests use only the Python standard library.

## License

MIT.

App Store is a trademark of Apple Inc., Flutter is a trademark of Google LLC, and this project is not affiliated with or endorsed by either.
