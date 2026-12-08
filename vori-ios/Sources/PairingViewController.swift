import AVFoundation
import UIKit

protocol PairingViewControllerDelegate: AnyObject {
    func pairingViewController(_ controller: PairingViewController, didPair pairing: Pairing)
    /// The person backed out without pairing.
    func pairingViewControllerDidCancel(_ controller: PairingViewController)
}

/// Pairing, once.
///
/// The Mac prints a QR of `https://remote.ginu.ai/r/<token>`
/// (`vori/remote/controller.py:pairing_url`). This reads it natively rather
/// than inside the web view, because a scanner that lives in the page cannot
/// run before the page can be reached — and because a native camera is one
/// permission prompt instead of two.
///
/// There is a typed fallback under the scanner. A camera that will not focus
/// at seven in the morning should not be the thing that ends a commute.
final class PairingViewController: UIViewController {

    weak var delegate: PairingViewControllerDelegate?

    private let session = AVCaptureSession()
    private let sessionQueue = DispatchQueue(label: "ai.ginu.ios.capture")
    private var preview: AVCaptureVideoPreviewLayer?
    private var handled = false

    private let status = UILabel()
    private let manualField = UITextField()
    // Glass over the live camera on iOS 26; below it, the plain controls this screen always had.
    private let statusPanel = GlassPanel()
    private let fieldPanel = GlassPanel(capsule: true)
    private let manualButton = GlassButton(title: "Paste the link instead", symbol: "doc.on.clipboard", style: .regular,
                                           font: UIFont.preferredFont(forTextStyle: .subheadline)) { button in
        button.setTitle("Paste the link instead", for: .normal)
        button.titleLabel?.font = UIFont.preferredFont(forTextStyle: .subheadline)
        button.setTitleColor(button.tintColor, for: .normal)
    }
    private let connectButton = GlassButton(title: "Pair this phone", style: .prominent,
                                            font: UIFont.preferredFont(forTextStyle: .headline)) { button in
        button.setTitle("Pair this phone", for: .normal)
        button.titleLabel?.font = UIFont.preferredFont(forTextStyle: .headline)
        button.setTitleColor(button.tintColor, for: .normal)
    }
    private let cancelButton = GinuTheme.backButton { button in
        button.setTitle("‹ Back", for: .normal)
        button.titleLabel?.font = UIFont.preferredFont(forTextStyle: .body)
        button.setTitleColor(.white, for: .normal)
    }

    override func viewDidLoad() {
        super.viewDidLoad()
        overrideUserInterfaceStyle = .dark
        GinuTheme.installGround(in: self)
        buildInterface()
        requestCamera()
    }

    override func viewWillAppear(_ animated: Bool) {
        super.viewWillAppear(animated)
        handled = false
        startIfPossible()
    }

    override func viewDidDisappear(_ animated: Bool) {
        super.viewDidDisappear(animated)
        sessionQueue.async { [weak self] in
            guard let self = self, self.session.isRunning else { return }
            self.session.stopRunning()
        }
    }

    override func viewDidLayoutSubviews() {
        super.viewDidLayoutSubviews()
        preview?.frame = view.bounds
    }

    // MARK: - interface

