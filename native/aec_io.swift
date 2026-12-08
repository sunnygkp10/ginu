// aec_io — full-duplex audio with Apple's echo canceller, over pipes.
//
// Why this exists: speaker mode needs acoustic echo cancellation, or the mic
// hears Kokoro and the thing interrupts itself. macOS ships a very good AEC —
// the VoiceProcessingIO unit, the same one FaceTime uses, hardware-accelerated
// on Apple Silicon. It's reachable from AVAudioEngine, but the audio tap
// callback cannot be bridged through PyObjC (it installs fine and never fires).
//
// So: this binary owns both directions of audio, and Python talks to it on pipes.
//
//   stdin   framed commands (see Tag below) — TTS audio to play, or flush
//   stdout  raw float32 mono @ 16 kHz — mic audio, echo already removed
//   stderr  log lines
//
// Crucially, playback and capture must live in the SAME engine: the canceller
// removes the echo by referencing what it is itself rendering. Playing through
// a separate path would leave it nothing to subtract.
//
// Build:  swiftc -O aec_io.swift -o aec_io

import AVFoundation
import Foundation

// MARK: - Wire protocol

enum Tag: UInt32 {
    case audio = 1          // float32 LE samples @ 24 kHz mono, to play
    case flush = 2          // stop playback immediately (barge-in)
    case ping  = 3
    case micPermission = 4  // --check-mic's answer: "granted"/"denied"/"undetermined"
}

let MIC_RATE: Double = 16_000   // what Whisper and Silero want
let TTS_RATE: Double = 24_000   // Kokoro's native rate

func log(_ s: String) {
    FileHandle.standardError.write("[aec_io] \(s)\n".data(using: .utf8)!)
}

// MARK: - Device selection
//
// Bluetooth headsets are actively hostile here. The moment the mic opens, the
// device renegotiates into a call profile and BOTH rates change underneath the
// unit mid-initialisation (48k -> 24k in, 48k -> 44.1k out), which fails with
// -10875. That constraint is real and is not being thrown away.
// What changed: this unit used to answer it by binding the
// built-in speakers ALWAYS, matching the first device whose *name* contained
// "macbook", "built-in" or "imac". Two things were wrong with that. It made
// speaker mode render to the built-in speakers whatever device the person had
// chosen — connect AirPods and vori went on talking to the room, which is the
// bug this file is being edited for — and it bound hardware by name, which
// docs/decisions/0035-entity-identity-immutable-ids.md forbids outright.
//
// So devices arrive as **CoreAudio UIDs** now, and the caller
// (`vori/platform/darwin/audio.py`) is the one that decides which device is
// appropriate: it resolves the current default pair through `DeviceChanges`
// and refuses to bring this unit up at all on a transport that cannot hold it
// (the -10875 case above). An empty argument still means "pick something
// sensible, prefer built-in" — that is no request, not a failed one. A UID
// that was supplied and does not resolve REFUSES rather than falling back to
// something wider, which is ADR 0035's rule and the difference between "the
// device you chose is gone" and silently rendering somewhere else.

func allDevices() -> [AudioDeviceID] {
    var addr = AudioObjectPropertyAddress(
        mSelector: kAudioHardwarePropertyDevices,
        mScope: kAudioObjectPropertyScopeGlobal,
        mElement: kAudioObjectPropertyElementMain)
    var size: UInt32 = 0
    guard AudioObjectGetPropertyDataSize(
        AudioObjectID(kAudioObjectSystemObject), &addr, 0, nil, &size) == noErr else { return [] }
    var ids = [AudioDeviceID](repeating: 0, count: Int(size) / MemoryLayout<AudioDeviceID>.size)
    guard AudioObjectGetPropertyData(
        AudioObjectID(kAudioObjectSystemObject), &addr, 0, nil, &size, &ids) == noErr else { return [] }
    return ids
}

func stringProperty(_ id: AudioDeviceID, _ selector: AudioObjectPropertySelector) -> String {
    var addr = AudioObjectPropertyAddress(
        mSelector: selector,
        mScope: kAudioObjectPropertyScopeGlobal,
        mElement: kAudioObjectPropertyElementMain)
    var value: CFString = "" as CFString
    var size = UInt32(MemoryLayout<CFString>.size)
    guard AudioObjectGetPropertyData(id, &addr, 0, nil, &size, &value) == noErr else { return "" }
    return value as String
}

