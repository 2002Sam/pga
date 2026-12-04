import Foundation
import IrohLib
import Network
import Combine

private let pairALPN = Data("pga/mesh/pair/1".utf8)
private let httpALPN = Data("pga/mesh/http/1".utf8)
private let maxPairFrameBytes = 4 * 1024

/// Checked continuations are resumed from Network.framework callback queues.
/// Keep the one-shot state behind a lock rather than capturing a mutable local.
private final class ContinuationOnce<T>: @unchecked Sendable {
    private let lock = NSLock()
    private var continuation: CheckedContinuation<T, Error>?

    init(_ continuation: CheckedContinuation<T, Error>) {
        self.continuation = continuation
    }

    func resume(returning value: T) {
        lock.lock()
        let current = continuation
        continuation = nil
        lock.unlock()
        current?.resume(returning: value)
    }

    func resume(throwing error: Error) {
        lock.lock()
        let current = continuation
        continuation = nil
        lock.unlock()
        current?.resume(throwing: error)
    }
}

private struct Invite: Decodable {
    let version: Int
    let issuer_node_id: String
    let issuer_node_name: String
    let issuer_endpoint_id: String
    let issuer_ticket: String
    let secret: String
    let role: String
    let issued_at: Int
    let expires_at: Int
}

struct PairedHost: Codable, Identifiable, Equatable {
    let endpointID: String
    let nodeID: String
    let nodeName: String
    let ticket: String

    var id: String { endpointID }
}

@MainActor
final class MeshClient: ObservableObject {
    @Published private(set) var status = "Paste a PGA mobile invitation to pair this iPhone."
    @Published private(set) var webPort: UInt16?
    @Published private(set) var isPaired = false
    @Published private(set) var hosts: [PairedHost] = []
    @Published private(set) var selectedHostID: String?

    private var endpoint: Endpoint?
    private var webListener: NWListener?
    private var currentPeerTicket: EndpointTicket?
    private var isStarting = false
    private let bridgeUserAgent = "PGACompanion/\(UUID().uuidString.lowercased())"

    var webViewUserAgent: String { bridgeUserAgent }
    var selectedHostName: String? { hosts.first(where: { $0.id == selectedHostID })?.nodeName }

    func pairAndOpen(_ text: String) async -> Bool {
        status = "Connecting to the invitation endpoint…"
        var createdEndpoint = false
        do {
            let invitation = try decodeInvite(text.trimmingCharacters(in: .whitespacesAndNewlines))
            let secretBytes: Data
            if let existing = KeychainStore.load("iroh-secret"), existing.count == 32 {
                secretBytes = existing
            } else {
                secretBytes = SecretKey.generate().toBytes()
                try KeychainStore.save(secretBytes, account: "iroh-secret")
            }
            let localKey = try SecretKey.fromBytes(bytes: secretBytes)
            let nodeID: String
            if let savedNodeID = KeychainStore.load("node-id"),
               let text = String(data: savedNodeID, encoding: .utf8), !text.isEmpty {
                nodeID = text
            } else {
                nodeID = UUID().uuidString.lowercased()
                try KeychainStore.save(Data(nodeID.utf8), account: "node-id")
            }
            let ep: Endpoint
            if let existing = endpoint {
                ep = existing
            } else {
                ep = try await Endpoint.bind(options: EndpointOptions(
                    preset: presetN0(), secretKey: secretBytes, alpns: [pairALPN, httpALPN]
                ))
                endpoint = ep
                createdEndpoint = true
            }
            let issuerTicket = try EndpointTicket.fromString(str: invitation.issuer_ticket)
            guard endpointHex(issuerTicket.endpointAddr().id()) == invitation.issuer_endpoint_id else {
                throw MeshError.invalid("The invitation ticket does not match its pinned endpoint key.")
            }
            let connection = try await ep.connect(addr: issuerTicket.endpointAddr(), alpn: pairALPN)
            defer { try? connection.close(errorCode: 0, reason: Data("pairing complete".utf8)) }
            guard endpointHex(connection.remoteId()) == invitation.issuer_endpoint_id else {
                throw MeshError.invalid("The connected endpoint key differs from the invitation.")
            }
            let ownTicket = try EndpointTicket.fromAddr(addr: ep.addr())
            let body: [String: Any] = [
                "invite": text.trimmingCharacters(in: .whitespacesAndNewlines),
                "claimant_endpoint_id": endpointHex(localKey.`public`()),
                "claimant_node_id": nodeID,
                "claimant_node_name": "iPhone",
                "claimant_ticket": ownTicket.description
            ]
            let request = try JSONSerialization.data(withJSONObject: body, options: [.sortedKeys])
            let stream = try await connection.openBi()
            try await stream.send().writeAll(buf: try frame(request))
            try await stream.send().finish()
            let data = try await stream.recv().readToEnd(sizeLimit: UInt32(maxPairFrameBytes + 4))
            let responseData = try unframe(data, limit: maxPairFrameBytes)
            let response = try JSONSerialization.jsonObject(with: responseData) as? [String: Any]
            guard let response, response["ok"] as? Bool == true,
                  response["version"] as? Int == 1,
                  response["role"] as? String == "mobile",
                  response["endpoint_id"] as? String == invitation.issuer_endpoint_id,
                  response["node_id"] as? String == invitation.issuer_node_id,
                  response["mesh_token"] == nil,
                  let returnedTicket = response["issuer_ticket"] as? String else {
                throw MeshError.invalid("The PGA node returned an invalid mobile pairing response.")
            }
            let checkedTicket = try EndpointTicket.fromString(str: returnedTicket)
            guard endpointHex(checkedTicket.endpointAddr().id()) == invitation.issuer_endpoint_id else {
                throw MeshError.invalid("The returned route ticket is not for the pinned PGA endpoint.")
            }
            let host = PairedHost(endpointID: invitation.issuer_endpoint_id,
                                  nodeID: invitation.issuer_node_id,
                                  nodeName: invitation.issuer_node_name,
                                  ticket: returnedTicket)
            try store(host)
            closeWebBridge()
            currentPeerTicket = checkedTicket
            status = "Paired securely. Starting the private PGA connection…"
            try await startWebBridge(ticket: checkedTicket)
            isPaired = true
            status = "Connected to \(invitation.issuer_node_name)."
            return true
        } catch {
            status = "Pairing failed: \(error.localizedDescription)"
            if createdEndpoint, let endpoint { try? await endpoint.close(); self.endpoint = nil }
            return false
        }
    }

