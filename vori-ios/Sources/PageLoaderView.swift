import UIKit
import WebKit

/// What a web view shows between "started loading" and "first paint": the
/// Ginu lockup (face + wordmark), pulsing, over the app's dark ground, with a thin progress bar.
/// If the load fails it becomes one line and a Retry button, never a blank
/// screen. Shared by About and the paired session; vori-android has the same
/// thing as `PageLoader` — change them together.
final class PageLoaderView: UIView {

    /// Called by the Retry button. Whoever owns the web view reloads it.
    var onRetry: (() -> Void)?

    private var mark = UIImageView(image: UIImage(named: "GinuLockup"))
    private var markSize = CGSize(width: 224, height: 60)
    private let warm: Bool
    private let bar = UIView()
    private let spinner = UIActivityIndicatorView(style: .large)
    private var barWidth: NSLayoutConstraint!
    private let message = UILabel()
    private let retry = GinuTheme.button("Retry", primary: false)
    private var progressObservation: NSKeyValueObservation?
    private weak var webView: WKWebView?

    /// `warm` covers the whole screen with the home carousel's backdrop (photo melting into its
    /// accent colour) and sits the Ginu face low, on the solid accent, with a spinner just under it, instead of the dark ground and lockup.
    init(warm: Bool = false) {
        self.warm = warm
        if warm {
            mark = UIImageView(image: UIImage(named: "GinuFace"))
            markSize = CGSize(width: 140, height: 140 * 225 / 672)
        }
        super.init(frame: .zero)
        backgroundColor = warm ? .clear : GinuTheme.launchGround
        if warm {
            let backdrop = CarouselView(backdropOnlyStartingAt: CarouselView.lastShown)
            backdrop.translatesAutoresizingMaskIntoConstraints = false
            backdrop.isUserInteractionEnabled = false
            addSubview(backdrop)
            NSLayoutConstraint.activate([
                backdrop.topAnchor.constraint(equalTo: topAnchor),
                backdrop.bottomAnchor.constraint(equalTo: bottomAnchor),
                backdrop.leadingAnchor.constraint(equalTo: leadingAnchor),
                backdrop.trailingAnchor.constraint(equalTo: trailingAnchor),
            ])
        }
        buildInterface()
    }

    required init?(coder: NSCoder) { fatalError("not used") }

    /// Covers `webView` exactly (a sibling above it) and follows its progress.
    func attach(to webView: WKWebView) {
        guard let parent = webView.superview else { return }
        self.webView = webView
        translatesAutoresizingMaskIntoConstraints = false
        parent.addSubview(self)
        // Warm: the whole screen, edge to edge, behind whatever chrome the owner re-raises.
        let top = warm ? parent.topAnchor : webView.topAnchor
        NSLayoutConstraint.activate([
            topAnchor.constraint(equalTo: top),
            bottomAnchor.constraint(equalTo: warm ? parent.bottomAnchor : webView.bottomAnchor),
            leadingAnchor.constraint(equalTo: webView.leadingAnchor),
            trailingAnchor.constraint(equalTo: webView.trailingAnchor),
        ])
        progressObservation = webView.observe(\.estimatedProgress, options: [.new]) { [weak self] view, _ in
            self?.setProgress(view.estimatedProgress)
        }
    }

    /// Show the loader — call when a load starts (or restarts).
    func begin() {
        layer.removeAllAnimations()
        alpha = 1
        isHidden = false
        isUserInteractionEnabled = true
        message.isHidden = true
        retry.isHidden = true
        mark.isHidden = false
        spinner.startAnimating()
        bar.superview?.isHidden = false
        setProgress(0)
        startPulse()
    }

    /// The page has painted: fade out quickly (instantly under Reduce Motion).
    func finish() {
        guard !isHidden else { return }
        mark.layer.removeAllAnimations()
        spinner.stopAnimating()
        isUserInteractionEnabled = false
        let done = { [weak self] in
            self?.isHidden = true
            self?.alpha = 1
        }
        if UIAccessibility.isReduceMotionEnabled {
            done()
        } else {
            UIView.animate(withDuration: 0.2, delay: 0, options: [.curveEaseOut, .beginFromCurrentState],
                           animations: { self.alpha = 0 },
                           completion: { finished in if finished { done() } })
        }
    }