func deviceName(_ id: AudioDeviceID) -> String {
    stringProperty(id, kAudioObjectPropertyName)
}

/// The device's stable identity — the same string `DeviceChanges` keys on
/// (`vori/platform/darwin/devices.py:device_uid`). A CoreAudio *device ID* is
/// an index into one enumeration of the table and goes stale the moment
/// AirPods connect; the UID does not, which is why it is what crosses the
/// pipe.
func deviceUID(_ id: AudioDeviceID) -> String {
    stringProperty(id, kAudioDevicePropertyDeviceUID)
}

func channelCount(_ id: AudioDeviceID, input: Bool) -> Int {
    var addr = AudioObjectPropertyAddress(
        mSelector: kAudioDevicePropertyStreamConfiguration,
        mScope: input ? kAudioDevicePropertyScopeInput : kAudioDevicePropertyScopeOutput,
        mElement: kAudioObjectPropertyElementMain)
    var size: UInt32 = 0
    guard AudioObjectGetPropertyDataSize(id, &addr, 0, nil, &size) == noErr, size > 0 else { return 0 }
    let ptr = UnsafeMutableRawPointer.allocate(byteCount: Int(size), alignment: 16)
    defer { ptr.deallocate() }
    guard AudioObjectGetPropertyData(id, &addr, 0, nil, &size, ptr) == noErr else { return 0 }
    let list = ptr.assumingMemoryBound(to: AudioBufferList.self)
    let buffers = UnsafeMutableAudioBufferListPointer(list)
    return buffers.reduce(0) { $0 + Int($1.mNumberChannels) }
}

/// Bind a device onto an IO unit's underlying AudioUnit.
///
/// This used to go through `auAudioUnit.setDeviceID`, which began failing with
/// -10851 for every device — both directions, any hardware — on macOS 26
/// (when the capture stream came up as pure zeros). The C
/// property it wraps still works, so talk to that directly. Element 0, global
/// scope: one HAL instance owns one device.
func bindDevice(_ unit: AudioUnit?, _ devID: AudioDeviceID, _ label: String) -> Bool {
    guard let unit = unit else {
        log("\(label): no underlying audio unit to bind")
        return false
    }
    var id = devID
    let err = AudioUnitSetProperty(
        unit, kAudioOutputUnitProperty_CurrentDevice,
        kAudioUnitScope_Global, 0, &id,
        UInt32(MemoryLayout<AudioDeviceID>.size))
    if err != noErr {
        log("\(label): could not bind \(deviceName(devID)) (\(err))")
        return false
    }
    return true
}

/// Resolve a device by CoreAudio UID — exact match, never a substring.
///
/// An empty `uid` is "no request": prefer built-in hardware, which is the
/// -10875-safe choice and what this unit has always done. A non-empty `uid`
/// that is not in the table answers nil, which brings the whole helper down
/// with a stated reason (ADR 0035: an id that fails to resolve refuses rather
/// than defaulting wider). The alternative — quietly binding built-in when
/// the chosen device has left — is precisely the failure that made vori speak
/// out of the MacBook speakers with AirPods in.
func findDevice(_ uid: String, input: Bool) -> AudioDeviceID? {
    let candidates = allDevices().filter { channelCount($0, input: input) > 0 }
    if !uid.isEmpty {
        if let hit = candidates.first(where: { deviceUID($0) == uid }) {
            return hit
        }
        log("no \(input ? "input" : "output") device with uid \"\(uid)\"")
        return nil
    }
    // Nothing asked for: prefer built-in over anything wireless. Still by
    // transport type rather than by name — `kAudioDevicePropertyTransportType`
    // is what "built-in" actually means, and a device called "Built-in Output"
    // from some virtual driver is not it.
    if let builtin = candidates.first(where: {
        transportType($0) == kAudioDeviceTransportTypeBuiltIn
    }) { return builtin }
    return candidates.first
}

