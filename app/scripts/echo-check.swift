// Loopback echo check: the app's audio graph (VoiceAudio.swift) plays a speech clip on the speakers and
// records what the mic side delivers, so the echo a canceller leaves can be measured on this Mac.
//
//   say -v Samantha -o /tmp/jarvis.wav --data-format=LEI16@24000 "Sure. I looked at your calendar ..."
//   say -v Daniel -o /tmp/user.wav --data-format=LEI16@24000 "Stop, stop. Jarvis, cancel that."
//   swiftc -O app/scripts/echo-check.swift -o /tmp/echo-check
//   /tmp/echo-check /tmp/jarvis.wav /tmp/user.wav /tmp/run-off --vp off       # the app with the brain's canceller
//   .venv/bin/python app/scripts/echo_check.py /tmp/run-off --aec
//   /tmp/echo-check /tmp/jarvis.wav /tmp/user.wav /tmp/run-on --vp on --capture EMEET   # Apple's voice processing
//   python3 app/scripts/echo_check.py /tmp/run-on /tmp/run-off
//
// Timeline: 1.5 s quiet, the Jarvis clip alone, 1 s quiet, the user clip alone (afplay, outside the
// engine, so no canceller has a reference for it: it stands in for a person in the room), 1 s quiet,
// both together. Writes mic.wav (first input channel, as the app takes it), ref.wav (what the engine
// played, 24 kHz) and timing.json. --capture "NAME,..." also records those mics raw through
// AVCaptureSession at the same time (capK.wav), to compare with what voice processing delivers.
import AVFoundation
import Foundation

setvbuf(stdout, nil, _IONBF, 0)
let args = CommandLine.arguments
guard args.count >= 4 else {
    print("usage: echo-check.swift <jarvis.wav> <user.wav> <out-dir> [--vp on|off]")
    exit(2)
}
let jarvisURL = URL(fileURLWithPath: args[1])
let userURL = URL(fileURLWithPath: args[2])
let outDir = URL(fileURLWithPath: args[3])
func option(_ name: String) -> String? { args.firstIndex(of: name).flatMap { args.count > $0 + 1 ? args[$0 + 1] : nil } }
let vp = option("--vp") != "off"
try FileManager.default.createDirectory(at: outDir, withIntermediateDirectories: true)

let outRate = 24000.0
func load(_ url: URL) throws -> [Float] {
    let file = try AVAudioFile(forReading: url)
    let format = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: outRate, channels: 1, interleaved: false)!
    let src = AVAudioPCMBuffer(pcmFormat: file.processingFormat, frameCapacity: AVAudioFrameCount(file.length))!
    try file.read(into: src)
    let conv = AVAudioConverter(from: file.processingFormat, to: format)!
    let dst = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(Double(file.length) * outRate / file.processingFormat.sampleRate) + 1024)!
    var fed = false
    var err: NSError?
    conv.convert(to: dst, error: &err) { _, status in
        if fed { status.pointee = .endOfStream; return nil }
        fed = true; status.pointee = .haveData; return src
    }
    return Array(UnsafeBufferPointer(start: dst.floatChannelData![0], count: Int(dst.frameLength)))
}
let jarvis = try load(jarvisURL)
let userSeconds = Double(try load(userURL).count) / outRate

let lead = 1.5, gap = 1.0
let jarvisSeconds = Double(jarvis.count) / outRate
let tA = lead, tB = tA + jarvisSeconds + gap, tAB = tB + userSeconds + gap
let total = tAB + max(jarvisSeconds, userSeconds) + 1.5
// The engine plays the Jarvis clip at tA and again at tAB.
var timeline = [Float](repeating: 0, count: Int(total * outRate))
for (i, s) in jarvis.enumerated() {
    timeline[Int(tA * outRate) + i] = s
    timeline[Int(tAB * outRate) + i] = s
}