    func resume() async {
        guard endpoint == nil, !isStarting else { return }
        isStarting = true
        defer { isStarting = false }
        do {
            try loadHostRoster()
            guard let selectedHost = hosts.first(where: { $0.id == selectedHostID }) else { return }
            let keyData = KeychainStore.load("iroh-secret") ?? Data()
            guard keyData.count == 32 else { throw MeshError.invalid("The saved iPhone key is unavailable.") }
            let ticket = try EndpointTicket.fromString(str: selectedHost.ticket)
            guard endpointHex(ticket.endpointAddr().id()) == selectedHost.endpointID else {
                throw MeshError.invalid("The saved PGA host ticket no longer matches its pinned key.")
            }
            let ep = try await Endpoint.bind(options: EndpointOptions(
                preset: presetN0(), secretKey: keyData, alpns: [pairALPN, httpALPN]
            ))
            endpoint = ep
            currentPeerTicket = ticket
            try await startWebBridge(ticket: ticket)
            isPaired = true
            status = "Connected to \(selectedHost.nodeName)."
        } catch {
            if let endpoint { try? await endpoint.close() }
            endpoint = nil
            status = "Could not reconnect: \(error.localizedDescription)"
        }
    }

    func stop() async {
        closeWebBridge()
        if let endpoint { try? await endpoint.close() }
        endpoint = nil
        isPaired = false
    }

    func suspend() async {
        guard isPaired else { return }
        closeWebBridge()
        if let endpoint { try? await endpoint.close() }
        endpoint = nil
        status = "PGA connection paused while the app is in the background."
    }

    func selectHost(_ endpointID: String) async {
        guard hosts.contains(where: { $0.endpointID == endpointID }) else { return }
        guard endpointID != selectedHostID || endpoint == nil else { return }
        do {
            selectedHostID = endpointID
            try KeychainStore.save(Data(endpointID.utf8), account: "selected-host")
            closeWebBridge()
            if let endpoint { try? await endpoint.close() }
            endpoint = nil
            isPaired = true
            status = "Switching to \(selectedHostName ?? "PGA node")…"
            await resume()
        } catch {
            status = "Could not switch PGA host: \(error.localizedDescription)"
        }
    }

    private func closeWebBridge() {
        webListener?.cancel()
        webListener = nil
        webPort = nil
        for connection in activeLocalConnections.values { connection.cancel() }
        activeLocalConnections.removeAll()
    }

    private var activeLocalConnections: [ObjectIdentifier: NWConnection] = [:]

    private func store(_ host: PairedHost) throws {
        hosts.removeAll { $0.endpointID == host.endpointID }
        hosts.insert(host, at: 0)
        selectedHostID = host.endpointID
        let encoded = try JSONEncoder().encode(hosts)
        try KeychainStore.save(encoded, account: "paired-hosts-v1")
        try KeychainStore.save(Data(host.endpointID.utf8), account: "selected-host")
        // Preserve a compatibility default for older client builds.
        try KeychainStore.save(Data(host.ticket.utf8), account: "peer-ticket")
    }