func transportType(_ id: AudioDeviceID) -> UInt32 {
    var addr = AudioObjectPropertyAddress(
        mSelector: kAudioDevicePropertyTransportType,
        mScope: kAudioObjectPropertyScopeGlobal,
        mElement: kAudioObjectPropertyElementMain)
    var value: UInt32 = 0
    var size = UInt32(MemoryLayout<UInt32>.size)
    guard AudioObjectGetPropertyData(id, &addr, 0, nil, &size, &value) == noErr else { return 0 }
    return value
}

// MARK: - stdout writer
//
// The tap runs on a real-time thread; blocking it on a pipe write would cause
// dropouts. Buffer there, drain here.

final class StdoutWriter {
    private var pending = Data()
    private let lock = NSLock()
    private let handle = FileHandle.standardOutput

    func enqueue(_ data: Data) {
        lock.lock()
        pending.append(data)
        lock.unlock()
    }

    func run() {
        while true {
            lock.lock()
            let chunk = pending
            pending = Data()
            lock.unlock()
            if chunk.isEmpty {
                usleep(4000)
            } else {
                handle.write(chunk)
            }
        }
    }
}

// MARK: - Microphone authorisation

// Opening the audio unit does NOT raise a TCC prompt. Without an explicit
// request macOS hands back a capture stream that is all zeros — no error, no
// dialog, just silence. Ask before anything touches the hardware, and block
// until the answer comes back, so the graph never initialises against a
// microphone we were denied.
//
// The prompt can only render if an Info.plist carrying
// NSMicrophoneUsageDescription is bound into this binary; see the swiftc
// invocation in vori/aec.py.
func requestMicrophone() {
    switch AVCaptureDevice.authorizationStatus(for: .audio) {
    case .authorized:
        return
    case .denied, .restricted:
        log("microphone access denied — grant it in System Settings > Privacy & Security > Microphone")
        exit(3)
    case .notDetermined:
        log("requesting microphone access (approve the system prompt)")
        let gate = DispatchSemaphore(value: 0)
        var granted = false
        AVCaptureDevice.requestAccess(for: .audio) { ok in
            granted = ok
            gate.signal()
        }
        gate.wait()
        if !granted {
            log("microphone access refused")
            exit(3)
        }
    @unknown default:
        return
    }
}

// MARK: - Other-audio ducking
// VoiceProcessingIO ducks every OTHER app's audio while it runs, the way a
// FaceTime call quietens music. Unconfigured, that duck is "advanced ducking
// off, level Default", and Default is a real, sustained attenuation: YouTube
// in a browser played very quietly for as long as this helper lived and came
// straight back the moment it died. The iPhone path turned this
// off (`vori-ios/Sources/MicBridge.swift`); this file never got
// the same change. Echo cancellation is untouched by it — ducking only scales
// other processes' output, never what the canceller subtracts.
//
// `.min` is the lowest level the API offers; there is no "off", and Apple does
// not say whether min means zero attenuation.
//
// Every result is printed as one `ducking:` line, which
// `coreaudio_vpio._read_stderr` publishes outside DEBUG, so a session log
// shows whether the setting took. Failure is logged and survived, never fatal:
// a ducked YouTube is better than a dead microphone.

let DUCKING_LEVEL_MIN: UInt32 = 10                   // kAUVoiceIOOtherAudioDuckingLevelMin
let DUCK_NON_VOICE_AUDIO: AudioUnitPropertyID = 2102 // kAUVoiceIOProperty_DuckNonVoiceAudio

/// The configuration this helper asks for. Separate so `--check-ducking`
/// and the live path cannot drift apart.
@available(macOS 14.0, *)
func otherAudioDuckingConfig() -> AUVoiceIOOtherAudioDuckingConfiguration {
    AUVoiceIOOtherAudioDuckingConfiguration(
        mEnableAdvancedDucking: false,
        mDuckingLevel: AUVoiceIOOtherAudioDuckingLevel(rawValue: DUCKING_LEVEL_MIN)!)
}

