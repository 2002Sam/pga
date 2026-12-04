# PGA iPhone companion

This SwiftUI app pairs an iPhone to one PGA node using the native iroh 1.2.0
Swift FFI. It stores the iPhone's iroh private key and the paired node's route
ticket in iOS Keychain. The app also stores a stable PGA node ID so retries keep
the same identity. The pairing exchange pins the invitation endpoint key and
requests the `mobile` role; it never sends or stores the PGA sync token.

The Keychain roster can hold multiple pinned PGA hosts. Use **Add PGA host** to
redeem a separate mobile invitation from each host, then select a saved host
from the navigation menu to switch without pairing again. Existing installs
migrate their saved `peer-ticket` into the roster on first launch. The client
does not discover or route to unpaired endpoints.

After pairing, the app opens PGA at `/mobile/` in a `WKWebView`. A loopback-only
Network framework listener forwards each local HTTP/WebSocket connection over
the authenticated iroh HTTP ALPN to the paired PGA node. The bridge binds only
to IPv4 loopback and checks a per-launch WebView user agent plus same-origin
fetch metadata before forwarding a connection; it is not a general local HTTP
proxy. External top-level navigation is blocked. The app closes the bridge
while backgrounded and reconnects when active. No VPN profile or public web
port is needed.

## Build

Requirements: macOS with full Xcode 16.4 or newer and an iPhone running iOS
17.5 or newer. The generated `PGACompanion.xcodeproj` is committed.

```sh
cd deploy/iphone/native
open PGACompanion.xcodeproj
```

To regenerate the project after editing `project.yml`, install XcodeGen and run
`xcodegen generate` from this directory.

In Xcode, select the `PGACompanion` scheme, choose the iPhone, set a signing
team under **Signing & Capabilities**, then Build and Run. Swift Package Manager
fetches the pinned `n0-computer/iroh-ffi` 1.2.0 release, which contains a
prebuilt Apple XCFramework. The upstream framework requires iOS 17.5 or newer.

## Pair

On a running PGA installation with iroh enabled, create a **mobile** invitation
from that node's local PGA mesh controls/CLI, then paste the whole
`pga-iroh1:...` code into the app. Keep the invitation private: anyone who
redeems it first becomes a browser-only mobile peer. The code expires in 15
minutes and is single-use. The app validates the peer's endpoint key before
trusting the returned route ticket.

The gateway depends on the PGA node allowing the paired `mobile` role to open
the HTTP ALPN. The durable endpoint key and node ID let a retry use the same
identity if a pairing response is lost. Deleting the app may preserve its
Keychain identity according to iOS behavior; use PGA's peer revocation command
if the phone is lost or access should end.

## Project checks

The repository's current macOS environment has Swift command line tools but not
full Xcode/iOS SDKs, so it cannot perform an iOS archive or device build.
Validate the project file and Swift syntax with:

```sh
plutil -lint PGACompanion/Info.plist
swiftc -parse PGACompanion/*.swift
```

Then use Xcode's iOS simulator or a physical device for the first full build.