final class Recorder: @unchecked Sendable {
    let lock = NSLock()
    var mic: [Float] = []
    var micRate = 0.0
    var played = 0  // samples of the timeline rendered
    var micAtFirstRender: Int?
    var micFirstHost: UInt64 = 0  // host time of the first mic buffer
}
let rec = Recorder()
rec.mic.reserveCapacity(Int(total * 48000) + 48000)

/// --capture "A,B": record these input devices raw with AVCaptureSession (no system setting changes).
final class Capture: NSObject, AVCaptureAudioDataOutputSampleBufferDelegate, @unchecked Sendable {
    let session = AVCaptureSession()
    let name: String
    var samples: [Float] = []
    var rate = 0.0
    var firstHost: UInt64 = 0
    let queue = DispatchQueue(label: "capture")
    init?(_ name: String) {
        self.name = name
        super.init()
        guard let dev = AVCaptureDevice.DiscoverySession(deviceTypes: [.microphone, .external], mediaType: .audio, position: .unspecified).devices.first(where: { $0.localizedName.contains(name) }),
              let input = try? AVCaptureDeviceInput(device: dev) else { print("no capture device \(name)"); return nil }
        let out = AVCaptureAudioDataOutput()
        out.audioSettings = [AVFormatIDKey: kAudioFormatLinearPCM, AVLinearPCMIsFloatKey: true, AVLinearPCMBitDepthKey: 32, AVLinearPCMIsNonInterleaved: false, AVNumberOfChannelsKey: 1]
        out.setSampleBufferDelegate(self, queue: queue)
        session.addInput(input); session.addOutput(out)
    }
    func captureOutput(_ output: AVCaptureOutput, didOutput buffer: CMSampleBuffer, from connection: AVCaptureConnection) {
        guard let block = CMSampleBufferGetDataBuffer(buffer), let fmt = CMSampleBufferGetFormatDescription(buffer),
              let asbd = CMAudioFormatDescriptionGetStreamBasicDescription(fmt)?.pointee else { return }
        if firstHost == 0 {
            firstHost = CMClockConvertHostTimeToSystemUnits(CMSampleBufferGetPresentationTimeStamp(buffer))
            rate = asbd.mSampleRate
        }
        var length = 0
        var ptr: UnsafeMutablePointer<Int8>?
        CMBlockBufferGetDataPointer(block, atOffset: 0, lengthAtOffsetOut: nil, totalLengthOut: &length, dataPointerOut: &ptr)
        guard let ptr else { return }
        let n = length / 4, ch = Int(max(1, asbd.mChannelsPerFrame))
        ptr.withMemoryRebound(to: Float.self, capacity: n) { f in for i in Swift.stride(from: 0, to: n, by: ch) { samples.append(f[i]) } }
    }
}
let captures = (option("--capture")?.split(separator: ",").map(String.init) ?? []).compactMap { Capture($0) }
captures.forEach { $0.session.startRunning() }

// The same graph as VoiceAudio.build().
let engine = AVAudioEngine()
_ = engine.mainMixerNode
let input = engine.inputNode
if vp {
    try input.setVoiceProcessingEnabled(true)
    input.isVoiceProcessingAGCEnabled = false
    input.voiceProcessingOtherAudioDuckingConfiguration = .init(enableAdvancedDucking: false, duckingLevel: .min)
}
let inFormat = input.outputFormat(forBus: 0)
rec.micRate = inFormat.sampleRate
print("voice processing \(vp ? "on" : "off"); mic format \(inFormat)")
let sink = AVAudioSinkNode { ts, frames, list in
    if rec.micFirstHost == 0 { rec.micFirstHost = ts.pointee.mHostTime }
    let buffers = UnsafeMutableAudioBufferListPointer(UnsafeMutablePointer(mutating: list))
    guard let first = buffers.first, let data = first.mData?.assumingMemoryBound(to: Float.self) else { return noErr }
    let stride = Int(max(1, first.mNumberChannels))  // interleaved channels: take the first
    rec.lock.lock()
    for i in 0..<Int(frames) { rec.mic.append(data[i * stride]) }
    rec.lock.unlock()
    return noErr
}
engine.attach(sink)
engine.connect(input, to: sink, format: inFormat)
let voiceFormat = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: outRate, channels: 1, interleaved: false)!
let source = AVAudioSourceNode(format: voiceFormat) { silence, _, frames, list in
    let buffers = UnsafeMutableAudioBufferListPointer(list)
    let out = buffers[0].mData!.assumingMemoryBound(to: Float.self)
    rec.lock.lock()
    if rec.micAtFirstRender == nil { rec.micAtFirstRender = rec.mic.count }
    for i in 0..<Int(frames) {
        let n = rec.played + i
        out[i] = n < timeline.count ? timeline[n] : 0
    }
    rec.played += Int(frames)
    rec.lock.unlock()
    silence.pointee = false
    return noErr
}
engine.attach(source)
engine.connect(source, to: engine.mainMixerNode, format: voiceFormat)
engine.prepare()
try engine.start()
let latency = engine.outputNode.presentationLatency + engine.inputNode.presentationLatency