    /// The load failed: one line and Retry in place of the mark.
    func fail() {
        layer.removeAllAnimations()
        alpha = 1
        isHidden = false
        isUserInteractionEnabled = true
        mark.layer.removeAllAnimations()
        mark.isHidden = true
        spinner.stopAnimating()
        bar.superview?.isHidden = true
        message.isHidden = false
        retry.isHidden = false
    }

    private func setProgress(_ fraction: Double) {
        guard let track = bar.superview else { return }
        let clamped = CGFloat(min(max(fraction, 0), 1))
        barWidth.isActive = false
        barWidth = bar.widthAnchor.constraint(equalTo: track.widthAnchor, multiplier: max(clamped, 0.001))
        barWidth.isActive = true
        if UIAccessibility.isReduceMotionEnabled || isHidden {
            layoutIfNeeded()
        } else {
            UIView.animate(withDuration: 0.15) { self.layoutIfNeeded() }
        }
    }

    private func startPulse() {
        mark.layer.removeAllAnimations()
        mark.alpha = 1
        guard !UIAccessibility.isReduceMotionEnabled else { return }
        UIView.animate(withDuration: 1.1, delay: 0,
                       options: [.repeat, .autoreverse, .curveEaseInOut, .allowUserInteraction],
                       animations: { self.mark.alpha = self.warm ? 0.8 : 0.45 })
    }

    @objc private func retryTapped() { onRetry?() }

    private func buildInterface() {
        mark.translatesAutoresizingMaskIntoConstraints = false
        mark.contentMode = .scaleAspectFit
        mark.isAccessibilityElement = false

        message.translatesAutoresizingMaskIntoConstraints = false
        message.text = "Couldn't load the website"
        message.font = UIFont.preferredFont(forTextStyle: .body)
        message.adjustsFontForContentSizeCategory = true
        message.textColor = GinuTheme.creamMuted
        message.textAlignment = .center
        message.numberOfLines = 0
        message.isHidden = true

        retry.translatesAutoresizingMaskIntoConstraints = false
        retry.isHidden = true
        retry.addTarget(self, action: #selector(retryTapped), for: .touchUpInside)

        let track = UIView()
        track.translatesAutoresizingMaskIntoConstraints = false
        track.backgroundColor = .clear
        bar.translatesAutoresizingMaskIntoConstraints = false
        bar.backgroundColor = GinuTheme.cream
        track.addSubview(bar)

        spinner.translatesAutoresizingMaskIntoConstraints = false
        spinner.color = .white
        spinner.hidesWhenStopped = true
        spinner.isHidden = !warm
        spinner.startAnimating()
        addSubview(mark)
        addSubview(spinner)
        addSubview(message)
        addSubview(retry)
        addSubview(track)

        barWidth = bar.widthAnchor.constraint(equalTo: track.widthAnchor, multiplier: 0.001)
        NSLayoutConstraint.activate([
            mark.widthAnchor.constraint(equalToConstant: markSize.width),
            mark.heightAnchor.constraint(equalToConstant: markSize.height),
            mark.centerXAnchor.constraint(equalTo: centerXAnchor),
            // Warm: low on the screen, below where the photo has finished fading into the accent.
            warm ? NSLayoutConstraint(item: mark, attribute: .centerY, relatedBy: .equal,
                                      toItem: self, attribute: .bottom, multiplier: 0.74, constant: 0)
                 : mark.centerYAnchor.constraint(equalTo: centerYAnchor),
            spinner.centerXAnchor.constraint(equalTo: centerXAnchor),
            spinner.topAnchor.constraint(equalTo: mark.bottomAnchor, constant: 28),

            message.centerYAnchor.constraint(equalTo: centerYAnchor, constant: -30),
            message.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 32),
            message.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -32),
            retry.topAnchor.constraint(equalTo: message.bottomAnchor, constant: 24),
            retry.centerXAnchor.constraint(equalTo: centerXAnchor),
            retry.widthAnchor.constraint(equalToConstant: 160),

            track.topAnchor.constraint(equalTo: topAnchor),
            track.leadingAnchor.constraint(equalTo: leadingAnchor),
            track.trailingAnchor.constraint(equalTo: trailingAnchor),
            track.heightAnchor.constraint(equalToConstant: 2),
            bar.topAnchor.constraint(equalTo: track.topAnchor),
            bar.bottomAnchor.constraint(equalTo: track.bottomAnchor),
            bar.leadingAnchor.constraint(equalTo: track.leadingAnchor),
            barWidth,
        ])
    }
}