/// Read back what the unit actually holds, as `status=… advanced=… level=…`.
func readOtherAudioDucking(_ unit: AudioUnit) -> String {
    guard #available(macOS 14.0, *) else { return "readback=unsupported" }
    var cfg = AUVoiceIOOtherAudioDuckingConfiguration()
    var size = UInt32(MemoryLayout<AUVoiceIOOtherAudioDuckingConfiguration>.size)
    let st = AudioUnitGetProperty(unit, kAUVoiceIOProperty_OtherAudioDuckingConfiguration,
                                  kAudioUnitScope_Global, 0, &cfg, &size)
    if st != noErr { return "readback_status=\(st)" }
    return "readback_status=0 advanced=\(cfg.mEnableAdvancedDucking.boolValue ? 1 : 0) "
        + "level=\(cfg.mDuckingLevel.rawValue)"
}

/// Turn other-audio ducking down to the minimum on a VoiceProcessingIO unit.
/// Must run before the unit is initialised (`engine.prepare()`); the live
/// path reads it back again once running. Returns whether the set succeeded.
@discardableResult
func disableOtherAudioDucking(_ unit: AudioUnit?, stage: String) -> Bool {
    guard let unit = unit else {
        log("ducking: stage=\(stage) route=none status=no-audio-unit")
        return false
    }
    if #available(macOS 14.0, *) {
        var cfg = otherAudioDuckingConfig()
        let st = AudioUnitSetProperty(
            unit, kAUVoiceIOProperty_OtherAudioDuckingConfiguration,
            kAudioUnitScope_Global, 0, &cfg,
            UInt32(MemoryLayout<AUVoiceIOOtherAudioDuckingConfiguration>.size))
        log("ducking: stage=\(stage) route=OtherAudioDuckingConfiguration status=\(st) "
            + readOtherAudioDucking(unit))
        return st == noErr
    }
    // Before macOS 14 the only lever is the old iOS property, which the macOS
    // SDK does not even declare — try it by number and report what happened.
    var off: UInt32 = 0
    let st = AudioUnitSetProperty(unit, DUCK_NON_VOICE_AUDIO, kAudioUnitScope_Global,
                                  0, &off, UInt32(MemoryLayout<UInt32>.size))
    log("ducking: stage=\(stage) route=DuckNonVoiceAudio status=\(st)")
    return st == noErr
}

// `--check-ducking`: build a bare VoiceProcessingIO unit, apply the same
// ducking configuration, read it back and exit. Never initialised, never
// started, never opens the mic — it asks the OS only whether it accepts and
// keeps the setting. `scripts/test_aec_ducking.py` runs it.
if CommandLine.arguments.contains("--check-ducking") {
    var desc = AudioComponentDescription(
        componentType: kAudioUnitType_Output,
        componentSubType: kAudioUnitSubType_VoiceProcessingIO,
        componentManufacturer: kAudioUnitManufacturer_Apple,
        componentFlags: 0, componentFlagsMask: 0)
    var unit: AudioUnit?
    if let comp = AudioComponentFindNext(nil, &desc) {
        AudioComponentInstanceNew(comp, &unit)
    }
    let ok = disableOtherAudioDucking(unit, stage: "check")
    if let unit = unit { AudioComponentInstanceDispose(unit) }
    exit(ok ? 0 : 1)
}

// `--check-mic`: answer authorizationStatus over the pipe as one framed
// `Tag.micPermission` message and exit, without touching AVAudioEngine or the
// hardware. This is `darwin/mic.py`'s door (platform-independence T2.4):
// `requestMicrophone()` below already reads this status, but only as a
// blocking gate on the real audio graph, reported by exit code — never as a
// query something else can ask cheaply. Only `authorizationStatus`, never
// `requestAccess`: reading this must never prompt.
if CommandLine.arguments.contains("--check-mic") {
    let payload: String
    switch AVCaptureDevice.authorizationStatus(for: .audio) {
    case .authorized: payload = "granted"
    case .denied, .restricted: payload = "denied"
    case .notDetermined: payload = "undetermined"
    @unknown default: payload = "undetermined"
    }
    let body = payload.data(using: .utf8)!
    var frame = Data()
    withUnsafeBytes(of: Tag.micPermission.rawValue.littleEndian) { frame.append(contentsOf: $0) }
    withUnsafeBytes(of: UInt32(body.count).littleEndian) { frame.append(contentsOf: $0) }
    frame.append(body)
    FileHandle.standardOutput.write(frame)
    exit(0)
}

requestMicrophone()

// MARK: - Engine

let engine = AVAudioEngine()
let player = AVAudioPlayerNode()
let writer = StdoutWriter()