    private func loadHostRoster() throws {
        if let encoded = KeychainStore.load("paired-hosts-v1") {
            hosts = try JSONDecoder().decode([PairedHost].self, from: encoded)
        } else if let oldTicket = KeychainStore.load("peer-ticket"),
                  let text = String(data: oldTicket, encoding: .utf8) {
            let ticket = try EndpointTicket.fromString(str: text)
            let endpointID = endpointHex(ticket.endpointAddr().id())
            let legacy = PairedHost(endpointID: endpointID, nodeID: "", nodeName: "PGA node", ticket: text)
            hosts = [legacy]
            try KeychainStore.save(JSONEncoder().encode(hosts), account: "paired-hosts-v1")
            try KeychainStore.save(Data(endpointID.utf8), account: "selected-host")
        } else {
            hosts = []
        }
        let storedSelection = KeychainStore.load("selected-host").flatMap { String(data: $0, encoding: .utf8) }
        if let storedSelection, hosts.contains(where: { $0.id == storedSelection }) {
            selectedHostID = storedSelection
        } else {
            selectedHostID = hosts.first?.id
            if let selectedHostID {
                try KeychainStore.save(Data(selectedHostID.utf8), account: "selected-host")
            }
        }
    }

    private func startWebBridge(ticket: EndpointTicket) async throws {
        let params = NWParameters.tcp
        params.requiredLocalEndpoint = .hostPort(host: .ipv4(.loopback), port: .any)
        let listener = try NWListener(using: params)
        // Network.framework requires an accept handler before the listener starts.
        listener.newConnectionHandler = { [weak self, weak listener] incoming in
            guard let self, let port = listener?.port?.rawValue else {
                incoming.cancel()
                return
            }
            Task { await self.forward(incoming, ticket: ticket, expectedOrigin: "http://127.0.0.1:\(port)") }
        }
        try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Void, Error>) in
                let once = ContinuationOnce(continuation)
                listener.stateUpdateHandler = { state in
                    switch state {
                    case .ready: once.resume(returning: ())
                    case .failed(let error): once.resume(throwing: error)
                    case .cancelled: once.resume(throwing: CancellationError())
                    default: break
                    }
                }
                listener.start(queue: .main)
            }
        } onCancel: {
            listener.cancel()
        }
        guard let port = listener.port?.rawValue else {
            listener.cancel()
            throw MeshError.invalid("The local PGA bridge did not receive a port.")
        }
        webListener = listener
        webPort = port
    }

    private func forward(_ local: NWConnection, ticket: EndpointTicket, expectedOrigin: String) async {
        guard let endpoint else { local.cancel(); return }
        do {
            try await start(local)
            let initialRequest = try await receiveAuthorizedRequest(local, expectedOrigin: expectedOrigin)
            let remote = try await endpoint.connect(addr: ticket.endpointAddr(), alpn: httpALPN)
            let stream = try await remote.openBi()
            async let outgoing: Void = copyLocalToIroh(local, send: stream.send(), initialData: initialRequest)
            async let incoming: Void = copyIrohToLocal(stream.recv(), local)
            _ = await (outgoing, incoming)
        } catch {
            // A closed page or network path simply ends this local stream.
        }
        local.cancel()
    }

    private func copyLocalToIroh(_ local: NWConnection, send: SendStream, initialData: Data = Data()) async {
        do {
            if !initialData.isEmpty { try await send.writeAll(buf: initialData) }
            while let data = try await receive(local) { try await send.writeAll(buf: data) }
            try await send.finish()
        } catch { try? await send.reset(errorCode: 1) }
    }

    private func copyIrohToLocal(_ recv: RecvStream, _ local: NWConnection) async {
        do {
            while true {
                let data = try await recv.read(sizeLimit: 64 * 1024)
                if data.isEmpty { break }
                try await transmit(local, data: data)
            }
            local.cancel()
        } catch { local.cancel() }
    }

    private func start(_ connection: NWConnection) async throws {
        try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Void, Error>) in
                let once = ContinuationOnce(continuation)
            connection.stateUpdateHandler = { state in
                switch state {
                    case .ready: once.resume(returning: ())
                    case .failed(let error): once.resume(throwing: error)
                    case .cancelled: once.resume(throwing: CancellationError())
                default: break
                }
            }
            connection.start(queue: .global(qos: .userInitiated))
            }
        } onCancel: {
            connection.cancel()
        }
    }

    private func receive(_ connection: NWConnection) async throws -> Data? {
        try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Data?, Error>) in
            connection.receive(minimumIncompleteLength: 1, maximumLength: 64 * 1024) { data, _, complete, error in
                if let error { continuation.resume(throwing: error) }
                else if let data, !data.isEmpty { continuation.resume(returning: data) }
                else if complete { continuation.resume(returning: nil) }
                else { continuation.resume(returning: nil) }
            }
        }
    }

    private func receiveAuthorizedRequest(_ connection: NWConnection, expectedOrigin: String) async throws -> Data {
        let delimiter = Data("\r\n\r\n".utf8)
        var bytes = Data()
        while true {
            guard let chunk = try await receive(connection) else {
                throw MeshError.invalid("The local browser closed before sending an HTTP request.")
            }
            bytes.append(chunk)
            guard let end = bytes.range(of: delimiter) else {
                guard bytes.count <= 32 * 1024 else {
                    throw MeshError.invalid("The local HTTP headers exceed the allowed size.")
                }
                continue
            }
            guard end.upperBound <= 32 * 1024,
                  let header = String(data: bytes[..<end.upperBound], encoding: .isoLatin1) else {
                throw MeshError.invalid("The local HTTP headers are malformed.")
            }
            let lines = header.components(separatedBy: "\r\n")
            let request = lines[0].split(separator: " ")
            guard request.count == 3, request[1].hasPrefix("/"),
                  request[2] == "HTTP/1.1" || request[2] == "HTTP/1.0" else {
                throw MeshError.invalid("Only origin-form HTTP requests are allowed on the local bridge.")
            }
            var headers: [String: String] = [:]
            for line in lines.dropFirst() where !line.isEmpty {
                guard let colon = line.firstIndex(of: ":") else {
                    throw MeshError.invalid("The local HTTP headers are malformed.")
                }
                headers[String(line[..<colon]).trimmingCharacters(in: .whitespaces).lowercased()] =
                    String(line[line.index(after: colon)...]).trimmingCharacters(in: .whitespaces)
            }
            guard headers["user-agent"] == bridgeUserAgent else {
                throw MeshError.invalid("This PGA bridge accepts requests from its own WKWebView only.")
            }
            if let origin = headers["origin"], origin != expectedOrigin {
                throw MeshError.invalid("Cross-origin requests are blocked by the PGA bridge.")
            }
            if let fetchSite = headers["sec-fetch-site"],
               fetchSite != "same-origin" && fetchSite != "none" {
                throw MeshError.invalid("Cross-site requests are blocked by the PGA bridge.")
            }
            return bytes
        }
    }

    private func transmit(_ connection: NWConnection, data: Data) async throws {
        try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Void, Error>) in
            connection.send(content: data, completion: .contentProcessed { error in
                if let error { continuation.resume(throwing: error) }
                else { continuation.resume() }
            })
        }
    }

    private func decodeInvite(_ text: String) throws -> Invite {
        let prefix = "pga-iroh1:"
        guard text.hasPrefix(prefix), text.count < 8192 else { throw MeshError.invalid("This is not a PGA iroh invitation.") }
        let encoded = String(text.dropFirst(prefix.count)).replacingOccurrences(of: "-", with: "+").replacingOccurrences(of: "_", with: "/")
        let padded = encoded + String(repeating: "=", count: (4 - encoded.count % 4) % 4)
        guard let bytes = Data(base64Encoded: padded) else { throw MeshError.invalid("The invitation code is malformed.") }
        let invite = try JSONDecoder().decode(Invite.self, from: bytes)
        let now = Int(Date().timeIntervalSince1970)
        guard invite.version == 1, invite.role == "mobile", invite.issued_at <= now + 60,
              invite.expires_at > now, invite.expires_at > invite.issued_at,
              invite.expires_at - invite.issued_at <= 900,
              invite.issuer_endpoint_id.count == 64 else {
            throw MeshError.invalid("The invitation has expired or is not for mobile access.")
        }
        return invite
    }

    private func endpointHex(_ id: EndpointId) -> String {
        id.toBytes().map { String(format: "%02x", $0) }.joined()
    }

    private func frame(_ payload: Data) throws -> Data {
        guard !payload.isEmpty, payload.count <= maxPairFrameBytes else {
            throw MeshError.invalid("The PGA pairing request exceeds the 4 KiB limit.")
        }
        var size = UInt32(payload.count).bigEndian
        return Data(bytes: &size, count: 4) + payload
    }

    private func unframe(_ data: Data, limit: Int) throws -> Data {
        guard data.count >= 5 else { throw MeshError.invalid("The PGA pairing response was truncated.") }
        let count = data.prefix(4).reduce(UInt32(0)) { ($0 << 8) | UInt32($1) }
        guard count > 0, count <= limit, data.count == Int(count) + 4 else {
            throw MeshError.invalid("The PGA pairing response had an invalid length.")
        }
        return data.dropFirst(4)
    }
}

private enum MeshError: LocalizedError {
    case invalid(String)
    var errorDescription: String? {
        if case let .invalid(message) = self { return message }
        return nil
    }
}
