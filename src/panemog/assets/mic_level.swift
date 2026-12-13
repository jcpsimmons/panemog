// panemog mic level meter: prints the default input's loudness (dBFS) every ~50 ms.
// Loudness only: audio is never stored, sent or transcribed. Used to find pauses in
// speech so voice-follows-gaze can commit dictation and look for "send it".
import AVFoundation
import Foundation

setvbuf(stdout, nil, _IOLBF, 0)
let engine = AVAudioEngine()
let input = engine.inputNode
let format = input.inputFormat(forBus: 0)
if format.channelCount == 0 || format.sampleRate == 0 {
    print("ERR no_input")
    exit(2)
}
let frames = AVAudioFrameCount(max(256, format.sampleRate * 0.05))
input.installTap(onBus: 0, bufferSize: frames, format: format) { buffer, _ in
    guard let data = buffer.floatChannelData else { return }
    let n = Int(buffer.frameLength)
    if n == 0 { return }
    var sum: Float = 0
    let chans = Int(buffer.format.channelCount)
    for c in 0..<chans {
        let p = data[c]
        for i in 0..<n { sum += p[i] * p[i] }
    }
    let rms = sqrt(sum / Float(n * max(1, chans)))
    let db = rms > 0 ? 20 * log10(rms) : -120
    print(String(format: "%.1f", db))
}
do {
    try engine.start()
} catch {
    print("ERR start_failed")
    exit(3)
}
// Exit when the parent closes stdin (daemon gone).
DispatchQueue.global().async {
    while readLine() != nil {}
    exit(0)
}
RunLoop.main.run()