let input = engine.inputNode
let output = engine.outputNode

// Pick devices BEFORE enabling voice processing, so the unit initialises against
// hardware whose sample rate won't move under it.
//   argv[1] = input device UID   ("" = auto, prefer built-in)
//   argv[2] = output device UID  ("" = auto, prefer built-in)
let args = CommandLine.arguments
let wantIn = args.count > 1 ? args[1] : ""
let wantOut = args.count > 2 ? args[2] : ""

let inDev = findDevice(wantIn, input: true)
let outDev = findDevice(wantOut, input: false)

// A UID that was asked for and is not there is fatal, not a reason to bind
// something else. `start()` on the Python side turns this into
// `AECUnavailable`, the session falls back to plain streams on the device the
// person actually chose, and nobody ends up listening to a speaker they did
// not pick. Checked before voice processing is enabled so the failure costs
// nothing.
if !wantIn.isEmpty && inDev == nil {
    log("FATAL: input device \(wantIn) is not in the CoreAudio device table")
    exit(5)
}
if !wantOut.isEmpty && outDev == nil {
    log("FATAL: output device \(wantOut) is not in the CoreAudio device table")
    exit(5)
}

/// Bound twice, and both times matter. Before voice processing, so the unit
/// initialises against hardware whose sample rate won't move under it (the
/// Bluetooth trap above). And again AFTER, because `setVoiceProcessingEnabled`
/// tears the unit down and rebuilds it — a binding made beforehand can be
/// discarded with it, leaving the graph on whatever aggregate the VP unit
/// invents from the system defaults. That aggregate is exactly what was
/// delivering zeros when this went wrong.
/// One machine-readable line per direction per stage, on top of the human one.
///
/// `bound:` is parsed by `coreaudio_vpio._read_stderr`, which publishes the
/// post-vp pair as `[aec] output bound to …` at a level that survives outside
/// DEBUG and stores it so `opened()` can report the device this unit is
/// ACTUALLY rendering to. Before this existed, the only record of the bound
/// device was a human line double-gated behind `CFG.DEBUG` — it had never
/// appeared in a normal session — while `opened()` fell back to the system
/// default and confidently named a device the unit was deliberately ignoring.
/// That cost a whole investigation.
func announce(_ stage: String, _ direction: String, _ d: AudioDeviceID) {
    log("\(direction) device (\(stage)): \(deviceName(d))")
    log("bound: stage=\(stage) \(direction)=\(deviceUID(d)) name=\(deviceName(d))")
}

func bindAll(_ stage: String) {
    if let d = inDev, bindDevice(input.audioUnit, d, "input") {
        announce(stage, "input", d)
    }
    if let d = outDev, bindDevice(output.audioUnit, d, "output") {
        announce(stage, "output", d)
    }
}
bindAll("pre-vp")

// Enable the canceller on BOTH ends. Input alone is not enough — the unit needs
// to own the render side to know what to subtract.
do {
    try input.setVoiceProcessingEnabled(true)
    try output.setVoiceProcessingEnabled(true)
    log("voice processing enabled (AEC + noise suppression + AGC)")
} catch {
    log("FATAL: could not enable voice processing: \(error)")
    exit(2)
}

bindAll("post-vp")

// Automatic gain control fights the VAD for control of the level, and makes
// quiet room noise loud enough to look like speech. We do our own thresholding.
input.isVoiceProcessingAGCEnabled = false

// Stop the unit ducking every other app (see "Other-audio ducking" above).
// After `setVoiceProcessingEnabled`, which rebuilds the unit, and before
// `engine.prepare()`, which initialises it.
disableOtherAudioDucking(input.audioUnit, stage: "pre-init")

engine.attach(player)

guard let ttsFormat = AVAudioFormat(standardFormatWithSampleRate: TTS_RATE, channels: 1),
      let micFormat = AVAudioFormat(commonFormat: .pcmFormatFloat32,
                                    sampleRate: MIC_RATE, channels: 1, interleaved: false)
else {
    log("FATAL: could not build audio formats")
    exit(2)
}

