# pre-commit-audit

[![CI](https://github.com/AndiF1208/pre-commit-audit/actions/workflows/ci.yml/badge.svg)](https://github.com/AndiF1208/pre-commit-audit/actions/workflows/ci.yml)

pre-commit-audit is a single-file, dependency-free Python 3.9+ Git pre-commit hook that blocks commits containing known App Store review-rejection patterns in Flutter iOS apps.

## What it checks

`pre_commit_audit.py` checks Dart, plist, and YAML text for the patterns below. All checks block commits except the subscription-price warning.

| Check | Why Apple rejects or what breaks | Fix |
| --- | --- | --- |
| `Share.share`, `Share.shareXFiles`, or `SharePlus.share` without `sharePositionOrigin` | The share sheet can crash on iPad, causing an App Review issue under Guideline 2.1. | Pass a valid `sharePositionOrigin` to the share call. |
| In-app purchase dedupe ledger keyed by a product ID or synthetic fallback | Restoring purchases can grant the same purchase more than once. | Key the processed-purchase ledger by the real purchase ID. |
| `clearAll()` deletes the processed-purchase ledger | Clearing data can allow previously processed purchases to be granted again. | Preserve the processed-purchase ledger when clearing other data. |
| Paywall files without tappable Terms of Use (EULA) and Privacy Policy links | Missing subscription links are an App Review issue under Guideline 3.1.2. Checks files matching `*paywall*`, `*shop_screen*`, and `*purchase_sheet*`. | Add both links and open them through `url_launcher`. |
| Incorrect settings in `ios/Runner/Info.plist` | Flags a portrait-only universal app without `UIRequiresFullScreen=true`, or a `UILaunchStoryboardName` value other than exactly `LaunchScreen`. | Set `UIRequiresFullScreen` to `true` for a portrait-only universal app, and set `UILaunchStoryboardName` to `LaunchScreen`. |
| Analytics, advertising, or crash reporting SDKs in `pubspec.yaml` | These dependencies conflict with the privacy-first app policy enforced by this check. | Remove the flagged dependencies or allow selected packages with `PCA_ALLOW_SDKS`. |
| Placeholder URLs or email addresses in `lib/` | App code still contains placeholder links or contact details. | Replace placeholders with the app's actual URLs and contact email addresses. |
| Button `onPressed` gated on `controller.text` without a `TextField.onChanged` callback calling `setState` | Pasted text may leave the button disabled, causing a functional issue under Guideline 2.1. | Call `setState` from `TextField.onChanged` so the button state updates. |
| `TapGestureRecognizer` created inside `StatelessWidget.build` | The recognizer is never disposed, causing a leak. | Move recognizer ownership out of `build` and dispose it when no longer needed. |
| `purchase_controller.dart` writes the entitlement before recording the purchase ID | A crash between those writes can result in a duplicate grant. | Record the purchase ID before writing the entitlement. |
| **Warning only:** hard-coded subscription prices in paywall copy, such as `$4.99/month` | A literal price can differ from the actual subscription price. This warning never blocks a commit. | Use the product's current price instead of a hard-coded price string. |

The placeholder check looks for `example.com`, `yourcompany.com`, `yourapp.com`, `your-app.com`, `your-domain.com`, `your-website.com`, and `TODO.com`.

## Quick start

You need Git and Python 3.9+. The audit script has no third-party Python dependencies. Choose one installation option.

### Option A: Plain Git hook

Clone this repository and run the installer with the path to your Flutter app:

```bash
git clone https://github.com/AndiF1208/pre-commit-audit.git
./pre-commit-audit/install_hook.sh /path/to/flutter_app
```

The installer:

- Symlinks `pre_commit_audit.py` as the app repository's `.git/hooks/pre-commit`.
- Moves an existing hook from another tool to `.git/hooks/pre-commit.bak` (that hook no longer runs), and refuses if a `.bak` already exists.
- Requires the Flutter app to be the root of its Git repository.
- Is idempotent, so it can be run again without duplicating the installation.

### Option B: pre-commit framework

With the pre-commit framework installed, add this entry to your Flutter app's `.pre-commit-config.yaml`:

```yaml
repos:
  - repo: https://github.com/AndiF1208/pre-commit-audit
    rev: v1.0.0
    hooks:
      - id: flutter-app-store-audit
```

Then install the hook from the Flutter app repository:

```bash
pre-commit install
```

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
mixpanel
amplitude
segment_analytics_flutter
posthog
appsflyer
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

- Checks use regular expressions over Dart, plist, and YAML text. They are heuristics, not a compiler: for example, the paywall check looks for Terms, Privacy, launch and tap tokens anywhere in the file, and the share check looks for `sharePositionOrigin` near each call.
- The script reads files from the working tree, not the Git index. With a plain Git hook, unstaged edits are included; the pre-commit framework stashes unstaged changes before running hooks.
- When run without a path, the hook starts at the repository root, so the Flutter app must be at the root. For a Flutter app in a subfolder, run `python3 pre_commit_audit.py path/to/app` yourself or in CI.
- Paywall files under a `brand` folder are treated as presentational and skipped.
- False positives are possible. Inspect flagged code before deciding whether to fix it or use `git commit --no-verify` for one commit.
- A clean audit does not guarantee App Store approval or detect every possible runtime problem.
- The SDK check enforces a privacy-first project policy. It does not mean Apple prohibits every listed SDK.

## FAQ

### How do I stop App Store rejection for an iPad share sheet crash in Flutter?

Supply a valid `sharePositionOrigin` when calling `Share.share`, `Share.shareXFiles`, or `SharePlus.share`. The audit blocks commits when it detects one of these calls without that argument.

### How do I check Flutter in-app purchases for duplicate grants?

The audit looks for three purchase-processing patterns: dedupe keys based on product IDs or synthetic fallbacks, `clearAll()` deleting the processed-purchase ledger, and entitlement writes before purchase IDs are recorded in `purchase_controller.dart`.

Use the real purchase ID as the dedupe key, preserve the processed-purchase ledger when clearing data, and record the purchase ID before writing the entitlement.

### What links does a Flutter subscription paywall need?

The audit checks for tappable Terms of Use (EULA) and Privacy Policy links opened through `url_launcher`. It checks files matching `*paywall*`, `*shop_screen*`, and `*purchase_sheet*` for this Guideline 3.1.2 pattern.

### Does it work with the pre-commit framework?

Yes. Use the `flutter-app-store-audit` hook from this repository in `.pre-commit-config.yaml`. The Quick start section includes the configuration pinned to `v1.0.0`.

### How do I skip it once?

Run `git commit --no-verify`. This bypasses the pre-commit hook for that commit.

### Can I run Flutter App Store checks in CI?

Yes. Run `python3 pre_commit_audit.py /path/to/app` and use the exit code. Exit `1` means at least one blocker; exit `0` means no blockers or a skipped non-Flutter project.

### Does it upload my code anywhere?

No. The audit runs locally, works offline, and makes no network requests.

### Does a clean audit guarantee App Store approval?

No. The script checks known text patterns. It is not a compiler or an App Review guarantee, and false positives are possible.

## Contributing

Open an issue or pull request with a failing fixture that reproduces a missed pattern or false positive. Include the expected result.

Run the tests from the repository root:

```bash
python3 -m unittest discover -s tests -v
```

The tests use only the Python standard library.

## License

MIT.
