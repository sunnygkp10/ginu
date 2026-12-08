import UIKit

/// Everything the shell can do that the page cannot, on one sheet: mute,
/// the microphone source, a reload, a rescan, and the log that says where
/// the last session stopped.
final class ControlsViewController: UIViewController {

    struct State {
        let origin: String
        let nativeMicEnabled: Bool
        let micMode: String
        let buffersDelivered: Int
        let captureRate: Double
        let route: String
        let health: CaptureHealth
        let muted: Bool
    }

    var onToggleNativeMic: ((Bool) -> Void)?
    var onToggleMute: ((Bool) -> Void)?
    var onReload: (() -> Void)?
    var onRescan: (() -> Void)?

    private let state: State
    private let muteSwitch = UISwitch()
    private let nativeMicSwitch = UISwitch()
    private let logView = UITextView()

    init(state: State) {
        self.state = state
        super.init(nibName: nil, bundle: nil)
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) {
        fatalError("init(coder:) is not used — this app has no storyboards")
    }

    override func viewDidLoad() {
        super.viewDidLoad()
        overrideUserInterfaceStyle = .dark
        applyBackground()
        Glass.observe(self, #selector(applyBackground))

        let stack = UIStackView()
        stack.axis = .vertical
        stack.spacing = 14
        stack.translatesAutoresizingMaskIntoConstraints = false

        stack.addArrangedSubview(title("Ginu"))
        stack.addArrangedSubview(caption(state.origin))

        muteSwitch.isOn = state.muted
        muteSwitch.addTarget(self, action: #selector(muteChanged), for: .valueChanged)
        stack.addArrangedSubview(row(label: "Microphone muted", control: muteSwitch))

        nativeMicSwitch.isOn = state.nativeMicEnabled
        nativeMicSwitch.addTarget(self, action: #selector(nativeMicChanged), for: .valueChanged)
        stack.addArrangedSubview(row(label: "Native microphone", control: nativeMicSwitch))
        stack.addArrangedSubview(caption("Captures in the app rather than in the web view, so the microphone keeps working with the screen off. Turning it off takes effect after a reload."))

        // The honest line, first and in colour. "Source: native" was true and
        // useless: capture was native, the engine was running,
        // and not one frame reached the Mac for two whole sessions.
        let status = UILabel()
        status.text = state.health.explanation
        status.font = UIFont.preferredFont(forTextStyle: .subheadline)
        status.textColor = state.health.severity.alertColour ?? .secondaryLabel
        status.numberOfLines = 0
        stack.addArrangedSubview(status)

        let rate = state.captureRate > 0 ? "\(Int(state.captureRate)) Hz" : "—"
        stack.addArrangedSubview(caption("Source: \(state.micMode) · \(rate) · \(state.buffersDelivered) buffers sent\nRoute: \(state.route)"))

        stack.addArrangedSubview(button("Reload the session", action: #selector(reloadTapped)))
        stack.addArrangedSubview(button("Scan a new pairing code", action: #selector(rescanTapped)))
        stack.addArrangedSubview(button("Copy the log", action: #selector(copyTapped)))

        logView.translatesAutoresizingMaskIntoConstraints = false
        logView.isEditable = false
        logView.font = UIFont.monospacedSystemFont(ofSize: UIFont.preferredFont(forTextStyle: .caption1).pointSize,
                                                   weight: .regular)
        logView.textColor = UIColor(white: 0.65, alpha: 1)
        logView.backgroundColor = .clear
        logView.text = Diagnostics.dump()

        let doneFont = UIFont.preferredFont(forTextStyle: .headline)
        let done = GlassButton(title: "Done", style: .prominent, font: doneFont) { button in
            button.setTitle("Done", for: .normal)
            button.titleLabel?.font = doneFont
            button.setTitleColor(button.tintColor, for: .normal)
        }
        done.translatesAutoresizingMaskIntoConstraints = false
        done.addTarget(self, action: #selector(doneTapped), for: .touchUpInside)
        if #available(iOS 26, *) {
            // The medium detent is too short for everything on this sheet; pinning Done's height
            // makes the squeeze land on the log, never on the one button that closes it.
            NSLayoutConstraint.activate([
                done.heightAnchor.constraint(equalToConstant: 48),
                done.widthAnchor.constraint(greaterThanOrEqualToConstant: 160),
            ])
            done.setContentCompressionResistancePriority(.required, for: .vertical)
        }

        view.addSubview(stack)
        view.addSubview(logView)
        view.addSubview(done)

        NSLayoutConstraint.activate([
            stack.topAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor, constant: 24),
            stack.leadingAnchor.constraint(equalTo: view.leadingAnchor, constant: 20),
            stack.trailingAnchor.constraint(equalTo: view.trailingAnchor, constant: -20),

            logView.topAnchor.constraint(equalTo: stack.bottomAnchor, constant: 16),
            logView.leadingAnchor.constraint(equalTo: view.leadingAnchor, constant: 16),
            logView.trailingAnchor.constraint(equalTo: view.trailingAnchor, constant: -16),
            logView.bottomAnchor.constraint(equalTo: done.topAnchor, constant: -8),

            done.centerXAnchor.constraint(equalTo: view.centerXAnchor),
            done.bottomAnchor.constraint(equalTo: view.safeAreaLayoutGuide.bottomAnchor, constant: -12),
        ])
    }

    override func viewDidAppear(_ animated: Bool) {
        super.viewDidAppear(animated)
        // Newest lines are at the bottom, which is where the interesting
        // ones are.
        let end = NSRange(location: max(0, (logView.text as NSString).length - 1), length: 1)
        logView.scrollRangeToVisible(end)
    }

    // MARK: - pieces

    private func title(_ text: String) -> UILabel {
        let label = UILabel()
        label.text = text
        label.font = UIFont.preferredFont(forTextStyle: .title2)
        label.textColor = .label
        return label
    }

    private func caption(_ text: String) -> UILabel {
        let label = UILabel()
        label.text = text
        label.font = UIFont.preferredFont(forTextStyle: .footnote)
        label.textColor = .secondaryLabel
        label.numberOfLines = 0
        return label
    }

    private func row(label text: String, control: UIView) -> UIView {
        let row = UIStackView()
        row.axis = .horizontal
        row.alignment = .center
        let label = UILabel()
        label.text = text
        label.font = UIFont.preferredFont(forTextStyle: .body)
        label.textColor = .label
        row.addArrangedSubview(label)
        row.addArrangedSubview(UIView())
        row.addArrangedSubview(control)
        return row
    }

    /// Plain text rows, glass or not: the sheet is already glass on iOS 26, and glass on glass
    /// only blurs the row it was meant to mark.
    private func button(_ text: String, action: Selector) -> UIButton {
        let button = UIButton(type: .system)
        button.setTitle(text, for: .normal)
        button.titleLabel?.font = UIFont.preferredFont(forTextStyle: .body)
        button.contentHorizontalAlignment = .leading
        button.addTarget(self, action: action, for: .touchUpInside)
        return button
    }

    /// On iOS 26 the sheet is the system's own glass, which only shows through a clear view;
    /// with glass off (below 26, Reduce Transparency, Increase Contrast) it is solid.
    @objc private func applyBackground() {
        view.backgroundColor = Glass.isOn ? .clear : .systemBackground
    }

    // MARK: - actions

    @objc private func muteChanged() {
        onToggleMute?(muteSwitch.isOn)
    }

    @objc private func nativeMicChanged() {
        onToggleNativeMic?(nativeMicSwitch.isOn)
    }

    @objc private func reloadTapped() {
        dismiss(animated: true) { [weak self] in self?.onReload?() }
    }

    @objc private func rescanTapped() {
        let confirm = UIAlertController(
            title: "Scan a new code?",
            message: "This forgets the current pairing. You will need the QR code and passcode from your computer.",
            preferredStyle: .alert)
        confirm.addAction(UIAlertAction(title: "Cancel", style: .cancel))
        confirm.addAction(UIAlertAction(title: "Scan", style: .destructive) { [weak self] _ in
            self?.dismiss(animated: true) { self?.onRescan?() }
        })
        present(confirm, animated: true)
    }

    @objc private func copyTapped() {
        UIPasteboard.general.string = Diagnostics.dump()
    }

    @objc private func doneTapped() {
        dismiss(animated: true)
    }
}