    private func buildInterface() {
        let glass: Bool
        if #available(iOS 26, *) { glass = true } else { glass = false }
        let inset = GlassPanel.inset

        statusPanel.translatesAutoresizingMaskIntoConstraints = false
        status.translatesAutoresizingMaskIntoConstraints = false
        status.text = "Point the camera at the pairing code on your computer."
        status.textColor = .white
        status.font = UIFont.preferredFont(forTextStyle: .body)
        status.textAlignment = .center
        status.numberOfLines = 0
        statusPanel.contentView.addSubview(status)

        manualButton.translatesAutoresizingMaskIntoConstraints = false
        manualButton.addTarget(self, action: #selector(pasteTapped), for: .touchUpInside)

        fieldPanel.translatesAutoresizingMaskIntoConstraints = false
        fieldPanel.isHidden = true
        manualField.translatesAutoresizingMaskIntoConstraints = false
        manualField.placeholder = "https://remote.ginu.ai/r/…"
        // Inside a glass capsule the field draws no box of its own.
        manualField.borderStyle = glass ? .none : .roundedRect
        manualField.textColor = glass ? GinuTheme.cream : nil
        manualField.autocapitalizationType = .none
        manualField.autocorrectionType = .no
        manualField.keyboardType = .URL
        manualField.delegate = self
        fieldPanel.contentView.addSubview(manualField)

        connectButton.translatesAutoresizingMaskIntoConstraints = false
        connectButton.isHidden = true
        connectButton.addTarget(self, action: #selector(connectTapped), for: .touchUpInside)

        cancelButton.addTarget(self, action: #selector(cancelTapped), for: .touchUpInside)

        view.addSubview(statusPanel)
        view.addSubview(cancelButton)
        view.addSubview(fieldPanel)
        view.addSubview(connectButton)
        view.addSubview(manualButton)

        // Glass controls are capsules with a real height; the pre-26 text buttons size themselves.
        if glass {
            NSLayoutConstraint.activate([
                fieldPanel.heightAnchor.constraint(equalToConstant: 48),
                connectButton.heightAnchor.constraint(equalToConstant: 48),
                connectButton.widthAnchor.constraint(greaterThanOrEqualToConstant: 160),
                manualButton.heightAnchor.constraint(equalToConstant: 44),
            ])
        }

        NSLayoutConstraint.activate([
            statusPanel.leadingAnchor.constraint(equalTo: view.leadingAnchor, constant: 24 - inset / 2),
            statusPanel.trailingAnchor.constraint(equalTo: view.trailingAnchor, constant: -(24 - inset / 2)),
            status.topAnchor.constraint(equalTo: statusPanel.contentView.topAnchor, constant: inset),
            status.bottomAnchor.constraint(equalTo: statusPanel.contentView.bottomAnchor, constant: -inset),
            status.leadingAnchor.constraint(equalTo: statusPanel.contentView.leadingAnchor, constant: inset / 2),
            status.trailingAnchor.constraint(equalTo: statusPanel.contentView.trailingAnchor, constant: -inset / 2),

            cancelButton.leadingAnchor.constraint(equalTo: view.leadingAnchor, constant: 16),
            cancelButton.topAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor, constant: 4),
            cancelButton.heightAnchor.constraint(equalToConstant: 44),

            statusPanel.topAnchor.constraint(equalTo: cancelButton.bottomAnchor, constant: 16),

            fieldPanel.leadingAnchor.constraint(equalTo: view.leadingAnchor, constant: 24),
            fieldPanel.trailingAnchor.constraint(equalTo: view.trailingAnchor, constant: -24),
            fieldPanel.bottomAnchor.constraint(equalTo: connectButton.topAnchor, constant: -12),
            manualField.topAnchor.constraint(equalTo: fieldPanel.contentView.topAnchor),
            manualField.bottomAnchor.constraint(equalTo: fieldPanel.contentView.bottomAnchor),
            manualField.leadingAnchor.constraint(equalTo: fieldPanel.contentView.leadingAnchor, constant: inset * 1.25),
            manualField.trailingAnchor.constraint(equalTo: fieldPanel.contentView.trailingAnchor, constant: -inset * 1.25),

            connectButton.centerXAnchor.constraint(equalTo: view.centerXAnchor),
            connectButton.bottomAnchor.constraint(equalTo: manualButton.topAnchor, constant: -16),

            manualButton.centerXAnchor.constraint(equalTo: view.centerXAnchor),
            manualButton.bottomAnchor.constraint(equalTo: view.safeAreaLayoutGuide.bottomAnchor, constant: -24),
        ])
    }

    @objc private func cancelTapped() {
        manualField.resignFirstResponder()
        delegate?.pairingViewControllerDidCancel(self)
    }

    /// Reads the link from the clipboard. A good link pairs at once; anything else opens the field
    /// with what was copied, so it can be fixed by hand.
    @objc private func pasteTapped() {
        let copied = UIPasteboard.general.string?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        if PairingStore.parse(copied) != nil {
            accept(copied, source: "pasted")
            return
        }
        showManualEntry()
        manualField.text = copied
        status.text = copied.isEmpty
            ? "The clipboard is empty. Copy the link on your computer, then paste it here."
            : "That is not a Ginu pairing link. Try the code on your computer's screen."
    }

    @objc private func showManualEntry() {
        fieldPanel.isHidden = false
        connectButton.isHidden = false
        manualField.becomeFirstResponder()
    }

    @objc private func connectTapped() {
        accept(manualField.text ?? "", source: "typed")
    }

    // MARK: - camera

    private func requestCamera() {
        switch AVCaptureDevice.authorizationStatus(for: .video) {
        case .authorized:
            configureCamera()
        case .notDetermined:
            AVCaptureDevice.requestAccess(for: .video) { [weak self] granted in
                DispatchQueue.main.async {
                    if granted {
                        self?.configureCamera()
                    } else {
                        self?.cameraUnavailable("Ginu needs the camera to read the pairing code.")
                    }
                }
            }
        default:
            cameraUnavailable("Camera access is off for Ginu. Turn it on in Settings, or paste the link.")
        }
    }

    private func cameraUnavailable(_ message: String) {
        Diagnostics.log("camera unavailable: \(message)")
        status.text = message
        showManualEntry()
    }

    private func configureCamera() {
        guard let device = AVCaptureDevice.default(for: .video) else {
            cameraUnavailable("No camera on this device. Paste the link instead.")
            return
        }
        let input: AVCaptureDeviceInput
        do {
            input = try AVCaptureDeviceInput(device: device)
        } catch {
            cameraUnavailable("The camera could not be opened. Paste the link instead.")
            return
        }

        session.beginConfiguration()
        guard session.canAddInput(input) else {
            session.commitConfiguration()
            cameraUnavailable("The camera could not be opened. Paste the link instead.")
            return
        }
        session.addInput(input)

        let output = AVCaptureMetadataOutput()
        guard session.canAddOutput(output) else {
            session.commitConfiguration()
            cameraUnavailable("This device cannot scan codes. Paste the link instead.")
            return
        }
        session.addOutput(output)
        output.setMetadataObjectsDelegate(self, queue: DispatchQueue.main)
        // Only valid once the output belongs to the session.
        output.metadataObjectTypes = [.qr]
        session.commitConfiguration()

        let layer = AVCaptureVideoPreviewLayer(session: session)
        layer.videoGravity = .resizeAspectFill
        layer.frame = view.bounds
        view.layer.insertSublayer(layer, at: 0)
        preview = layer

        startIfPossible()
    }

    private func startIfPossible() {
        guard preview != nil else { return }
        sessionQueue.async { [weak self] in
            guard let self = self, !self.session.isRunning else { return }
            self.session.startRunning()
        }
    }

    // MARK: - accepting a code

    private func accept(_ raw: String, source: String) {
        guard !handled else { return }
        guard let pairing = PairingStore.parse(raw) else {
            Diagnostics.log("ignored an unreadable \(source) code")
            status.text = "That is not a Ginu pairing link. Try the code on your computer's screen."
            return
        }
        handled = true
        Diagnostics.log("paired from \(source): \(pairing.origin.absoluteString)")
        PairingStore.save(pairing)
        manualField.resignFirstResponder()
        delegate?.pairingViewController(self, didPair: pairing)
    }
}

// MARK: - AVCaptureMetadataOutputObjectsDelegate

extension PairingViewController: AVCaptureMetadataOutputObjectsDelegate {

    func metadataOutput(_ output: AVCaptureMetadataOutput,
                        didOutput metadataObjects: [AVMetadataObject],
                        from connection: AVCaptureConnection) {
        guard !handled,
              let object = metadataObjects.first as? AVMetadataMachineReadableCodeObject,
              object.type == .qr,
              let value = object.stringValue else { return }
        UINotificationFeedbackGenerator().notificationOccurred(.success)
        accept(value, source: "scan")
    }
}

// MARK: - UITextFieldDelegate

extension PairingViewController: UITextFieldDelegate {

    func textFieldShouldReturn(_ textField: UITextField) -> Bool {
        connectTapped()
        return true
    }
}