// The main mixer defaults to 44.1 kHz while the voice-processing output node
// runs at the hardware rate (48 kHz here). Without voice processing the engine
// papers over that mismatch; with it enabled, kAUInitialize on the output node
// fails outright (-10875). So pin the mixer to the output's own format first.
// Order matters: touching mainMixerNode lazily creates a mixer->output
// connection at the mixer's own default (44.1 kHz), which then *becomes*
// output.inputFormat. Read the real hardware format first, or we'd pin the
// graph to 44.1 kHz against 48 kHz hardware and fail to initialise.
let outFormat = output.inputFormat(forBus: 0)
log("output hardware: \(outFormat.sampleRate) Hz, \(outFormat.channelCount) ch")
let mixer = engine.mainMixerNode
engine.connect(mixer, to: output, format: outFormat)

// The mixer resamples 24 kHz mono up to the hardware rate for us.
engine.connect(player, to: mixer, format: ttsFormat)

// The hardware format after voice processing is whatever the unit decides —
// don't assume 48 kHz, ask.
let hwFormat = input.outputFormat(forBus: 0)
log("hardware input: \(hwFormat.sampleRate) Hz, \(hwFormat.channelCount) ch")

// Convert from MONO at the hardware rate, not from the aggregate's own channel
// count. The voice-processing unit presents a multi-channel aggregate (3 or 9
// channels have both been seen) and carries the processed microphone on an
// unpredictable channel — sometimes 0, sometimes not, varying run to run. An
// AVAudioConverter downmixing 3→1 reads a fixed mapping, so on the wrong run
// it forwards a silent channel while the tap can see real audio right next to
// it. In that state the tap's liveness check passes while Python receives
// pure zeros. The tap now picks the live channel itself (below) and hands the
// converter mono, which leaves it nothing to get wrong.
guard let monoFormat = AVAudioFormat(commonFormat: .pcmFormatFloat32,
                                     sampleRate: hwFormat.sampleRate,
                                     channels: 1, interleaved: false),
      let converter = AVAudioConverter(from: monoFormat, to: micFormat) else {
    log("FATAL: no converter \(hwFormat.sampleRate) -> \(MIC_RATE)")
    exit(2)
}

// Which aggregate channel actually carries the microphone. Latched on first
// energy, re-picked only if the latched one goes silent while another is live
// — channels don't swap mid-stream, but the first choice can be wrong.
var activeChannel = 0

var tapCount = 0
var emitCount = 0
// Set the moment any sample is not exactly zero. Real microphones never
// deliver pure digital silence — thermal noise sees to that — so an all-zero
// stream always means the capture path is dead: a TCC denial, a broken VP
// aggregate, a device that left. Every silent failure so far has worn exactly
// this disguise, so "ready" is gated on it below.
var captureAlive = false
let diag = ProcessInfo.processInfo.environment["AEC_DIAG"] != nil

input.installTap(onBus: 0, bufferSize: 1024, format: hwFormat) { buffer, _ in
    tapCount += 1
    if diag && tapCount % 50 == 1 {
        log("tap #\(tapCount) frames=\(buffer.frameLength) emitted=\(emitCount)")
    }
    guard let raw = buffer.floatChannelData else { return }
    let n = Int(buffer.frameLength)
    let ch = Int(buffer.format.channelCount)

    // Per-channel peaks: they drive both the liveness gate and the channel
    // pick, so they are computed unconditionally.
    var peaks = [Float](repeating: 0, count: ch)
    for c in 0..<ch {
        var p: Float = 0
        for i in 0..<n { p = max(p, abs(raw[c][i])) }
        peaks[c] = p
    }
    if diag && (tapCount <= 5 || tapCount % 20 == 1) {
        log("tap #\(tapCount) [using ch\(activeChannel)] peaks: "
            + peaks.map { String(format: "%.5f", $0) }.joined(separator: " "))
    }
    if !captureAlive && peaks.contains(where: { $0 != 0 }) {
        captureAlive = true
    }
    // Follow the energy if the latched channel is dead and another is not.
    if peaks[activeChannel] == 0, let live = peaks.firstIndex(where: { $0 != 0 }) {
        if diag { log("mic channel \(activeChannel) → \(live)") }
        activeChannel = live
    }

    let ratio = MIC_RATE / hwFormat.sampleRate
    let capacity = AVAudioFrameCount(Double(n) * ratio) + 16
    guard let mono = AVAudioPCMBuffer(pcmFormat: monoFormat,
                                      frameCapacity: AVAudioFrameCount(n)),
          let out = AVAudioPCMBuffer(pcmFormat: micFormat, frameCapacity: capacity),
          let monoDst = mono.floatChannelData
    else { return }
    mono.frameLength = AVAudioFrameCount(n)
    monoDst[0].update(from: raw[min(activeChannel, ch - 1)], count: n)

    var supplied = false
    var err: NSError?
    converter.convert(to: out, error: &err) { _, status in
        if supplied {
            status.pointee = .noDataNow
            return nil
        }
        supplied = true
        status.pointee = .haveData
        return mono
    }
    if let err = err {
        log("convert error: \(err.localizedDescription)")
        return
    }
    guard out.frameLength > 0, let ch = out.floatChannelData else {
        if diag && tapCount % 50 == 1 { log("  -> no output frames from converter") }
        return
    }
    emitCount += 1
    writer.enqueue(Data(bytes: ch[0], count: Int(out.frameLength) * MemoryLayout<Float>.size))
}

