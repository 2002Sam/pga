import CryptoKit
import Foundation
import WebKit

/// A native banner can appear before the workbench even has a web view.
struct CompletionDelivery: Codable {
    let runId: String
    let key: String
    let project: String?
    let title: String
    let text: String
    let startedAt: Double
    let at: Double
    let read: Bool
    var prio = 1
}

final class CompletionOutbox {
    private var file = ""
    private var pending: [CompletionDelivery] = []
    private var sending = false

    private func load(_ cfg: Config) {
        let owner = cfg.server + "|" + cfg.uid
        let hash = SHA256.hash(data: Data(owner.utf8)).map { String(format: "%02x", $0) }.joined()
        let name = "completion-delivery-" + hash + ".json"
        guard name != file else { return }
        file = name
        pending = Store.read(name, as: [CompletionDelivery].self) ?? []
    }
    func enqueue(_ event: CompletionDelivery, config: Config) {
        load(config)
        guard !pending.contains(where: { $0.runId == event.runId }) else { return }
        pending.append(event)
        Store.write(file, pending)
    }
    func deliver(to web: WKWebView?, config: Config) {
        guard let web, !sending, !config.uid.isEmpty, BrowserPolicy.isAppPage(web.url, server: config.server) else { return }
        load(config)
        guard !pending.isEmpty, let origin = URL(string: config.server),
              let host = origin.host, let scheme = origin.scheme else { return }
        let batch = Array(pending.prefix(32)), name = file
        guard let data = try? JSONEncoder().encode(batch),
              let events = try? JSONSerialization.jsonObject(with: data) else { return }
        let source = """
            if (location.protocol !== scheme + ':' || location.hostname !== host || location.port !== port) return false;
            return await window.pgaNotifications?.receive(uid, events) === true;
            """
        let port = origin.port.flatMap { (scheme == "http" && $0 == 80 || scheme == "https" && $0 == 443) ? nil : String($0) } ?? ""
        sending = true
        web.callAsyncJavaScript(source, arguments: ["events":events, "uid":config.uid, "scheme":scheme, "host":host, "port":port], in: nil, in: .page) { result in
            self.sending = false
            guard self.file == name, case .success(let ack) = result, ack as? Bool == true else { return }
            let delivered = Set(batch.map(\.runId))
            self.pending.removeAll { delivered.contains($0.runId) }
            Store.write(name, self.pending)
        }
    }
}
