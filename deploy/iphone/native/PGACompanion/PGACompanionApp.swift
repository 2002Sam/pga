import SwiftUI
import WebKit

@main
struct PGACompanionApp: App {
    var body: some Scene {
        WindowGroup { CompanionView() }
    }
}

struct CompanionView: View {
    @StateObject private var client = MeshClient()
    @State private var showAddHost = false
    @State private var invitation = ""
    @Environment(\.scenePhase) private var scenePhase

    var body: some View {
        NavigationStack {
            Group {
                if let port = client.webPort, client.isPaired {
                    PGAWebView(
                        url: URL(string: "http://127.0.0.1:\(port)/mobile/")!,
                        userAgent: client.webViewUserAgent,
                        port: port
                    )
                        .id(port)
                        .ignoresSafeArea(edges: .bottom)
                } else if client.isPaired {
                    VStack(spacing: 16) {
                        ProgressView()
                        Text(client.status).font(.callout).foregroundStyle(.secondary)
                    }
                    .padding()
                } else {
                    PairingForm(client: client, isPresented: $showAddHost, invitation: $invitation)
                }
            }
            .navigationTitle("PGA Companion")
            .toolbar {
                if !client.hosts.isEmpty {
                    Menu {
                        ForEach(client.hosts) { host in
                            Button {
                                Task { await client.selectHost(host.endpointID) }
                            } label: {
                                if host.endpointID == client.selectedHostID {
                                    Label(host.nodeName, systemImage: "checkmark")
                                } else {
                                    Text(host.nodeName)
                                }
                            }
                        }
                        Divider()
                        Button("Add PGA host") {
                            invitation = ""
                            showAddHost = true
                        }
                        if client.isPaired {
                            Button("Disconnect") { Task { await client.stop() } }
                        }
                    } label: {
                        Label(client.selectedHostName ?? "PGA hosts", systemImage: "server.rack")
                    }
                }
            }
        }
        .sheet(isPresented: $showAddHost) {
            NavigationStack {
                PairingForm(client: client, isPresented: $showAddHost, invitation: $invitation)
                    .navigationTitle("Add PGA host")
                    .toolbar {
                        ToolbarItem(placement: .topBarTrailing) {
                            Button("Cancel") { showAddHost = false }
                        }
                    }
            }
        }
        .onOpenURL { url in
            guard let parts = URLComponents(url: url, resolvingAgainstBaseURL: false),
                  parts.scheme == "pga-companion", parts.host == "pair",
                  parts.user == nil, parts.password == nil, parts.port == nil,
                  parts.query == nil, parts.fragment == nil,
                  parts.path.hasPrefix("/"), parts.path.utf8.count < 8192 else { return }
            let payload = parts.path.dropFirst()
            let alphabet = CharacterSet(charactersIn: "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-=")
            guard !payload.isEmpty, payload.unicodeScalars.allSatisfy(alphabet.contains) else { return }
            invitation = "pga-iroh1:" + payload
            showAddHost = client.isPaired
        }
        .task { await client.resume() }
        .onChange(of: scenePhase) { _, phase in
            Task {
                if phase == .active { await client.resume() }
                else if phase == .background { await client.suspend() }
            }
        }
    }
}

private struct PairingForm: View {
    @ObservedObject var client: MeshClient
    @Binding var isPresented: Bool
    @Binding var invitation: String

    var body: some View {
        Form {
            Section("Pair with PGA") {
                Text("Create a mobile invitation on the PGA host, then paste it here. Each host needs its own invitation; saved hosts can be selected later without pairing again.")
                    .font(.callout)
                TextEditor(text: $invitation)
                    .frame(minHeight: 120)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                Button("Pair and open host") {
                    Task {
                        if await client.pairAndOpen(invitation) {
                            invitation = ""
                            isPresented = false
                        }
                    }
                }
                .disabled(invitation.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
            Section("Connection") {
                Text(client.status)
                    .font(.footnote)
                    .foregroundStyle(.secondary)
            }
        }
    }
}

@MainActor
private struct PGAWebView: UIViewRepresentable {
    let url: URL
    let userAgent: String
    let port: UInt16

    final class Coordinator: NSObject, WKNavigationDelegate {
        let port: UInt16

        init(port: UInt16) { self.port = port }

        func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction,
                     decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
            guard let target = navigationAction.request.url,
                  target.scheme == "http", target.host == "127.0.0.1",
                  target.port == Int(port) else {
                decisionHandler(.cancel)
                return
            }
            decisionHandler(.allow)
        }
    }

    func makeCoordinator() -> Coordinator { Coordinator(port: port) }

    func makeUIView(context: Context) -> WKWebView {
        let view = WKWebView(frame: .zero)
        view.customUserAgent = userAgent
        view.navigationDelegate = context.coordinator
        view.load(URLRequest(url: url))
        return view
    }
    func updateUIView(_ view: WKWebView, context: Context) {}
}