engine.prepare()
do {
    try engine.start()
} catch {
    log("FATAL: engine start failed: \(error)")
    exit(2)
}
// What the running unit actually holds — initialisation could in principle
// have reset it, and this is the line that says so if it did.
if let unit = input.audioUnit {
    log("ducking: stage=running " + readOtherAudioDucking(unit))
}
player.play()

// "ready" is a claim, so earn it: wait for the first genuinely nonzero sample
// before making it. This process ran for a whole session's worth
// of testing, said ready, and delivered nothing but zeros — and everything
// downstream believed it. Five seconds is generous (the mic's own noise floor
// arrives in the first buffer on working hardware); a capture path that stays
// at pure zero that long is dead, and dying loudly here is what lets the
// session fall back to earphones mode instead of going deaf silently.
let deadline = Date().addingTimeInterval(5.0)
while !captureAlive && Date() < deadline {
    usleep(50_000)
}
if !captureAlive {
    log("FATAL: capture is silent (all zeros) — dead input path. Check "
        + "System Settings > Privacy & Security > Microphone, and the input device.")
    engine.stop()
    exit(4)
}
log("ready")

// MARK: - stdin reader

func readExactly(_ n: Int) -> Data? {
    var out = Data()
    while out.count < n {
        let chunk = FileHandle.standardInput.readData(ofLength: n - out.count)
        if chunk.isEmpty { return nil }   // EOF
        out.append(chunk)
    }
    return out
}

Thread.detachNewThread { writer.run() }

Thread.detachNewThread {
    while true {
        guard let header = readExactly(8) else { break }
        let tagRaw = header.withUnsafeBytes { $0.load(fromByteOffset: 0, as: UInt32.self) }
        let length = Int(header.withUnsafeBytes { $0.load(fromByteOffset: 4, as: UInt32.self) })

        guard let tag = Tag(rawValue: tagRaw) else {
            log("unknown tag \(tagRaw), stopping")
            break
        }

        switch tag {
        case .flush:
            // Barge-in. Drop everything queued and go silent now.
            player.stop()
            player.play()

        case .ping:
            break

        case .micPermission:
            // Outgoing only, and only from the `--check-mic` path above,
            // which exits before this loop ever starts. Python never sends
            // this tag; receiving it here would mean two aec_io's on one
            // pipe, which is a bug elsewhere, not a state to act on.
            break

        case .audio:
            guard length > 0, let payload = readExactly(length) else { break }
            let frames = length / MemoryLayout<Float>.size
            guard frames > 0,
                  let buf = AVAudioPCMBuffer(pcmFormat: ttsFormat,
                                             frameCapacity: AVAudioFrameCount(frames)),
                  let dst = buf.floatChannelData
            else { break }
            buf.frameLength = AVAudioFrameCount(frames)
            payload.withUnsafeBytes { raw in
                if let base = raw.bindMemory(to: Float.self).baseAddress {
                    dst[0].update(from: base, count: frames)
                }
            }
            player.scheduleBuffer(buf, completionHandler: nil)
        }
    }
    log("stdin closed, exiting")
    engine.stop()
    exit(0)
}

RunLoop.main.run()
