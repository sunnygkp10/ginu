import Foundation

/// The one setting the app has.
///
/// `UserDefaults` rather than the keychain, deliberately: this is a
/// preference, not a credential, and it should disappear with the app.
enum Preferences {

    private static let nativeMicKey = "ai.ginu.ios.nativeMic"

    /// On by default, because off is the shape that fails on a commute:
    /// WKWebView's own capture mutes the moment the screen locks. Kept as a
    /// switch because it is also the first thing to try if the microphone
    /// misbehaves in a way the native path could explain.
    static var nativeMicEnabled: Bool {
        get {
            if UserDefaults.standard.object(forKey: nativeMicKey) == nil { return true }
            return UserDefaults.standard.bool(forKey: nativeMicKey)
        }
        set {
            UserDefaults.standard.set(newValue, forKey: nativeMicKey)
        }
    }
}
