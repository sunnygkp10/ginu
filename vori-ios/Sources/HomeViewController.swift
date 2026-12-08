import UIKit

protocol HomeViewControllerDelegate: AnyObject {
    func homeViewControllerDidChooseConnect(_ controller: HomeViewController)
    func homeViewControllerDidChooseAbout(_ controller: HomeViewController)
}

/// Where an unpaired phone lands: a slow photo carousel, the face, one line,
/// and two ways on. Designed (402x874pt reference).
/// The same screen as vori-android's `HomeActivity` — change them together.
final class HomeViewController: UIViewController {

    weak var delegate: HomeViewControllerDelegate?

    private let carousel = CarouselView()
    private let lede = UILabel()

    override func viewDidLoad() {
        super.viewDidLoad()
        overrideUserInterfaceStyle = .dark
        view.backgroundColor = GinuTheme.ink
        buildInterface()
    }

    override func viewDidAppear(_ animated: Bool) {
        super.viewDidAppear(animated)
        carousel.startAutoAdvance()
    }

    override func viewWillDisappear(_ animated: Bool) {
        super.viewWillDisappear(animated)
        carousel.stopAutoAdvance()
    }

    override var preferredStatusBarStyle: UIStatusBarStyle { .lightContent }

    private func buildInterface() {
        carousel.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(carousel)

        let mark = UIImageView(image: UIImage(named: "GinuFace"))
        mark.translatesAutoresizingMaskIntoConstraints = false
        mark.contentMode = .scaleAspectFit
        mark.accessibilityLabel = "Ginu"
        mark.isAccessibilityElement = true
        mark.accessibilityTraits = .image

        let ledeFont = UIFontMetrics(forTextStyle: .callout).scaledFont(for: .systemFont(ofSize: 15.5))
        let ledeStyle = NSMutableParagraphStyle()
        ledeStyle.alignment = .center
        ledeStyle.lineHeightMultiple = 1.25
        lede.attributedText = NSAttributedString(
            string: "Pair with Ginu on your computer and keep the conversation going, even with the screen off.",
            attributes: [.font: ledeFont, .paragraphStyle: ledeStyle])
        lede.adjustsFontForContentSizeCategory = true
        lede.textColor = UIColor(red: 0xA9 / 255, green: 0xB1 / 255, blue: 0xAC / 255, alpha: 1)
        lede.textAlignment = .center
        lede.numberOfLines = 0

        let connect = GlassButton(title: "Pair this phone", symbol: "qrcode.viewfinder", style: .prominent,
                                  font: .systemFont(ofSize: 17, weight: .semibold)) { button in
            button.setTitle("Pair this phone", for: .normal)
            button.titleLabel?.font = .systemFont(ofSize: 17, weight: .semibold)
            button.setTitleColor(GinuTheme.ink, for: .normal)
            button.backgroundColor = GinuTheme.cream
            button.layer.cornerRadius = 28
        }
        connect.heightAnchor.constraint(equalToConstant: 56).isActive = true
        connect.addTarget(self, action: #selector(connectTapped), for: .touchUpInside)

        let about = UIButton(type: .system)
        var config = UIButton.Configuration.plain()
        config.title = "About Ginu"
        config.image = UIImage(systemName: "info.circle")
        config.imagePadding = 8
        config.baseForegroundColor = UIColor(red: 0xCF / 255, green: 0xD8 / 255, blue: 0xD2 / 255, alpha: 1)
        config.titleTextAttributesTransformer = UIConfigurationTextAttributesTransformer { attrs in
            var attrs = attrs
            attrs.font = UIFontMetrics(forTextStyle: .body).scaledFont(for: .systemFont(ofSize: 16, weight: .medium))
            return attrs
        }
        about.configuration = config
        about.heightAnchor.constraint(greaterThanOrEqualToConstant: 44).isActive = true
        about.addTarget(self, action: #selector(aboutTapped), for: .touchUpInside)

        let markRow = UIView()
        markRow.addSubview(mark)
        let ledeRow = UIView()
        lede.translatesAutoresizingMaskIntoConstraints = false
        ledeRow.addSubview(lede)
        let stack = UIStackView(arrangedSubviews: [markRow, ledeRow, connect, about])
        stack.translatesAutoresizingMaskIntoConstraints = false
        stack.axis = .vertical
        stack.alignment = .fill
        stack.spacing = 20
        stack.setCustomSpacing(31, after: markRow)
        stack.setCustomSpacing(44, after: ledeRow)
        stack.setCustomSpacing(6, after: connect)
        view.addSubview(stack)

        // The photo is 540pt of the 874pt reference screen.
        let photoBottom = carousel.photoBottomGuide
        NSLayoutConstraint.activate([
            carousel.topAnchor.constraint(equalTo: view.topAnchor),
            carousel.leadingAnchor.constraint(equalTo: view.leadingAnchor),
            carousel.trailingAnchor.constraint(equalTo: view.trailingAnchor),
            carousel.bottomAnchor.constraint(equalTo: view.bottomAnchor),
            mark.heightAnchor.constraint(equalTo: mark.widthAnchor, multiplier: 1685.0 / 5036.0),
            mark.widthAnchor.constraint(equalToConstant: 112),
            stack.leadingAnchor.constraint(equalTo: view.leadingAnchor, constant: 20),
            stack.trailingAnchor.constraint(equalTo: view.trailingAnchor, constant: -20),
            stack.bottomAnchor.constraint(equalTo: view.safeAreaLayoutGuide.bottomAnchor, constant: -12),
        ])
        // Content may rise into the photo's fade at large text sizes rather than squeeze.
        let clearOfPhoto = stack.topAnchor.constraint(greaterThanOrEqualTo: photoBottom.bottomAnchor, constant: -40)
        clearOfPhoto.priority = .defaultLow
        clearOfPhoto.isActive = true
        NSLayoutConstraint.activate([
            mark.topAnchor.constraint(equalTo: markRow.topAnchor),
            mark.bottomAnchor.constraint(equalTo: markRow.bottomAnchor),
            mark.centerXAnchor.constraint(equalTo: markRow.centerXAnchor),
            lede.topAnchor.constraint(equalTo: ledeRow.topAnchor),
            lede.bottomAnchor.constraint(equalTo: ledeRow.bottomAnchor),
            lede.leadingAnchor.constraint(equalTo: ledeRow.leadingAnchor, constant: 36),  // narrow enough to wrap in three even lines
            lede.trailingAnchor.constraint(equalTo: ledeRow.trailingAnchor, constant: -36),
        ])
    }

    override func viewDidLayoutSubviews() {
        super.viewDidLayoutSubviews()
        // The label sits in a padded row; tell it the width it will wrap at so its height is right.
        let width = view.bounds.width - 112
        if lede.preferredMaxLayoutWidth != width {
            lede.preferredMaxLayoutWidth = width
            lede.invalidateIntrinsicContentSize()
        }
    }

    @objc private func connectTapped() { delegate?.homeViewControllerDidChooseConnect(self) }
    @objc private func aboutTapped() { delegate?.homeViewControllerDidChooseAbout(self) }
}

/// vori-web's `void` theme tokens, shared by the native screens.
enum GinuTheme {
    /// The launch screen's colour, read from the very asset the launch screen names
    /// (Info.plist `UILaunchScreen.UIColorName` = LaunchBackground), so the unpaired screens
    /// can never drift from it. Solid: no gradient.
    static let launchGround = UIColor(named: "LaunchBackground")!

    /// Paint `controller`'s view with the launch ground.
    static func installGlow(in controller: UIViewController) {
        controller.view.backgroundColor = launchGround
    }

    /// Home and pairing: the deep green-black ground with copper rising from the bottom and a
    /// faint touch in the top-left. Solid launch ground sits underneath, so there is no flash.
    static func installGround(in controller: UIViewController) {
        installGlow(in: controller)
        let ground = CopperGroundView()
        ground.translatesAutoresizingMaskIntoConstraints = false
        controller.view.insertSubview(ground, at: 0)
        NSLayoutConstraint.activate([
            ground.topAnchor.constraint(equalTo: controller.view.topAnchor),
            ground.bottomAnchor.constraint(equalTo: controller.view.bottomAnchor),
            ground.leadingAnchor.constraint(equalTo: controller.view.leadingAnchor),
            ground.trailingAnchor.constraint(equalTo: controller.view.trailingAnchor),
        ])
    }

    static let ink = UIColor(red: 5 / 255, green: 5 / 255, blue: 5 / 255, alpha: 1)
    static let cream = UIColor(red: 0xF1 / 255, green: 0xEF / 255, blue: 0xE9 / 255, alpha: 1)
    static let creamMuted = UIColor(red: 0xA3 / 255, green: 0x9E / 255, blue: 0x93 / 255, alpha: 1)
    static let borderStrong = UIColor(red: 0x3A / 255, green: 0x36 / 255, blue: 0x2E / 255, alpha: 1)

    /// Button.tsx's `primary` and `secondary`. On iOS 26 a glass capsule (cream-tinted for
    /// primary); below 26 the original solid cream / border-strong ring with 4pt corners.
    static func button(_ title: String, primary: Bool) -> UIButton {
        let font = UIFont.systemFont(ofSize: 17, weight: primary ? .semibold : .regular)
        let button = GlassButton(title: title, style: primary ? .prominent : .regular, font: font) { button in
            button.setTitle(title, for: .normal)
            button.titleLabel?.font = font
            button.setTitleColor(primary ? ink : cream, for: .normal)
            button.backgroundColor = primary ? cream : .clear
            button.layer.cornerRadius = 4
            if !primary {
                button.layer.borderWidth = 1
                button.layer.borderColor = borderStrong.cgColor
            }
        }
        button.heightAnchor.constraint(equalToConstant: 52).isActive = true
        return button
    }

    /// The floating back control on About and the scanner: a glass "‹ Back" capsule on iOS 26,
    /// and below 26 whatever plain text button the screen had (`legacy`).
    static func backButton(legacy: (UIButton) -> Void) -> UIButton {
        let button = GlassButton(title: "Back", symbol: "chevron.left", style: .regular,
                                 font: UIFont.systemFont(ofSize: 17, weight: .regular), legacy: legacy)
        button.translatesAutoresizingMaskIntoConstraints = false
        button.accessibilityLabel = "Back to home"
        return button
    }

    /// Where a back control sits from the leading edge: inset on iOS 26 so the capsule floats
    /// clear of the edge; below 26 the screen's original value.
    static func backLeading(legacy: CGFloat) -> CGFloat {
        if #available(iOS 26, *) { return 16 }
        return legacy
    }
}

/// The three copper washes of the "Linework warm" ground, from linework-warm.html: top-left,
/// a bottom wash at 58%/80%, and a wide one from the bottom-right corner. Each is an ellipse sized
/// as a fraction of the screen. Nothing sits behind the face, which stays clean green.
final class CopperGroundView: UIView {

    private struct Wash {
        let rx: CGFloat, ry: CGFloat      // radii, fraction of width / height
        let cx: CGFloat, cy: CGFloat      // centre, fraction of width / height
        let r: CGFloat, g: CGFloat, b: CGFloat, a0: CGFloat
        let inner: (CGFloat, CGFloat, CGFloat, CGFloat)  // colour at the 45% stop
        let mid: CGFloat, end: CGFloat    // where the middle stop and the fade-out fall
    }

    private static let washes: [Wash] = [
        Wash(rx: 0.70, ry: 0.26, cx: 0, cy: 0, r: 214, g: 132, b: 62, a0: 0.24,
             inner: (232, 106, 43, 0.07), mid: 0.45, end: 0.80),
        Wash(rx: 0.95, ry: 0.34, cx: 0.58, cy: 0.80, r: 214, g: 132, b: 62, a0: 0.30,
             inner: (232, 106, 43, 0.10), mid: 0.45, end: 0.78),
        Wash(rx: 1.30, ry: 0.60, cx: 1, cy: 1, r: 205, g: 128, b: 56, a0: 0.30,
             inner: (232, 106, 43, 0.10), mid: 0.42, end: 0.76),
    ]

    override init(frame: CGRect) {
        super.init(frame: frame)
        isOpaque = false
        backgroundColor = .clear
        isUserInteractionEnabled = false
        isAccessibilityElement = false
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("not used") }

    override func draw(_ rect: CGRect) {
        guard let ctx = UIGraphicsGetCurrentContext() else { return }
        let space = CGColorSpaceCreateDeviceRGB()
        func color(_ r: CGFloat, _ g: CGFloat, _ b: CGFloat, _ a: CGFloat) -> CGColor {
            CGColor(colorSpace: space, components: [r / 255, g / 255, b / 255, a])!
        }
        for w in Self.washes {
            let colors = [color(w.r, w.g, w.b, w.a0),
                          color(w.inner.0, w.inner.1, w.inner.2, w.inner.3),
                          color(w.inner.0, w.inner.1, w.inner.2, 0)] as CFArray
            guard let gradient = CGGradient(colorsSpace: space, colors: colors,
                                            locations: [0, w.mid, w.end]) else { continue }
            ctx.saveGState()
            // A unit circle stretched into the ellipse.
            ctx.translateBy(x: w.cx * bounds.width, y: w.cy * bounds.height)
            ctx.scaleBy(x: w.rx * bounds.width, y: w.ry * bounds.height)
            ctx.drawRadialGradient(gradient, startCenter: .zero, startRadius: 0,
                                   endCenter: .zero, endRadius: 1, options: [])
            ctx.restoreGState()
        }
    }

    override func layoutSubviews() {
        super.layoutSubviews()
        setNeedsDisplay()
    }
}
