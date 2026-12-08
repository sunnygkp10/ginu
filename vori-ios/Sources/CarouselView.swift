import UIKit

/// The home screen's photo carousel: four full-bleed photos that crossfade slowly, each melting into
/// the bottom of the screen through a blurred, darkened copy of itself so the whole screen takes on
/// the photo's colour. Caption and page dots sit at the fade. From carousel-r4b.html.
final class CarouselView: UIView {

    private struct Slide {
        let image: String
        let caption: String
        let description: String
    }

    private static let slides = [
        Slide(image: "Carousel-desk", caption: "Your team, hands free.", description: "A person at a desk at dusk"),
        Slide(image: "Carousel-sea", caption: "Keep working on a walk.", description: "A person walking by the sea"),
        Slide(image: "Carousel-kitchen", caption: "Work while you cook.", description: "A person cooking in a kitchen in the evening"),
        Slide(image: "Carousel-garden", caption: "Work from the garden.", description: "A woman kneeling in a garden, wearing an earbud"),
    ]

    static let interval: TimeInterval = 6
    static let fade: TimeInterval = 1.4

    /// The bottom edge of the photo, which the screen lays the rest of its content below.
    let photoBottomGuide = UILayoutGuide()

    private let ambientHost = UIView()
    private let photoHost = UIView()
    private let veil = CAGradientLayer()
    private let ambientFeather = CAGradientLayer()
    private let fadeMask = CAGradientLayer()
    private var photos: [UIImageView] = []
    private var ambients: [UIView] = []
    private var captions: [UILabel] = []
    private var dots: [UIView] = []
    private var dotWidths: [NSLayoutConstraint] = []
    private var timer: Timer?
    private var current = 0
    private var started = false

    private var reduceMotion: Bool { UIAccessibility.isReduceMotionEnabled }

    /// The slide the home screen is showing, so a screen that borrows the backdrop matches it.
    private(set) static var lastShown = 0

    /// True for the bare backdrop: photo and ambient colour only, no caption, dots, swiping or timer.
    private let backdropOnly: Bool

    override init(frame: CGRect) {
        backdropOnly = false
        super.init(frame: frame)
        backgroundColor = GinuTheme.ink
        build()
    }

    /// The home screen's look without its content, frozen on the slide home last showed.
    init(backdropOnlyStartingAt index: Int = CarouselView.lastShown) {
        backdropOnly = true
        super.init(frame: .zero)
        backgroundColor = .clear
        current = index % Self.slides.count
        build()
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("not used") }

    // MARK: Build

