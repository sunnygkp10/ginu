import Foundation
import Security

/// What the phone remembers between launches.
///
/// Two fields, and the split between them is the whole of the pairing
/// design. The QR the Mac prints encodes `https://remote.ginu.ai/r/<token>`
/// — a one-shot pairing token. The web bundle treats a token in the URL as
/// "a fresh scan: ask for the passcode and pair", and a bare `/r` as "use
/// the credential this origin already stored and rejoin silently"
/// (`vori-web/src/remote/PairGate.tsx`, `connect.ts:tokenFromUrl`).
///
/// So loading the scanned URL on every launch would be wrong twice: it would
/// demand the passcode every morning, and it would spend a token that the
/// server has already retired. The app therefore keeps the ORIGIN forever
/// and the TOKEN only until the page has a credential of its own — after
/// which every launch opens `<origin>/r` and the page rejoins by itself.
struct Pairing: Equatable {
    /// Scheme + host + port, no path. e.g. `https://remote.ginu.ai`
    let origin: URL
    /// The unspent pairing token, or nil once the page has a credential.
    var pendingToken: String?

    /// Where the web view should be pointed right now.
    var sessionURL: URL {
        if let token = pendingToken, !token.isEmpty {
            return origin.appendingPathComponent("r").appendingPathComponent(token)
        }
        return origin.appendingPathComponent("r")
    }
}

enum PairingStore {

    private static let service = "ai.ginu.ios"
    private static let originKey = "remote-origin"
    private static let tokenKey = "pending-token"

    static func load() -> Pairing? {
        guard let raw = Keychain.read(service: service, account: originKey),
              let origin = URL(string: raw) else { return nil }
        return Pairing(origin: origin, pendingToken: Keychain.read(service: service, account: tokenKey))
    }

    static func save(_ pairing: Pairing) {
        Keychain.write(pairing.origin.absoluteString, service: service, account: originKey)
        if let token = pairing.pendingToken, !token.isEmpty {
            Keychain.write(token, service: service, account: tokenKey)
        } else {
            Keychain.delete(service: service, account: tokenKey)
        }
        Diagnostics.log("pairing saved: \(pairing.origin.absoluteString) token=\(pairing.pendingToken == nil ? "spent" : "pending")")
    }

    /// Called once the page reports a stored credential — from here on the
    /// app opens the bare `/r` and the page rejoins without a passcode.
    static func spendToken() {
        Keychain.delete(service: service, account: tokenKey)
        Diagnostics.log("pairing token spent — future launches open /r")
    }

    static func clear() {
        Keychain.delete(service: service, account: originKey)
        Keychain.delete(service: service, account: tokenKey)
        Diagnostics.log("pairing cleared")
    }

    // MARK: - parsing

    /// Accepts what the Mac's QR carries and what a person might paste:
    /// `https://host/r/<token>`, `https://host/r?t=<token>`, or a bare
    /// `https://host` (no token — only useful when a credential is already
    /// stored, but it is a legitimate thing to type).
    ///
    /// Returns nil rather than guessing. A camera pointed at the wrong thing
    /// must not send the web view somewhere arbitrary.
    static func parse(_ raw: String) -> Pairing? {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty,
              var components = URLComponents(string: trimmed),
              let scheme = components.scheme?.lowercased(),
              scheme == "https" || scheme == "http",
              let host = components.host, !host.isEmpty else { return nil }

        var token: String? = components.queryItems?.first(where: { $0.name == "t" })?.value
        if token == nil {
            let parts = components.path.split(separator: "/").map(String.init)
            if parts.count == 2, parts[0] == "r" { token = parts[1] }
        }

        components.path = ""
        components.query = nil
        components.fragment = nil
        guard let origin = components.url else { return nil }
        return Pairing(origin: origin, pendingToken: token)
    }
}

/// The smallest keychain wrapper that does the job. `afterFirstUnlock`
/// matters: the app reads this on a relaunch that can happen with the device
/// locked, and the default accessibility would hand back nothing then.
enum Keychain {

    static func read(service: String, account: String) -> String? {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
            kSecReturnData as String: true,
            kSecMatchLimit as String: kSecMatchLimitOne,
        ]
        var item: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &item)
        guard status == errSecSuccess, let data = item as? Data else { return nil }
        return String(data: data, encoding: .utf8)
    }

    static func write(_ value: String, service: String, account: String) {
        guard let data = value.data(using: .utf8) else { return }
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
        ]
        let attributes: [String: Any] = [
            kSecValueData as String: data,
            kSecAttrAccessible as String: kSecAttrAccessibleAfterFirstUnlock,
        ]
        let updated = SecItemUpdate(query as CFDictionary, attributes as CFDictionary)
        if updated == errSecItemNotFound {
            var insert = query
            insert[kSecValueData as String] = data
            insert[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlock
            let added = SecItemAdd(insert as CFDictionary, nil)
            if added != errSecSuccess {
                Diagnostics.log("keychain add failed for \(account): \(added)")
            }
        } else if updated != errSecSuccess {
            Diagnostics.log("keychain update failed for \(account): \(updated)")
        }
    }

    static func delete(service: String, account: String) {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
        ]
        _ = SecItemDelete(query as CFDictionary)
    }
}
