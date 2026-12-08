import UIKit
import WebKit

protocol AboutViewControllerDelegate: AnyObject {
    func aboutViewControllerDidFinish(_ controller: AboutViewController)
}

/// The project's site, inside the app. Every link stays in this web view;
/// nothing is handed to Safari.
final class AboutViewController: UIViewController, WKNavigationDelegate, WKUIDelegate {

    /// The one place the About address lives. When the site moves from the
    /// beta host to vori.dev, change this line and nothing else.
    static let aboutURL = URL(string: "https://ginu.ai")!

    weak var delegate: AboutViewControllerDelegate?

    private let webView = WKWebView(frame: .zero, configuration: WKWebViewConfiguration())
    private let loader = PageLoaderView(warm: true)

    override func viewDidLoad() {
        super.viewDidLoad()
        overrideUserInterfaceStyle = .dark
        GinuTheme.installGlow(in: self)

        let back = GinuTheme.backButton { back in
            back.setTitle("‹ Back", for: .normal)
            back.titleLabel?.font = UIFont.systemFont(ofSize: 17, weight: .regular)
            back.setTitleColor(GinuTheme.cream, for: .normal)
            back.contentEdgeInsets = UIEdgeInsets(top: 0, left: 16, bottom: 0, right: 16)
        }
        back.addTarget(self, action: #selector(backTapped), for: .touchUpInside)

        webView.translatesAutoresizingMaskIntoConstraints = false
        webView.isOpaque = false
        webView.backgroundColor = .clear
        webView.scrollView.backgroundColor = .clear
        webView.navigationDelegate = self
        webView.uiDelegate = self

        view.addSubview(back)
        view.addSubview(webView)
        NSLayoutConstraint.activate([
            back.leadingAnchor.constraint(equalTo: view.leadingAnchor, constant: GinuTheme.backLeading(legacy: 0)),
            back.topAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor),
            back.heightAnchor.constraint(equalToConstant: 44),
            webView.topAnchor.constraint(equalTo: back.bottomAnchor),
            webView.leadingAnchor.constraint(equalTo: view.leadingAnchor),
            webView.trailingAnchor.constraint(equalTo: view.trailingAnchor),
            webView.bottomAnchor.constraint(equalTo: view.bottomAnchor),
        ])
        loader.attach(to: webView)
        view.bringSubviewToFront(back)  // the loader covers the whole screen; Back stays tappable above it
        loader.onRetry = { [weak self] in self?.load() }
        load()
    }

    private func load() {
        loader.begin()
        #if DEBUG
        // Screenshot hook: hold the loading state indefinitely.
        if ProcessInfo.processInfo.arguments.contains("--hold-about-loader") { return }
        #endif
        webView.load(URLRequest(url: Self.aboutURL))
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) { loader.finish() }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        loader.fail()
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        loader.fail()
    }

    // A link followed inside the page starts a new load: show the loader again.
    func webView(_ webView: WKWebView, didStartProvisionalNavigation navigation: WKNavigation!) {
        loader.begin()
    }

    override var preferredStatusBarStyle: UIStatusBarStyle { .lightContent }

    @objc private func backTapped() { delegate?.aboutViewControllerDidFinish(self) }

    // A link that asks for a new window (target=_blank) loads here instead.
    func webView(_ webView: WKWebView,
                 createWebViewWith configuration: WKWebViewConfiguration,
                 for navigationAction: WKNavigationAction,
                 windowFeatures: WKWindowFeatures) -> WKWebView? {
        if navigationAction.targetFrame == nil {
            webView.load(navigationAction.request)
        }
        return nil
    }
}
