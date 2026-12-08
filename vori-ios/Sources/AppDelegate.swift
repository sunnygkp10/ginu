import UIKit

/// No storyboard: the window and its root are made in code, in
/// `SceneDelegate`. The app delegate keeps process-level launch work only.
@main
final class AppDelegate: UIResponder, UIApplicationDelegate {

    func application(_ application: UIApplication,
                     didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]?) -> Bool {
        Diagnostics.log("Ginu \(Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "?") launched")
        return true
    }
}
