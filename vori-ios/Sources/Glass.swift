import UIKit

/// Liquid Glass for the native chrome — and the one switch that decides whether it is drawn.
///
/// The app still targets iOS 16.4, so glass is iOS 26 only, behind `#available`. Below 26 every
/// piece keeps exactly the look it had before glass (each call site passes that look in as
/// `legacy`). On 26, Reduce Transparency or Increase Contrast turns glass off and the same
/// shapes come back with solid fills — live, the moment the setting changes.
///
/// Native chrome only. Nothing here touches the page inside a web view.
enum Glass {

    /// Glass is drawn right now: iOS 26 or later, and neither accessibility setting asks for solid.
    static var isOn: Bool {
        guard #available(iOS 26, *) else { return false }
        return !UIAccessibility.isReduceTransparencyEnabled && !UIAccessibility.isDarkerSystemColorsEnabled
    }

    /// The two settings that flip `isOn` while the app is running.
    static let settingsChanged: [Notification.Name] = [
        UIAccessibility.reduceTransparencyStatusDidChangeNotification,
        UIAccessibility.darkerSystemColorsStatusDidChangeNotification,
    ]

    /// Calls `selector` on `observer` whenever either setting changes.
    static func observe(_ observer: Any, _ selector: Selector) {
        for name in settingsChanged {
            NotificationCenter.default.addObserver(observer, selector: selector, name: name, object: nil)
        }
    }

    /// The solid stand-in's ring: the web theme's border under normal contrast, muted cream
    /// (far brighter) when Increase Contrast is on.
    static var solidStroke: UIColor {
        UIAccessibility.isDarkerSystemColorsEnabled ? GinuTheme.creamMuted : GinuTheme.borderStrong
    }
}

/// A capsule button that is glass on iOS 26 and solid when glass is off.
final class GlassButton: UIButton {

    enum Style {
        /// Cream-tinted glass, ink text: Button.tsx's `primary`, the one thing to press.
        case prominent
        /// Clear glass, cream text: everything else.
        case regular
    }

    private let style: Style
    private let title: String?
    private let symbol: String?
    private let font: UIFont

    /// - Parameters:
    ///   - symbol: an SF Symbol drawn before the title (glass and solid on iOS 26 only).
    ///   - legacy: the pre-glass look, applied once and only below iOS 26.
    init(title: String?, symbol: String? = nil, style: Style, font: UIFont,
         legacy: (UIButton) -> Void) {
        self.style = style
        self.title = title
        self.symbol = symbol
        self.font = font
        super.init(frame: .zero)
        if #available(iOS 26, *) {
            restyle()
            Glass.observe(self, #selector(restyle))
        } else {
            legacy(self)
        }
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("not used") }

    @objc private func restyle() {
        guard #available(iOS 26, *) else { return }
        var config: UIButton.Configuration
        if Glass.isOn {
            config = style == .prominent ? .prominentGlass() : .glass()
            if style == .prominent {
                tintColor = GinuTheme.cream
            }
        } else {
            config = .plain()
            config.background.backgroundColor = style == .prominent ? GinuTheme.cream : GinuTheme.launchGround
            config.background.strokeColor = style == .prominent ? nil : Glass.solidStroke
            config.background.strokeWidth = style == .prominent ? 0 : 1
        }
        config.cornerStyle = .capsule
        config.baseForegroundColor = style == .prominent ? GinuTheme.ink : GinuTheme.cream
        config.title = title
        let font = self.font
        config.titleTextAttributesTransformer = UIConfigurationTextAttributesTransformer { attributes in
            var attributes = attributes
            attributes.font = font
            return attributes
        }
        if let symbol {
            config.image = UIImage(systemName: symbol,
                                   withConfiguration: UIImage.SymbolConfiguration(font: font, scale: .small))
            config.imagePadding = 6
        }
        config.contentInsets = NSDirectionalEdgeInsets(top: 12, leading: 16, bottom: 12, trailing: 16)
        configuration = config
    }
}

/// A rounded surface that is glass on iOS 26 and solid when glass is off. Put content in
/// `contentView`. Below iOS 26 it is invisible — the content sits exactly where it did.
final class GlassPanel: UIView {

    let contentView: UIView
    private let effectView: UIVisualEffectView?
    private let capsule: Bool
    private let radius: CGFloat

    init(capsule: Bool = false, cornerRadius: CGFloat = 22) {
        self.capsule = capsule
        self.radius = cornerRadius
        if #available(iOS 26, *) {
            let effectView = UIVisualEffectView(effect: nil)
            self.effectView = effectView
            self.contentView = effectView.contentView
        } else {
            self.effectView = nil
            self.contentView = UIView()
        }
        super.init(frame: .zero)
        let host = effectView ?? contentView
        host.translatesAutoresizingMaskIntoConstraints = false
        addSubview(host)
        NSLayoutConstraint.activate([
            host.topAnchor.constraint(equalTo: topAnchor),
            host.bottomAnchor.constraint(equalTo: bottomAnchor),
            host.leadingAnchor.constraint(equalTo: leadingAnchor),
            host.trailingAnchor.constraint(equalTo: trailingAnchor),
        ])
        if #available(iOS 26, *) {
            restyle()
            Glass.observe(self, #selector(restyle))
        }
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("not used") }

    /// How far content should sit from the panel's edge: none below iOS 26, where there is no
    /// visible panel and the content must land exactly where it used to.
    static var inset: CGFloat {
        if #available(iOS 26, *) { return 16 }
        return 0
    }

    @objc private func restyle() {
        guard #available(iOS 26, *), let effectView else { return }
        effectView.cornerConfiguration = capsule ? .capsule() : .corners(radius: .fixed(radius))
        if Glass.isOn {
            effectView.effect = UIGlassEffect(style: .regular)
            effectView.backgroundColor = nil
            effectView.layer.borderWidth = 0
        } else {
            effectView.effect = nil
            effectView.backgroundColor = GinuTheme.launchGround
            effectView.layer.borderColor = Glass.solidStroke.cgColor
            effectView.layer.borderWidth = 1
        }
    }
}