    private func build() {
        isAccessibilityElement = !backdropOnly
        accessibilityTraits = .adjustable
        addLayoutGuide(photoBottomGuide)
        NSLayoutConstraint.activate([
            photoBottomGuide.topAnchor.constraint(equalTo: topAnchor),
            photoBottomGuide.heightAnchor.constraint(equalTo: heightAnchor, multiplier: 540.0 / 874.0),
        ])

        ambientHost.clipsToBounds = true
        // Blur feathers its own edge in CSS; here the top of the ambient box fades in by mask.
        ambientFeather.colors = [UIColor.clear, UIColor.black].map { $0.cgColor }
        ambientHost.layer.mask = ambientFeather
        photoHost.clipsToBounds = true
        addSubview(ambientHost)
        addSubview(photoHost)

        for (i, slide) in Self.slides.enumerated() {
            let image = UIImage(named: slide.image)

            let photo = UIImageView(image: image)
            photo.contentMode = .scaleAspectFill
            photo.clipsToBounds = true
            photo.alpha = i == current ? 1 : 0
            photoHost.addSubview(photo)
            photos.append(photo)

            let ambient = Self.makeAmbient(from: image)
            // A borrowed backdrop is a clear colour field, not the home's dark blur: flat warm accent.
            if backdropOnly {
                ambient.subviews.forEach { $0.isHidden = true }
                ambient.backgroundColor = UIColor(named: "LaunchCopper") ?? Self.brandCopper
            }
            ambient.alpha = i == current ? 1 : 0
            ambientHost.addSubview(ambient)
            ambients.append(ambient)
        }

        // Darkening inside the photo, then the long fade to nothing at its foot.
        veil.colors = [0.35, 0, 0, 0.25, 0.35].map { UIColor.black.withAlphaComponent($0).cgColor }
        veil.locations = [0, 0.12, 0.30, 0.60, 1.0]
        photoHost.layer.addSublayer(veil)
        fadeMask.colors = [1, 1, 0.85, 0.55, 0.25, 0.07, 0].map { UIColor.black.withAlphaComponent($0).cgColor }
        fadeMask.locations = [0, 0.22, 0.38, 0.54, 0.70, 0.84, 0.96]
        photoHost.layer.mask = fadeMask

        let captionStack = UIView()
        captionStack.translatesAutoresizingMaskIntoConstraints = false
        captionStack.isAccessibilityElement = false
        addSubview(captionStack)
        for (i, slide) in Self.slides.enumerated() {
            let label = UILabel()
            label.translatesAutoresizingMaskIntoConstraints = false
            label.text = slide.caption
            label.font = UIFontMetrics(forTextStyle: .title1).scaledFont(for: .systemFont(ofSize: 30, weight: .semibold))
            label.adjustsFontForContentSizeCategory = true
            label.textColor = .white
            label.textAlignment = .center
            label.numberOfLines = 0
            label.layer.shadowColor = UIColor.black.cgColor
            label.layer.shadowOpacity = 0.6
            label.layer.shadowRadius = 12
            label.layer.shadowOffset = CGSize(width: 0, height: 2)
            label.alpha = i == current ? 1 : 0
            captionStack.addSubview(label)
            captions.append(label)
            NSLayoutConstraint.activate([
                label.leadingAnchor.constraint(equalTo: captionStack.leadingAnchor),
                label.trailingAnchor.constraint(equalTo: captionStack.trailingAnchor),
                label.bottomAnchor.constraint(equalTo: captionStack.bottomAnchor),
                label.topAnchor.constraint(greaterThanOrEqualTo: captionStack.topAnchor),
            ])
        }

        let dotRow = UIStackView()
        dotRow.translatesAutoresizingMaskIntoConstraints = false
        dotRow.axis = .horizontal
        dotRow.spacing = 7
        dotRow.alignment = .center
        dotRow.isAccessibilityElement = false
        addSubview(dotRow)
        for i in 0..<Self.slides.count {
            let dot = UIView()
            dot.translatesAutoresizingMaskIntoConstraints = false
            dot.layer.cornerRadius = 3
            dot.heightAnchor.constraint(equalToConstant: 6).isActive = true
            let width = dot.widthAnchor.constraint(equalToConstant: i == current ? 20 : 6)
            width.isActive = true
            dot.backgroundColor = i == current ? Self.dotOn : Self.dotOff
            dotRow.addArrangedSubview(dot)
            dots.append(dot)
            dotWidths.append(width)
        }

        NSLayoutConstraint.activate([
            // Caption: 156pt above the photo's foot in the reference; dots 100pt above.
            captionStack.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 28),
            captionStack.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -28),
            captionStack.bottomAnchor.constraint(equalTo: photoBottomGuide.bottomAnchor, constant: -(540 - 384 - 33)),
            dotRow.centerXAnchor.constraint(equalTo: centerXAnchor),
            dotRow.topAnchor.constraint(equalTo: captionStack.bottomAnchor, constant: 20),
        ])

        captionStack.isHidden = backdropOnly
        dotRow.isHidden = backdropOnly
        for direction in [UISwipeGestureRecognizer.Direction.left, .right] where !backdropOnly {
            let swipe = UISwipeGestureRecognizer(target: self, action: #selector(swiped(_:)))
            swipe.direction = direction
            addGestureRecognizer(swipe)
        }

        Glass.observe(self, #selector(transparencyChanged))
        NotificationCenter.default.addObserver(self, selector: #selector(motionChanged),
                                               name: UIAccessibility.reduceMotionStatusDidChangeNotification, object: nil)
        NotificationCenter.default.addObserver(self, selector: #selector(appResumed),
                                               name: UIApplication.didBecomeActiveNotification, object: nil)
        NotificationCenter.default.addObserver(self, selector: #selector(appPaused),
                                               name: UIApplication.willResignActiveNotification, object: nil)
        if !backdropOnly { updateAccessibility() }
        applyTransparencyMode()
    }

    private static let dotOn = UIColor(red: 0xF1 / 255, green: 0xEF / 255, blue: 0xE9 / 255, alpha: 1)
    private static let dotOff = UIColor.white.withAlphaComponent(0.32)

    // MARK: Layout

    override func layoutSubviews() {
        super.layoutSubviews()
        let w = bounds.width, h = bounds.height
        let photoH = h * 540 / 874
        photoHost.frame = CGRect(x: 0, y: 0, width: w, height: photoH)
        photos.forEach { $0.frame = photoHost.bounds }
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        veil.frame = photoHost.bounds
        fadeMask.frame = photoHost.bounds
        CATransaction.commit()

        // 80pt wider each side, from 200/874 down to 80 below the foot — blur needs room to bleed.
        let top = h * 200 / 874
        ambientHost.frame = CGRect(x: -80, y: top, width: w + 160, height: h - top + 80)
        for host in ambients {
            host.frame = ambientHost.bounds
            host.subviews.forEach { $0.frame = host.bounds }  // blurred copy, then the dark wash
        }
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        ambientFeather.frame = ambientHost.bounds
        ambientFeather.startPoint = .zero
        ambientFeather.endPoint = CGPoint(x: 0, y: min(1, 60 / ambientHost.bounds.height))
        CATransaction.commit()
    }

    // MARK: Ambient layer

    /// A heavily blurred, darkened, saturated copy of the photo (blur 48, saturate 140%, brightness .42,
    /// then a dark wash), drawn small — blurring a thumbnail is the same picture, far cheaper.
    private static func makeAmbient(from image: UIImage?) -> UIView {
        let host = UIView()
        let view = UIImageView()
        view.contentMode = .scaleAspectFill
        view.clipsToBounds = true
        view.image = blurred(image)
        view.frame = host.bounds
        view.autoresizingMask = [.flexibleWidth, .flexibleHeight]
        host.addSubview(view)
        host.clipsToBounds = true
        host.transform = CGAffineTransform(scaleX: 1, y: -1)  // mirrored, as in the mockup
        let wash = WashView()
        wash.frame = host.bounds
        wash.autoresizingMask = [.flexibleWidth, .flexibleHeight]
        host.addSubview(wash)
        return host
    }

    private static let ciContext = CIContext()

    private static func blurred(_ image: UIImage?) -> UIImage? {
        guard let image, let cg = image.cgImage else { return nil }
        let small = 140.0 / CGFloat(cg.width)
        var input = CIImage(cgImage: cg).transformed(by: CGAffineTransform(scaleX: small, y: small))
        let extent = input.extent
        input = input.clampedToExtent().applyingFilter("CIGaussianBlur", parameters: [kCIInputRadiusKey: 12])
            .cropped(to: extent)
        input = input.applyingFilter("CIColorControls", parameters: [kCIInputSaturationKey: 1.4])
        input = input.applyingFilter("CIColorMatrix", parameters: [
            "inputRVector": CIVector(x: 0.3, y: 0, z: 0, w: 0),
            "inputGVector": CIVector(x: 0, y: 0.3, z: 0, w: 0),
            "inputBVector": CIVector(x: 0, y: 0, z: 0.3, w: 0),
        ])
        guard let out = ciContext.createCGImage(input, from: extent) else { return nil }
        return UIImage(cgImage: out)
    }

    /// Under Reduce Transparency the ambient layer is a flat tone sampled from the same blurred image
    /// — still shifting with each slide, but nothing translucent.
    @objc private func transparencyChanged() { applyTransparencyMode() }

    private func applyTransparencyMode() {
        let solid = UIAccessibility.isReduceTransparencyEnabled
        for host in ambients where !backdropOnly {
            guard let imageView = host.subviews.first as? UIImageView else { continue }
            if solid {
                host.backgroundColor = Self.averageColour(of: imageView.image)
                imageView.isHidden = true
            } else {
                host.backgroundColor = .clear
                imageView.isHidden = false
            }
        }
        // The caption's glow is a shadow, not a fill; with solid chrome it goes.
        captions.forEach { $0.layer.shadowOpacity = solid ? 0 : 0.6 }
    }

    /// The flat brand copper, identical to the launch screen's `LaunchCopper` asset (176/92/38), so
    /// splash -> loader has no colour jump and no slide nudges it. Fallback only if the asset is missing.
    private static let brandCopper = UIColor(red: 176.0 / 255, green: 92.0 / 255, blue: 38.0 / 255, alpha: 1)

    private static func averageColour(of image: UIImage?) -> UIColor {
        guard let ci = image?.cgImage.map({ CIImage(cgImage: $0) }) else { return GinuTheme.ink }
        let avg = ci.applyingFilter("CIAreaAverage", parameters: [kCIInputExtentKey: CIVector(cgRect: ci.extent)])
        var px = [UInt8](repeating: 0, count: 4)
        ciContext.render(avg, toBitmap: &px, rowBytes: 4, bounds: CGRect(x: 0, y: 0, width: 1, height: 1),
                         format: .RGBA8, colorSpace: CGColorSpaceCreateDeviceRGB())
        return UIColor(red: CGFloat(px[0]) / 255, green: CGFloat(px[1]) / 255, blue: CGFloat(px[2]) / 255, alpha: 1)
    }

    // MARK: Advancing

    func startAutoAdvance() {
        stopAutoAdvance()
        guard !reduceMotion, !backdropOnly else { return }
        timer = Timer.scheduledTimer(withTimeInterval: Self.interval, repeats: true) { [weak self] _ in
            guard let self else { return }
            self.show((self.current + 1) % Self.slides.count)
        }
    }

    func stopAutoAdvance() {
        timer?.invalidate()
        timer = nil
    }

    @objc private func appResumed() { if window != nil { startAutoAdvance() } }
    @objc private func appPaused() { stopAutoAdvance() }
    @objc private func motionChanged() { startAutoAdvance() }

    @objc private func swiped(_ gesture: UISwipeGestureRecognizer) {
        step(gesture.direction == .left ? 1 : -1)
    }

    private func step(_ delta: Int) {
        let n = Self.slides.count
        show((current + delta + n) % n)
        startAutoAdvance()  // a swipe restarts the 6s clock
    }

    private func show(_ index: Int) {
        guard index != current else { return }
        let from = current
        current = index
        if !backdropOnly { Self.lastShown = index }
        let apply = {
            self.photos[from].alpha = 0; self.photos[index].alpha = 1
            self.ambients[from].alpha = 0; self.ambients[index].alpha = 1
            self.captions[from].alpha = 0; self.captions[index].alpha = 1
            for (i, w) in self.dotWidths.enumerated() {
                w.constant = i == index ? 20 : 6
                self.dots[i].backgroundColor = i == index ? Self.dotOn : Self.dotOff
            }
            self.layoutIfNeeded()
        }
        if reduceMotion {
            apply()
        } else {
            UIView.animate(withDuration: Self.fade, delay: 0, options: [.curveEaseInOut, .allowUserInteraction], animations: apply)
        }
        updateAccessibility()
    }

    // MARK: VoiceOver

    private func updateAccessibility() {
        let slide = Self.slides[current]
        accessibilityLabel = "Photo \(current + 1) of \(Self.slides.count). \(slide.description)"
        accessibilityValue = slide.caption
        accessibilityHint = "Swipe up or down to change photo"
    }

    override func accessibilityIncrement() { step(1) }
    override func accessibilityDecrement() { step(-1) }

    override func didMoveToWindow() {
        super.didMoveToWindow()
        if window == nil { stopAutoAdvance() }
    }
}

/// The dark gradient laid over each ambient copy: .45 black at the top of its box, .15 at the foot.
private final class WashView: UIView {
    override class var layerClass: AnyClass { CAGradientLayer.self }
    override init(frame: CGRect) {
        super.init(frame: frame)
        isUserInteractionEnabled = false
        (layer as! CAGradientLayer).colors = [UIColor.black.withAlphaComponent(0.45).cgColor, UIColor.black.withAlphaComponent(0.15).cgColor]
    }
    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("not used") }
}
