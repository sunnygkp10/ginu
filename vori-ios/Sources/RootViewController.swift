import UIKit

/// One decision, made once per launch and again on a rescan: is this phone
/// paired, and if so, open the session. If not, the home page — the scanner
/// is one tap further (Connect), never the first thing on screen.
final class RootViewController: UIViewController {

    private var current: UIViewController?

    override func viewDidLoad() {
        super.viewDidLoad()
        overrideUserInterfaceStyle = .dark
        view.backgroundColor = .black
        showAppropriateScreen()
    }

    private func showAppropriateScreen() {
        // Reached only from `devicectl --route-probe` (see `RouteProbe`);
        // launching by tapping the icon never takes this branch.
        if RouteProbe.isEnabled {
            let origin = PairingStore.load()?.origin ?? URL(string: "https://remote.ginu.ai")!
            swap(to: RouteProbeViewController(origin: origin))
            return
        }
        #if DEBUG
        // Screenshot hook: `simctl launch … --open-about` lands straight on About.
        if ProcessInfo.processInfo.arguments.contains("--open-about") { showAbout(); return }
        #endif
        if let pairing = PairingStore.load() {
            showSession(pairing)
        } else {
            showHome()
        }
    }

    private func showHome() {
        let controller = HomeViewController()
        controller.delegate = self
        swap(to: controller)
    }

    private func showAbout() {
        let controller = AboutViewController()
        controller.delegate = self
        swap(to: controller)
    }

    private func showPairing() {
        let controller = PairingViewController()
        controller.delegate = self
        swap(to: controller)
    }

    private func showSession(_ pairing: Pairing) {
        let controller = SessionViewController(pairing: pairing)
        controller.delegate = self
        swap(to: controller)
    }

    private func swap(to controller: UIViewController) {
        // Released BEFORE the replacement's view loads, and the order
        // matters: the session screen tears the audio session down in
        // `deinit`, so an outgoing controller still alive at that moment
        // would deactivate the session the incoming one had just started.
        if let existing = current {
            existing.willMove(toParent: nil)
            existing.view.removeFromSuperview()
            existing.removeFromParent()
            current = nil
        }
        addChild(controller)
        controller.view.frame = view.bounds
        controller.view.autoresizingMask = [.flexibleWidth, .flexibleHeight]
        view.addSubview(controller.view)
        controller.didMove(toParent: self)
        current = controller
        setNeedsStatusBarAppearanceUpdate()
    }

    override var childForStatusBarStyle: UIViewController? { current }

    override var childForStatusBarHidden: UIViewController? { current }
}

extension RootViewController: PairingViewControllerDelegate {

    func pairingViewController(_ controller: PairingViewController, didPair pairing: Pairing) {
        showSession(pairing)
    }

    func pairingViewControllerDidCancel(_ controller: PairingViewController) {
        showHome()
    }
}

extension RootViewController: SessionViewControllerDelegate {

    func sessionViewControllerDidRequestRescan(_ controller: SessionViewController) {
        // The credential the page holds belongs to the session being left
        // behind. Clearing the app's copy is enough — a fresh token in the
        // URL beats a stored credential on the page side
        // (`connect.ts:pairForConnect`).
        PairingStore.clear()
        showHome()
    }
}

extension RootViewController: HomeViewControllerDelegate {

    func homeViewControllerDidChooseConnect(_ controller: HomeViewController) { showPairing() }

    func homeViewControllerDidChooseAbout(_ controller: HomeViewController) { showAbout() }
}

extension RootViewController: AboutViewControllerDelegate {

    func aboutViewControllerDidFinish(_ controller: AboutViewController) { showHome() }
}