// The user clip plays at tB and tAB on the engine's clock: wait until the timeline reaches them.
func waitUntil(_ t: Double) {
    while true {
        rec.lock.lock(); let p = rec.played; rec.lock.unlock()
        if Double(p) / outRate >= t { return }
        usleep(2000)
    }
}
func afplay() -> Process {
    let p = Process()
    p.executableURL = URL(fileURLWithPath: "/usr/bin/afplay")
    p.arguments = [userURL.path]
    try! p.run()
    return p
}
waitUntil(tB); afplay().waitUntilExit()
waitUntil(tAB); let both = afplay()
waitUntil(total); both.waitUntilExit()
engine.stop()
captures.forEach { $0.session.stopRunning() }

func writeWav(_ url: URL, _ samples: [Float], rate: Double) throws {
    let format = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: rate, channels: 1, interleaved: false)!
    let file = try AVAudioFile(forWriting: url, settings: [AVFormatIDKey: kAudioFormatLinearPCM, AVSampleRateKey: rate, AVNumberOfChannelsKey: 1, AVLinearPCMBitDepthKey: 16, AVLinearPCMIsFloatKey: false])
    let buf = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(samples.count))!
    buf.frameLength = AVAudioFrameCount(samples.count)
    samples.withUnsafeBufferPointer { buf.floatChannelData![0].update(from: $0.baseAddress!, count: samples.count) }
    try file.write(from: buf)
}
rec.lock.lock()
try writeWav(outDir.appendingPathComponent("mic.wav"), rec.mic, rate: rec.micRate)
var info = mach_timebase_info_data_t()
mach_timebase_info(&info)
for (k, c) in captures.enumerated() {
    c.queue.sync {}
    let seconds = (Double(rec.micFirstHost) - Double(c.firstHost)) * Double(info.numer) / Double(info.denom) / 1e9
    let shift = Int(seconds * c.rate)
    let cut = shift >= 0 ? Array(c.samples.dropFirst(shift)) : [Float](repeating: 0, count: -shift) + c.samples
    print("capture \(c.name): \(c.samples.count) samples at \(c.rate) Hz, shifted by \(shift)")
    try writeWav(outDir.appendingPathComponent("cap\(k).wav"), cut, rate: c.rate)
}
try writeWav(outDir.appendingPathComponent("ref.wav"), timeline, rate: outRate)
let timing: [String: Any] = [
    "vp": vp, "mic_rate": rec.micRate, "mic_offset": rec.micAtFirstRender ?? 0, "latency_s": latency,
    "t_a": tA, "t_b": tB, "t_ab": tAB, "jarvis_s": jarvisSeconds, "user_s": userSeconds, "total_s": total,
]
rec.lock.unlock()
try JSONSerialization.data(withJSONObject: timing, options: [.prettyPrinted, .sortedKeys]).write(to: outDir.appendingPathComponent("timing.json"))
print("wrote \(outDir.path); output+input latency \(Int(latency * 1000)) ms")
