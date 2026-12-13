import AppKit
import CoreGraphics
import Foundation

struct CityState: Decodable {
    let id: String
    let label: String
    let status: String
    let repo: String?
}

struct PetCommand: Decodable {
    let x: Double?
    let y: Double?
    let mood: String?
    let label: String?
    let flip: Bool?
    let hide: Bool?
    let trick: String?
    let anim: String?
    let chapter: String?
    let energy: Double?
    let tier: Int?
    let accent: String?
    let skin: String?
    let whisper: String?
    let whisperTtl: Double?
    let overdrive: Bool?
    let workingCount: Int?
    let winX: Double?
    let winY: Double?
    let winW: Double?
    let winH: Double?
    let scoutX: Double?
    let scoutY: Double?
    let scoutMode: String?
    let scoutLabel: String?
    let snack: String?
    let toy: String?
    let props: [String]?
    let travel: String?
    let game: String?
    let gameHighScore: Int?
    let cities: [CityState]?
    let eyeGazeX: Double?
    let eyeGazeY: Double?
    let eyeBlink: Bool?
    let eyeWink: String?
    let eyeMode: String?
    let eyeRec: Bool?
    let eyeReticle: Bool?
    let eyeDwell: Double?
}

struct TrailPoint {
    let x: Double
    let y: Double
    let bornAt: Double
}

enum ParticleKind {
    case pixel
    case heart
    case dust
    case packet
}

struct PixelParticle {
    var x: Double
    var y: Double
    var vx: Double
    var vy: Double
    let color: CGColor
    let size: Double
    let bornAt: Double
    let ttl: Double
    let kind: ParticleKind
}

enum PetSkin: String, CaseIterable {
    case synth
    case amber
    case gameboy
    case matrix
    case vapor
    case frost
    case solar

    var palette: [Character: CGColor] {
        switch self {
        case .synth:
            return [
                "k": CGColor(srgbRed: 0.08, green: 0.06, blue: 0.15, alpha: 1.0),
                "v": CGColor(srgbRed: 0.48, green: 0.36, blue: 1.00, alpha: 1.0),
                "l": CGColor(srgbRed: 0.66, green: 0.58, blue: 1.00, alpha: 1.0),
                "w": CGColor(srgbRed: 0.95, green: 0.93, blue: 1.00, alpha: 1.0),
                "c": CGColor(srgbRed: 0.00, green: 0.96, blue: 1.00, alpha: 1.0),
                "m": CGColor(srgbRed: 1.00, green: 0.24, blue: 0.62, alpha: 1.0),
                "y": CGColor(srgbRed: 1.00, green: 0.75, blue: 0.00, alpha: 1.0),
                "r": CGColor(srgbRed: 1.00, green: 0.22, blue: 0.28, alpha: 1.0),
                "g": CGColor(srgbRed: 0.20, green: 0.96, blue: 0.56, alpha: 1.0),
            ]
        case .amber:
            return [
                "k": CGColor(srgbRed: 0.14, green: 0.06, blue: 0.02, alpha: 1.0),
                "v": CGColor(srgbRed: 0.85, green: 0.44, blue: 0.04, alpha: 1.0),
                "l": CGColor(srgbRed: 1.00, green: 0.65, blue: 0.16, alpha: 1.0),
                "w": CGColor(srgbRed: 1.00, green: 0.93, blue: 0.72, alpha: 1.0),
                "c": CGColor(srgbRed: 1.00, green: 0.76, blue: 0.10, alpha: 1.0),
                "m": CGColor(srgbRed: 1.00, green: 0.42, blue: 0.12, alpha: 1.0),
                "y": CGColor(srgbRed: 1.00, green: 0.88, blue: 0.30, alpha: 1.0),
                "r": CGColor(srgbRed: 1.00, green: 0.28, blue: 0.14, alpha: 1.0),
                "g": CGColor(srgbRed: 0.95, green: 0.80, blue: 0.20, alpha: 1.0),
            ]
        case .gameboy:
            return [
                "k": CGColor(srgbRed: 0.06, green: 0.22, blue: 0.06, alpha: 1.0),
                "v": CGColor(srgbRed: 0.19, green: 0.38, blue: 0.19, alpha: 1.0),
                "l": CGColor(srgbRed: 0.55, green: 0.67, blue: 0.06, alpha: 1.0),
                "w": CGColor(srgbRed: 0.61, green: 0.74, blue: 0.06, alpha: 1.0),
                "c": CGColor(srgbRed: 0.76, green: 0.88, blue: 0.22, alpha: 1.0),
                "m": CGColor(srgbRed: 0.55, green: 0.67, blue: 0.06, alpha: 1.0),
                "y": CGColor(srgbRed: 0.84, green: 0.92, blue: 0.32, alpha: 1.0),
                "r": CGColor(srgbRed: 0.30, green: 0.52, blue: 0.16, alpha: 1.0),
                "g": CGColor(srgbRed: 0.61, green: 0.74, blue: 0.06, alpha: 1.0),
            ]
        case .matrix:
            return [
                "k": CGColor(srgbRed: 0.02, green: 0.08, blue: 0.04, alpha: 1.0),
                "v": CGColor(srgbRed: 0.06, green: 0.42, blue: 0.18, alpha: 1.0),
                "l": CGColor(srgbRed: 0.14, green: 0.72, blue: 0.32, alpha: 1.0),
                "w": CGColor(srgbRed: 0.82, green: 1.00, blue: 0.86, alpha: 1.0),
                "c": CGColor(srgbRed: 0.18, green: 1.00, blue: 0.48, alpha: 1.0),
                "m": CGColor(srgbRed: 0.40, green: 1.00, blue: 0.65, alpha: 1.0),
                "y": CGColor(srgbRed: 0.72, green: 1.00, blue: 0.42, alpha: 1.0),
                "r": CGColor(srgbRed: 1.00, green: 0.30, blue: 0.38, alpha: 1.0),
                "g": CGColor(srgbRed: 0.20, green: 1.00, blue: 0.55, alpha: 1.0),
            ]
        case .vapor:
            return [
                "k": CGColor(srgbRed: 0.12, green: 0.06, blue: 0.20, alpha: 1.0),
                "v": CGColor(srgbRed: 0.96, green: 0.48, blue: 0.78, alpha: 1.0),
                "l": CGColor(srgbRed: 1.00, green: 0.70, blue: 0.88, alpha: 1.0),
                "w": CGColor(srgbRed: 0.98, green: 0.96, blue: 1.00, alpha: 1.0),
                "c": CGColor(srgbRed: 0.32, green: 0.96, blue: 0.94, alpha: 1.0),
                "m": CGColor(srgbRed: 1.00, green: 0.32, blue: 0.72, alpha: 1.0),
                "y": CGColor(srgbRed: 1.00, green: 0.82, blue: 0.45, alpha: 1.0),
                "r": CGColor(srgbRed: 1.00, green: 0.28, blue: 0.48, alpha: 1.0),
                "g": CGColor(srgbRed: 0.45, green: 0.96, blue: 0.80, alpha: 1.0),
            ]
        case .frost:
            return [
                "k": CGColor(srgbRed: 0.05, green: 0.10, blue: 0.20, alpha: 1.0),
                "v": CGColor(srgbRed: 0.34, green: 0.62, blue: 0.98, alpha: 1.0),
                "l": CGColor(srgbRed: 0.66, green: 0.84, blue: 1.00, alpha: 1.0),
                "w": CGColor(srgbRed: 0.95, green: 0.98, blue: 1.00, alpha: 1.0),
                "c": CGColor(srgbRed: 0.48, green: 0.96, blue: 1.00, alpha: 1.0),
                "m": CGColor(srgbRed: 0.80, green: 0.64, blue: 1.00, alpha: 1.0),
                "y": CGColor(srgbRed: 0.92, green: 0.96, blue: 0.72, alpha: 1.0),
                "r": CGColor(srgbRed: 1.00, green: 0.35, blue: 0.48, alpha: 1.0),
                "g": CGColor(srgbRed: 0.42, green: 0.98, blue: 0.86, alpha: 1.0),
            ]
        case .solar:
            return [
                "k": CGColor(srgbRed: 0.16, green: 0.06, blue: 0.12, alpha: 1.0),
                "v": CGColor(srgbRed: 1.00, green: 0.46, blue: 0.20, alpha: 1.0),
                "l": CGColor(srgbRed: 1.00, green: 0.72, blue: 0.36, alpha: 1.0),
                "w": CGColor(srgbRed: 1.00, green: 0.96, blue: 0.88, alpha: 1.0),
                "c": CGColor(srgbRed: 1.00, green: 0.86, blue: 0.20, alpha: 1.0),
                "m": CGColor(srgbRed: 1.00, green: 0.22, blue: 0.56, alpha: 1.0),
                "y": CGColor(srgbRed: 1.00, green: 0.92, blue: 0.42, alpha: 1.0),
                "r": CGColor(srgbRed: 1.00, green: 0.24, blue: 0.24, alpha: 1.0),
                "g": CGColor(srgbRed: 0.45, green: 0.96, blue: 0.55, alpha: 1.0),
            ]
        }
    }

    var trailColors: [(CGFloat, CGFloat, CGFloat)] {
        switch self {
        case .synth:
            return [(1.0, 0.18, 0.59), (1.0, 0.48, 0.0), (1.0, 0.85, 0.40), (0.20, 1.0, 0.53), (0.0, 0.96, 1.0), (0.61, 0.36, 1.0)]
        case .amber:
            return [(1.0, 0.88, 0.35), (1.0, 0.72, 0.12), (1.0, 0.55, 0.05), (0.90, 0.40, 0.02), (0.72, 0.28, 0.02), (0.50, 0.18, 0.02)]
        case .gameboy:
            return [(0.76, 0.88, 0.22), (0.61, 0.74, 0.06), (0.55, 0.67, 0.06), (0.30, 0.52, 0.16), (0.19, 0.38, 0.19), (0.06, 0.22, 0.06)]
        case .matrix:
            return [(0.82, 1.0, 0.86), (0.40, 1.0, 0.65), (0.18, 1.0, 0.48), (0.14, 0.72, 0.32), (0.08, 0.52, 0.22), (0.04, 0.32, 0.12)]
        case .vapor:
            return [(1.0, 0.45, 0.80), (0.98, 0.68, 0.92), (0.72, 0.62, 1.0), (0.38, 0.88, 1.0), (0.32, 0.96, 0.94), (0.68, 0.42, 0.98)]
        case .frost:
            return [(0.95, 0.98, 1.0), (0.68, 0.90, 1.0), (0.48, 0.96, 1.0), (0.34, 0.68, 1.0), (0.52, 0.54, 1.0), (0.28, 0.45, 0.90)]
        case .solar:
            return [(1.0, 0.92, 0.42), (1.0, 0.76, 0.22), (1.0, 0.52, 0.15), (1.0, 0.28, 0.36), (1.0, 0.22, 0.56), (0.75, 0.18, 0.68)]
        }
    }

    var primaryAccent: CGColor {
        palette["c"] ?? CGColor(srgbRed: 0.0, green: 0.96, blue: 1.0, alpha: 1.0)
    }

    var secondaryAccent: CGColor {
        palette["m"] ?? CGColor(srgbRed: 1.0, green: 0.24, blue: 0.62, alpha: 1.0)
    }
}

enum TravelStyle: String {
    case dash
    case leap
    case portal
    case grapple
    case jetpack
}

enum PetMood: String {
    case alert
    case working
    case idle
    case celebrate
}

enum PetAnimation: String, CaseIterable {
    // Idle (24)
    case napCurl = "nap_curl"
    case groomPaw = "groom_paw"
    case bigStretch = "big_stretch"
    case yawnBig = "yawn_big"
    case tailSwish = "tail_swish"
    case earTwitchBlink = "ear_twitch_blink"
    case loafMode = "loaf_mode"
    case sipCoffee = "sip_coffee"
    case ramenNom = "ramen_nom"
    case synthHeadphones = "synth_headphones"
    case chaseLaser = "chase_laser"
    case butterflyWatch = "butterfly_watch"
    case readingManual = "reading_manual"
    case bonsaiTrim = "bonsai_trim"
    case campfireWarm = "campfire_warm"
    case rainUmbrella = "rain_umbrella"
    case stargazeBlanket = "stargaze_blanket"
    case fireflyJar = "firefly_jar"
    case telescopeSky = "telescope_sky"
    case vinylSpin = "vinyl_spin"
    case cassetteTape = "cassette_tape"
    case paperPlane = "paper_plane"
    case origamiCrane = "origami_crane"
    case fishingBobber = "fishing_bobber"

    // Working (18)
    case laptopHack = "laptop_hack"
    case keytarShred = "keytar_shred"
    case djTurntable = "dj_turntable"
    case wizardCast = "wizard_cast"
    case skateboardOllie = "skateboard_ollie"
    case jetpackHover = "jetpack_hover"
    case meditateLevitate = "meditate_levitate"
    case juggleTokens = "juggle_tokens"
    case solderPcb = "solder_pcb"
    case oscilloscopeTune = "oscilloscope_tune"
    case rubberDuck = "rubber_duck"
    case synthPatchbay = "synth_patchbay"
    case serverRackBlink = "server_rack_blink"
    case whiteboardMath = "whiteboard_math"
    case espressoDouble = "espresso_double"
    case floppySave = "floppy_save"
    case radarSweep = "radar_sweep"
    case terminalMatrix = "terminal_matrix"

    // Alert (11)
    case flagWave = "flag_wave"
    case megaphoneShout = "megaphone_shout"
    case sirenHat = "siren_hat"
    case jumpJacks = "jump_jacks"
    case laserEyes = "laser_eyes"
    case drumRoll = "drum_roll"
    case knockGlass = "knock_glass"
    case hourglassFlip = "hourglass_flip"
    case spotlightBeam = "spotlight_beam"
    case tapFoot = "tap_foot"
    case pagerBuzz = "pager_buzz"

    // Celebrate / Special / Wonder (11)
    case nyanSprint = "nyan_sprint"
    case backflipSpin = "backflip_spin"
    case moonwalkGlide = "moonwalk_glide"
    case ufoAbductBeam = "ufo_abduct_beam"
    case fireworksCheer = "fireworks_cheer"
    case matrixShades = "matrix_shades"
    case auroraCurtain = "aurora_curtain"
    case shootingStar = "shooting_star"
    case trophyLift = "trophy_lift"
    case confettiPop = "confetti_pop"
    case constellationDraw = "constellation_draw"

    static let idlePool: [PetAnimation] = [
        .napCurl, .groomPaw, .bigStretch, .yawnBig, .tailSwish, .earTwitchBlink,
        .loafMode, .sipCoffee, .ramenNom, .synthHeadphones, .chaseLaser, .butterflyWatch,
        .readingManual, .bonsaiTrim, .campfireWarm, .rainUmbrella, .stargazeBlanket,
        .fireflyJar, .telescopeSky, .vinylSpin, .cassetteTape, .paperPlane,
        .origamiCrane, .fishingBobber,
    ]
    static let workingPool: [PetAnimation] = [
        .laptopHack, .keytarShred, .djTurntable, .wizardCast, .skateboardOllie,
        .jetpackHover, .meditateLevitate, .juggleTokens, .solderPcb, .oscilloscopeTune,
        .rubberDuck, .synthPatchbay, .serverRackBlink, .whiteboardMath, .espressoDouble,
        .floppySave, .radarSweep, .terminalMatrix,
    ]
    static let alertPool: [PetAnimation] = [
        .flagWave, .megaphoneShout, .sirenHat, .jumpJacks, .laserEyes, .drumRoll,
        .knockGlass, .hourglassFlip, .spotlightBeam, .tapFoot, .pagerBuzz,
    ]
    static let specialPool: [PetAnimation] = [
        .nyanSprint, .backflipSpin, .moonwalkGlide, .ufoAbductBeam, .fireworksCheer,
        .matrixShades, .auroraCurtain, .shootingStar, .trophyLift, .confettiPop,
        .constellationDraw,
    ]
}

private let palette: [Character: CGColor] = [
    "k": CGColor(srgbRed: 0.08, green: 0.06, blue: 0.15, alpha: 1.0),
    "v": CGColor(srgbRed: 0.48, green: 0.36, blue: 1.00, alpha: 1.0),
    "l": CGColor(srgbRed: 0.66, green: 0.58, blue: 1.00, alpha: 1.0),
    "w": CGColor(srgbRed: 0.95, green: 0.93, blue: 1.00, alpha: 1.0),
    "c": CGColor(srgbRed: 0.00, green: 0.96, blue: 1.00, alpha: 1.0),
    "m": CGColor(srgbRed: 1.00, green: 0.24, blue: 0.62, alpha: 1.0),
    "y": CGColor(srgbRed: 1.00, green: 0.75, blue: 0.00, alpha: 1.0),
    "r": CGColor(srgbRed: 1.00, green: 0.22, blue: 0.28, alpha: 1.0),
    "g": CGColor(srgbRed: 0.20, green: 0.96, blue: 0.56, alpha: 1.0),
]

private let walkFrame0: [String] = [
    "..kk........kk..",
    ".kvmk......kmvk.",
    ".kvlmk....kmlvk.",
    ".kvlvvkkkkvvlvk.",
    ".kvvvvvvvvvvvvk.",
    ".kvkcccccccckvk.",
    ".kvkcwwccwwckvk.",
    ".kvvvkkmmkkvvvk.",
    "..kkvvvvvvvvkk..",
    "...kcccccccck...",
    "kmk.kvwwwwvk....",
    "kvkkkvwwwwvk....",
    ".kk.kvvvvvvk....",
    "....kwwkkwwk....",
    "....kww..wwk....",
    "....kkk..kkk....",
]

private let walkFrame1: [String] = [
    "..kk........kk..",
    ".kvmk......kmvk.",
    ".kvlmk....kmlvk.",
    ".kvlvvkkkkvvlvk.",
    ".kvvvvvvvvvvvvk.",
    ".kvkcccccccckvk.",
    ".kvkcwwccwwckvk.",
    ".kvvvkkmmkkvvvk.",
    "..kkvvvvvvvvkk..",
    ".mk.kcccccck....",
    "kvk.kvwwwwvk....",
    ".kkkkvwwwwvk....",
    "...kkvvvvvvkk...",
    "...kwwk..kwwk...",
    "..kwwk....kwwk..",
    "..kkkk....kkkk..",
]

private let idleFrame: [String] = [
    "................",
    "................",
    "................",
    "................",
    "................",
    "..kk........kk..",
    ".kvmk......kmvk.",
    ".kvlvkkkkkkvlvk.",
    ".kvvvvvvvvvvvvk.",
    ".kvkcckkkkcckvk.",
    ".kvvvkkmmkkvvvk.",
    "..kkcccccccckk..",
    ".kkvvvvwwwwvvkk.",
    "kmkvvvvvvvvvvvvk",
    ".kkwwwwwwwwwwkk.",
    "..kkkkkkkkkkkk..",
]

private let cheerFrame: [String] = [
    "..kk........kk..",
    ".kvmk..yy..kmvk.",
    ".kvlmk....kmlvk.",
    ".kvlvvkkkkvvlvk.",
    ".kvvvvvvvvvvvvk.",
    ".kvkcccccccckvk.",
    ".kvkcwwccwwckvk.",
    ".kvvvkkmmkkvvvk.",
    "..kkcccccccckk..",
    ".kwwkvwwwwvkwwk.",
    ".kk.kvwwwwvk.kk.",
    "kmk.kvvvvvvk....",
    "kvkkkvvvvvvk....",
    ".kk.kvvkkvvk....",
    "....kww..wwk....",
    "....kkk..kkk....",
]

private let sitFrame: [String] = [
    "................",
    "..kk........kk..",
    ".kvmk......kmvk.",
    ".kvlvkkkkkkvlvk.",
    ".kvvvvvvvvvvvvk.",
    ".kvkcccccccckvk.",
    ".kvkcwwccwwckvk.",
    ".kvvvkkmmkkvvvk.",
    "..kkvvvvvvvvkk..",
    "...kcccccccck...",
    "...kvwwwwwwvk...",
    "..kkvvwwwwvvkk..",
    "kmkvvvvvvvvvvk..",
    "kvkkvvwwwwvvvk..",
    ".kk.kwwkkwwkk...",
    "....kkk..kkkk...",
]

private let sitBlinkFrame: [String] = [
    "................",
    "..kk........kk..",
    ".kvmk......kmvk.",
    ".kvlvkkkkkkvlvk.",
    ".kvvvvvvvvvvvvk.",
    ".kvvvvvvvvvvvvk.",
    ".kvkcckkkkcckvk.",
    ".kvvvkkmmkkvvvk.",
    "..kkvvvvvvvvkk..",
    "...kcccccccck...",
    "...kvwwwwwwvk...",
    "..kkvvwwwwvvkk..",
    "....kvvvvvvvkk..",
    "kmk.kvwwwwvvvk..",
    ".kkkkwwkkwwkk...",
    "...kkkk..kkkk...",
]

private let groomFrame0: [String] = [
    "................",
    "..kk........kk..",
    ".kvmk......kmvk.",
    ".kvlvkkkkkkvlvk.",
    ".kvvvvvvvvvvvvk.",
    ".kvkcckkkkcckvk.",
    ".kvvvkkmmkkvvvk.",
    "..kkvvvvvvvvkk..",
    "..kwwkcccccck...",
    "..kwwkvwwwwvk...",
    "...kkvvwwwwvvk..",
    "...kvvvvvvvvvk..",
    "kmkkvwwwwwwvvk..",
    ".kk.kwwkkwwkk...",
    "....kkk..kkkk...",
    "................",
]

private let groomFrame1: [String] = [
    "................",
    "..kk........kk..",
    ".kvmk......kmvk.",
    ".kvlvkkkkkkvlvk.",
    ".kvvvkwwkkkkvvk.",
    ".kvkccwwkkcckvk.",
    ".kvvvkkmmkkvvvk.",
    "..kkvvvvvvvvkk..",
    "...kcccccccck...",
    "...kvwwwwwwvk...",
    "..kkvvwwwwvvkk..",
    "..kvvvvvvvvvvk..",
    "kmkvvwwwwwwvvk..",
    ".kk.kwwkkwwkk...",
    "....kkk..kkkk...",
    "................",
]

private let stretchFrame: [String] = [
    "................",
    "................",
    "................",
    ".............kk.",
    "............kmvk",
    ".......kk..kmvlk",
    "..kk..kmvkkvvvvk",
    ".kvmk.kvvvvvvvvk",
    ".kvlvkkvvccwwcvk",
    ".kvvvvvvvvkkmmvk",
    "..kkvvvvvvvvvvkk",
    "....kccccccck...",
    ".kkkvwwwwwwvvkk.",
    "kwwwkvvvvvvvvwwk",
    ".kkk..kkkk...kkk",
    "................",
]

private let yawnFrame: [String] = [
    "..kk........kk..",
    ".kvmk......kmvk.",
    ".kvlvkkkkkkvlvk.",
    ".kvvvvvvvvvvvvk.",
    ".kvkcckkkkcckvk.",
    ".kvvvkkrrkkvvvk.",
    ".kvvvkrmmrkvvvk.",
    "..kkvvvkkvvvkk..",
    "...kcccccccck...",
    "...kvwwwwwwvk...",
    "..kkvvwwwwvvkk..",
    "..kvvvvvvvvvvk..",
    "kmkvvwwwwwwvvk..",
    ".kk.kwwkkwwkk...",
    "....kkk..kkkk...",
    "................",
]

private let loafFrame: [String] = [
    "................",
    "................",
    "................",
    "................",
    "................",
    "................",
    "..kk........kk..",
    ".kvmk......kmvk.",
    ".kvlvkkkkkkvlvk.",
    ".kvvvvvvvvvvvvk.",
    ".kvkcckkkkcckvk.",
    ".kvvvkkmmkkvvvk.",
    ".kcccccccccccck.",
    "kvvvvwwwwwwvvvvk",
    "kvvvvvvvvvvvvvvk",
    ".kkkkkkkkkkkkkk.",
]

private let jumpJackFrame: [String] = [
    ".kk..........kk.",
    "kvmk...yy...kmvk",
    "kvlmk......kmlvk",
    ".kvlvkkkkkkvlvk.",
    ".kvvvvvvvvvvvvk.",
    ".kvkcccccccckvk.",
    ".kvkcwwccwwckvk.",
    ".kvvvkkmmkkvvvk.",
    "kwwkcccccccckwwk",
    ".kk.kvwwwwvk.kk.",
    "....kvvvvvvk....",
    "...kwwk..kwwk...",
    "..kwwk....kwwk..",
    ".kkkk......kkkk.",
    "................",
    "................",
]

private let lookUpFrame: [String] = [
    "................",
    "..kk........kk..",
    ".kvmk......kmvk.",
    ".kvlvkkkkkkvlvk.",
    ".kvkcwwccwwckvk.",
    ".kvkcccccccckvk.",
    ".kvvvkkmmkkvvvk.",
    "..kkvvvvvvvvkk..",
    "...kcccccccck...",
    "...kvwwwwwwvk...",
    "..kkvvwwwwvvkk..",
    "kmkvvvvvvvvvvk..",
    ".kkkvvwwwwvvvk..",
    "...kkwwkkwwkk...",
    "....kkk..kkkk...",
    "................",
]

private let typingFrame0: [String] = [
    "................",
    "..kk........kk..",
    ".kvmk......kmvk.",
    ".kvlvkkkkkkvlvk.",
    ".kvvvvvvvvvvvvk.",
    ".kvkcccccccckvk.",
    ".kvkcwwccwwckvk.",
    ".kvvvkkmmkkvvvk.",
    "..kkvvvvvvvvkk..",
    "...kcccccccck...",
    "...kvwwwwwwvk...",
    "..kkvvwwwwvvkk..",
    "kmkkvvvvvvvvvwwk",
    ".kk.kvvwwwwvk.kk",
    "....kkk..kkkk...",
    "................",
]

private let typingFrame1: [String] = [
    "................",
    "..kk........kk..",
    ".kvmk......kmvk.",
    ".kvlvkkkkkkvlvk.",
    ".kvvvvvvvvvvvvk.",
    ".kvkcccccccckvk.",
    ".kvkcwwccwwckvk.",
    ".kvvvkkmmkkvvvk.",
    "..kkvvvvvvvvkk..",
    "...kcccccccck...",
    "...kvwwwwwwvk...",
    "..kkvvwwwwvvwwk.",
    "kmkkvvvvvvvvvk..",
    ".kk.kvvwwwwvk...",
    "....kkk..kkkk...",
    "................",
]

private let tapFootFrame: [String] = [
    "................",
    "..kk........kk..",
    ".kvmk......kmvk.",
    ".kvlvkkkkkkvlvk.",
    ".kvvvvvvvvvvvvk.",
    ".kvkccckkccckvk.",
    ".kvkwwckkwwckvk.",
    ".kvvvkkmmkkvvvk.",
    "..kkcccccccckk..",
    "...kvwwwwwwvk...",
    "..kkvvwwwwvvkk..",
    "kmkvvvvvvvvvvk..",
    ".kk.kwwkkwwkk...",
    "....kkk..kkkk...",
    "........kwwk....",
    "........kkkk....",
]

private let sleepDeepFrame: [String] = [
    "................",
    "................",
    "................",
    "................",
    "................",
    "................",
    "................",
    "..kk........kk..",
    ".kvmk......kmvk.",
    ".kvlvkkkkkkvlvk.",
    ".kvvvvvvvvvvvvk.",
    ".kvkcckkkkcckvk.",
    ".kvvvkkmmkkvvvk.",
    ".kkkkkkkkkkkkkk.",
    "kvvvwwwwwwwwvvvk",
    ".kkkkkkkkkkkkkk.",
]

private let purrFrame: [String] = [
    "................",
    "..kk........kk..",
    ".kvmk......kmvk.",
    ".kvlvkkkkkkvlvk.",
    ".kvvvvvvvvvvvvk.",
    ".kvkcckkkkcckvk.",
    ".kvmvvvvvvvvmvk.",
    ".kvvvkkmmkkvvvk.",
    "..kkcccccccckk..",
    "...kvwwwwwwvk...",
    "..kkvvwwwwvvkk..",
    "kmkvvvvvvvvvvk..",
    "kvkkvvwwwwvvvk..",
    ".kk.kwwkkwwkk...",
    "....kkk..kkkk...",
    "................",
]

private let startleFrame: [String] = [
    "..kk........kk..",
    ".kcmk......kmck.",
    ".kclmk....kmlck.",
    ".kvlvvkkkkvvlvk.",
    ".kvkwwwkkwwwkvk.",
    ".kvkwwckkcwwkvk.",
    ".kvkwwwkkwwwkvk.",
    ".kvvvkkrrkkvvvk.",
    "..kkvvvvvvvvkk..",
    "...kcccccccck...",
    "kmkkvwwwwwwvk...",
    ".kk.kvwwwwvk....",
    "....kwwkkwwk....",
    "....kkk..kkk....",
    "................",
    "................",
]

final class OverlayWindow: NSWindow {
    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }
}

final class PetCanvasView: NSView {
    var mood: PetMood = .idle
    var currentAnim: PetAnimation = .napCurl
    var activeSkin: PetSkin = .synth
    var chapter: String = "cozy"
    var energy: Double = 0.75
    var tier: Int = 0
    var accent: String = "day"
    var labelText: String = ""
    var labelChangedAt: Double = 0.0
    var whisperText: String = ""
    var whisperStartedAt: Double = 0.0
    var whisperUntil: Double = 0.0
    var flipSprite: Bool = false
    var isMoving: Bool = false
    var isBlinking: Bool = false
    var isPurring: Bool = false
    var isStartled: Bool = false
    var overdrive: Bool = false
    var workingCount: Int = 0
    var eyeMode: String = "off"
    var eyeRec: Bool = false
    var gazeDX: Double = 0.0
    var gazeDY: Double = 0.0
    var squashX: CGFloat = 1.0
    var squashY: CGFloat = 1.0
    var spriteScale: CGFloat = 1.0
    var activeTravelStyle: TravelStyle? = nil
    var travelArcY: CGFloat = 0.0
    var grappleFromScreen: (Double, Double)? = nil
    var grappleToScreen: (Double, Double)? = nil
    var grappleProgress: Double = 0.0
    var portalFromScreen: (Double, Double)? = nil
    var portalToScreen: (Double, Double)? = nil
    var portalProgress: Double = 0.0
    var props: [String] = []
    var particles: [PixelParticle] = []
    var phase: Double = 0.0
    var animElapsed: Double = 0.0
    var petScreenX: Double = 0.0
    var petScreenY: Double = 0.0
    var windowOriginTopLeftX: Double = 0.0
    var windowOriginTopLeftY: Double = 0.0
    var trail: [TrailPoint] = []
    let trailTTL: Double = 0.65

    override var isFlipped: Bool { true }
    override var isOpaque: Bool { false }

    override func draw(_ dirtyRect: NSRect) {
        guard let ctx = NSGraphicsContext.current?.cgContext else { return }
        ctx.clear(bounds)
        ctx.setShouldAntialias(false)
        ctx.interpolationQuality = .none

        let px: CGFloat = 3.0
        let spriteSize: CGFloat = 16.0 * px
        let centerX: CGFloat = CGFloat(petScreenX - windowOriginTopLeftX)
        let centerY: CGFloat = CGFloat(petScreenY - windowOriginTopLeftY)

        var dxOffset: CGFloat = 0.0
        var dyOffset: CGFloat = travelArcY
        var rotAngle: CGFloat = 0.0

        if isStartled {
            dyOffset -= CGFloat(abs(sin(phase * 18.0)) * 7.0)
        } else if isPurring {
            dyOffset += CGFloat(sin(phase * 10.0) * 1.8)
        } else {
            switch currentAnim {
            case .jetpackHover:
                dyOffset += CGFloat(-8.0 + sin(phase * 9.0) * 4.0)
            case .meditateLevitate:
                dyOffset += CGFloat(-10.0 + sin(phase * 4.5) * 4.5)
            case .ufoAbductBeam:
                dyOffset += CGFloat(-12.0 * abs(sin(animElapsed * 1.4)) + sin(phase * 8.0) * 2.0)
            case .backflipSpin:
                let p = (animElapsed * 1.6).truncatingRemainder(dividingBy: 1.0)
                dyOffset += CGFloat(-22.0 * sin(p * .pi))
                rotAngle = CGFloat(p * Double.pi * 2.0)
            case .skateboardOllie:
                let p = (animElapsed * 1.3).truncatingRemainder(dividingBy: 1.0)
                let hop = p < 0.45 ? sin((p / 0.45) * .pi) : 0.0
                dyOffset += CGFloat(-16.0 * hop - 5.0)
                dxOffset += CGFloat(sin(phase * 3.0) * 4.0)
            case .jumpJacks:
                dyOffset += CGFloat(-7.0 * abs(sin(phase * 9.0)))
            case .chaseLaser:
                dxOffset += CGFloat(sin(phase * 5.0) * 14.0)
                dyOffset += CGFloat(abs(cos(phase * 5.0)) * -4.0)
            case .moonwalkGlide:
                dxOffset += CGFloat(sin(phase * 4.0) * 10.0)
            case .bigStretch:
                dyOffset += 1.0
            case .confettiPop, .trophyLift:
                dyOffset += CGFloat(-5.0 * abs(sin(phase * 7.5)))
            case .napCurl, .loafMode, .stargazeBlanket:
                dyOffset += (sin(phase * 1.6) > 0.6) ? 1.0 : 0.0
            default:
                if isMoving {
                    dyOffset += (Int(phase * 10.0) % 2 == 0) ? -1.5 : 0.0
                } else if mood == .working {
                    dyOffset += CGFloat(round(sin(phase * (6.0 + 4.0 * energy)) * 1.2))
                } else if mood == .alert {
                    dyOffset += CGFloat(round(abs(sin(phase * 8.0)) * -3.0))
                } else if mood == .celebrate {
                    dyOffset += CGFloat(round(abs(sin(phase * 9.0)) * -4.0))
                }
            }
        }

        let drawCenterX = centerX + dxOffset
        let drawCenterY = centerY + dyOffset
        let spriteX: CGFloat = drawCenterX - spriteSize * 0.5
        let spriteY: CGFloat = drawCenterY - spriteSize * 0.5

        // Grapple beam or portal rings if active during traversal
        drawTravelFX(ctx: ctx)

        // Draw skin-tinted rainbow ribbon behind sprite when moving or running sprint tricks
        drawRainbowTrail(ctx: ctx)

        // Unlocked desk trinkets resting near home perch when calm/idle
        if mood == .idle && !isMoving && !isPurring && !isStartled && spriteScale > 0.85 {
            drawDeskProps(ctx: ctx, cx: centerX, cy: centerY)
        }

        // Overdrive floor ring under pet when 3+ panes run concurrently
        if overdrive && spriteScale > 0.85 {
            let ringAlpha = CGFloat(0.28 + 0.16 * abs(sin(phase * 6.0)))
            let rw = CGFloat(38.0 + sin(phase * 5.0) * 4.0)
            ctx.setFillColor(activeSkin.primaryAccent.copy(alpha: ringAlpha) ?? activeSkin.primaryAccent)
            ctx.fill(CGRect(x: drawCenterX - rw * 0.5, y: centerY + 21.0, width: rw, height: 3.0))
        }

        // Ground shadow (shrinks when levitating / jumping)
        let shadowScale = max(0.25, (1.0 - abs(dyOffset) / 36.0) * Double(spriteScale))
        let shadowW = 28.0 * shadowScale
        ctx.setFillColor(CGColor(srgbRed: 0.04, green: 0.02, blue: 0.12, alpha: 0.42 * shadowScale))
        ctx.fill(CGRect(x: drawCenterX - shadowW * 0.5, y: centerY + 23.0, width: shadowW, height: 4.0))

        // Background props drawn behind sprite
        if spriteScale > 0.55 {
            drawBehindProps(ctx: ctx, cx: drawCenterX, cy: drawCenterY, spriteY: spriteY)
        }

        // Choose sprite frame + draw pixels (with optional flip/rotation/squash-stretch)
        let frame = selectSpriteFrame()
        ctx.saveGState()
        let sx = squashX * spriteScale
        let sy = squashY * spriteScale
        if abs(rotAngle) > 0.01 || abs(sx - 1.0) > 0.01 || abs(sy - 1.0) > 0.01 {
            ctx.translateBy(x: drawCenterX, y: drawCenterY + 20.0 * (1.0 - sy))
            if abs(rotAngle) > 0.01 {
                ctx.rotate(by: flipSprite ? -rotAngle : rotAngle)
            }
            ctx.scaleBy(x: sx, y: sy)
            ctx.translateBy(x: -drawCenterX, y: -(drawCenterY + 20.0 * (1.0 - sy)))
        }
        if spriteScale > 0.08 {
            drawSprite(ctx: ctx, frame: frame, spriteX: spriteX, spriteY: spriteY, px: px)
            drawTierEvolution(ctx: ctx, cx: drawCenterX, cy: drawCenterY, spriteX: spriteX, spriteY: spriteY, px: px)
        }
        ctx.restoreGState()

        // Foreground props, particles, whisper & mood badges
        if spriteScale > 0.55 && !isPurring && !isStartled {
            drawFrontProps(ctx: ctx, cx: drawCenterX, cy: drawCenterY, spriteX: spriteX, spriteY: spriteY, px: px)
        }
        drawParticles(ctx: ctx)
        drawMoodOverlay(ctx: ctx, centerX: drawCenterX, topY: max(4.0, spriteY - 34.0))
    }

    private func drawTravelFX(ctx: CGContext) {
        if let from = grappleFromScreen, let to = grappleToScreen, activeTravelStyle == .grapple {
            let x0 = CGFloat(from.0 - windowOriginTopLeftX)
            let y0 = CGFloat(from.1 - windowOriginTopLeftY)
            let x1 = CGFloat(to.0 - windowOriginTopLeftX)
            let y1 = CGFloat(to.1 - windowOriginTopLeftY)
            let reach = CGFloat(min(1.0, grappleProgress / 0.28))
            let ex = x0 + (x1 - x0) * reach
            let ey = y0 + (y1 - y0) * reach
            let segs = 16
            ctx.setFillColor(activeSkin.primaryAccent)
            for i in 0...segs {
                let t = CGFloat(i) / CGFloat(segs)
                let px = x0 + (ex - x0) * t
                let py = y0 + (ey - y0) * t
                ctx.fill(CGRect(x: px - 1.5, y: py - 1.5, width: 3.0, height: 3.0))
            }
            ctx.setFillColor(activeSkin.secondaryAccent)
            ctx.fill(CGRect(x: ex - 4, y: ey - 4, width: 8, height: 8))
        }

        if let pFrom = portalFromScreen, let pTo = portalToScreen, activeTravelStyle == .portal {
            let fx = CGFloat(pFrom.0 - windowOriginTopLeftX)
            let fy = CGFloat(pFrom.1 - windowOriginTopLeftY)
            let tx = CGFloat(pTo.0 - windowOriginTopLeftX)
            let ty = CGFloat(pTo.1 - windowOriginTopLeftY)
            if portalProgress < 0.55 {
                let ring = CGFloat(18.0 * sin(min(1.0, portalProgress / 0.5) * .pi))
                drawPortalRing(ctx: ctx, cx: fx, cy: fy, radius: max(4.0, ring), color: activeSkin.primaryAccent)
            }
            if portalProgress > 0.42 {
                let q = (portalProgress - 0.42) / 0.58
                let ring = CGFloat(20.0 * sin(min(1.0, q) * .pi))
                drawPortalRing(ctx: ctx, cx: tx, cy: ty, radius: max(4.0, ring), color: activeSkin.secondaryAccent)
            }
        }
    }

    private func drawPortalRing(ctx: CGContext, cx: CGFloat, cy: CGFloat, radius: CGFloat, color: CGColor) {
        ctx.setFillColor(color)
        for i in 0..<10 {
            let a = Double(i) * (Double.pi * 2.0 / 10.0) + phase * 8.0
            let rx = cx + CGFloat(cos(a)) * radius
            let ry = cy + CGFloat(sin(a)) * radius * 0.65
            ctx.fill(CGRect(x: rx - 2, y: ry - 2, width: 4, height: 4))
        }
    }

    private func drawDeskProps(ctx: CGContext, cx: CGFloat, cy: CGFloat) {
        for (idx, prop) in props.prefix(3).enumerated() {
            let offsetX: CGFloat = idx == 0 ? -36.0 : (idx == 1 ? 36.0 : -52.0)
            let pxPos = cx + offsetX
            let pyPos = cy + 12.0
            switch prop {
            case "mug":
                ctx.setFillColor(CGColor(srgbRed: 0.94, green: 0.94, blue: 1.0, alpha: 0.9))
                ctx.fill(CGRect(x: pxPos - 4, y: pyPos, width: 8, height: 8))
                ctx.setFillColor(activeSkin.secondaryAccent)
                ctx.fill(CGRect(x: pxPos - 4, y: pyPos + 2, width: 8, height: 2))
            case "lantern":
                let glow = CGFloat(0.65 + 0.35 * sin(phase * 4.5))
                ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.85, blue: 0.20, alpha: glow))
                ctx.fill(CGRect(x: pxPos - 4, y: pyPos - 3, width: 8, height: 10))
                ctx.setFillColor(CGColor(srgbRed: 0.25, green: 0.28, blue: 0.40, alpha: 1.0))
                ctx.fill(CGRect(x: pxPos - 5, y: pyPos - 4, width: 10, height: 2))
                ctx.fill(CGRect(x: pxPos - 5, y: pyPos + 7, width: 10, height: 2))
            case "coil":
                ctx.setFillColor(activeSkin.primaryAccent)
                ctx.fill(CGRect(x: pxPos - 3, y: pyPos - 2, width: 6, height: 10))
                ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.82, blue: 0.15, alpha: 1.0))
                ctx.fill(CGRect(x: pxPos - 5, y: pyPos, width: 10, height: 2))
                ctx.fill(CGRect(x: pxPos - 5, y: pyPos + 4, width: 10, height: 2))
            case "trophy":
                ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.82, blue: 0.12, alpha: 1.0))
                ctx.fill(CGRect(x: pxPos - 4, y: pyPos - 1, width: 8, height: 6))
                ctx.fill(CGRect(x: pxPos - 1.5, y: pyPos + 5, width: 3, height: 4))
                ctx.fill(CGRect(x: pxPos - 3.5, y: pyPos + 9, width: 7, height: 2))
            case "bento":
                ctx.setFillColor(CGColor(srgbRed: 0.96, green: 0.26, blue: 0.45, alpha: 1.0))
                ctx.fill(CGRect(x: pxPos - 6, y: pyPos + 1, width: 12, height: 8))
                ctx.setFillColor(CGColor(srgbRed: 0.98, green: 0.96, blue: 0.90, alpha: 1.0))
                ctx.fill(CGRect(x: pxPos - 4, y: pyPos + 2, width: 5, height: 5))
            case "yarn":
                ctx.setFillColor(activeSkin.secondaryAccent)
                ctx.fill(CGRect(x: pxPos - 4, y: pyPos + 1, width: 8, height: 8))
                ctx.setFillColor(activeSkin.primaryAccent)
                ctx.fill(CGRect(x: pxPos - 3, y: pyPos + 4, width: 6, height: 2))
            case "breaker":
                ctx.setFillColor(activeSkin.primaryAccent)
                ctx.fill(CGRect(x: pxPos - 7, y: pyPos + 7, width: 14, height: 3))
                let bxOff = CGFloat(sin(phase * 5.0) * 4.0)
                let byOff = CGFloat(-abs(cos(phase * 5.0)) * 5.0)
                ctx.setFillColor(activeSkin.secondaryAccent)
                ctx.fill(CGRect(x: pxPos - 1.5 + bxOff, y: pyPos + 2 + byOff, width: 3, height: 3))
            case "commander":
                ctx.setFillColor(activeSkin.primaryAccent)
                ctx.fill(CGRect(x: pxPos - 6, y: pyPos + 4, width: 12, height: 6))
                ctx.fill(CGRect(x: pxPos - 1, y: pyPos - 2, width: 2, height: 6))
                ctx.setFillColor(activeSkin.secondaryAccent)
                ctx.fill(CGRect(x: pxPos - 3, y: pyPos + 1, width: 6, height: 3))
            case "holo":
                let hy = pyPos - 4 + CGFloat(sin(phase * 4.0) * 2.0)
                ctx.setFillColor(CGColor(srgbRed: 0.0, green: 0.96, blue: 1.0, alpha: 0.88))
                ctx.fill(CGRect(x: pxPos - 5, y: hy, width: 10, height: 2))
                ctx.fill(CGRect(x: pxPos - 5, y: hy - 3, width: 2, height: 3))
                ctx.fill(CGRect(x: pxPos - 1, y: hy - 4, width: 2, height: 4))
                ctx.fill(CGRect(x: pxPos + 3, y: hy - 3, width: 2, height: 3))
            default:
                break
            }
        }
    }

    private func drawParticles(ctx: CGContext) {
        for p in particles {
            let age = phase - p.bornAt
            if age < 0 || age >= p.ttl { continue }
            let alpha = CGFloat(max(0.0, 1.0 - age / p.ttl))
            let lx = CGFloat(p.x - windowOriginTopLeftX)
            let ly = CGFloat(p.y - windowOriginTopLeftY)
            let sz = CGFloat(p.size)
            ctx.setFillColor(p.color.copy(alpha: alpha) ?? p.color)
            if p.kind == .heart {
                ctx.fill(CGRect(x: lx - 3, y: ly - 2, width: 2, height: 2))
                ctx.fill(CGRect(x: lx + 1, y: ly - 2, width: 2, height: 2))
                ctx.fill(CGRect(x: lx - 3, y: ly, width: 6, height: 2))
                ctx.fill(CGRect(x: lx - 1, y: ly + 2, width: 2, height: 2))
            } else {
                ctx.fill(CGRect(x: lx - sz * 0.5, y: ly - sz * 0.5, width: sz, height: sz))
            }
        }
    }

    private func drawTierEvolution(ctx: CGContext, cx: CGFloat, cy: CGFloat, spriteX: CGFloat, spriteY: CGFloat, px: CGFloat) {
        if tier >= 1 && !isMoving && currentAnim != .loafMode {
            let collarY = spriteY + 9.0 * px
            let claspColor = tier >= 3
                ? activeSkin.primaryAccent
                : CGColor(srgbRed: 1.00, green: 0.80, blue: 0.15, alpha: 0.95)
            ctx.setFillColor(claspColor)
            ctx.fill(CGRect(x: cx - px, y: collarY, width: px * 2, height: px * 0.8))
        }
        if tier >= 5 && (mood == .celebrate || currentAnim == .trophyLift) {
            ctx.setFillColor(CGColor(srgbRed: 1.00, green: 0.82, blue: 0.10, alpha: 1.0))
            ctx.fill(CGRect(x: cx - 6, y: spriteY - 3, width: 12, height: 3))
            ctx.fill(CGRect(x: cx - 6, y: spriteY - 6, width: 3, height: 3))
            ctx.fill(CGRect(x: cx - 1.5, y: spriteY - 7, width: 3, height: 4))
            ctx.fill(CGRect(x: cx + 3, y: spriteY - 6, width: 3, height: 3))
        }
    }

    private func selectSpriteFrame() -> [String] {
        if isStartled {
            return startleFrame
        }
        if isPurring {
            return purrFrame
        }
        if isMoving {
            return (Int(phase * 9.0) % 2 == 0) ? walkFrame0 : walkFrame1
        }
        switch currentAnim {
        case .napCurl:
            return (sin(phase * 1.2) > 0.0) ? idleFrame : sleepDeepFrame
        case .loafMode:
            return loafFrame
        case .groomPaw:
            return (Int(phase * 4.0) % 2 == 0) ? groomFrame0 : groomFrame1
        case .bigStretch:
            return stretchFrame
        case .yawnBig:
            return ((Int(phase * 2.0) % 2) == 0) ? yawnFrame : sitBlinkFrame
        case .tailSwish, .earTwitchBlink:
            return isBlinking ? sitBlinkFrame : sitFrame
        case .stargazeBlanket, .telescopeSky, .auroraCurtain, .shootingStar, .constellationDraw, .butterflyWatch, .paperPlane, .fireflyJar:
            return isBlinking ? sitBlinkFrame : lookUpFrame
        case .laptopHack, .solderPcb, .oscilloscopeTune, .synthPatchbay, .terminalMatrix, .floppySave:
            return (Int(phase * 7.0) % 2 == 0) ? typingFrame0 : typingFrame1
        case .tapFoot, .hourglassFlip, .knockGlass:
            return (Int(phase * 4.0) % 2 == 0) ? tapFootFrame : (isBlinking ? sitBlinkFrame : sitFrame)
        case .sipCoffee, .ramenNom, .synthHeadphones, .readingManual, .bonsaiTrim, .campfireWarm, .rainUmbrella,
             .vinylSpin, .cassetteTape, .origamiCrane, .fishingBobber, .keytarShred, .djTurntable, .wizardCast,
             .meditateLevitate, .juggleTokens, .rubberDuck, .serverRackBlink, .whiteboardMath, .espressoDouble,
             .radarSweep, .drumRoll, .sirenHat, .spotlightBeam, .pagerBuzz, .matrixShades:
            return isBlinking ? sitBlinkFrame : sitFrame
        case .chaseLaser, .nyanSprint, .moonwalkGlide:
            return (Int(phase * 9.0) % 2 == 0) ? walkFrame0 : walkFrame1
        case .skateboardOllie, .jetpackHover, .ufoAbductBeam, .backflipSpin, .fireworksCheer, .flagWave,
             .megaphoneShout, .trophyLift, .confettiPop:
            return cheerFrame
        case .jumpJacks:
            return (Int(phase * 8.0) % 2 == 0) ? jumpJackFrame : sitFrame
        case .laserEyes:
            return cheerFrame
        }
    }

    private func drawSprite(ctx: CGContext, frame: [String], spriteX: CGFloat, spriteY: CGFloat, px: CGFloat) {
        let shouldFlip = (currentAnim == .moonwalkGlide) ? !flipSprite : flipSprite
        let skinPal = activeSkin.palette
        let eyeCamActive = eyeMode != "off"
        let canGazeShift = (!isMoving || eyeCamActive) && !isBlinking && !isPurring && !isStartled && (eyeCamActive || (currentAnim != .napCurl && currentAnim != .loafMode))
        let shiftCol = canGazeShift ? Int(round(gazeDX)) * (shouldFlip ? -1 : 1) : 0
        let shiftRow = canGazeShift ? Int(round(gazeDY)) : 0
        for (rowIdx, row) in frame.enumerated() {
            for (colIdx, ch) in row.enumerated() {
                if ch == "w" && canGazeShift && (rowIdx == 5 || rowIdx == 6) && (shiftCol != 0 || shiftRow != 0) {
                    continue
                }
                guard let color = skinPal[ch] else { continue }
                let drawCol = shouldFlip ? (15 - colIdx) : colIdx
                ctx.setFillColor(color)
                ctx.fill(CGRect(x: spriteX + CGFloat(drawCol) * px, y: spriteY + CGFloat(rowIdx) * px, width: px, height: px))
            }
        }
        if canGazeShift && (shiftCol != 0 || shiftRow != 0), let wColor = skinPal["w"] {
            ctx.setFillColor(wColor)
            for (rowIdx, row) in frame.enumerated() where rowIdx == 5 || rowIdx == 6 {
                for (colIdx, ch) in row.enumerated() where ch == "w" {
                    let nc = max(3, min(12, colIdx + shiftCol))
                    let nr = max(5, min(7, rowIdx + shiftRow))
                    let drawCol = shouldFlip ? (15 - nc) : nc
                    ctx.fill(CGRect(x: spriteX + CGFloat(drawCol) * px, y: spriteY + CGFloat(nr) * px, width: px, height: px))
                }
            }
        }
    }

    private func drawRainbowTrail(ctx: CGContext) {
        guard !trail.isEmpty else { return }
        let bandH: CGFloat = 4.0
        let bands = activeSkin.trailColors
        let totalH: CGFloat = bandH * CGFloat(bands.count)
        let blockW: CGFloat = 6.0

        for (idx, pt) in trail.enumerated() {
            let age = phase - pt.bornAt
            if age >= trailTTL { continue }
            let life = max(0.0, min(1.0, 1.0 - age / trailTTL))
            let alpha = CGFloat(0.90 * life)
            let stepWave: CGFloat = ((idx / 2 + Int(phase * 12.0)) % 2 == 0) ? 0.0 : 2.5
            let localX = CGFloat(pt.x - windowOriginTopLeftX) - blockW * 0.5
            let localTopY = CGFloat(pt.y - windowOriginTopLeftY) - totalH * 0.5 + stepWave

            for (bIdx, rgb) in bands.enumerated() {
                ctx.setFillColor(CGColor(srgbRed: rgb.0, green: rgb.1, blue: rgb.2, alpha: alpha))
                ctx.fill(CGRect(x: localX, y: localTopY + CGFloat(bIdx) * bandH, width: blockW, height: bandH))
            }

            if idx % 5 == 0 {
                let tw = (idx + Int(phase * 15.0)) % 3
                let sx = localX + (tw == 0 ? 1.0 : -1.0)
                let sy = (tw == 1) ? (localTopY - 5.0) : (localTopY + totalH + 3.0)
                let sColor = tw == 0
                    ? CGColor(srgbRed: 1.0, green: 1.0, blue: 1.0, alpha: alpha)
                    : (tw == 1
                        ? (activeSkin.primaryAccent.copy(alpha: alpha) ?? activeSkin.primaryAccent)
                        : CGColor(srgbRed: 1.0, green: 0.85, blue: 0.40, alpha: alpha))
                ctx.setFillColor(sColor)
                ctx.fill(CGRect(x: sx, y: sy, width: 3.0, height: 3.0))
            }
        }
    }

    private func drawBehindProps(ctx: CGContext, cx: CGFloat, cy: CGFloat, spriteY: CGFloat) {
        switch currentAnim {
        case .jetpackHover:
            // Dual thruster pack + flickering plasma jet
            let dir: CGFloat = flipSprite ? 1.0 : -1.0
            let jx = cx + dir * 18.0
            ctx.setFillColor(CGColor(srgbRed: 0.35, green: 0.42, blue: 0.55, alpha: 1.0))
            ctx.fill(CGRect(x: jx - 5, y: cy - 4, width: 10, height: 18))
            let flameH = CGFloat(10.0 + abs(sin(phase * 28.0)) * 10.0)
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.48, blue: 0.0, alpha: 0.95))
            ctx.fill(CGRect(x: jx - 4, y: cy + 14, width: 8, height: flameH))
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.92, blue: 0.45, alpha: 1.0))
            ctx.fill(CGRect(x: jx - 2, y: cy + 14, width: 4, height: flameH * 0.55))

        case .meditateLevitate:
            // Glowing Synthworld chakra rings underneath
            for i in 0..<2 {
                let rW = CGFloat(34 - i * 10)
                let ry = cy + 26 + CGFloat(i * 6) + CGFloat(sin(phase * 6.0 + Double(i)) * 1.5)
                ctx.setFillColor(CGColor(srgbRed: 0.0, green: 0.96, blue: 1.0, alpha: 0.65 - CGFloat(i) * 0.2))
                ctx.fill(CGRect(x: cx - rW * 0.5, y: ry, width: rW, height: 2.5))
            }

        case .ufoAbductBeam:
            // Pixel UFO saucer + translucent tractor beam above
            let ux = cx + CGFloat(sin(phase * 3.0) * 3.0)
            let uy = max(6.0, spriteY - 30.0)
            ctx.setFillColor(CGColor(srgbRed: 0.20, green: 0.96, blue: 0.65, alpha: 0.22))
            ctx.fill(CGRect(x: ux - 18, y: uy + 10, width: 36, height: max(20.0, cy - uy + 14)))
            ctx.setFillColor(CGColor(srgbRed: 0.00, green: 0.96, blue: 1.00, alpha: 0.95))
            ctx.fill(CGRect(x: ux - 8, y: uy, width: 16, height: 6))
            ctx.setFillColor(CGColor(srgbRed: 0.55, green: 0.60, blue: 0.72, alpha: 1.0))
            ctx.fill(CGRect(x: ux - 16, y: uy + 5, width: 32, height: 6))
            let blink = Int(phase * 8.0) % 2 == 0
            ctx.setFillColor(blink ? CGColor(srgbRed: 1.0, green: 0.24, blue: 0.62, alpha: 1.0) : CGColor(srgbRed: 1.0, green: 0.85, blue: 0.0, alpha: 1.0))
            ctx.fill(CGRect(x: ux - 11, y: uy + 7, width: 4, height: 2))
            ctx.fill(CGRect(x: ux - 2, y: uy + 7, width: 4, height: 2))
            ctx.fill(CGRect(x: ux + 7, y: uy + 7, width: 4, height: 2))

        case .auroraCurtain:
            // Shimmering polar synth aurora bands arching overhead
            for band in 0..<6 {
                let x = cx - 26.0 + CGFloat(band) * 9.0
                let h = CGFloat(14.0 + sin(phase * 2.4 + Double(band) * 0.8) * 6.0)
                let y = max(4.0, spriteY - 26.0 + CGFloat(cos(phase * 2.0 + Double(band)) * 3.0))
                let c = (band % 2 == 0)
                    ? CGColor(srgbRed: 0.15, green: 0.96, blue: 0.72, alpha: 0.48)
                    : CGColor(srgbRed: 0.52, green: 0.36, blue: 1.00, alpha: 0.45)
                ctx.setFillColor(c)
                ctx.fill(CGRect(x: x, y: y, width: 7, height: h))
            }

        case .shootingStar:
            // Golden meteor + fading pixel tail streaking overhead
            let p = (animElapsed * 0.9).truncatingRemainder(dividingBy: 1.0)
            let sx = cx - 32.0 + CGFloat(p) * 64.0
            let sy = max(6.0, spriteY - 24.0 + CGFloat(p) * 14.0)
            for tail in 0..<5 {
                let alpha = CGFloat(0.90 - Double(tail) * 0.18)
                ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.88, blue: 0.35, alpha: alpha))
                ctx.fill(CGRect(x: sx - CGFloat(tail * 4), y: sy - CGFloat(tail) * 1.2, width: 3, height: 2))
            }
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 1.0, blue: 1.0, alpha: 1.0))
            ctx.fill(CGRect(x: sx, y: sy - 1, width: 4, height: 4))

        case .constellationDraw:
            // Twinkling 5-star synth constellation overhead
            let pts: [(CGFloat, CGFloat)] = [(-20, -18), (-8, -24), (4, -17), (16, -25), (24, -14)]
            let revealed = 1 + (Int(phase * 2.5) % pts.count)
            ctx.setFillColor(CGColor(srgbRed: 0.0, green: 0.96, blue: 1.0, alpha: 0.45))
            for i in 0..<max(0, revealed - 1) {
                let p0 = pts[i]
                let p1 = pts[i + 1]
                for step in 0...4 {
                    let t = CGFloat(step) / 4.0
                    let px = cx + p0.0 + (p1.0 - p0.0) * t
                    let py = max(5.0, spriteY + p0.1 + (p1.1 - p0.1) * t)
                    ctx.fill(CGRect(x: px, y: py, width: 2, height: 2))
                }
            }
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.92, blue: 0.45, alpha: 1.0))
            for i in 0..<revealed {
                let pt = pts[i]
                ctx.fill(CGRect(x: cx + pt.0 - 1, y: max(4.0, spriteY + pt.1 - 1), width: 4, height: 4))
            }

        default:
            break
        }
    }

    private func drawFrontProps(ctx: CGContext, cx: CGFloat, cy: CGFloat, spriteX: CGFloat, spriteY: CGFloat, px: CGFloat) {
        let dir: CGFloat = flipSprite ? -1.0 : 1.0
        if !drawIdleProps(ctx: ctx, cx: cx, cy: cy, spriteX: spriteX, spriteY: spriteY, dir: dir) {
            if !drawWorkProps(ctx: ctx, cx: cx, cy: cy, spriteX: spriteX, spriteY: spriteY, dir: dir) {
                drawAlertCelebrateProps(ctx: ctx, cx: cx, cy: cy, spriteX: spriteX, spriteY: spriteY, px: px, dir: dir)
            }
        }
    }

    private func drawIdleProps(ctx: CGContext, cx: CGFloat, cy: CGFloat, spriteX: CGFloat, spriteY: CGFloat, dir: CGFloat) -> Bool {
        switch currentAnim {
        case .sipCoffee:
            let mx = cx + dir * 18.0
            let my = cy + 6.0
            ctx.setFillColor(CGColor(srgbRed: 0.95, green: 0.95, blue: 1.0, alpha: 1.0))
            ctx.fill(CGRect(x: mx - 5, y: my, width: 10, height: 11))
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.24, blue: 0.62, alpha: 1.0))
            ctx.fill(CGRect(x: mx - 5, y: my + 3, width: 10, height: 3))
            let sOff = CGFloat((phase * 10.0).truncatingRemainder(dividingBy: 8.0))
            ctx.setFillColor(CGColor(srgbRed: 0.85, green: 0.95, blue: 1.0, alpha: max(0.2, 0.9 - sOff / 9.0)))
            ctx.fill(CGRect(x: mx - 2, y: my - 4 - sOff, width: 2, height: 4))
            ctx.fill(CGRect(x: mx + 2, y: my - 6 - sOff, width: 2, height: 4))
            return true

        case .ramenNom:
            let rx = cx + dir * 16.0
            let ry = cy + 8.0
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.24, blue: 0.62, alpha: 1.0))
            ctx.fill(CGRect(x: rx - 8, y: ry + 4, width: 16, height: 8))
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.85, blue: 0.35, alpha: 1.0))
            ctx.fill(CGRect(x: rx - 6, y: ry + 1, width: 12, height: 4))
            let chopY = CGFloat(sin(phase * 10.0) * 2.5)
            ctx.setFillColor(CGColor(srgbRed: 0.0, green: 0.96, blue: 1.0, alpha: 1.0))
            ctx.fill(CGRect(x: rx - 4, y: ry - 4 + chopY, width: 12, height: 2))
            return true

        case .synthHeadphones:
            ctx.setFillColor(CGColor(srgbRed: 0.0, green: 0.96, blue: 1.0, alpha: 1.0))
            ctx.fill(CGRect(x: spriteX + 8, y: spriteY + 1, width: 32, height: 3))
            ctx.fill(CGRect(x: spriteX + 2, y: spriteY + 10, width: 5, height: 11))
            ctx.fill(CGRect(x: spriteX + 41, y: spriteY + 10, width: 5, height: 11))
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.24, blue: 0.62, alpha: 1.0))
            ctx.fill(CGRect(x: spriteX + 3, y: spriteY + 12, width: 3, height: 7))
            ctx.fill(CGRect(x: spriteX + 42, y: spriteY + 12, width: 3, height: 7))
            return true

        case .chaseLaser:
            let lx = cx + dir * (26.0 + CGFloat(sin(phase * 12.0) * 6.0))
            let ly = cy + 16.0
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.15, blue: 0.25, alpha: 0.45))
            ctx.fill(CGRect(x: lx - 4, y: ly - 4, width: 8, height: 8))
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.35, blue: 0.45, alpha: 1.0))
            ctx.fill(CGRect(x: lx - 2, y: ly - 2, width: 4, height: 4))
            return true

        case .butterflyWatch:
            let bx = cx + CGFloat(sin(phase * 3.5) * 18.0)
            let by = spriteY - 8.0 + CGFloat(cos(phase * 7.0) * 5.0)
            let wingW: CGFloat = (Int(phase * 12.0) % 2 == 0) ? 4.0 : 2.0
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.85, blue: 0.25, alpha: 0.95))
            ctx.fill(CGRect(x: bx - wingW - 1, y: by, width: wingW, height: 4))
            ctx.fill(CGRect(x: bx + 1, y: by, width: wingW, height: 4))
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 1.0, blue: 1.0, alpha: 1.0))
            ctx.fill(CGRect(x: bx - 1, y: by, width: 2, height: 5))
            return true

        case .readingManual:
            let rx = cx + dir * 15.0
            let ry = cy + 7.0
            ctx.setFillColor(CGColor(srgbRed: 0.95, green: 0.93, blue: 0.86, alpha: 1.0))
            ctx.fill(CGRect(x: rx - 9, y: ry, width: 18, height: 11))
            ctx.setFillColor(CGColor(srgbRed: 0.0, green: 0.85, blue: 0.95, alpha: 1.0))
            ctx.fill(CGRect(x: rx - 1, y: ry, width: 2, height: 11))
            ctx.fill(CGRect(x: rx - 7, y: ry + 3, width: 5, height: 2))
            ctx.fill(CGRect(x: rx + 2, y: ry + 5, width: 5, height: 2))
            return true

        case .bonsaiTrim:
            let tx = cx + dir * 20.0
            let ty = cy + 6.0
            ctx.setFillColor(CGColor(srgbRed: 0.55, green: 0.35, blue: 0.24, alpha: 1.0))
            ctx.fill(CGRect(x: tx - 6, y: ty + 10, width: 12, height: 6))
            ctx.fill(CGRect(x: tx - 2, y: ty + 3, width: 4, height: 7))
            ctx.setFillColor(CGColor(srgbRed: 0.20, green: 0.92, blue: 0.55, alpha: 1.0))
            ctx.fill(CGRect(x: tx - 9, y: ty - 4, width: 18, height: 8))
            let dropY = CGFloat((phase * 12.0).truncatingRemainder(dividingBy: 14.0))
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.45, blue: 0.72, alpha: 0.95))
            ctx.fill(CGRect(x: tx + 3, y: ty + dropY, width: 3, height: 3))
            return true

        case .campfireWarm:
            let fx = cx + dir * 21.0
            let fy = cy + 14.0
            ctx.setFillColor(CGColor(srgbRed: 0.45, green: 0.26, blue: 0.16, alpha: 1.0))
            ctx.fill(CGRect(x: fx - 7, y: fy + 5, width: 14, height: 4))
            let flick = CGFloat(abs(sin(phase * 12.0)) * 5.0)
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.42, blue: 0.05, alpha: 0.95))
            ctx.fill(CGRect(x: fx - 5, y: fy - 4 - flick, width: 10, height: 9 + flick))
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.88, blue: 0.30, alpha: 1.0))
            ctx.fill(CGRect(x: fx - 2, y: fy - 1 - flick * 0.5, width: 4, height: 6))
            return true

        case .rainUmbrella:
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.24, blue: 0.62, alpha: 1.0))
            ctx.fill(CGRect(x: cx - 18, y: spriteY - 9, width: 36, height: 6))
            ctx.fill(CGRect(x: cx - 12, y: spriteY - 13, width: 24, height: 4))
            ctx.setFillColor(CGColor(srgbRed: 0.90, green: 0.94, blue: 1.0, alpha: 1.0))
            ctx.fill(CGRect(x: cx - 1, y: spriteY - 3, width: 2, height: 12))
            ctx.setFillColor(CGColor(srgbRed: 0.0, green: 0.92, blue: 1.0, alpha: 0.80))
            for d in 0..<4 {
                let ry = CGFloat((phase * 34.0 + Double(d * 7)).truncatingRemainder(dividingBy: 28.0))
                ctx.fill(CGRect(x: cx - 16 + CGFloat(d * 10), y: spriteY - 4 + ry, width: 2, height: 5))
            }
            return true

        case .stargazeBlanket:
            ctx.setFillColor(CGColor(srgbRed: 0.36, green: 0.24, blue: 0.85, alpha: 0.92))
            ctx.fill(CGRect(x: cx - 22, y: cy + 8, width: 44, height: 12))
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.85, blue: 0.25, alpha: 0.95))
            ctx.fill(CGRect(x: cx - 14, y: cy + 12, width: 4, height: 4))
            ctx.fill(CGRect(x: cx + 10, y: cy + 11, width: 4, height: 4))
            return true

        case .fireflyJar:
            let jx = cx + dir * 20.0
            let jy = cy + 6.0
            ctx.setFillColor(CGColor(srgbRed: 0.65, green: 0.92, blue: 1.0, alpha: 0.35))
            ctx.fill(CGRect(x: jx - 6, y: jy, width: 12, height: 14))
            ctx.setFillColor(CGColor(srgbRed: 0.85, green: 0.95, blue: 1.0, alpha: 0.90))
            ctx.fill(CGRect(x: jx - 5, y: jy - 2, width: 10, height: 3))
            for f in 0..<3 {
                let fx = jx + CGFloat(sin(phase * 4.0 + Double(f) * 2.1) * 4.0)
                let fy = jy + 6.0 + CGFloat(cos(phase * 5.0 + Double(f) * 1.7) * 4.0)
                ctx.setFillColor(CGColor(srgbRed: 0.82, green: 1.0, blue: 0.30, alpha: 1.0))
                ctx.fill(CGRect(x: fx - 1.5, y: fy - 1.5, width: 3, height: 3))
            }
            return true

        case .telescopeSky:
            let tx = cx + dir * 16.0
            let ty = spriteY + 10.0
            ctx.setFillColor(CGColor(srgbRed: 0.82, green: 0.86, blue: 0.96, alpha: 1.0))
            ctx.fill(CGRect(x: tx - 6, y: ty, width: 16, height: 5))
            ctx.setFillColor(CGColor(srgbRed: 0.0, green: 0.96, blue: 1.0, alpha: 1.0))
            ctx.fill(CGRect(x: tx + 10, y: ty - 2, width: 4, height: 7))
            ctx.setFillColor(CGColor(srgbRed: 0.45, green: 0.48, blue: 0.60, alpha: 1.0))
            ctx.fill(CGRect(x: tx, y: ty + 5, width: 3, height: 14))
            return true

        case .vinylSpin:
            let vx = cx + dir * 20.0
            let vy = cy + 6.0
            ctx.setFillColor(CGColor(srgbRed: 0.09, green: 0.09, blue: 0.14, alpha: 1.0))
            ctx.fill(CGRect(x: vx - 9, y: vy, width: 18, height: 14))
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.24, blue: 0.62, alpha: 1.0))
            ctx.fill(CGRect(x: vx - 3, y: vy + 4, width: 6, height: 6))
            let glint = Int(phase * 8.0) % 2 == 0
            ctx.setFillColor(CGColor(srgbRed: 0.0, green: 0.96, blue: 1.0, alpha: 0.9))
            ctx.fill(CGRect(x: vx + (glint ? -6 : 4), y: vy + 2, width: 3, height: 2))
            return true

        case .cassetteTape:
            let tx = cx + dir * 20.0
            let ty = cy + 7.0
            ctx.setFillColor(CGColor(srgbRed: 0.95, green: 0.45, blue: 0.15, alpha: 1.0))
            ctx.fill(CGRect(x: tx - 10, y: ty, width: 20, height: 12))
            ctx.setFillColor(CGColor(srgbRed: 0.10, green: 0.10, blue: 0.18, alpha: 1.0))
            ctx.fill(CGRect(x: tx - 7, y: ty + 3, width: 14, height: 5))
            let s = (Int(phase * 10.0) % 2 == 0) ? CGFloat(0.0) : CGFloat(1.0)
            ctx.setFillColor(CGColor(srgbRed: 0.95, green: 0.95, blue: 1.0, alpha: 1.0))
            ctx.fill(CGRect(x: tx - 5 + s, y: ty + 4, width: 3, height: 3))
            ctx.fill(CGRect(x: tx + 2 - s, y: ty + 4, width: 3, height: 3))
            return true

        case .paperPlane:
            let pxPos = cx + CGFloat(sin(phase * 2.8) * 20.0)
            let pyPos = spriteY - 8.0 + CGFloat(cos(phase * 4.2) * 5.0)
            ctx.setFillColor(CGColor(srgbRed: 0.96, green: 0.98, blue: 1.0, alpha: 1.0))
            ctx.fill(CGRect(x: pxPos - 6, y: pyPos, width: 12, height: 3))
            ctx.fill(CGRect(x: pxPos - 2, y: pyPos - 3, width: 6, height: 3))
            ctx.setFillColor(CGColor(srgbRed: 0.0, green: 0.96, blue: 1.0, alpha: 0.7))
            ctx.fill(CGRect(x: pxPos - 10, y: pyPos + 1, width: 3, height: 2))
            return true

        case .origamiCrane:
            let ox = cx + dir * 18.0
            let oy = cy + 9.0
            ctx.setFillColor(CGColor(srgbRed: 0.0, green: 0.96, blue: 1.0, alpha: 1.0))
            ctx.fill(CGRect(x: ox - 5, y: oy + 2, width: 10, height: 5))
            ctx.fill(CGRect(x: ox + 3, y: oy - 3, width: 3, height: 6))
            let wingUp = Int(phase * 3.0) % 2 == 0
            ctx.fill(CGRect(x: ox - 8, y: wingUp ? oy - 2 : oy + 1, width: 6, height: 3))
            return true

        case .fishingBobber:
            let fx = cx + dir * 20.0
            ctx.setFillColor(CGColor(srgbRed: 0.75, green: 0.55, blue: 0.35, alpha: 1.0))
            ctx.fill(CGRect(x: fx - 6, y: cy - 6, width: 14, height: 2))
            let bob = CGFloat(sin(phase * 4.0) * 3.0)
            ctx.setFillColor(CGColor(srgbRed: 0.85, green: 0.92, blue: 1.0, alpha: 0.85))
            ctx.fill(CGRect(x: fx + 7, y: cy - 4, width: 1.5, height: 18 + bob))
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.24, blue: 0.35, alpha: 1.0))
            ctx.fill(CGRect(x: fx + 5, y: cy + 14 + bob, width: 5, height: 5))
            return true

        default:
            return false
        }
    }

    private func drawWorkProps(ctx: CGContext, cx: CGFloat, cy: CGFloat, spriteX: CGFloat, spriteY: CGFloat, dir: CGFloat) -> Bool {
        switch currentAnim {
        case .laptopHack:
            let kx = cx + dir * 16.0
            let ky = cy + 8.0
            ctx.setFillColor(CGColor(srgbRed: 0.12, green: 0.16, blue: 0.28, alpha: 1.0))
            ctx.fill(CGRect(x: kx - 8, y: ky + 6, width: 16, height: 4))
            ctx.fill(CGRect(x: kx - 7, y: ky - 3, width: 14, height: 9))
            ctx.setFillColor(CGColor(srgbRed: 0.0, green: 0.96, blue: 1.0, alpha: 0.95))
            ctx.fill(CGRect(x: kx - 5, y: ky - 1, width: 10, height: 5))
            let bOff = CGFloat((phase * 16.0).truncatingRemainder(dividingBy: 14.0))
            ctx.setFillColor(CGColor(srgbRed: 0.20, green: 1.0, blue: 0.55, alpha: max(0.2, 1.0 - bOff / 15.0)))
            ctx.fill(CGRect(x: kx - 3, y: ky - 6 - bOff, width: 3, height: 3))
            ctx.fill(CGRect(x: kx + 2, y: ky - 9 - bOff, width: 3, height: 3))
            return true

        case .keytarShred:
            let gx = cx - 14.0
            let gy = cy + 6.0
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.24, blue: 0.62, alpha: 1.0))
            ctx.fill(CGRect(x: gx, y: gy, width: 22, height: 7))
            ctx.setFillColor(CGColor(srgbRed: 0.95, green: 0.95, blue: 1.0, alpha: 1.0))
            ctx.fill(CGRect(x: gx + 3, y: gy + 2, width: 12, height: 3))
            ctx.setFillColor(CGColor(srgbRed: 0.0, green: 0.96, blue: 1.0, alpha: 1.0))
            ctx.fill(CGRect(x: gx + 20, y: gy + 1, width: 9, height: 3))
            return true

        case .djTurntable:
            let dx = cx - 18.0
            let dy = cy + 11.0
            ctx.setFillColor(CGColor(srgbRed: 0.14, green: 0.12, blue: 0.24, alpha: 1.0))
            ctx.fill(CGRect(x: dx, y: dy, width: 36, height: 10))
            ctx.setFillColor(CGColor(srgbRed: 0.0, green: 0.96, blue: 1.0, alpha: 1.0))
            ctx.fill(CGRect(x: dx + 4, y: dy + 2, width: 8, height: 6))
            ctx.fill(CGRect(x: dx + 24, y: dy + 2, width: 8, height: 6))
            for b in 0..<3 {
                let bh = CGFloat(3.0 + abs(sin(phase * 14.0 + Double(b) * 1.3)) * 8.0)
                ctx.setFillColor(b == 1 ? CGColor(srgbRed: 1.0, green: 0.24, blue: 0.62, alpha: 1.0) : CGColor(srgbRed: 1.0, green: 0.85, blue: 0.0, alpha: 1.0))
                ctx.fill(CGRect(x: dx + 14 + CGFloat(b) * 3, y: dy - bh, width: 2, height: bh))
            }
            return true

        case .wizardCast:
            ctx.setFillColor(CGColor(srgbRed: 0.48, green: 0.30, blue: 1.0, alpha: 1.0))
            ctx.fill(CGRect(x: cx - 14, y: spriteY - 2, width: 28, height: 4))
            ctx.fill(CGRect(x: cx - 9, y: spriteY - 9, width: 18, height: 7))
            ctx.fill(CGRect(x: cx - 4, y: spriteY - 15, width: 8, height: 6))
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.85, blue: 0.2, alpha: 1.0))
            ctx.fill(CGRect(x: cx - 9, y: spriteY - 4, width: 18, height: 2))
            let ox = cx + dir * 22.0 + CGFloat(cos(phase * 6.0) * 3.0)
            let oy = cy + CGFloat(sin(phase * 6.0) * 5.0)
            ctx.setFillColor(CGColor(srgbRed: 0.0, green: 0.96, blue: 1.0, alpha: 0.95))
            ctx.fill(CGRect(x: ox - 3, y: oy - 3, width: 6, height: 6))
            return true

        case .skateboardOllie:
            let sx = cx - 16.0
            let sy = spriteY + 46.0
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.24, blue: 0.62, alpha: 1.0))
            ctx.fill(CGRect(x: sx, y: sy, width: 32, height: 4))
            ctx.setFillColor(CGColor(srgbRed: 0.0, green: 0.96, blue: 1.0, alpha: 1.0))
            ctx.fill(CGRect(x: sx + 4, y: sy + 4, width: 5, height: 4))
            ctx.fill(CGRect(x: sx + 23, y: sy + 4, width: 5, height: 4))
            return true

        case .juggleTokens:
            let cols: [CGColor] = [
                CGColor(srgbRed: 0.0, green: 0.96, blue: 1.0, alpha: 1.0),
                CGColor(srgbRed: 1.0, green: 0.24, blue: 0.62, alpha: 1.0),
                CGColor(srgbRed: 1.0, green: 0.82, blue: 0.1, alpha: 1.0),
            ]
            for (i, c) in cols.enumerated() {
                let a = phase * 5.5 + Double(i) * (2.0 * Double.pi / 3.0)
                let tx = cx + CGFloat(cos(a) * 18.0)
                let ty = spriteY - 6.0 + CGFloat(sin(a) * 9.0)
                ctx.setFillColor(c)
                ctx.fill(CGRect(x: tx - 3, y: ty - 3, width: 6, height: 6))
            }
            return true

        case .solderPcb:
            let px = cx + dir * 18.0
            let py = cy + 10.0
            ctx.setFillColor(CGColor(srgbRed: 0.12, green: 0.68, blue: 0.36, alpha: 1.0))
            ctx.fill(CGRect(x: px - 9, y: py + 4, width: 18, height: 7))
            ctx.setFillColor(CGColor(srgbRed: 0.80, green: 0.85, blue: 0.95, alpha: 1.0))
            ctx.fill(CGRect(x: px - 2, y: py - 5, width: 4, height: 8))
            if Int(phase * 12.0) % 3 == 0 {
                ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.90, blue: 0.25, alpha: 1.0))
                ctx.fill(CGRect(x: px - 4, y: py + 1, width: 4, height: 4))
                ctx.fill(CGRect(x: px + 2, y: py - 1, width: 3, height: 3))
            }
            return true

        case .oscilloscopeTune:
            let ox = cx + dir * 20.0
            let oy = cy + 4.0
            ctx.setFillColor(CGColor(srgbRed: 0.16, green: 0.18, blue: 0.28, alpha: 1.0))
            ctx.fill(CGRect(x: ox - 11, y: oy, width: 22, height: 15))
            ctx.setFillColor(CGColor(srgbRed: 0.04, green: 0.14, blue: 0.10, alpha: 1.0))
            ctx.fill(CGRect(x: ox - 9, y: oy + 2, width: 18, height: 11))
            ctx.setFillColor(CGColor(srgbRed: 0.20, green: 1.0, blue: 0.55, alpha: 1.0))
            for k in 0..<8 {
                let wy = CGFloat(sin(phase * 9.0 + Double(k) * 0.9) * 3.5)
                ctx.fill(CGRect(x: ox - 8 + CGFloat(k * 2), y: oy + 6.5 + wy, width: 2, height: 2))
            }
            return true

        case .rubberDuck:
            let dx = cx + dir * 20.0
            let dy = cy + 10.0
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.84, blue: 0.10, alpha: 1.0))
            ctx.fill(CGRect(x: dx - 6, y: dy + 4, width: 12, height: 7))
            ctx.fill(CGRect(x: dx - 3, y: dy - 2, width: 7, height: 7))
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.48, blue: 0.05, alpha: 1.0))
            ctx.fill(CGRect(x: dx + 4, y: dy + 1, width: 4, height: 3))
            ctx.setFillColor(CGColor(srgbRed: 0.05, green: 0.05, blue: 0.10, alpha: 1.0))
            ctx.fill(CGRect(x: dx + 1, y: dy, width: 2, height: 2))
            return true

        case .synthPatchbay:
            let sx = cx - 15.0
            let sy = cy + 7.0
            ctx.setFillColor(CGColor(srgbRed: 0.18, green: 0.16, blue: 0.30, alpha: 1.0))
            ctx.fill(CGRect(x: sx, y: sy, width: 30, height: 13))
            let b0 = Int(phase * 10.0) % 4
            for col in 0..<4 {
                ctx.setFillColor(col == b0 ? CGColor(srgbRed: 1.0, green: 0.24, blue: 0.62, alpha: 1.0) : CGColor(srgbRed: 0.0, green: 0.96, blue: 1.0, alpha: 0.85))
                ctx.fill(CGRect(x: sx + 3 + CGFloat(col * 7), y: sy + 3, width: 4, height: 4))
                ctx.fill(CGRect(x: sx + 4 + CGFloat(col * 7), y: sy + 9, width: 2, height: 3))
            }
            return true

        case .serverRackBlink:
            let rx = cx + dir * 21.0
            let ry = cy - 4.0
            ctx.setFillColor(CGColor(srgbRed: 0.12, green: 0.14, blue: 0.22, alpha: 1.0))
            ctx.fill(CGRect(x: rx - 7, y: ry, width: 14, height: 24))
            for r in 0..<4 {
                let on = (Int(phase * 9.0) + r) % 2 == 0
                ctx.setFillColor(on ? CGColor(srgbRed: 0.20, green: 1.0, blue: 0.55, alpha: 1.0) : CGColor(srgbRed: 0.0, green: 0.85, blue: 0.95, alpha: 0.45))
                ctx.fill(CGRect(x: rx - 4, y: ry + 3 + CGFloat(r * 5), width: 8, height: 2))
            }
            return true

        case .whiteboardMath:
            let wx = cx + dir * 20.0
            let wy = cy - 2.0
            ctx.setFillColor(CGColor(srgbRed: 0.94, green: 0.96, blue: 1.0, alpha: 1.0))
            ctx.fill(CGRect(x: wx - 11, y: wy, width: 22, height: 16))
            ctx.setFillColor(CGColor(srgbRed: 0.0, green: 0.65, blue: 0.95, alpha: 1.0))
            ctx.fill(CGRect(x: wx - 8, y: wy + 3, width: 9, height: 2))
            ctx.fill(CGRect(x: wx - 8, y: wy + 7, width: 14, height: 2))
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.24, blue: 0.62, alpha: 1.0))
            ctx.fill(CGRect(x: wx - 8, y: wy + 11, width: 11, height: 2))
            return true

        case .espressoDouble:
            let ex = cx + dir * 18.0
            let ey = cy + 9.0
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.72, blue: 0.10, alpha: 1.0))
            ctx.fill(CGRect(x: ex - 4, y: ey, width: 8, height: 9))
            ctx.fill(CGRect(x: ex + 6, y: ey, width: 8, height: 9))
            ctx.setFillColor(CGColor(srgbRed: 0.0, green: 0.96, blue: 1.0, alpha: 0.95))
            let zap = CGFloat((phase * 14.0).truncatingRemainder(dividingBy: 6.0))
            ctx.fill(CGRect(x: ex - 1, y: ey - 5 - zap, width: 2, height: 4))
            ctx.fill(CGRect(x: ex + 9, y: ey - 7 - zap, width: 2, height: 4))
            return true

        case .floppySave:
            let fx = cx + dir * 18.0
            let fy = cy + 5.0 + CGFloat(sin(phase * 4.0) * 3.0)
            ctx.setFillColor(CGColor(srgbRed: 0.30, green: 0.45, blue: 1.0, alpha: 1.0))
            ctx.fill(CGRect(x: fx - 7, y: fy, width: 14, height: 14))
            ctx.setFillColor(CGColor(srgbRed: 0.88, green: 0.92, blue: 1.0, alpha: 1.0))
            ctx.fill(CGRect(x: fx - 4, y: fy + 1, width: 8, height: 5))
            ctx.fill(CGRect(x: fx - 5, y: fy + 8, width: 10, height: 5))
            return true

        case .radarSweep:
            let rx = cx + dir * 20.0
            let ry = cy + 5.0
            ctx.setFillColor(CGColor(srgbRed: 0.04, green: 0.22, blue: 0.16, alpha: 0.95))
            ctx.fill(CGRect(x: rx - 9, y: ry, width: 18, height: 18))
            ctx.setFillColor(CGColor(srgbRed: 0.20, green: 1.0, blue: 0.55, alpha: 1.0))
            let a = phase * 5.0
            ctx.fill(CGRect(x: rx - 1, y: ry + 8, width: 3, height: 3))
            ctx.fill(CGRect(x: rx + CGFloat(cos(a) * 6.0), y: ry + 8 + CGFloat(sin(a) * 6.0), width: 3, height: 3))
            return true

        case .terminalMatrix:
            ctx.setFillColor(CGColor(srgbRed: 0.20, green: 1.0, blue: 0.55, alpha: 0.92))
            for col in 0..<4 {
                let x = cx - 22.0 + CGFloat(col * 14)
                let yOff = CGFloat((phase * 24.0 + Double(col * 6)).truncatingRemainder(dividingBy: 26.0))
                ctx.fill(CGRect(x: x, y: spriteY - 8 + yOff, width: 2, height: 6))
            }
            return true

        default:
            return false
        }
    }

    private func drawAlertCelebrateProps(ctx: CGContext, cx: CGFloat, cy: CGFloat, spriteX: CGFloat, spriteY: CGFloat, px: CGFloat, dir: CGFloat) {
        switch currentAnim {
        case .flagWave:
            let fx = cx + dir * 20.0
            let fy = spriteY + 4.0
            ctx.setFillColor(CGColor(srgbRed: 0.92, green: 0.94, blue: 1.0, alpha: 1.0))
            ctx.fill(CGRect(x: fx, y: fy - 10, width: 2, height: 26))
            let wave = (Int(phase * 10.0) % 2 == 0) ? CGFloat(0.0) : CGFloat(2.0)
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.72, blue: 0.0, alpha: 1.0))
            ctx.fill(CGRect(x: fx + 2, y: fy - 10 + wave, width: 12, height: 8))

        case .megaphoneShout:
            let mx = cx + dir * 18.0
            let my = cy - 4.0
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.30, blue: 0.45, alpha: 1.0))
            ctx.fill(CGRect(x: mx - 4, y: my, width: 10, height: 6))
            let ringShift = CGFloat((phase * 18.0).truncatingRemainder(dividingBy: 12.0))
            ctx.setFillColor(CGColor(srgbRed: 0.0, green: 0.96, blue: 1.0, alpha: max(0.2, 1.0 - ringShift / 13.0)))
            ctx.fill(CGRect(x: mx + dir * (10.0 + ringShift), y: my - 4, width: 3, height: 14))

        case .sirenHat:
            let redActive = Int(phase * 10.0) % 2 == 0
            ctx.setFillColor(CGColor(srgbRed: 0.25, green: 0.28, blue: 0.38, alpha: 1.0))
            ctx.fill(CGRect(x: cx - 7, y: spriteY - 2, width: 14, height: 3))
            ctx.setFillColor(redActive ? CGColor(srgbRed: 1.0, green: 0.2, blue: 0.28, alpha: 1.0) : CGColor(srgbRed: 0.0, green: 0.92, blue: 1.0, alpha: 1.0))
            ctx.fill(CGRect(x: cx - 5, y: spriteY - 8, width: 10, height: 6))

        case .laserEyes:
            let eyeY = spriteY + 6.0 * px
            let beamLen: CGFloat = 40.0
            let bx = flipSprite ? (cx - beamLen - 6.0) : (cx + 6.0)
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.15, blue: 0.45, alpha: 0.95))
            ctx.fill(CGRect(x: bx, y: eyeY, width: beamLen, height: 3.0))
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.95, blue: 0.60, alpha: 1.0))
            ctx.fill(CGRect(x: bx, y: eyeY + 1.0, width: beamLen, height: 1.5))

        case .drumRoll:
            let dy = cy + 12.0
            ctx.setFillColor(CGColor(srgbRed: 0.95, green: 0.25, blue: 0.55, alpha: 1.0))
            ctx.fill(CGRect(x: cx - 10, y: dy, width: 20, height: 9))
            ctx.setFillColor(CGColor(srgbRed: 0.95, green: 0.95, blue: 1.0, alpha: 1.0))
            ctx.fill(CGRect(x: cx - 10, y: dy, width: 20, height: 3))
            let hitL = (Int(phase * 16.0) % 2 == 0) ? CGFloat(-3.0) : CGFloat(1.0)
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.85, blue: 0.25, alpha: 1.0))
            ctx.fill(CGRect(x: cx - 6, y: dy - 4 + hitL, width: 3, height: 5))
            ctx.fill(CGRect(x: cx + 3, y: dy - 4 - hitL, width: 3, height: 5))

        case .knockGlass:
            let kx = cx + dir * 20.0
            let ky = cy - 4.0
            let pulse = CGFloat((phase * 16.0).truncatingRemainder(dividingBy: 10.0))
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.85, blue: 0.15, alpha: max(0.2, 1.0 - pulse / 11.0)))
            ctx.fill(CGRect(x: kx - pulse, y: ky - pulse, width: 4 + pulse * 2, height: 2))
            ctx.fill(CGRect(x: kx - pulse, y: ky + 4 + pulse, width: 4 + pulse * 2, height: 2))

        case .hourglassFlip:
            let hx = cx + dir * 19.0
            let hy = cy + 2.0
            ctx.setFillColor(CGColor(srgbRed: 0.95, green: 0.85, blue: 0.25, alpha: 1.0))
            ctx.fill(CGRect(x: hx - 6, y: hy - 2, width: 12, height: 2))
            ctx.fill(CGRect(x: hx - 6, y: hy + 14, width: 12, height: 2))
            ctx.setFillColor(CGColor(srgbRed: 0.0, green: 0.96, blue: 1.0, alpha: 0.85))
            ctx.fill(CGRect(x: hx - 4, y: hy, width: 8, height: 6))
            ctx.fill(CGRect(x: hx - 4, y: hy + 8, width: 8, height: 6))

        case .spotlightBeam:
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.95, blue: 0.45, alpha: 0.22))
            ctx.fill(CGRect(x: cx - 22, y: spriteY - 12, width: 44, height: 64))

        case .pagerBuzz:
            let pxPos = cx + dir * 18.0
            let pyPos = cy + 6.0
            ctx.setFillColor(CGColor(srgbRed: 0.20, green: 1.0, blue: 0.55, alpha: 1.0))
            ctx.fill(CGRect(x: pxPos - 6, y: pyPos, width: 12, height: 8))
            if Int(phase * 10.0) % 2 == 0 {
                ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.85, blue: 0.0, alpha: 1.0))
                ctx.fill(CGRect(x: pxPos - 8, y: pyPos - 3, width: 3, height: 3))
                ctx.fill(CGRect(x: pxPos + 5, y: pyPos - 3, width: 3, height: 3))
            }

        case .fireworksCheer, .confettiPop:
            let fColors: [CGColor] = [
                CGColor(srgbRed: 1.0, green: 0.24, blue: 0.62, alpha: 1.0),
                CGColor(srgbRed: 0.0, green: 0.96, blue: 1.0, alpha: 1.0),
                CGColor(srgbRed: 1.0, green: 0.85, blue: 0.20, alpha: 1.0),
            ]
            let rad = CGFloat((phase * 28.0).truncatingRemainder(dividingBy: 20.0)) + 4.0
            let bx = cx - 16.0
            let by = spriteY - 8.0
            for (i, c) in fColors.enumerated() {
                let a = Double(i) * 2.1 + phase * 3.0
                let sx = bx + CGFloat(cos(a)) * rad
                let sy = by + CGFloat(sin(a)) * rad
                ctx.setFillColor(c)
                ctx.fill(CGRect(x: sx, y: sy, width: 3, height: 3))
                ctx.fill(CGRect(x: cx + 16.0 - CGFloat(cos(a)) * rad, y: by + CGFloat(sin(a)) * rad, width: 3, height: 3))
            }

        case .trophyLift:
            let tx = cx + dir * 18.0
            let ty = spriteY + 4.0
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.82, blue: 0.10, alpha: 1.0))
            ctx.fill(CGRect(x: tx - 6, y: ty, width: 12, height: 8))
            ctx.fill(CGRect(x: tx - 2, y: ty + 8, width: 4, height: 5))
            ctx.fill(CGRect(x: tx - 5, y: ty + 13, width: 10, height: 3))

        case .matrixShades:
            let drop = CGFloat(min(1.0, animElapsed * 1.8))
            let targetY = spriteY + 5.5 * px
            let gy = spriteY - 12.0 + (targetY - (spriteY - 12.0)) * drop
            ctx.setFillColor(CGColor(srgbRed: 0.05, green: 0.05, blue: 0.09, alpha: 1.0))
            ctx.fill(CGRect(x: cx - 15, y: gy, width: 30, height: 6))
            ctx.fill(CGRect(x: cx - 14, y: gy + 6, width: 10, height: 3))
            ctx.fill(CGRect(x: cx + 4, y: gy + 6, width: 10, height: 3))
            if drop >= 1.0 {
                ctx.setFillColor(CGColor(srgbRed: 1.0, green: 1.0, blue: 1.0, alpha: 0.95))
                ctx.fill(CGRect(x: cx - 11, y: gy + 2, width: 4, height: 2))
                ctx.fill(CGRect(x: cx + 7, y: gy + 2, width: 4, height: 2))
            }

        default:
            break
        }
    }

    private static var badgeFontCache: [CGFloat: NSFont] = [:]

    static func resolveBadgeFont(size: CGFloat) -> NSFont {
        if let cached = badgeFontCache[size] {
            return cached
        }
        let candidateNames = [
            "BigBlueTerm437NFM",
            "BigBlueTerm437NerdFontMono-Regular",
            "BigBlueTerm437NF",
            "BigBlueTerm437NerdFont-Regular",
            "BigBlueTerm437",
            "BigBlueTermPlusNFM",
            "BigBlueTermPlusNerdFontMono-Regular",
        ]
        for name in candidateNames {
            if let font = NSFont(name: name, size: size) {
                badgeFontCache[size] = font
                return font
            }
        }
        let families = NSFontManager.shared.availableFontFamilies
            .filter { $0.lowercased().contains("bigblueterm437") }
            .sorted { lhs, rhs in
                let lMono = lhs.lowercased().contains("mono") ? 0 : 1
                let rMono = rhs.lowercased().contains("mono") ? 0 : 1
                return lMono < rMono
            }
        for fam in families {
            if let members = NSFontManager.shared.availableMembers(ofFontFamily: fam) {
                for member in members {
                    if let psName = member.first as? String,
                       let font = NSFont(name: psName, size: size) {
                        badgeFontCache[size] = font
                        return font
                    }
                }
            }
        }
        let fallback = NSFont.monospacedSystemFont(ofSize: size, weight: .bold)
        badgeFontCache[size] = fallback
        return fallback
    }

    private func drawMoodOverlay(ctx: CGContext, centerX: CGFloat, topY: CGFloat) {
        switch mood {
        case .alert:
            let flashCyan = Int(phase * 4.5) % 2 == 0
            let bgColor = flashCyan
                ? CGColor(srgbRed: 0.00, green: 0.85, blue: 0.95, alpha: 0.95)
                : CGColor(srgbRed: 1.00, green: 0.72, blue: 0.00, alpha: 0.95)
            let borderColor = CGColor(srgbRed: 0.08, green: 0.06, blue: 0.15, alpha: 1.0)
            let text = labelText.isEmpty ? "!" : labelText
            let font = PetCanvasView.resolveBadgeFont(size: 13.5)
            let textSize = (text as NSString).size(withAttributes: [.font: font])
            let maxAlertW = min(176.0, max(34.0, bounds.width - 10.0))
            let bubbleWidth = min(maxAlertW, max(34.0, ceil(textSize.width) + 18.0))
            let bubbleHeight = max(24.0, ceil(textSize.height) + 10.0)
            let bx = max(3.0, min(bounds.width - bubbleWidth - 3.0, centerX - bubbleWidth * 0.5))
            let bubbleRect = CGRect(x: bx, y: topY, width: bubbleWidth, height: bubbleHeight)

            ctx.setFillColor(borderColor)
            ctx.fill(bubbleRect.insetBy(dx: -2, dy: -2))
            ctx.setFillColor(bgColor)
            ctx.fill(bubbleRect)

            ctx.setFillColor(borderColor)
            ctx.fill(CGRect(x: centerX - 4, y: topY + bubbleHeight, width: 8, height: 5))
            ctx.setFillColor(bgColor)
            ctx.fill(CGRect(x: centerX - 3, y: topY + bubbleHeight - 1, width: 6, height: 4))

            drawMarqueeText(
                text,
                in: bubbleRect.insetBy(dx: 7.0, dy: 2.0),
                font: font,
                color: NSColor(srgbRed: 0.05, green: 0.04, blue: 0.12, alpha: 1.0),
                elapsed: max(0.0, phase - labelChangedAt),
                speed: 46.0,
                pauseSec: 0.65,
                separator: "   ·   ",
                ctx: ctx
            )

        case .working:
            let beat = Int(phase * 4.0) % 2
            let noteColor = beat == 0
                ? CGColor(srgbRed: 0.00, green: 0.96, blue: 1.00, alpha: 0.95)
                : CGColor(srgbRed: 1.00, green: 0.24, blue: 0.62, alpha: 0.95)
            let ny = topY + CGFloat(sin(phase * 7.0) * 2.0)
            let nx = centerX + 16.0
            ctx.setFillColor(noteColor)
            ctx.fill(CGRect(x: nx, y: ny + 6, width: 4, height: 4))
            ctx.fill(CGRect(x: nx + 3, y: ny, width: 2, height: 9))
            ctx.fill(CGRect(x: nx + 3, y: ny, width: 5, height: 2))

        case .celebrate:
            let gold = CGColor(srgbRed: 1.00, green: 0.80, blue: 0.05, alpha: 1.0)
            let cyan = CGColor(srgbRed: 0.00, green: 0.96, blue: 1.00, alpha: 1.0)
            let offset = CGFloat(sin(phase * 8.0) * 3.0)
            drawPixelStar(ctx: ctx, x: centerX - 18, y: topY + 5 - offset, color: gold)
            drawPixelStar(ctx: ctx, x: centerX + 18, y: topY + 5 + offset, color: cyan)
            let label = labelText.isEmpty ? "★" : labelText
            let font = PetCanvasView.resolveBadgeFont(size: 13.0)
            let textSize = (label as NSString).size(withAttributes: [.font: font])
            let w = max(36.0, ceil(textSize.width) + 14.0)
            drawBadgeText(
                label,
                in: CGRect(x: centerX - w * 0.5, y: topY - 1, width: w, height: 22),
                color: NSColor(srgbRed: 1.00, green: 0.85, blue: 0.15, alpha: 1.0),
                fontSize: 13.0
            )

        case .idle:
            if currentAnim == .napCurl || currentAnim == .loafMode {
                let drift = CGFloat((phase * 14.0).truncatingRemainder(dividingBy: 12.0))
                let zColor = NSColor(srgbRed: 0.66, green: 0.58, blue: 1.00, alpha: max(0.25, 1.0 - drift / 14.0))
                drawBadgeText(
                    "zZ",
                    in: CGRect(x: centerX + 10, y: topY + 12 - drift, width: 30, height: 18),
                    color: zColor,
                    fontSize: 12.0
                )
            }
        }

        if eyeMode != "off" {
            let dotPulse = 0.55 + 0.45 * sin(phase * 5.0)
            let dotColor = eyeRec
                ? CGColor(srgbRed: 1.00, green: 0.18, blue: 0.34, alpha: CGFloat(dotPulse))
                : CGColor(srgbRed: 0.00, green: 0.94, blue: 1.00, alpha: CGFloat(dotPulse))
            let ringColor = CGColor(srgbRed: 0.05, green: 0.04, blue: 0.12, alpha: 0.9)
            let dx = centerX + 20.0
            let dy = topY + 26.0
            ctx.setFillColor(ringColor)
            ctx.fillEllipse(in: CGRect(x: dx - 4.0, y: dy - 4.0, width: 8.0, height: 8.0))
            ctx.setFillColor(dotColor)
            ctx.fillEllipse(in: CGRect(x: dx - 2.5, y: dy - 2.5, width: 5.0, height: 5.0))
        }

        if !whisperText.isEmpty && phase < whisperUntil {
            let fullText = String(whisperText.prefix(88))
            let font = PetCanvasView.resolveBadgeFont(size: 12.5)
            let textSize = (fullText as NSString).size(withAttributes: [.font: font])
            let maxBubbleW = min(max(60.0, bounds.width - 10.0), 260.0)
            let bw = min(maxBubbleW, max(60.0, ceil(textSize.width) + 20.0))
            let bh: CGFloat = max(26.0, ceil(textSize.height) + 10.0)
            let bx = max(4.0, min(bounds.width - bw - 4.0, centerX - bw * 0.5))
            let extraClearance: CGFloat = (mood == .alert) ? (bh + 12.0) : (mood == .celebrate ? (bh + 6.0) : 6.0)
            let wy = max(3.0, topY - extraClearance)
            let rect = CGRect(x: bx, y: wy, width: bw, height: bh)
            let fade = CGFloat(min(1.0, max(0.0, (whisperUntil - phase) * 2.0)))

            // Double-pixel retro arcade border + dark CRT background + corner accents
            ctx.setFillColor(CGColor(srgbRed: 0.04, green: 0.03, blue: 0.10, alpha: 0.96 * fade))
            ctx.fill(rect.insetBy(dx: -3.0, dy: -3.0))
            ctx.setFillColor(activeSkin.primaryAccent.copy(alpha: 0.94 * fade) ?? activeSkin.primaryAccent)
            ctx.fill(rect.insetBy(dx: -1.5, dy: -1.5))
            ctx.setFillColor(CGColor(srgbRed: 0.055, green: 0.047, blue: 0.133, alpha: 0.94 * fade))
            ctx.fill(rect)

            // Pixel corner notches in secondary accent
            ctx.setFillColor(activeSkin.secondaryAccent.copy(alpha: 0.9 * fade) ?? activeSkin.secondaryAccent)
            ctx.fill(CGRect(x: bx - 1.5, y: wy - 1.5, width: 3.0, height: 3.0))
            ctx.fill(CGRect(x: bx + bw - 1.5, y: wy - 1.5, width: 3.0, height: 3.0))

            // Pointer tail to pet
            let tailX = max(bx + 8.0, min(bx + bw - 14.0, centerX - 3.0))
            ctx.setFillColor(activeSkin.primaryAccent.copy(alpha: 0.94 * fade) ?? activeSkin.primaryAccent)
            ctx.fill(CGRect(x: tailX, y: wy + bh, width: 6.0, height: 4.0))
            ctx.fill(CGRect(x: tailX + 1.0, y: wy + bh + 4.0, width: 3.0, height: 2.0))

            let textColor = NSColor(srgbRed: 0.96, green: 0.98, blue: 1.00, alpha: fade)
            drawMarqueeText(
                fullText,
                in: rect.insetBy(dx: 8.0, dy: 2.0),
                font: font,
                color: textColor,
                elapsed: max(0.0, phase - whisperStartedAt),
                speed: 56.0,
                pauseSec: 0.90,
                separator: "   ★   ",
                ctx: ctx
            )
        }
    }

    private func drawMarqueeText(
        _ text: String,
        in rect: CGRect,
        font: NSFont,
        color: NSColor,
        elapsed: Double,
        speed: CGFloat = 54.0,
        pauseSec: Double = 0.85,
        separator: String = "   ★   ",
        ctx: CGContext
    ) {
        let attrs: [NSAttributedString.Key: Any] = [
            .font: font,
            .foregroundColor: color,
        ]
        let textSize = (text as NSString).size(withAttributes: attrs)
        let ty = rect.origin.y + max(0.0, (rect.height - textSize.height) * 0.5)
        if textSize.width <= rect.width {
            let dx = max(0.0, (rect.width - textSize.width) * 0.5)
            (text as NSString).draw(at: NSPoint(x: rect.origin.x + dx, y: ty), withAttributes: attrs)
            return
        }

        ctx.saveGState()
        ctx.clip(to: rect)
        let fullLoop = text + separator
        let loopW = (fullLoop as NSString).size(withAttributes: attrs).width
        let scrollElapsed = max(0.0, elapsed - pauseSec)
        let offset = CGFloat((scrollElapsed * Double(speed)).truncatingRemainder(dividingBy: max(1.0, Double(loopW))))
        (fullLoop as NSString).draw(at: NSPoint(x: rect.origin.x - offset, y: ty), withAttributes: attrs)
        (fullLoop as NSString).draw(at: NSPoint(x: rect.origin.x - offset + loopW, y: ty), withAttributes: attrs)
        ctx.restoreGState()
    }

    private func drawPixelStar(ctx: CGContext, x: CGFloat, y: CGFloat, color: CGColor) {
        ctx.setFillColor(color)
        ctx.fill(CGRect(x: x - 1, y: y - 4, width: 2, height: 8))
        ctx.fill(CGRect(x: x - 4, y: y - 1, width: 8, height: 2))
    }

    private func drawBadgeText(_ text: String, in rect: CGRect, color: NSColor, fontSize: CGFloat = 14.0) {
        let style = NSMutableParagraphStyle()
        style.alignment = .center
        let font = PetCanvasView.resolveBadgeFont(size: fontSize)
        let attrs: [NSAttributedString.Key: Any] = [
            .font: font,
            .foregroundColor: color,
            .paragraphStyle: style,
        ]
        let textSize = (text as NSString).size(withAttributes: attrs)
        let dy = max(0.0, (rect.height - textSize.height) * 0.5)
        let drawRect = CGRect(x: rect.origin.x, y: rect.origin.y + dy, width: rect.width, height: ceil(textSize.height) + 2.0)
        (text as NSString).draw(in: drawRect, withAttributes: attrs)
    }
}

final class ScoutCanvasView: NSView {
    var mode: String = "off"
    var badgeLabel: String = "!"
    var activeSkin: PetSkin = .synth
    var phase: Double = 0.0

    override var isFlipped: Bool { true }
    override var isOpaque: Bool { false }

    override func draw(_ dirtyRect: NSRect) {
        guard let ctx = NSGraphicsContext.current?.cgContext else { return }
        ctx.clear(bounds)
        ctx.setShouldAntialias(false)
        ctx.interpolationQuality = .none

        let cx = bounds.width * 0.5
        let bob = CGFloat(sin(phase * 6.5) * 3.0)
        let cy = bounds.height * 0.5 + 4.0 + bob

        // Radar ring pulse
        let ringR = CGFloat(12.0 + (phase * 14.0).truncatingRemainder(dividingBy: 10.0))
        let ringAlpha = CGFloat(max(0.08, 0.55 - Double(ringR - 12.0) / 18.0))
        ctx.setFillColor(activeSkin.primaryAccent.copy(alpha: ringAlpha) ?? activeSkin.primaryAccent)
        ctx.fill(CGRect(x: cx - ringR, y: cy - 1, width: 2, height: 2))
        ctx.fill(CGRect(x: cx + ringR - 2, y: cy - 1, width: 2, height: 2))
        ctx.fill(CGRect(x: cx - 1, y: cy - ringR * 0.65, width: 2, height: 2))

        // Mini cyber-drone shell + fluttering wings + eye
        let wingY: CGFloat = (Int(phase * 14.0) % 2 == 0) ? -3.0 : 0.0
        ctx.setFillColor(activeSkin.secondaryAccent)
        ctx.fill(CGRect(x: cx - 14, y: cy - 2 + wingY, width: 5, height: 4))
        ctx.fill(CGRect(x: cx + 9, y: cy - 2 - wingY, width: 5, height: 4))

        ctx.setFillColor(CGColor(srgbRed: 0.08, green: 0.07, blue: 0.16, alpha: 1.0))
        ctx.fill(CGRect(x: cx - 9, y: cy - 7, width: 18, height: 14))
        ctx.setFillColor(activeSkin.primaryAccent)
        ctx.fill(CGRect(x: cx - 7, y: cy - 5, width: 14, height: 10))
        ctx.setFillColor(CGColor(srgbRed: 0.98, green: 0.98, blue: 1.0, alpha: 1.0))
        ctx.fill(CGRect(x: cx - 3, y: cy - 2, width: 6, height: 4))

        if mode == "alert" {
            let flash = Int(phase * 5.0) % 2 == 0
            let bx = cx - 9.0
            let by = cy - 24.0
            ctx.setFillColor(CGColor(srgbRed: 0.06, green: 0.05, blue: 0.14, alpha: 1.0))
            ctx.fill(CGRect(x: bx - 1, y: by - 1, width: 20, height: 14))
            ctx.setFillColor(flash ? CGColor(srgbRed: 1.0, green: 0.72, blue: 0.0, alpha: 0.96) : activeSkin.primaryAccent)
            ctx.fill(CGRect(x: bx, y: by, width: 18, height: 12))
            let txt = badgeLabel.isEmpty ? "!" : String(badgeLabel.prefix(2))
            let attrs: [NSAttributedString.Key: Any] = [
                .font: NSFont.monospacedSystemFont(ofSize: 10.0, weight: .bold),
                .foregroundColor: NSColor(srgbRed: 0.05, green: 0.04, blue: 0.12, alpha: 1.0),
            ]
            let sz = (txt as NSString).size(withAttributes: attrs)
            (txt as NSString).draw(at: NSPoint(x: bx + (18.0 - sz.width) * 0.5, y: by + (12.0 - sz.height) * 0.5), withAttributes: attrs)
        }
    }
}

final class ToyCanvasView: NSView {
    var itemKind: String = "ball"
    var activeSkin: PetSkin = .synth
    var phase: Double = 0.0

    override var isFlipped: Bool { true }
    override var isOpaque: Bool { false }

    override func draw(_ dirtyRect: NSRect) {
        guard let ctx = NSGraphicsContext.current?.cgContext else { return }
        ctx.clear(bounds)
        ctx.setShouldAntialias(false)
        ctx.interpolationQuality = .none

        let cx = bounds.width * 0.5
        let cy = bounds.height * 0.5

        switch itemKind {
        case "ball":
            ctx.setFillColor(CGColor(srgbRed: 0.08, green: 0.06, blue: 0.14, alpha: 1.0))
            ctx.fill(CGRect(x: cx - 9, y: cy - 9, width: 18, height: 18))
            ctx.setFillColor(activeSkin.primaryAccent)
            ctx.fill(CGRect(x: cx - 7, y: cy - 7, width: 14, height: 14))
            let spin = (Int(phase * 10.0) % 2 == 0) ? CGFloat(-3.0) : CGFloat(1.0)
            ctx.setFillColor(activeSkin.secondaryAccent)
            ctx.fill(CGRect(x: cx + spin, y: cy - 5, width: 4, height: 10))
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 1.0, blue: 1.0, alpha: 0.9))
            ctx.fill(CGRect(x: cx - 5, y: cy - 5, width: 3, height: 3))

        case "yarn":
            ctx.setFillColor(activeSkin.secondaryAccent)
            ctx.fill(CGRect(x: cx - 8, y: cy - 8, width: 16, height: 16))
            ctx.setFillColor(activeSkin.primaryAccent)
            ctx.fill(CGRect(x: cx - 6, y: cy - 3, width: 12, height: 2))
            ctx.fill(CGRect(x: cx - 2, y: cy - 6, width: 2, height: 12))

        case "laser":
            let r = CGFloat(6.0 + abs(sin(phase * 10.0)) * 4.0)
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.14, blue: 0.30, alpha: 0.38))
            ctx.fill(CGRect(x: cx - r, y: cy - r, width: r * 2, height: r * 2))
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.25, blue: 0.40, alpha: 1.0))
            ctx.fill(CGRect(x: cx - 4, y: cy - 4, width: 8, height: 8))
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.95, blue: 0.95, alpha: 1.0))
            ctx.fill(CGRect(x: cx - 1.5, y: cy - 1.5, width: 3, height: 3))

        case "drone":
            ctx.setFillColor(activeSkin.primaryAccent)
            ctx.fill(CGRect(x: cx - 12, y: cy - 6, width: 24, height: 3))
            ctx.setFillColor(CGColor(srgbRed: 0.12, green: 0.14, blue: 0.24, alpha: 1.0))
            ctx.fill(CGRect(x: cx - 7, y: cy - 3, width: 14, height: 9))
            ctx.setFillColor(activeSkin.secondaryAccent)
            ctx.fill(CGRect(x: cx - 3, y: cy, width: 6, height: 3))

        case "coffee":
            ctx.setFillColor(CGColor(srgbRed: 0.96, green: 0.96, blue: 1.0, alpha: 1.0))
            ctx.fill(CGRect(x: cx - 6, y: cy - 6, width: 12, height: 13))
            ctx.setFillColor(activeSkin.secondaryAccent)
            ctx.fill(CGRect(x: cx - 6, y: cy - 2, width: 12, height: 4))

        case "ramen":
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.24, blue: 0.56, alpha: 1.0))
            ctx.fill(CGRect(x: cx - 9, y: cy - 1, width: 18, height: 9))
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.86, blue: 0.35, alpha: 1.0))
            ctx.fill(CGRect(x: cx - 7, y: cy - 5, width: 14, height: 4))

        case "pizza":
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.78, blue: 0.22, alpha: 1.0))
            ctx.fill(CGRect(x: cx - 7, y: cy - 6, width: 14, height: 4))
            ctx.fill(CGRect(x: cx - 5, y: cy - 2, width: 10, height: 4))
            ctx.fill(CGRect(x: cx - 3, y: cy + 2, width: 6, height: 4))
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.25, blue: 0.25, alpha: 1.0))
            ctx.fill(CGRect(x: cx - 2, y: cy - 3, width: 3, height: 3))

        case "boba":
            ctx.setFillColor(CGColor(srgbRed: 0.88, green: 0.72, blue: 1.0, alpha: 0.95))
            ctx.fill(CGRect(x: cx - 6, y: cy - 4, width: 12, height: 14))
            ctx.setFillColor(activeSkin.primaryAccent)
            ctx.fill(CGRect(x: cx - 1, y: cy - 11, width: 3, height: 8))
            ctx.setFillColor(CGColor(srgbRed: 0.10, green: 0.08, blue: 0.16, alpha: 1.0))
            ctx.fill(CGRect(x: cx - 4, y: cy + 5, width: 3, height: 3))
            ctx.fill(CGRect(x: cx + 1, y: cy + 6, width: 3, height: 3))

        case "battery":
            ctx.setFillColor(CGColor(srgbRed: 0.20, green: 1.0, blue: 0.55, alpha: 1.0))
            ctx.fill(CGRect(x: cx - 6, y: cy - 6, width: 12, height: 14))
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.85, blue: 0.15, alpha: 1.0))
            ctx.fill(CGRect(x: cx - 3, y: cy - 9, width: 6, height: 3))
            ctx.fill(CGRect(x: cx - 2, y: cy - 3, width: 4, height: 8))

        case "floppy":
            ctx.setFillColor(CGColor(srgbRed: 0.28, green: 0.48, blue: 1.0, alpha: 1.0))
            ctx.fill(CGRect(x: cx - 7, y: cy - 7, width: 14, height: 14))
            ctx.setFillColor(CGColor(srgbRed: 0.92, green: 0.95, blue: 1.0, alpha: 1.0))
            ctx.fill(CGRect(x: cx - 4, y: cy - 6, width: 8, height: 5))

        case "sushi":
            ctx.setFillColor(CGColor(srgbRed: 0.98, green: 0.98, blue: 1.0, alpha: 1.0))
            ctx.fill(CGRect(x: cx - 8, y: cy - 2, width: 16, height: 8))
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.42, blue: 0.28, alpha: 1.0))
            ctx.fill(CGRect(x: cx - 8, y: cy - 6, width: 16, height: 4))
            ctx.setFillColor(CGColor(srgbRed: 0.10, green: 0.14, blue: 0.18, alpha: 1.0))
            ctx.fill(CGRect(x: cx - 2, y: cy - 6, width: 4, height: 12))

        default:
            ctx.setFillColor(activeSkin.primaryAccent)
            ctx.fill(CGRect(x: cx - 5, y: cy - 5, width: 10, height: 10))
        }
    }
}

struct BreakoutBrick {
    var x: Double
    var y: Double
    var w: Double
    var h: Double
    var hp: Int
    var maxHp: Int
    var points: Int
    var color: CGColor
}

struct BreakoutBall {
    var x: Double
    var y: Double
    var vx: Double
    var vy: Double
    var trail: [(Double, Double)] = []
}

struct BreakoutCapsule {
    var x: Double
    var y: Double
    var kind: String // "W", "M", "L", "+"
}

struct BreakoutLaser {
    var x: Double
    var y: Double
}

struct BreakoutShard {
    var x: Double
    var y: Double
    var vx: Double
    var vy: Double
    var color: CGColor
    var bornAt: Double
}

final class BreakoutEngine {
    var active: Bool = false
    var autoPlay: Bool = false
    var arenaX: Double = 80.0
    var arenaY: Double = 80.0
    var arenaW: Double = 640.0
    var arenaH: Double = 420.0

    var score: Int = 0
    var highScore: Int = 0
    var wave: Int = 1
    var lives: Int = 3
    var combo: Int = 0
    var bricksBroken: Int = 0

    var paddleX: Double = 320.0
    var paddleY: Double = 396.0
    var basePaddleW: Double = 96.0
    var paddleW: Double = 96.0
    var wideUntil: Double = 0.0
    var laserUntil: Double = 0.0
    var nextLaserAt: Double = 0.0

    var bricks: [BreakoutBrick] = []
    var balls: [BreakoutBall] = []
    var capsules: [BreakoutCapsule] = []
    var lasers: [BreakoutLaser] = []
    var shards: [BreakoutShard] = []

    var bannerText: String = ""
    var bannerUntil: Double = 0.0
    var gameOverAt: Double? = nil
    var paddleHitThisTick: Bool = false
    var ballDirX: Double = 1.0

    func updateWinRect(_ wr: (Double, Double, Double, Double)) {
        let nx = wr.0 + 14.0
        let ny = wr.1 + 30.0
        let nw = max(320.0, wr.2 - 28.0)
        let nh = max(220.0, wr.3 - 44.0)
        if abs(nw - arenaW) > 12.0 || abs(nh - arenaH) > 12.0 {
            let scaleX = nw / max(1.0, arenaW)
            for idx in bricks.indices {
                bricks[idx].x *= scaleX
                bricks[idx].w *= scaleX
            }
            paddleX *= scaleX
        }
        arenaX = nx
        arenaY = ny
        arenaW = nw
        arenaH = nh
        paddleY = arenaH - 18.0
        paddleX = min(max(paddleW * 0.5 + 8.0, paddleX), arenaW - paddleW * 0.5 - 8.0)
    }

    func start(auto: Bool, wr: (Double, Double, Double, Double), hiScore: Int, nowPhase: Double) {
        active = true
        autoPlay = auto
        score = 0
        highScore = max(highScore, hiScore)
        wave = 1
        lives = 3
        combo = 0
        bricksBroken = 0
        wideUntil = 0.0
        laserUntil = 0.0
        gameOverAt = nil
        capsules.removeAll()
        lasers.removeAll()
        shards.removeAll()
        updateWinRect(wr)
        paddleW = basePaddleW
        paddleX = arenaW * 0.5
        buildWave(1, nowPhase: nowPhase)
        spawnBall()
        bannerText = auto ? "AUTO BREAKOUT · WAVE 1" : "BREAKOUT · WAVE 1"
        bannerUntil = nowPhase + 2.2
    }

    func stop() {
        active = false
        balls.removeAll()
        bricks.removeAll()
        capsules.removeAll()
        lasers.removeAll()
        shards.removeAll()
        gameOverAt = nil
    }

    private func spawnBall() {
        let b = BreakoutBall(
            x: paddleX,
            y: paddleY - 14.0,
            vx: (Bool.random() ? 1.0 : -1.0) * 190.0,
            vy: -275.0
        )
        balls.append(b)
    }

    func buildWave(_ w: Int, nowPhase: Double) {
        bricks.removeAll()
        let cols = 10
        let rows = 5
        let sidePad = 18.0
        let gap = 4.0
        let bw = (arenaW - sidePad * 2.0 - Double(cols - 1) * gap) / Double(cols)
        let bh = 14.0
        let topStart = 44.0
        let rowColors: [CGColor] = [
            CGColor(srgbRed: 1.00, green: 0.18, blue: 0.42, alpha: 0.94),
            CGColor(srgbRed: 1.00, green: 0.54, blue: 0.08, alpha: 0.94),
            CGColor(srgbRed: 1.00, green: 0.85, blue: 0.14, alpha: 0.94),
            CGColor(srgbRed: 0.20, green: 0.96, blue: 0.56, alpha: 0.94),
            CGColor(srgbRed: 0.00, green: 0.92, blue: 1.00, alpha: 0.94),
        ]
        let rowPoints = [50, 40, 30, 20, 10]
        let pat = (w - 1) % 4
        let invaderMask: [[Int]] = [
            [0, 0, 1, 0, 0, 0, 0, 1, 0, 0],
            [0, 0, 0, 1, 1, 1, 1, 0, 0, 0],
            [0, 1, 1, 0, 1, 1, 0, 1, 1, 0],
            [1, 1, 1, 1, 1, 1, 1, 1, 1, 1],
            [0, 1, 0, 1, 0, 0, 1, 0, 1, 0],
        ]

        for r in 0..<rows {
            for c in 0..<cols {
                var include = true
                var hp = 1
                if pat == 1 {
                    include = invaderMask[r][c] == 1
                } else if pat == 2 {
                    hp = (r == 0) ? 2 : 1
                } else if pat == 3 {
                    include = abs(Double(c) - 4.5) + abs(Double(r) - 2.0) <= 4.5
                }
                if !include { continue }
                let bx = sidePad + Double(c) * (bw + gap)
                let by = topStart + Double(r) * (bh + gap)
                bricks.append(
                    BreakoutBrick(
                        x: bx,
                        y: by,
                        w: bw,
                        h: bh,
                        hp: hp,
                        maxHp: hp,
                        points: rowPoints[r],
                        color: rowColors[r]
                    )
                )
            }
        }
        _ = nowPhase
    }

    func step(nowPhase: Double, mouseCGX: Double) -> (score: Int, wave: Int, bricks: Int)? {
        guard active else { return nil }
        let dt = 1.0 / 45.0
        paddleHitThisTick = false

        shards.removeAll { (nowPhase - $0.bornAt) >= 0.45 }
        for idx in shards.indices {
            shards[idx].x += shards[idx].vx * dt
            shards[idx].y += shards[idx].vy * dt
            shards[idx].vy += 180.0 * dt
        }

        if let ended = gameOverAt {
            if (nowPhase - ended) >= 3.2 {
                let finalResult = (score: score, wave: wave, bricks: bricksBroken)
                stop()
                return finalResult
            }
            return nil
        }

        paddleW = (nowPhase < wideUntil) ? min(arenaW * 0.42, basePaddleW * 1.55) : basePaddleW
        let minPX = paddleW * 0.5 + 8.0
        let maxPX = arenaW - paddleW * 0.5 - 8.0

        // Steer paddle via mouse or autonomous AI
        let targetPX: Double
        if autoPlay {
            if let cap = capsules.sorted(by: { $0.y > $1.y }).first, cap.y > arenaH * 0.45 {
                targetPX = cap.x
            } else if let targetBall = balls.sorted(by: { ($0.vy > 0 ? 1000.0 : 0.0) + $0.y > ($1.vy > 0 ? 1000.0 : 0.0) + $1.y }).first {
                targetPX = targetBall.x + sin(nowPhase * 2.4) * 14.0
            } else {
                targetPX = arenaW * 0.5
            }
            let clamped = min(max(targetPX, minPX), maxPX)
            paddleX += (clamped - paddleX) * 0.22
        } else {
            targetPX = min(max(mouseCGX - arenaX, minPX), maxPX)
            paddleX += (targetPX - paddleX) * 0.48
        }

        // Dual laser power-up
        if nowPhase < laserUntil && nowPhase >= nextLaserAt {
            nextLaserAt = nowPhase + 0.38
            lasers.append(BreakoutLaser(x: paddleX - paddleW * 0.34, y: paddleY - 12.0))
            lasers.append(BreakoutLaser(x: paddleX + paddleW * 0.34, y: paddleY - 12.0))
        }
        var keptLasers: [BreakoutLaser] = []
        for var lz in lasers {
            lz.y -= 420.0 * dt
            if lz.y < 32.0 { continue }
            var hit = false
            for idx in bricks.indices {
                let br = bricks[idx]
                if lz.x >= br.x && lz.x <= br.x + br.w && lz.y >= br.y && lz.y <= br.y + br.h {
                    damageBrick(at: idx, nowPhase: nowPhase)
                    hit = true
                    break
                }
            }
            if !hit {
                keptLasers.append(lz)
            }
        }
        lasers = keptLasers

        // Update falling power-up capsules
        var keptCapsules: [BreakoutCapsule] = []
        for var cap in capsules {
            cap.y += 135.0 * dt
            if abs(cap.x - paddleX) <= (paddleW * 0.5 + 10.0) && abs(cap.y - paddleY) <= 18.0 {
                applyCapsule(cap.kind, nowPhase: nowPhase)
                continue
            }
            if cap.y < arenaH + 12.0 {
                keptCapsules.append(cap)
            }
        }
        capsules = keptCapsules

        // Update balls
        var keptBalls: [BreakoutBall] = []
        let r = 5.0
        for var b in balls {
            b.trail.append((b.x, b.y))
            if b.trail.count > 6 {
                b.trail.removeFirst(b.trail.count - 6)
            }
            b.x += b.vx * dt
            b.y += b.vy * dt

            if b.x - r < 4.0 {
                b.x = 4.0 + r
                b.vx = abs(b.vx)
            } else if b.x + r > arenaW - 4.0 {
                b.x = arenaW - 4.0 - r
                b.vx = -abs(b.vx)
            }
            if b.y - r < 34.0 {
                b.y = 34.0 + r
                b.vy = abs(b.vy)
            }

            // Paddle collision
            if b.vy > 0.0 && b.y + r >= paddleY - 5.0 && b.y - r <= paddleY + 8.0 {
                if abs(b.x - paddleX) <= paddleW * 0.5 + r {
                    let norm = max(-1.0, min(1.0, (b.x - paddleX) / max(1.0, paddleW * 0.5)))
                    let speed = min(440.0, hypot(b.vx, b.vy) * 1.025)
                    let angle = norm * 1.15
                    b.vx = sin(angle) * speed
                    b.vy = -max(180.0, cos(angle) * speed)
                    b.y = paddleY - 5.0 - r
                    combo = 0
                    paddleHitThisTick = true
                }
            }

            // Brick collision
            for idx in bricks.indices {
                let br = bricks[idx]
                if b.x + r >= br.x && b.x - r <= br.x + br.w && b.y + r >= br.y && b.y - r <= br.y + br.h {
                    let overlapL = (b.x + r) - br.x
                    let overlapR = (br.x + br.w) - (b.x - r)
                    let overlapT = (b.y + r) - br.y
                    let overlapB = (br.y + br.h) - (b.y - r)
                    let minX = min(overlapL, overlapR)
                    let minY = min(overlapT, overlapB)
                    if minX < minY {
                        b.vx = -b.vx
                    } else {
                        b.vy = -b.vy
                    }
                    damageBrick(at: idx, nowPhase: nowPhase)
                    break
                }
            }

            if b.y <= arenaH + 14.0 {
                keptBalls.append(b)
            }
        }
        balls = keptBalls
        if let firstB = balls.first {
            ballDirX = firstB.x - paddleX
        }

        if balls.isEmpty {
            lives -= 1
            combo = 0
            if lives <= 0 {
                gameOverAt = nowPhase
                let newHi = score > highScore && score > 0
                if newHi { highScore = score }
                bannerText = newHi ? "NEW HIGH SCORE! \(score)" : "GAME OVER · \(score)"
                bannerUntil = nowPhase + 3.2
                return nil
            }
            spawnBall()
        }

        if bricks.isEmpty {
            wave += 1
            score += 250
            lasers.removeAll()
            buildWave(wave, nowPhase: nowPhase)
            if balls.isEmpty { spawnBall() }
            bannerText = "WAVE \(wave) · +250"
            bannerUntil = nowPhase + 2.0
        }
        return nil
    }

    private func damageBrick(at idx: Int, nowPhase: Double) {
        guard bricks.indices.contains(idx) else { return }
        bricks[idx].hp -= 1
        if bricks[idx].hp > 0 {
            score += 15
            return
        }
        let br = bricks.remove(at: idx)
        bricksBroken += 1
        combo = min(4, combo + 1)
        score += br.points * combo
        let cx = br.x + br.w * 0.5
        let cy = br.y + br.h * 0.5
        for _ in 0..<5 {
            let ang = Double.random(in: 0...(Double.pi * 2.0))
            let spd = Double.random(in: 45.0...130.0)
            shards.append(BreakoutShard(x: cx, y: cy, vx: cos(ang) * spd, vy: sin(ang) * spd - 35.0, color: br.color, bornAt: nowPhase))
        }
        if Int.random(in: 0..<100) < 18 && capsules.count < 3 {
            let kind = ["W", "M", "L", "+"].randomElement() ?? "W"
            capsules.append(BreakoutCapsule(x: cx, y: cy, kind: kind))
        }
    }

    private func applyCapsule(_ kind: String, nowPhase: Double) {
        switch kind {
        case "W":
            wideUntil = nowPhase + 12.0
            bannerText = "WIDE PADDLE!"
            bannerUntil = nowPhase + 1.4
        case "M":
            if let src = balls.first, balls.count < 5 {
                balls.append(BreakoutBall(x: src.x, y: src.y, vx: -max(150.0, abs(src.vx)), vy: -abs(src.vy)))
                balls.append(BreakoutBall(x: src.x, y: src.y, vx: max(150.0, abs(src.vx)), vy: -abs(src.vy)))
            }
            bannerText = "MULTIBALL!!"
            bannerUntil = nowPhase + 1.4
        case "L":
            laserUntil = nowPhase + 8.0
            bannerText = "LASER PADDLE!"
            bannerUntil = nowPhase + 1.4
        default:
            score += 250
            lives = min(3, lives + 1)
            bannerText = "+1UP · +250"
            bannerUntil = nowPhase + 1.4
        }
    }
}

final class BreakoutCanvasView: NSView {
    var engine: BreakoutEngine? = nil
    var activeSkin: PetSkin = .synth
    var phase: Double = 0.0
    var alertActive: Bool = false
    var alertText: String = "!"

    override var isFlipped: Bool { true }
    override var isOpaque: Bool { false }

    override func draw(_ dirtyRect: NSRect) {
        guard let ctx = NSGraphicsContext.current?.cgContext, let eng = engine, eng.active else { return }
        ctx.clear(bounds)
        ctx.setShouldAntialias(false)
        ctx.interpolationQuality = .none

        // Faint synth arena floor rail
        ctx.setFillColor(activeSkin.primaryAccent.copy(alpha: 0.16) ?? activeSkin.primaryAccent)
        ctx.fill(CGRect(x: 4.0, y: 32.0, width: bounds.width - 8.0, height: 2.0))
        ctx.setFillColor(activeSkin.secondaryAccent.copy(alpha: 0.14) ?? activeSkin.secondaryAccent)
        ctx.fill(CGRect(x: 4.0, y: bounds.height - 6.0, width: bounds.width - 8.0, height: 2.0))

        // Bricks
        for br in eng.bricks {
            ctx.setFillColor(CGColor(srgbRed: 0.05, green: 0.04, blue: 0.12, alpha: 0.9))
            ctx.fill(CGRect(x: br.x, y: br.y, width: br.w, height: br.h))
            ctx.setFillColor(br.color)
            ctx.fill(CGRect(x: br.x + 1.0, y: br.y + 1.0, width: max(2.0, br.w - 2.0), height: max(2.0, br.h - 2.0)))
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 1.0, blue: 1.0, alpha: 0.25))
            ctx.fill(CGRect(x: br.x + 2.0, y: br.y + 1.0, width: max(1.0, br.w - 4.0), height: 2.0))
            if br.hp >= 2 {
                ctx.setFillColor(CGColor(srgbRed: 0.95, green: 0.98, blue: 1.0, alpha: 0.85))
                ctx.fill(CGRect(x: br.x + 4.0, y: br.y + br.h * 0.5 - 1.0, width: max(2.0, br.w - 8.0), height: 2.0))
            }
        }

        // Lasers
        ctx.setFillColor(CGColor(srgbRed: 0.0, green: 0.98, blue: 1.0, alpha: 0.96))
        for lz in eng.lasers {
            ctx.fill(CGRect(x: lz.x - 1.5, y: lz.y - 6.0, width: 3.0, height: 10.0))
        }

        // Falling power-up capsules
        for cap in eng.capsules {
            let color: CGColor = cap.kind == "W"
                ? CGColor(srgbRed: 0.0, green: 0.96, blue: 1.0, alpha: 0.95)
                : (cap.kind == "M"
                    ? CGColor(srgbRed: 1.0, green: 0.24, blue: 0.62, alpha: 0.95)
                    : (cap.kind == "L"
                        ? CGColor(srgbRed: 1.0, green: 0.78, blue: 0.12, alpha: 0.95)
                        : CGColor(srgbRed: 0.20, green: 0.98, blue: 0.56, alpha: 0.95)))
            let rect = CGRect(x: cap.x - 10.0, y: cap.y - 6.0, width: 20.0, height: 12.0)
            ctx.setFillColor(CGColor(srgbRed: 0.05, green: 0.04, blue: 0.12, alpha: 1.0))
            ctx.fill(rect.insetBy(dx: -1.5, dy: -1.5))
            ctx.setFillColor(color)
            ctx.fill(rect)
            let attrs: [NSAttributedString.Key: Any] = [
                .font: PetCanvasView.resolveBadgeFont(size: 10.0),
                .foregroundColor: NSColor(srgbRed: 0.04, green: 0.03, blue: 0.10, alpha: 1.0),
            ]
            let sz = (cap.kind as NSString).size(withAttributes: attrs)
            (cap.kind as NSString).draw(at: NSPoint(x: cap.x - sz.width * 0.5, y: cap.y - sz.height * 0.5), withAttributes: attrs)
        }

        // Shards
        for sh in eng.shards {
            let age = phase - sh.bornAt
            let alpha = CGFloat(max(0.0, 1.0 - age / 0.45))
            ctx.setFillColor(sh.color.copy(alpha: alpha) ?? sh.color)
            ctx.fill(CGRect(x: sh.x - 2.0, y: sh.y - 2.0, width: 4.0, height: 4.0))
        }

        // Balls & short pixel trail
        for b in eng.balls {
            for (idx, pt) in b.trail.enumerated() {
                let a = CGFloat(Double(idx + 1) / Double(b.trail.count + 2) * 0.45)
                ctx.setFillColor(activeSkin.secondaryAccent.copy(alpha: a) ?? activeSkin.secondaryAccent)
                ctx.fill(CGRect(x: pt.0 - 3.0, y: pt.1 - 3.0, width: 6.0, height: 6.0))
            }
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 1.0, blue: 1.0, alpha: 1.0))
            ctx.fill(CGRect(x: b.x - 5.0, y: b.y - 5.0, width: 10.0, height: 10.0))
            ctx.setFillColor(activeSkin.primaryAccent)
            ctx.fill(CGRect(x: b.x - 3.0, y: b.y - 3.0, width: 6.0, height: 6.0))
        }

        // Paddle
        let pRect = CGRect(x: eng.paddleX - eng.paddleW * 0.5, y: eng.paddleY - 5.0, width: eng.paddleW, height: 10.0)
        ctx.setFillColor(CGColor(srgbRed: 0.05, green: 0.04, blue: 0.14, alpha: 0.96))
        ctx.fill(pRect.insetBy(dx: -2.0, dy: -2.0))
        ctx.setFillColor(activeSkin.primaryAccent)
        ctx.fill(pRect)
        ctx.setFillColor(activeSkin.secondaryAccent)
        ctx.fill(CGRect(x: pRect.origin.x, y: pRect.origin.y, width: 8.0, height: 10.0))
        ctx.fill(CGRect(x: pRect.maxX - 8.0, y: pRect.origin.y, width: 8.0, height: 10.0))

        // Compact top HUD pill
        let hearts = String(repeating: "♥", count: max(0, eng.lives))
        let modeTag = eng.autoPlay ? " [AUTO]" : ""
        let comboTag = eng.combo >= 2 ? "  \(eng.combo)X" : ""
        let hud = String(format: "BREAKOUT W%d · %05d · HI %05d · %@%@%@", eng.wave, eng.score, eng.highScore, hearts, comboTag, modeTag)
        let hudFont = PetCanvasView.resolveBadgeFont(size: 11.5)
        let hudAttrs: [NSAttributedString.Key: Any] = [
            .font: hudFont,
            .foregroundColor: NSColor(srgbRed: 0.95, green: 0.98, blue: 1.0, alpha: 0.96),
        ]
        let hudSz = (hud as NSString).size(withAttributes: hudAttrs)
        let hudRect = CGRect(x: 8.0, y: 4.0, width: ceil(hudSz.width) + 16.0, height: 22.0)
        ctx.setFillColor(activeSkin.primaryAccent.copy(alpha: 0.85) ?? activeSkin.primaryAccent)
        ctx.fill(hudRect.insetBy(dx: -1.5, dy: -1.5))
        ctx.setFillColor(CGColor(srgbRed: 0.05, green: 0.04, blue: 0.13, alpha: 0.92))
        ctx.fill(hudRect)
        (hud as NSString).draw(at: NSPoint(x: 16.0, y: 4.0 + max(0.0, (22.0 - hudSz.height) * 0.5)), withAttributes: hudAttrs)

        if alertActive {
            let aTxt = alertText.isEmpty ? "! ALERT" : String(alertText.prefix(16))
            let aAttrs: [NSAttributedString.Key: Any] = [
                .font: hudFont,
                .foregroundColor: NSColor(srgbRed: 0.05, green: 0.04, blue: 0.12, alpha: 1.0),
            ]
            let aSz = (aTxt as NSString).size(withAttributes: aAttrs)
            let aw = ceil(aSz.width) + 16.0
            let ax = max(hudRect.maxX + 8.0, bounds.width - aw - 8.0)
            let aRect = CGRect(x: ax, y: 4.0, width: aw, height: 22.0)
            let flash = Int(phase * 4.5) % 2 == 0
            ctx.setFillColor(flash ? CGColor(srgbRed: 0.0, green: 0.92, blue: 1.0, alpha: 0.96) : CGColor(srgbRed: 1.0, green: 0.72, blue: 0.0, alpha: 0.96))
            ctx.fill(aRect)
            (aTxt as NSString).draw(at: NSPoint(x: ax + 8.0, y: 4.0 + max(0.0, (22.0 - aSz.height) * 0.5)), withAttributes: aAttrs)
        }

        if !eng.bannerText.isEmpty && (eng.gameOverAt != nil || phase < eng.bannerUntil) {
            let bFont = PetCanvasView.resolveBadgeFont(size: 16.0)
            let bAttrs: [NSAttributedString.Key: Any] = [
                .font: bFont,
                .foregroundColor: NSColor(srgbRed: 1.0, green: 0.90, blue: 0.25, alpha: 1.0),
            ]
            let bSz = (eng.bannerText as NSString).size(withAttributes: bAttrs)
            let bw = ceil(bSz.width) + 28.0
            let bh = ceil(bSz.height) + 14.0
            let bRect = CGRect(x: (bounds.width - bw) * 0.5, y: bounds.height * 0.52 - bh * 0.5, width: bw, height: bh)
            ctx.setFillColor(activeSkin.secondaryAccent)
            ctx.fill(bRect.insetBy(dx: -2.0, dy: -2.0))
            ctx.setFillColor(CGColor(srgbRed: 0.05, green: 0.04, blue: 0.14, alpha: 0.95))
            ctx.fill(bRect)
            (eng.bannerText as NSString).draw(at: NSPoint(x: bRect.origin.x + 14.0, y: bRect.origin.y + 7.0), withAttributes: bAttrs)
        }
    }
}

struct MCity {
    var id: String
    var label: String
    var status: String
    var x: Double
    var y: Double
    var alive: Bool = true
    var reprieveUntil: Double = 0.0
    var fireworkUntil: Double = 0.0
    var shieldFlashUntil: Double = 0.0
}

struct MEnemyMissile {
    var startX: Double
    var startY: Double
    var x: Double
    var y: Double
    var vx: Double
    var vy: Double
    var targetCityId: String
    var isPaneThreat: Bool
    var label: String
    var canSplit: Bool = false
    var didSplit: Bool = false
}

struct MABMInterceptor {
    var startX: Double
    var startY: Double
    var x: Double
    var y: Double
    var targetX: Double
    var targetY: Double
    var vx: Double
    var vy: Double
    var isOverride: Bool = false
    var targetLabel: String = ""
}

struct MExplosion {
    var x: Double
    var y: Double
    var bornAt: Double
    var maxRadius: Double
    var isOverride: Bool = false
}

struct MUfoBomber {
    var x: Double
    var y: Double
    var vx: Double
    var nextDropAt: Double
}

struct MSpark {
    var x: Double
    var y: Double
    var vx: Double
    var vy: Double
    var color: CGColor
    var bornAt: Double
}

final class MissileCommandEngine {
    var active: Bool = false
    var autoPlay: Bool = false
    var overdrive: Bool = false
    var workingCount: Int = 0
    var arenaX: Double = 80.0
    var arenaY: Double = 80.0
    var arenaW: Double = 640.0
    var arenaH: Double = 420.0

    var score: Int = 0
    var highScore: Int = 0
    var wave: Int = 1
    var intercepts: Int = 0
    var combo: Int = 0

    var cities: [MCity] = []
    var enemies: [MEnemyMissile] = []
    var interceptors: [MABMInterceptor] = []
    var explosions: [MExplosion] = []
    var sparks: [MSpark] = []
    var ufo: MUfoBomber? = nil

    var aimX: Double = 320.0
    var aimY: Double = 200.0
    var lockedPos: (Double, Double)? = nil
    var lockAccum: Double = 0.0
    var prevMouseDown: Bool = false
    var lastShotAt: Double = -10.0
    var nextPaneThreatScanAt: Double = 0.0
    var nextAmbientSpawnAt: Double = 0.0
    var nextUfoAt: Double = 14.0
    var waveSpawned: Int = 0
    var waveTotal: Int = 10

    var bannerText: String = ""
    var bannerUntil: Double = 0.0
    var gameOverAt: Double? = nil
    var shotDirX: Double = 0.0
    var petCheerThisTick: Bool = false

    func updateWinRect(_ wr: (Double, Double, Double, Double)) {
        arenaX = wr.0 + 14.0
        arenaY = wr.1 + 30.0
        arenaW = max(340.0, wr.2 - 28.0)
        arenaH = max(240.0, wr.3 - 44.0)
        layoutCities()
    }

    private func layoutCities() {
        let count = max(1, cities.count)
        let pad = min(84.0, arenaW * 0.12)
        let usable = max(60.0, arenaW - pad * 2.0)
        for idx in cities.indices {
            let frac = (count == 1) ? 0.5 : Double(idx) / Double(count - 1)
            cities[idx].x = pad + frac * usable
            cities[idx].y = arenaH - 24.0
        }
    }

    func syncCities(_ incoming: [CityState], nowPhase: Double) {
        guard active, !incoming.isEmpty else { return }
        let limited = Array(incoming.prefix(6))
        if cities.count != limited.count {
            var oldById: [String: MCity] = [:]
            for c in cities { oldById[c.id] = c }
            cities = limited.enumerated().map { idx, st in
                var city = oldById[st.id] ?? MCity(id: st.id, label: st.label, status: st.status, x: 0.0, y: arenaH - 24.0)
                city.label = st.label
                city.status = st.status
                if city.status == "done" {
                    city.fireworkUntil = max(city.fireworkUntil, nowPhase + 3.0)
                }
                _ = idx
                return city
            }
            layoutCities()
            return
        }

        for i in limited.indices {
            let inc = limited[i]
            let prevStatus = cities[i].status
            cities[i].id = inc.id
            cities[i].label = inc.label
            cities[i].status = inc.status

            if prevStatus == "waiting" && inc.status != "waiting" {
                score += 500
                intercepts += 1
                bannerText = "PANE CLEARED! +500"
                bannerUntil = nowPhase + 1.8
                petCheerThisTick = true
                if inc.status == "done" {
                    cities[i].fireworkUntil = nowPhase + 3.5
                }
                if let eIdx = enemies.firstIndex(where: { $0.targetCityId == inc.id && $0.isPaneThreat }) {
                    let tgt = enemies[eIdx]
                    fireInterceptor(toX: tgt.x, toY: tgt.y, isOverride: true, nowPhase: nowPhase)
                } else {
                    spawnFireworkBurst(x: cities[i].x, y: cities[i].y - 54.0, nowPhase: nowPhase)
                }
            } else if prevStatus != "done" && inc.status == "done" {
                cities[i].fireworkUntil = nowPhase + 3.2
                spawnFireworkBurst(x: cities[i].x, y: cities[i].y - 52.0, nowPhase: nowPhase)
            }
        }
    }

    func start(auto: Bool, wr: (Double, Double, Double, Double), hiScore: Int, initialCities: [CityState], nowPhase: Double) {
        active = true
        autoPlay = auto
        score = 0
        highScore = max(highScore, hiScore)
        wave = 1
        intercepts = 0
        combo = 0
        gameOverAt = nil
        enemies.removeAll()
        interceptors.removeAll()
        explosions.removeAll()
        sparks.removeAll()
        ufo = nil
        lockAccum = 0.0
        lockedPos = nil
        lastShotAt = nowPhase - 1.0
        nextPaneThreatScanAt = nowPhase
        nextAmbientSpawnAt = nowPhase + 0.8
        nextUfoAt = nowPhase + 16.0
        waveSpawned = 0
        waveTotal = 10

        updateWinRect(wr)
        let seedCities: [CityState] = initialCities.isEmpty
            ? [
                CityState(id: "0", label: "CITY 1", status: "idle", repo: nil),
                CityState(id: "1", label: "CITY 2", status: "working", repo: nil),
                CityState(id: "2", label: "CITY 3", status: "idle", repo: nil),
                CityState(id: "3", label: "CITY 4", status: "working", repo: nil),
                CityState(id: "4", label: "CITY 5", status: "idle", repo: nil),
                CityState(id: "5", label: "CITY 6", status: "idle", repo: nil),
            ]
            : Array(initialCities.prefix(6))

        cities = seedCities.map {
            MCity(id: $0.id, label: $0.label, status: $0.status, x: 0.0, y: arenaH - 24.0)
        }
        layoutCities()
        aimX = arenaW * 0.5
        aimY = arenaH * 0.42
        bannerText = auto ? "AUTO MISSILE CMD · WAVE 1" : "MISSILE COMMAND · WAVE 1"
        bannerUntil = nowPhase + 2.4
    }

    func stop() {
        active = false
        enemies.removeAll()
        interceptors.removeAll()
        explosions.removeAll()
        sparks.removeAll()
        ufo = nil
        gameOverAt = nil
    }

    private func fireInterceptor(toX: Double, toY: Double, isOverride: Bool, nowPhase: Double) {
        let clampedX = min(max(12.0, toX), arenaW - 12.0)
        let clampedY = min(max(36.0, toY), arenaH - 44.0)
        let batXs = [arenaW * 0.14, arenaW * 0.5, arenaW * 0.86]
        let startX = batXs.min(by: { abs($0 - clampedX) < abs($1 - clampedX) }) ?? (arenaW * 0.5)
        let startY = arenaH - 34.0
        let dx = clampedX - startX
        let dy = clampedY - startY
        let dist = max(1.0, hypot(dx, dy))
        let speed = overdrive ? 680.0 : 540.0
        interceptors.append(
            MABMInterceptor(
                startX: startX,
                startY: startY,
                x: startX,
                y: startY,
                targetX: clampedX,
                targetY: clampedY,
                vx: (dx / dist) * speed,
                vy: (dy / dist) * speed,
                isOverride: isOverride
            )
        )
        shotDirX = clampedX - (arenaW * 0.5)
        if !isOverride {
            lastShotAt = nowPhase
        }
    }

    private func spawnFireworkBurst(x: Double, y: Double, nowPhase: Double) {
        let cols: [CGColor] = [
            CGColor(srgbRed: 1.0, green: 0.85, blue: 0.15, alpha: 1.0),
            CGColor(srgbRed: 0.0, green: 0.96, blue: 1.0, alpha: 1.0),
            CGColor(srgbRed: 1.0, green: 0.24, blue: 0.62, alpha: 1.0),
        ]
        for i in 0..<8 {
            let ang = Double(i) * (Double.pi * 2.0 / 8.0)
            let spd = Double.random(in: 45.0...110.0)
            sparks.append(MSpark(x: x, y: y, vx: cos(ang) * spd, vy: sin(ang) * spd - 20.0, color: cols[i % cols.count], bornAt: nowPhase))
        }
    }

    private func spawnEnemy(city: MCity, isPaneThreat: Bool) {
        let sx = Double.random(in: 24.0...max(48.0, arenaW - 24.0))
        let sy = 34.0
        let dx = city.x - sx
        let dy = city.y - sy
        let dist = max(1.0, hypot(dx, dy))
        let spd = isPaneThreat ? 38.0 : (52.0 + Double(wave - 1) * 10.0 + Double.random(in: 0.0...18.0))
        enemies.append(
            MEnemyMissile(
                startX: sx,
                startY: sy,
                x: sx,
                y: sy,
                vx: (dx / dist) * spd,
                vy: (dy / dist) * spd,
                targetCityId: city.id,
                isPaneThreat: isPaneThreat,
                label: isPaneThreat ? "! \(city.label)" : "",
                canSplit: !isPaneThreat && wave >= 2 && Int.random(in: 0..<4) == 0
            )
        )
    }

    func step(nowPhase: Double, mouseCGX: Double, mouseCGY: Double) -> (score: Int, wave: Int, intercepts: Int)? {
        guard active else { return nil }
        let dt = 1.0 / 45.0
        petCheerThisTick = false

        sparks.removeAll { (nowPhase - $0.bornAt) >= 0.55 }
        for idx in sparks.indices {
            sparks[idx].x += sparks[idx].vx * dt
            sparks[idx].y += sparks[idx].vy * dt
            sparks[idx].vy += 120.0 * dt
        }

        if let ended = gameOverAt {
            if (nowPhase - ended) >= 3.2 {
                let res = (score: score, wave: wave, intercepts: intercepts)
                stop()
                return res
            }
            return nil
        }

        let rawAimX = min(max(16.0, mouseCGX - arenaX), arenaW - 16.0)
        let rawAimY = min(max(38.0, mouseCGY - arenaY), arenaH - 48.0)
        aimX += (rawAimX - aimX) * 0.55
        aimY += (rawAimY - aimY) * 0.55

        let fireCooldown = max(0.11, 0.24 - Double(min(4, workingCount)) * 0.025)
        let mouseDown = (NSEvent.pressedMouseButtons & 1) != 0
        let clickEdge = mouseDown && !prevMouseDown
        prevMouseDown = mouseDown

        for idx in cities.indices where nowPhase < cities[idx].fireworkUntil {
            if Int(nowPhase * 45.0) % 14 == (idx * 3) % 14 {
                spawnFireworkBurst(x: cities[idx].x + Double.random(in: -14...14), y: cities[idx].y - Double.random(in: 42...74), nowPhase: nowPhase)
            }
        }

        if nowPhase >= nextPaneThreatScanAt {
            nextPaneThreatScanAt = nowPhase + 0.8
            for city in cities where city.status == "waiting" && nowPhase >= city.reprieveUntil {
                let alreadyTargeted = enemies.contains { $0.targetCityId == city.id && $0.isPaneThreat }
                if !alreadyTargeted {
                    spawnEnemy(city: city, isPaneThreat: true)
                }
            }
        }
        if waveSpawned < waveTotal && nowPhase >= nextAmbientSpawnAt {
            nextAmbientSpawnAt = nowPhase + max(0.45, 1.25 - Double(wave) * 0.1)
            let aliveCities = cities.filter { $0.alive }
            if let victim = aliveCities.randomElement() {
                waveSpawned += 1
                spawnEnemy(city: victim, isPaneThreat: false)
            }
        }

        if wave >= 2 && ufo == nil && nowPhase >= nextUfoAt {
            nextUfoAt = nowPhase + 18.0
            let fromLeft = Bool.random()
            ufo = MUfoBomber(x: fromLeft ? -20.0 : arenaW + 20.0, y: 62.0, vx: fromLeft ? 95.0 : -95.0, nextDropAt: nowPhase + 1.8)
        }
        if var activeUfo = ufo {
            activeUfo.x += activeUfo.vx * dt
            if nowPhase >= activeUfo.nextDropAt && activeUfo.x > 40.0 && activeUfo.x < arenaW - 40.0 {
                activeUfo.nextDropAt = nowPhase + 2.1
                if let targetCity = cities.filter({ $0.alive }).randomElement() {
                    let dx = targetCity.x - activeUfo.x
                    let dy = targetCity.y - activeUfo.y
                    let dist = max(1.0, hypot(dx, dy))
                    let spd = 64.0 + Double(wave) * 8.0
                    enemies.append(MEnemyMissile(startX: activeUfo.x, startY: activeUfo.y, x: activeUfo.x, y: activeUfo.y, vx: (dx / dist) * spd, vy: (dy / dist) * spd, targetCityId: targetCity.id, isPaneThreat: false, label: ""))
                }
            }
            if activeUfo.x < -30.0 || activeUfo.x > arenaW + 30.0 {
                ufo = nil
            } else {
                ufo = activeUfo
            }
        }

        if autoPlay {
            lockedPos = nil
            let candidates = enemies.filter { !$0.isPaneThreat || $0.y > arenaH * 0.62 }
            if let threat = candidates.max(by: { $0.y < $1.y }), (nowPhase - lastShotAt) >= max(0.28, fireCooldown) {
                let leadX = threat.x + threat.vx * 0.22
                let leadY = threat.y + threat.vy * 0.22
                let alreadyCovered = interceptors.contains { hypot($0.targetX - leadX, $0.targetY - leadY) < 38.0 }
                    || explosions.contains { hypot($0.x - leadX, $0.y - leadY) < $0.maxRadius }
                if !alreadyCovered {
                    fireInterceptor(toX: leadX, toY: leadY, isOverride: false, nowPhase: nowPhase)
                }
            }
        } else {
            if clickEdge && (nowPhase - lastShotAt) >= fireCooldown {
                fireInterceptor(toX: aimX, toY: aimY, isOverride: false, nowPhase: nowPhase)
                if overdrive {
                    fireInterceptor(toX: aimX - 28.0, toY: aimY - 10.0, isOverride: true, nowPhase: nowPhase)
                    fireInterceptor(toX: aimX + 28.0, toY: aimY - 10.0, isOverride: true, nowPhase: nowPhase)
                }
            }
            if let near = enemies.min(by: { hypot($0.x - aimX, $0.y - aimY) < hypot($1.x - aimX, $1.y - aimY) }),
               hypot(near.x - aimX, near.y - aimY) <= 56.0 {
                lockedPos = (near.x, near.y)
                lockAccum += dt
                let alreadyCovered = interceptors.contains { hypot($0.targetX - near.x, $0.targetY - near.y) < 38.0 }
                    || explosions.contains { hypot($0.x - near.x, $0.y - near.y) < $0.maxRadius }
                if lockAccum >= 0.14 && !alreadyCovered && (nowPhase - lastShotAt) >= fireCooldown {
                    lockAccum = 0.0
                    let lx = near.x + near.vx * 0.18
                    let ly = near.y + near.vy * 0.18
                    fireInterceptor(toX: lx, toY: ly, isOverride: false, nowPhase: nowPhase)
                }
            } else {
                lockedPos = nil
                lockAccum = 0.0
            }
        }

        var remainingInterceptors: [MABMInterceptor] = []
        for var shot in interceptors {
            shot.x += shot.vx * dt
            shot.y += shot.vy * dt
            if hypot(shot.targetX - shot.x, shot.targetY - shot.y) <= 14.0 || shot.y <= shot.targetY {
                explosions.append(MExplosion(x: shot.targetX, y: shot.targetY, bornAt: nowPhase, maxRadius: overdrive ? 48.0 : 42.0, isOverride: shot.isOverride))
            } else {
                remainingInterceptors.append(shot)
            }
        }
        interceptors = remainingInterceptors

        var livingExplosions: [MExplosion] = []
        var blastKills = 0
        for exp in explosions {
            let age = nowPhase - exp.bornAt
            if age < 0.85 {
                let p = age / 0.85
                let curR = (p < 0.55) ? (6.0 + (exp.maxRadius - 6.0) * (p / 0.55)) : (exp.maxRadius * max(0.35, 1.0 - (p - 0.55) * 1.1))
                var survivedEnemies: [MEnemyMissile] = []
                for e in enemies {
                    if hypot(e.x - exp.x, e.y - exp.y) <= curR {
                        blastKills += 1
                        intercepts += 1
                        score += e.isPaneThreat ? 150 : (100 * max(1, min(4, blastKills)))
                        if e.isPaneThreat, let cIdx = cities.firstIndex(where: { $0.id == e.targetCityId }) {
                            cities[cIdx].reprieveUntil = nowPhase + 5.5
                        }
                        spawnFireworkBurst(x: e.x, y: e.y, nowPhase: nowPhase)
                    } else {
                        survivedEnemies.append(e)
                    }
                }
                enemies = survivedEnemies
                if let u = ufo, hypot(u.x - exp.x, u.y - exp.y) <= curR + 12.0 {
                    score += 350
                    intercepts += 1
                    spawnFireworkBurst(x: u.x, y: u.y, nowPhase: nowPhase)
                    ufo = nil
                    bannerText = "UFO DESTROYED! +350"
                    bannerUntil = nowPhase + 1.6
                    petCheerThisTick = true
                }
                livingExplosions.append(exp)
            }
        }
        if blastKills >= 2 {
            combo = min(4, blastKills)
            petCheerThisTick = true
        }
        explosions = livingExplosions

        var nextEnemies: [MEnemyMissile] = []
        for var e in enemies {
            e.x += e.vx * dt
            e.y += e.vy * dt
            if e.canSplit && !e.didSplit && e.y >= arenaH * 0.36 {
                e.didSplit = true
                if let sibling = cities.filter({ $0.alive && $0.id != e.targetCityId }).randomElement() {
                    let dx = sibling.x - e.x
                    let dy = sibling.y - e.y
                    let dist = max(1.0, hypot(dx, dy))
                    let spd = hypot(e.vx, e.vy)
                    nextEnemies.append(MEnemyMissile(startX: e.x, startY: e.y, x: e.x, y: e.y, vx: (dx / dist) * spd, vy: (dy / dist) * spd, targetCityId: sibling.id, isPaneThreat: false, label: ""))
                }
            }
            if e.y >= arenaH - 28.0 {
                if let cIdx = cities.firstIndex(where: { $0.id == e.targetCityId }) {
                    cities[cIdx].shieldFlashUntil = nowPhase + 1.2
                    if e.isPaneThreat {
                        cities[cIdx].reprieveUntil = nowPhase + 6.0
                    } else {
                        cities[cIdx].alive = false
                    }
                }
                explosions.append(MExplosion(x: e.x, y: arenaH - 28.0, bornAt: nowPhase, maxRadius: 24.0))
            } else {
                nextEnemies.append(e)
            }
        }
        enemies = nextEnemies

        let aliveCount = cities.filter { $0.alive }.count
        if aliveCount == 0 {
            gameOverAt = nowPhase
            let newHi = score > highScore && score > 0
            if newHi { highScore = score }
            bannerText = newHi ? "NEW MISSILE HI! \(score)" : "ALL CITIES LOST · \(score)"
            bannerUntil = nowPhase + 3.2
            return nil
        }

        if waveSpawned >= waveTotal && enemies.allSatisfy({ $0.isPaneThreat }) && ufo == nil {
            let bonus = aliveCount * 100
            score += bonus
            wave += 1
            waveSpawned = 0
            waveTotal = 10 + wave * 3
            nextAmbientSpawnAt = nowPhase + 1.4
            bannerText = "WAVE \(wave) · CITY BONUS +\(bonus)"
            bannerUntil = nowPhase + 2.2
            petCheerThisTick = true
        }
        return nil
    }
}

final class MissileCanvasView: NSView {
    var engine: MissileCommandEngine? = nil
    var activeSkin: PetSkin = .synth
    var phase: Double = 0.0

    override var isFlipped: Bool { true }
    override var isOpaque: Bool { false }

    override func draw(_ dirtyRect: NSRect) {
        guard let ctx = NSGraphicsContext.current?.cgContext, let eng = engine, eng.active else { return }
        ctx.clear(bounds)
        ctx.setShouldAntialias(false)
        ctx.interpolationQuality = .none

        let groundY = eng.arenaH - 18.0
        ctx.setFillColor(activeSkin.primaryAccent.copy(alpha: 0.45) ?? activeSkin.primaryAccent)
        ctx.fill(CGRect(x: 4.0, y: groundY, width: bounds.width - 8.0, height: 3.0))
        ctx.setFillColor(CGColor(srgbRed: 0.08, green: 0.06, blue: 0.18, alpha: 0.85))
        ctx.fill(CGRect(x: 4.0, y: groundY + 3.0, width: bounds.width - 8.0, height: 15.0))

        let batXs = [eng.arenaW * 0.14, eng.arenaW * 0.5, eng.arenaW * 0.86]
        for bx in batXs {
            ctx.setFillColor(activeSkin.primaryAccent)
            ctx.fill(CGRect(x: bx - 12.0, y: groundY - 8.0, width: 24.0, height: 8.0))
            ctx.fill(CGRect(x: bx - 6.0, y: groundY - 14.0, width: 12.0, height: 6.0))
            ctx.setFillColor(activeSkin.secondaryAccent)
            ctx.fill(CGRect(x: bx - 2.0, y: groundY - 18.0, width: 4.0, height: 4.0))
        }

        let labelFont = PetCanvasView.resolveBadgeFont(size: 10.0)
        for city in eng.cities {
            let cx = city.x
            let cy = groundY
            let baseColor: CGColor
            if !city.alive {
                baseColor = CGColor(srgbRed: 0.35, green: 0.32, blue: 0.42, alpha: 0.65)
            } else if city.status == "waiting" {
                let flash = Int(phase * 5.0) % 2 == 0
                baseColor = flash ? CGColor(srgbRed: 1.0, green: 0.22, blue: 0.32, alpha: 0.96) : CGColor(srgbRed: 1.0, green: 0.76, blue: 0.12, alpha: 0.96)
            } else if city.status == "done" {
                baseColor = CGColor(srgbRed: 1.0, green: 0.85, blue: 0.18, alpha: 0.98)
            } else if city.status == "working" {
                baseColor = CGColor(srgbRed: 0.20, green: 0.96, blue: 0.64, alpha: 0.96)
            } else {
                baseColor = activeSkin.primaryAccent.copy(alpha: 0.88) ?? activeSkin.primaryAccent
            }

            if city.alive {
                ctx.setFillColor(baseColor)
                ctx.fill(CGRect(x: cx - 18.0, y: cy - 12.0, width: 7.0, height: 12.0))
                ctx.fill(CGRect(x: cx - 10.0, y: cy - 22.0, width: 8.0, height: 22.0))
                ctx.fill(CGRect(x: cx - 1.0, y: cy - 16.0, width: 8.0, height: 16.0))
                ctx.fill(CGRect(x: cx + 8.0, y: cy - 10.0, width: 8.0, height: 10.0))
                if city.status == "working" {
                    let r = CGFloat(14.0 + (phase * 18.0).truncatingRemainder(dividingBy: 10.0))
                    ctx.setFillColor(CGColor(srgbRed: 0.20, green: 0.98, blue: 0.72, alpha: 0.55))
                    ctx.fill(CGRect(x: cx - r, y: cy - 24.0, width: 3.0, height: 2.0))
                    ctx.fill(CGRect(x: cx + r - 3.0, y: cy - 24.0, width: 3.0, height: 2.0))
                }
            } else {
                ctx.setFillColor(baseColor)
                ctx.fill(CGRect(x: cx - 15.0, y: cy - 5.0, width: 10.0, height: 5.0))
                ctx.fill(CGRect(x: cx - 2.0, y: cy - 3.0, width: 14.0, height: 3.0))
            }

            let lAttrs: [NSAttributedString.Key: Any] = [
                .font: labelFont,
                .foregroundColor: NSColor(cgColor: baseColor) ?? NSColor.white,
            ]
            let lSz = (city.label as NSString).size(withAttributes: lAttrs)
            (city.label as NSString).draw(at: NSPoint(x: cx - lSz.width * 0.5, y: cy + 3.0), withAttributes: lAttrs)
        }

        if let u = eng.ufo {
            ctx.setFillColor(activeSkin.primaryAccent)
            ctx.fill(CGRect(x: u.x - 10.0, y: u.y - 6.0, width: 20.0, height: 5.0))
            ctx.setFillColor(activeSkin.secondaryAccent)
            ctx.fill(CGRect(x: u.x - 16.0, y: u.y - 1.0, width: 32.0, height: 6.0))
        }

        let warnFont = PetCanvasView.resolveBadgeFont(size: 10.5)
        for e in eng.enemies {
            let segs = 12
            ctx.setFillColor(e.isPaneThreat ? CGColor(srgbRed: 1.0, green: 0.24, blue: 0.34, alpha: 0.85) : CGColor(srgbRed: 1.0, green: 0.42, blue: 0.20, alpha: 0.65))
            for i in 0...segs {
                let t = Double(i) / Double(segs)
                let px = e.startX + (e.x - e.startX) * t
                let py = e.startY + (e.y - e.startY) * t
                ctx.fill(CGRect(x: px - 1.0, y: py - 1.0, width: 2.0, height: 2.0))
            }
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.95, blue: 0.45, alpha: 1.0))
            ctx.fill(CGRect(x: e.x - 3.0, y: e.y - 3.0, width: 6.0, height: 6.0))
            if !e.label.isEmpty {
                let wAttrs: [NSAttributedString.Key: Any] = [
                    .font: warnFont,
                    .foregroundColor: NSColor(srgbRed: 1.0, green: 0.78, blue: 0.25, alpha: 1.0),
                ]
                (e.label as NSString).draw(at: NSPoint(x: e.x + 7.0, y: e.y - 7.0), withAttributes: wAttrs)
            }
        }

        for shot in eng.interceptors {
            let c = shot.isOverride ? CGColor(srgbRed: 1.0, green: 0.86, blue: 0.15, alpha: 0.95) : activeSkin.primaryAccent
            ctx.setFillColor(c)
            let segs = 8
            for i in 0...segs {
                let t = Double(i) / Double(segs)
                let px = shot.startX + (shot.x - shot.startX) * t
                let py = shot.startY + (shot.y - shot.startY) * t
                ctx.fill(CGRect(x: px - 1.0, y: py - 1.0, width: 2.0, height: 2.0))
            }
            ctx.fill(CGRect(x: shot.x - 2.5, y: shot.y - 2.5, width: 5.0, height: 5.0))
            ctx.fill(CGRect(x: shot.targetX - 3.0, y: shot.targetY - 1.0, width: 6.0, height: 2.0))
            ctx.fill(CGRect(x: shot.targetX - 1.0, y: shot.targetY - 3.0, width: 2.0, height: 6.0))
        }

        let expColors: [CGColor] = [
            CGColor(srgbRed: 1.0, green: 1.0, blue: 1.0, alpha: 0.92),
            CGColor(srgbRed: 1.0, green: 0.86, blue: 0.15, alpha: 0.88),
            activeSkin.secondaryAccent,
            activeSkin.primaryAccent,
        ]
        for exp in eng.explosions {
            let age = phase - exp.bornAt
            let p = max(0.0, min(1.0, age / 0.85))
            let curR = (p < 0.55) ? (6.0 + (exp.maxRadius - 6.0) * (p / 0.55)) : (exp.maxRadius * max(0.35, 1.0 - (p - 0.55) * 1.1))
            let col = exp.isOverride ? expColors[1] : expColors[Int(phase * 16.0) % expColors.count]
            ctx.setFillColor(col.copy(alpha: CGFloat(0.75 * (1.0 - p * 0.4))) ?? col)
            ctx.fillEllipse(in: CGRect(x: exp.x - curR, y: exp.y - curR, width: curR * 2.0, height: curR * 2.0))
            ctx.setFillColor(CGColor(srgbRed: 1.0, green: 1.0, blue: 1.0, alpha: CGFloat(0.65 * (1.0 - p))))
            ctx.fillEllipse(in: CGRect(x: exp.x - curR * 0.45, y: exp.y - curR * 0.45, width: curR * 0.9, height: curR * 0.9))
        }

        for sp in eng.sparks {
            let a = CGFloat(max(0.0, 1.0 - (phase - sp.bornAt) / 0.55))
            ctx.setFillColor(sp.color.copy(alpha: a) ?? sp.color)
            ctx.fill(CGRect(x: sp.x - 1.5, y: sp.y - 1.5, width: 3.0, height: 3.0))
        }

        if !eng.autoPlay {
            ctx.setFillColor(activeSkin.primaryAccent)
            ctx.fill(CGRect(x: eng.aimX - 9.0, y: eng.aimY - 1.0, width: 5.0, height: 2.0))
            ctx.fill(CGRect(x: eng.aimX + 4.0, y: eng.aimY - 1.0, width: 5.0, height: 2.0))
            ctx.fill(CGRect(x: eng.aimX - 1.0, y: eng.aimY - 9.0, width: 2.0, height: 5.0))
            ctx.fill(CGRect(x: eng.aimX - 1.0, y: eng.aimY + 4.0, width: 2.0, height: 5.0))
            if let lp = eng.lockedPos {
                ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.85, blue: 0.15, alpha: 0.96))
                ctx.fill(CGRect(x: lp.0 - 12.0, y: lp.1 - 12.0, width: 6.0, height: 2.0))
                ctx.fill(CGRect(x: lp.0 + 6.0, y: lp.1 - 12.0, width: 6.0, height: 2.0))
                ctx.fill(CGRect(x: lp.0 - 12.0, y: lp.1 + 10.0, width: 6.0, height: 2.0))
                ctx.fill(CGRect(x: lp.0 + 6.0, y: lp.1 + 10.0, width: 6.0, height: 2.0))
            }
        }

        let aliveCount = eng.cities.filter { $0.alive }.count
        let modeTag = eng.autoPlay ? " · [AUTO]" : (eng.overdrive ? " · OVERDRIVE" : "")
        let hud = String(format: "MISSILE CMD W%d · %05d · HI %05d · %d/%d%@ · ⌘⇧G", eng.wave, eng.score, eng.highScore, aliveCount, max(1, eng.cities.count), modeTag)
        let hudFont = PetCanvasView.resolveBadgeFont(size: 11.5)
        let hudAttrs: [NSAttributedString.Key: Any] = [
            .font: hudFont,
            .foregroundColor: NSColor(srgbRed: 0.95, green: 0.98, blue: 1.0, alpha: 0.96),
        ]
        let hudSz = (hud as NSString).size(withAttributes: hudAttrs)
        let hudRect = CGRect(x: 8.0, y: 4.0, width: ceil(hudSz.width) + 16.0, height: 22.0)
        ctx.setFillColor(activeSkin.primaryAccent.copy(alpha: 0.85) ?? activeSkin.primaryAccent)
        ctx.fill(hudRect.insetBy(dx: -1.5, dy: -1.5))
        ctx.setFillColor(CGColor(srgbRed: 0.05, green: 0.04, blue: 0.13, alpha: 0.92))
        ctx.fill(hudRect)
        (hud as NSString).draw(at: NSPoint(x: 16.0, y: 4.0 + max(0.0, (22.0 - hudSz.height) * 0.5)), withAttributes: hudAttrs)

        if !eng.bannerText.isEmpty && (eng.gameOverAt != nil || phase < eng.bannerUntil) {
            let bFont = PetCanvasView.resolveBadgeFont(size: 15.5)
            let bAttrs: [NSAttributedString.Key: Any] = [
                .font: bFont,
                .foregroundColor: NSColor(srgbRed: 1.0, green: 0.90, blue: 0.25, alpha: 1.0),
            ]
            let bSz = (eng.bannerText as NSString).size(withAttributes: bAttrs)
            let bw = ceil(bSz.width) + 28.0
            let bh = ceil(bSz.height) + 14.0
            let bRect = CGRect(x: (bounds.width - bw) * 0.5, y: bounds.height * 0.45 - bh * 0.5, width: bw, height: bh)
            ctx.setFillColor(activeSkin.secondaryAccent)
            ctx.fill(bRect.insetBy(dx: -2.0, dy: -2.0))
            ctx.setFillColor(CGColor(srgbRed: 0.05, green: 0.04, blue: 0.14, alpha: 0.95))
            ctx.fill(bRect)
            (eng.bannerText as NSString).draw(at: NSPoint(x: bRect.origin.x + 14.0, y: bRect.origin.y + 7.0), withAttributes: bAttrs)
        }
    }
}

final class EyeReticleCanvasView: NSView {
    var dwell: Double = 0.0
    var phase: Double = 0.0

    override var isFlipped: Bool { true }
    override var isOpaque: Bool { false }

    override func draw(_ dirtyRect: NSRect) {
        guard let ctx = NSGraphicsContext.current?.cgContext else { return }
        ctx.clear(bounds)
        let cx = bounds.midX
        let cy = bounds.midY
        let pulse = 0.78 + 0.22 * sin(phase * 8.0)
        let locked = dwell >= 0.99

        // Soft neon pink halo (subtle when locked so reading stays calm)
        ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.24, blue: 0.66, alpha: CGFloat(locked ? 0.08 : 0.16 * pulse)))
        ctx.fillEllipse(in: CGRect(x: cx - 15.0, y: cy - 15.0, width: 30.0, height: 30.0))

        // Crisp outer reticle ring
        let r: CGFloat = 11.5
        ctx.setStrokeColor(CGColor(srgbRed: 1.0, green: 0.30, blue: 0.72, alpha: CGFloat(locked ? 0.30 : 0.80)))
        ctx.setLineWidth(locked ? 1.3 : 1.8)
        ctx.strokeEllipse(in: CGRect(x: cx - r, y: cy - r, width: r * 2.0, height: r * 2.0))

        // Dwell progress arc when focusing a new pane
        if dwell > 0.02 && dwell < 0.99 {
            let startAngle = -CGFloat.pi * 0.5
            let endAngle = startAngle + CGFloat(dwell) * (2.0 * CGFloat.pi)
            ctx.setStrokeColor(CGColor(srgbRed: 1.0, green: 0.62, blue: 0.86, alpha: 0.95))
            ctx.setLineWidth(2.6)
            ctx.setLineCap(.round)
            ctx.addArc(center: CGPoint(x: cx, y: cy), radius: r + 3.0, startAngle: startAngle, endAngle: endAngle, clockwise: false)
            ctx.strokePath()
        }

        // Crosshair ticks
        ctx.setStrokeColor(CGColor(srgbRed: 1.0, green: 0.42, blue: 0.78, alpha: CGFloat(locked ? 0.32 : 0.90)))
        ctx.setLineWidth(1.5)
        ctx.setLineCap(.round)
        let inner: CGFloat = 6.0
        let outer: CGFloat = 16.5
        ctx.move(to: CGPoint(x: cx - outer, y: cy))
        ctx.addLine(to: CGPoint(x: cx - inner, y: cy))
        ctx.move(to: CGPoint(x: cx + inner, y: cy))
        ctx.addLine(to: CGPoint(x: cx + outer, y: cy))
        ctx.move(to: CGPoint(x: cx, y: cy - outer))
        ctx.addLine(to: CGPoint(x: cx, y: cy - inner))
        ctx.move(to: CGPoint(x: cx, y: cy + inner))
        ctx.addLine(to: CGPoint(x: cx, y: cy + outer))
        ctx.strokePath()

        // Pink center core + pinpoint
        ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.18, blue: 0.64, alpha: CGFloat(locked ? 0.50 : 0.98)))
        ctx.fillEllipse(in: CGRect(x: cx - 3.2, y: cy - 3.2, width: 6.4, height: 6.4))
        ctx.setFillColor(CGColor(srgbRed: 1.0, green: 0.92, blue: 0.98, alpha: CGFloat(locked ? 0.55 : 0.98)))
        ctx.fillEllipse(in: CGRect(x: cx - 1.2, y: cy - 1.2, width: 2.4, height: 2.4))
    }
}

final class PetOverlayController {
    private let spritePadX: Double = 96.0
    private let spritePadY: Double = 82.0
    private let trailTTL: Double = 0.65
    private let maxTrailPoints: Int = 45

    private let window: OverlayWindow
    private let canvas: PetCanvasView
    private let scoutWindow: OverlayWindow
    private let scoutCanvas: ScoutCanvasView
    private let toyWindow: OverlayWindow
    private let toyCanvas: ToyCanvasView
    private let breakoutWindow: OverlayWindow
    private let breakoutCanvas: BreakoutCanvasView
    private let breakout = BreakoutEngine()
    private let missileWindow: OverlayWindow
    private let missileCanvas: MissileCanvasView
    private let missile = MissileCommandEngine()
    private let reticleWindow: OverlayWindow
    private let reticleCanvas: EyeReticleCanvasView
    private var lastCities: [CityState] = []

    private var currentX: Double = 0.0
    private var currentY: Double = 0.0
    private var targetX: Double = 0.0
    private var targetY: Double = 0.0
    private var hasPosition: Bool = false
    private var isHidden: Bool = true
    private var explicitFlip: Bool? = nil
    private var winRect: (Double, Double, Double, Double)? = nil
    private var tickCount: Int = 0
    private var trail: [TrailPoint] = []
    private var animSwitchAt: Double = 0.0
    private var animStartedAt: Double = 0.0
    private var forcedTrickUntil: Double = 0.0
    private var hasDaemonAnim: Bool = false
    private var nextBlinkAt: Double = 2.8
    private var blinkUntil: Double = 0.0
    private var cycleCounter: Int = 0
    private var timer: Timer?

    // Cursor awareness & interactions
    private var prevMouseCG: (Double, Double)? = nil
    private var prevMouseDX: Double = 0.0
    private var rubTimestamps: [Double] = []
    private var purrUntil: Double = 0.0
    private var lastPetEmitAt: Double = -10.0
    private var startleUntil: Double = 0.0
    private var hoverNearStart: Double? = nil
    private var dodgeOffsetX: Double = 0.0
    private var dodgeTargetX: Double = 0.0

    // Travel FX state
    private var travelStyle: TravelStyle? = nil
    private var travelStartPhase: Double = 0.0
    private var travelDuration: Double = 0.55
    private var travelFrom: (Double, Double) = (0.0, 0.0)
    private var travelTo: (Double, Double) = (0.0, 0.0)
    private var portalMidDone: Bool = false
    private var pendingTravelHint: TravelStyle? = nil

    // Scout Bit state
    private var scoutMode: String = "off"
    private var scoutX: Double = 0.0
    private var scoutY: Double = 0.0
    private var scoutTargetX: Double = 0.0
    private var scoutTargetY: Double = 0.0
    private var scoutHasPos: Bool = false

    // Snack Toss & Interactive Toy state
    private var activeSnack: String? = nil
    private var snackStartPhase: Double = 0.0
    private var snackFrom: (Double, Double) = (0.0, 0.0)
    private var activeToy: String? = nil
    private var toyUntil: Double = 0.0
    private var toyX: Double = 0.0
    private var toyY: Double = 0.0
    private var toyVX: Double = 140.0
    private var toyVY: Double = -110.0
    private var toyHits: Int = 0
    private var nextLaserHopAt: Double = 0.0

    // Camera eye tracking state
    private var eyeMode: String = "off"
    private var eyeGazeX: Double = 0.0
    private var eyeGazeY: Double = 0.0
    private var eyeActiveUntil: Double = -10.0
    private var lastEyeBlinkAt: Double = -10.0
    private var lastEyeWinkAt: Double = -10.0
    private var prevEyeWink: String? = nil

    // Gaze reticle + pane highlight mode state
    private var reticleMode: Bool = false
    private var reticleX: Double = 0.0
    private var reticleY: Double = 0.0
    private var reticleTargetX: Double = 0.0
    private var reticleTargetY: Double = 0.0
    private var reticleHasPos: Bool = false
    private var reticleDwell: Double = 0.0
    private var spaceObserver: NSObjectProtocol? = nil

    private static func makeAuxWindow(size: Double) -> OverlayWindow {
        let win = OverlayWindow(
            contentRect: NSRect(x: 0, y: 0, width: size, height: size),
            styleMask: .borderless,
            backing: .buffered,
            defer: false
        )
        win.isOpaque = false
        win.backgroundColor = .clear
        win.hasShadow = false
        win.ignoresMouseEvents = true
        win.level = .floating
        win.collectionBehavior = [
            .moveToActiveSpace,
            .stationary,
            .ignoresCycle,
            .fullScreenAuxiliary,
        ]
        win.isReleasedWhenClosed = false
        win.orderOut(nil)
        return win
    }

    init() {
        let rect = NSRect(x: 0, y: 0, width: 192.0, height: 164.0)
        window = OverlayWindow(
            contentRect: rect,
            styleMask: .borderless,
            backing: .buffered,
            defer: false
        )
        window.isOpaque = false
        window.backgroundColor = .clear
        window.hasShadow = false
        window.ignoresMouseEvents = true
        window.level = .floating
        window.collectionBehavior = [
            .moveToActiveSpace,
            .stationary,
            .ignoresCycle,
            .fullScreenAuxiliary,
        ]
        window.isReleasedWhenClosed = false

        canvas = PetCanvasView(frame: NSRect(x: 0, y: 0, width: 192.0, height: 164.0))
        window.contentView = canvas
        window.orderOut(nil)

        scoutWindow = PetOverlayController.makeAuxWindow(size: 68.0)
        scoutCanvas = ScoutCanvasView(frame: NSRect(x: 0, y: 0, width: 68.0, height: 68.0))
        scoutWindow.contentView = scoutCanvas

        toyWindow = PetOverlayController.makeAuxWindow(size: 56.0)
        toyCanvas = ToyCanvasView(frame: NSRect(x: 0, y: 0, width: 56.0, height: 56.0))
        toyWindow.contentView = toyCanvas

        breakoutWindow = PetOverlayController.makeAuxWindow(size: 320.0)
        breakoutCanvas = BreakoutCanvasView(frame: NSRect(x: 0, y: 0, width: 320.0, height: 240.0))
        breakoutCanvas.engine = breakout
        breakoutWindow.contentView = breakoutCanvas

        missileWindow = PetOverlayController.makeAuxWindow(size: 320.0)
        missileCanvas = MissileCanvasView(frame: NSRect(x: 0, y: 0, width: 320.0, height: 240.0))
        missileCanvas.engine = missile
        missileWindow.contentView = missileCanvas

        reticleWindow = PetOverlayController.makeAuxWindow(size: 52.0)
        reticleCanvas = EyeReticleCanvasView(frame: NSRect(x: 0, y: 0, width: 52.0, height: 52.0))
        reticleWindow.contentView = reticleCanvas
    }

    private func emitEvent(_ jsonLine: String) {
        fputs(jsonLine + "\n", stdout)
        fflush(stdout)
    }

    deinit {
        if let obs = spaceObserver {
            NSWorkspace.shared.notificationCenter.removeObserver(obs)
        }
    }

    private func hideAllWindows() {
        trail.removeAll(keepingCapacity: true)
        canvas.trail = []
        cancelToy(emitDone: false)
        scoutWindow.orderOut(nil)
        toyWindow.orderOut(nil)
        breakoutWindow.orderOut(nil)
        missileWindow.orderOut(nil)
        reticleWindow.orderOut(nil)
        if !isHidden {
            isHidden = true
            window.orderOut(nil)
        }
    }

    func start() {
        spaceObserver = NSWorkspace.shared.notificationCenter.addObserver(
            forName: NSWorkspace.activeSpaceDidChangeNotification,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            self?.hideAllWindows()
        }
        timer = Timer.scheduledTimer(withTimeInterval: 1.0 / 45.0, repeats: true) { [weak self] _ in
            self?.step()
        }
        if let timer = timer {
            RunLoop.main.add(timer, forMode: .common)
        }
    }

    func apply(_ cmd: PetCommand) {
        if cmd.hide == true {
            hideAllWindows()
            return
        }

        if let er = cmd.eyeReticle {
            reticleMode = er
            if !er {
                reticleHasPos = false
                reticleWindow.orderOut(nil)
            }
        }
        if let ed = cmd.eyeDwell, ed.isFinite {
            reticleDwell = max(0.0, min(1.0, ed))
        }

        if let wx = cmd.winX, let wy = cmd.winY, let ww = cmd.winW, let wh = cmd.winH,
           wx.isFinite, wy.isFinite, ww > 40.0, wh > 40.0 {
            winRect = (wx, wy, ww, wh)
            if breakout.active {
                breakout.updateWinRect((wx, wy, ww, wh))
            }
            if missile.active {
                missile.updateWinRect((wx, wy, ww, wh))
            }
        }

        if let rawSkin = cmd.skin, let parsedSkin = PetSkin(rawValue: rawSkin) {
            canvas.activeSkin = parsedSkin
            scoutCanvas.activeSkin = parsedSkin
            toyCanvas.activeSkin = parsedSkin
            breakoutCanvas.activeSkin = parsedSkin
            missileCanvas.activeSkin = parsedSkin
        }

        if let tr = cmd.travel, let style = TravelStyle(rawValue: tr) {
            pendingTravelHint = style
        }

        if let nx = cmd.x, let ny = cmd.y, nx.isFinite, ny.isFinite {
            if reticleMode {
                reticleTargetX = nx
                reticleTargetY = ny
                targetX = nx
                targetY = ny
                currentX = nx
                currentY = ny
                hasPosition = true
                if !reticleHasPos || isHidden || hypot(reticleTargetX - reticleX, reticleTargetY - reticleY) > 600.0 {
                    reticleX = nx
                    reticleY = ny
                    reticleHasPos = true
                }
            } else {
                let prevTX = targetX
                let prevTY = targetY
                targetX = nx
                targetY = ny
                if !hasPosition || isHidden || hypot(targetX - currentX, targetY - currentY) > 2200.0 {
                    currentX = nx
                    currentY = ny
                    hasPosition = true
                    trail.removeAll(keepingCapacity: true)
                    travelStyle = nil
                } else if activeToy == nil && travelStyle == nil && hypot(nx - prevTX, ny - prevTY) >= 90.0 {
                    startTravel(toX: nx, toY: ny, hint: pendingTravelHint)
                    pendingTravelHint = nil
                }
            }
        }

        var moodChanged = false
        if let rawMood = cmd.mood, let parsedMood = PetMood(rawValue: rawMood) {
            if parsedMood != canvas.mood {
                canvas.mood = parsedMood
                moodChanged = true
            }
        }
        if let label = cmd.label {
            if label != canvas.labelText {
                canvas.labelText = label
                canvas.labelChangedAt = canvas.phase
            }
        }
        if let flip = cmd.flip {
            explicitFlip = flip
            canvas.flipSprite = flip
        } else {
            explicitFlip = nil
        }

        if let ch = cmd.chapter {
            canvas.chapter = ch
        }
        if let en = cmd.energy, en.isFinite {
            canvas.energy = max(0.25, min(1.0, en))
        }
        if let t = cmd.tier {
            canvas.tier = max(0, min(5, t))
        }
        if let acc = cmd.accent {
            canvas.accent = acc
        }
        if let em = cmd.eyeMode {
            eyeMode = em
            canvas.eyeMode = em
            if em == "off" {
                eyeActiveUntil = -10.0
                canvas.eyeRec = false
                prevEyeWink = nil
            }
        }
        if let er = cmd.eyeRec {
            canvas.eyeRec = er
        }
        if let egx = cmd.eyeGazeX, let egy = cmd.eyeGazeY, egx.isFinite, egy.isFinite {
            eyeGazeX = max(-1.0, min(1.0, egx))
            eyeGazeY = max(-1.0, min(1.0, egy))
            if eyeMode != "off" {
                eyeActiveUntil = canvas.phase + 2.0
            }
        }
        if let eblink = cmd.eyeBlink, eblink, canvas.phase - lastEyeBlinkAt >= 0.28 {
            lastEyeBlinkAt = canvas.phase
            blinkUntil = max(blinkUntil, canvas.phase + 0.16)
        }
        if let ewink = cmd.eyeWink, !ewink.isEmpty {
            if ewink != prevEyeWink && canvas.phase - lastEyeWinkAt >= 0.85 {
                lastEyeWinkAt = canvas.phase
                blinkUntil = max(blinkUntil, canvas.phase + 0.12)
                spawnBurst(x: currentX, y: currentY - 12.0, count: 5, kind: .heart, color: canvas.activeSkin.secondaryAccent)
                canvas.squashX = 1.12
                canvas.squashY = 0.88
            }
            prevEyeWink = ewink
        } else if cmd.eyeMode != nil || cmd.eyeGazeX != nil {
            prevEyeWink = nil
        }
        if let od = cmd.overdrive {
            canvas.overdrive = od
        }
        if let wc = cmd.workingCount {
            canvas.workingCount = max(0, wc)
        }
        if let props = cmd.props {
            canvas.props = props
        }
        if let w = cmd.whisper, !w.isEmpty {
            canvas.whisperText = w
            canvas.whisperStartedAt = canvas.phase
            canvas.whisperUntil = canvas.phase + max(1.0, cmd.whisperTtl ?? 4.5)
        }

        if let sMode = cmd.scoutMode {
            scoutMode = sMode
            scoutCanvas.mode = sMode
        }
        if let sLbl = cmd.scoutLabel {
            scoutCanvas.badgeLabel = sLbl
        }
        if let sx = cmd.scoutX, let sy = cmd.scoutY, sx.isFinite, sy.isFinite {
            scoutTargetX = sx
            scoutTargetY = sy
            if !scoutHasPos {
                scoutX = sx
                scoutY = sy
                scoutHasPos = true
            }
        }

        if canvas.mood == .alert {
            cancelToy(emitDone: false)
            dodgeTargetX = 0.0
        }

        if let sn = cmd.snack, !sn.isEmpty {
            startSnackToss(sn)
        }
        if let ty = cmd.toy, !ty.isEmpty, canvas.mood != .alert {
            startToyPlay(ty)
        }

        if let cities = cmd.cities {
            lastCities = cities
            if missile.active {
                missile.syncCities(cities, nowPhase: canvas.phase)
            }
        }

        if let hi = cmd.gameHighScore {
            if cmd.game == "missile" || cmd.game == "missile-auto" || missile.active {
                missile.highScore = max(missile.highScore, max(0, hi))
            } else {
                breakout.highScore = max(breakout.highScore, max(0, hi))
            }
        }
        if let gm = cmd.game?.lowercased() {
            if gm == "off" || gm == "stop" {
                if breakout.active && breakout.score > 0 {
                    emitEvent("{\"event\":\"game_over\",\"game\":\"breakout\",\"score\":\(breakout.score),\"wave\":\(breakout.wave),\"bricks\":\(breakout.bricksBroken)}")
                }
                if missile.active && missile.score > 0 {
                    emitEvent("{\"event\":\"game_over\",\"game\":\"missile\",\"score\":\(missile.score),\"wave\":\(missile.wave),\"intercepts\":\(missile.intercepts)}")
                }
                breakout.stop()
                breakoutWindow.orderOut(nil)
                missile.stop()
                missileWindow.orderOut(nil)
            } else if gm == "missile" || gm == "missile-auto" {
                cancelToy(emitDone: false)
                breakout.stop()
                breakoutWindow.orderOut(nil)
                travelStyle = nil
                let wr = winRect ?? (currentX - 320.0, currentY - 260.0, 640.0, 420.0)
                missile.overdrive = canvas.overdrive
                missile.workingCount = canvas.workingCount
                missile.start(auto: gm == "missile-auto", wr: wr, hiScore: cmd.gameHighScore ?? missile.highScore, initialCities: lastCities, nowPhase: canvas.phase)
                missileWindow.orderFrontRegardless()
            } else if gm == "breakout" || gm == "auto" {
                cancelToy(emitDone: false)
                missile.stop()
                missileWindow.orderOut(nil)
                travelStyle = nil
                let wr = winRect ?? (currentX - 320.0, currentY - 260.0, 640.0, 420.0)
                breakout.start(auto: gm == "auto", wr: wr, hiScore: cmd.gameHighScore ?? breakout.highScore, nowPhase: canvas.phase)
                breakoutWindow.orderFrontRegardless()
            }
        }

        if let rawTrick = cmd.trick, let parsedTrick = PetAnimation(rawValue: rawTrick) {
            canvas.currentAnim = parsedTrick
            animStartedAt = canvas.phase
            canvas.animElapsed = 0.0
            forcedTrickUntil = canvas.phase + 6.0
            animSwitchAt = forcedTrickUntil
        } else if let rawAnim = cmd.anim, let parsedAnim = PetAnimation(rawValue: rawAnim), canvas.phase >= forcedTrickUntil {
            hasDaemonAnim = true
            if parsedAnim != canvas.currentAnim {
                canvas.currentAnim = parsedAnim
                animStartedAt = canvas.phase
                canvas.animElapsed = 0.0
            }
        } else if moodChanged && canvas.phase >= forcedTrickUntil {
            pickNextAnimation(for: canvas.mood)
        }

        if reticleMode {
            isHidden = false
            window.orderOut(nil)
            scoutWindow.orderOut(nil)
            toyWindow.orderOut(nil)
            breakoutWindow.orderOut(nil)
            missileWindow.orderOut(nil)
        } else if (isHidden || !window.isVisible) && hasPosition {
            isHidden = false
            if !hasDaemonAnim && canvas.phase >= forcedTrickUntil {
                pickNextAnimation(for: canvas.mood)
            }
            updateWindowBounds()
            window.orderFrontRegardless()
            canvas.needsDisplay = true
        }
    }

    private func startTravel(toX: Double, toY: Double, hint: TravelStyle?) {
        let dist = hypot(toX - currentX, toY - currentY)
        var style = hint ?? [.dash, .leap, .grapple, .jetpack].randomElement() ?? .dash
        if style == .portal && dist < 180.0 {
            style = .leap
        }
        travelStyle = style
        travelStartPhase = canvas.phase
        travelFrom = (currentX, currentY)
        travelTo = (toX, toY)
        portalMidDone = false
        canvas.activeTravelStyle = style
        switch style {
        case .dash: travelDuration = 0.42
        case .leap: travelDuration = 0.62
        case .portal: travelDuration = 0.72
        case .grapple: travelDuration = 0.56
        case .jetpack: travelDuration = 0.65
        }
        if style == .grapple {
            canvas.grappleFromScreen = travelFrom
            canvas.grappleToScreen = travelTo
            canvas.grappleProgress = 0.0
        } else if style == .portal {
            canvas.portalFromScreen = travelFrom
            canvas.portalToScreen = travelTo
            canvas.portalProgress = 0.0
        }
    }

    private func startSnackToss(_ snackName: String) {
        activeSnack = snackName
        snackStartPhase = canvas.phase
        let wr = winRect ?? (currentX - 240.0, currentY - 180.0, 480.0, 260.0)
        let dir: Double = (currentX > wr.0 + wr.2 * 0.5) ? -1.0 : 1.0
        snackFrom = (currentX + dir * 130.0, max(wr.1 + 24.0, currentY - 120.0))
        toyCanvas.itemKind = snackName
        toyWindow.orderFrontRegardless()
    }

    private func startToyPlay(_ toyName: String) {
        activeToy = toyName
        toyUntil = canvas.phase + 16.0
        toyHits = 0
        let wr = winRect ?? (currentX - 240.0, currentY - 180.0, 480.0, 260.0)
        toyX = wr.0 + wr.2 * 0.35
        toyY = wr.1 + wr.3 * 0.45
        toyVX = (toyName == "drone") ? 130.0 : 195.0
        toyVY = -140.0
        nextLaserHopAt = canvas.phase
        toyCanvas.itemKind = toyName
        toyWindow.orderFrontRegardless()
    }

    private func cancelToy(emitDone: Bool) {
        guard let toyName = activeToy else { return }
        activeToy = nil
        if activeSnack == nil {
            toyWindow.orderOut(nil)
        }
        if emitDone {
            emitEvent("{\"event\":\"toy_done\",\"toy\":\"\(toyName)\",\"hits\":\(toyHits)}")
        }
    }

    private func spawnBurst(x: Double, y: Double, count: Int, kind: ParticleKind = .pixel, color: CGColor? = nil) {
        let baseColors: [CGColor] = [
            canvas.activeSkin.primaryAccent,
            canvas.activeSkin.secondaryAccent,
            CGColor(srgbRed: 1.0, green: 0.85, blue: 0.25, alpha: 1.0),
        ]
        for i in 0..<count {
            let ang = Double.random(in: 0...(Double.pi * 2.0))
            let spd = Double.random(in: 24.0...85.0)
            let c = color ?? baseColors[i % baseColors.count]
            canvas.particles.append(
                PixelParticle(
                    x: x,
                    y: y,
                    vx: kind == .heart ? Double.random(in: -18.0...18.0) : cos(ang) * spd,
                    vy: kind == .heart ? Double.random(in: -48.0 ... -24.0) : (kind == .dust ? Double.random(in: -22.0 ... -6.0) : sin(ang) * spd - 12.0),
                    color: c,
                    size: kind == .dust ? 4.0 : 3.0,
                    bornAt: canvas.phase,
                    ttl: kind == .heart ? 0.95 : 0.52,
                    kind: kind
                )
            )
        }
        if canvas.particles.count > 70 {
            canvas.particles.removeFirst(canvas.particles.count - 70)
        }
    }

    private func pickNextAnimation(for mood: PetMood) {
        cycleCounter += 1
        let basePool: [PetAnimation]
        switch mood {
        case .idle:
            basePool = (cycleCounter % 4 == 0) ? (PetAnimation.idlePool + [.ufoAbductBeam, .backflipSpin, .matrixShades, .moonwalkGlide]) : PetAnimation.idlePool
        case .working:
            basePool = (cycleCounter % 4 == 0) ? (PetAnimation.workingPool + [.nyanSprint, .matrixShades, .backflipSpin]) : PetAnimation.workingPool
        case .alert:
            basePool = PetAnimation.alertPool
        case .celebrate:
            basePool = PetAnimation.specialPool
        }
        let filtered = basePool.filter { $0 != canvas.currentAnim }
        let chosen = filtered.randomElement() ?? basePool.first ?? .napCurl
        canvas.currentAnim = chosen
        animStartedAt = canvas.phase
        canvas.animElapsed = 0.0
        let duration = 6.5 + Double.random(in: 0.0...5.0)
        animSwitchAt = canvas.phase + duration
    }

    private func appendTrailSegment(fromX: Double, fromY: Double, toX: Double, toY: Double, bornAt: Double) {
        let segDist = hypot(toX - fromX, toY - fromY)
        let steps = max(1, min(12, Int(ceil(segDist / 6.0))))
        for i in 1...steps {
            let t = Double(i) / Double(steps)
            trail.append(
                TrailPoint(
                    x: fromX + (toX - fromX) * t,
                    y: fromY + (toY - fromY) * t,
                    bornAt: bornAt
                )
            )
        }
        if trail.count > maxTrailPoints {
            trail.removeFirst(trail.count - maxTrailPoints)
        }
    }

    private func stepCursorPhysics(nowPhase: Double, primaryHeight: Double) {
        let mouseLoc = NSEvent.mouseLocation
        let mx = Double(mouseLoc.x)
        let my = primaryHeight - Double(mouseLoc.y)
        let dt = 1.0 / 45.0

        var mdx = 0.0
        var mdy = 0.0
        if let prev = prevMouseCG {
            mdx = mx - prev.0
            mdy = my - prev.1
        }
        prevMouseCG = (mx, my)
        let mDistMove = hypot(mdx, mdy)
        let mSpeed = mDistMove / dt

        let distToPet = hypot(mx - currentX, my - currentY)
        let baseAnchorDist = hypot(mx - targetX, my - targetY)

        // Eye gaze tracking: camera gaze overrides cursor gaze while active
        if eyeMode != "off" && nowPhase <= eyeActiveUntil {
            let gx = max(-1.0, min(1.0, eyeGazeX * 1.15))
            let gy = max(-1.0, min(1.0, -eyeGazeY * 1.15))
            canvas.gazeDX += (gx - canvas.gazeDX) * 0.42
            canvas.gazeDY += (gy - canvas.gazeDY) * 0.42
        } else if distToPet < 220.0 && distToPet > 4.0 {
            let gx = max(-1.0, min(1.0, (mx - currentX) / 48.0))
            let gy = max(-1.0, min(1.0, (my - currentY) / 48.0))
            canvas.gazeDX += (gx - canvas.gazeDX) * 0.25
            canvas.gazeDY += (gy - canvas.gazeDY) * 0.25
        } else {
            canvas.gazeDX *= 0.85
            canvas.gazeDY *= 0.85
        }

        // Zero-click mouse petting (rub horizontal back-and-forth over sprite)
        rubTimestamps.removeAll { (nowPhase - $0) > 1.4 }
        if distToPet < 48.0 && abs(mdx) > 1.5 {
            if prevMouseDX != 0.0 && ((mdx > 0.0 && prevMouseDX < 0.0) || (mdx < 0.0 && prevMouseDX > 0.0)) {
                rubTimestamps.append(nowPhase)
            }
            prevMouseDX = mdx
        } else if distToPet >= 70.0 {
            prevMouseDX = 0.0
        }

        if rubTimestamps.count >= 4 {
            rubTimestamps.removeAll()
            purrUntil = nowPhase + 2.8
            canvas.whisperText = "PURR ♥"
            canvas.whisperStartedAt = nowPhase
            canvas.whisperUntil = nowPhase + 2.4
            spawnBurst(x: currentX, y: currentY - 12.0, count: 6, kind: .heart, color: canvas.activeSkin.secondaryAccent)
            if (nowPhase - lastPetEmitAt) >= 3.5 {
                lastPetEmitAt = nowPhase
                emitEvent("{\"event\":\"petted\"}")
            }
        }
        canvas.isPurring = nowPhase < purrUntil

        // Fast flick startle
        if distToPet < 55.0 && mSpeed > 2600.0 && canvas.mood != .alert && !canvas.isPurring && nowPhase >= startleUntil {
            startleUntil = nowPhase + 0.70
            canvas.squashX = 0.86
            canvas.squashY = 1.18
            spawnBurst(x: currentX, y: currentY - 18.0, count: 4, kind: .pixel)
        }
        canvas.isStartled = nowPhase < startleUntil

        // Smart courtesy dodge when cursor rests over pet while not alerting/playing
        if baseAnchorDist < 34.0 && mSpeed < 160.0 && canvas.mood != .alert && !canvas.isPurring && activeToy == nil {
            if hoverNearStart == nil {
                hoverNearStart = nowPhase
            } else if (nowPhase - hoverNearStart!) >= 0.75 && dodgeTargetX == 0.0 {
                var shift = (mx <= targetX) ? 62.0 : -62.0
                if let wr = winRect {
                    let cand = targetX + shift
                    if cand < wr.0 + 44.0 || cand > wr.0 + wr.2 - 44.0 {
                        shift = -shift
                    }
                    let clamped = min(max(targetX + shift, wr.0 + 40.0), wr.0 + wr.2 - 40.0)
                    dodgeTargetX = clamped - targetX
                } else {
                    dodgeTargetX = shift
                }
            }
        } else {
            hoverNearStart = nil
            if distToPet > 110.0 && baseAnchorDist > 90.0 {
                dodgeTargetX = 0.0
            }
        }
        dodgeOffsetX += (dodgeTargetX - dodgeOffsetX) * 0.16
    }

    private func stepParticles(nowPhase: Double) {
        let dt = 1.0 / 45.0
        for idx in canvas.particles.indices {
            canvas.particles[idx].x += canvas.particles[idx].vx * dt
            canvas.particles[idx].y += canvas.particles[idx].vy * dt
            if canvas.particles[idx].kind == .pixel || canvas.particles[idx].kind == .dust {
                canvas.particles[idx].vy += 90.0 * dt
            }
        }
        canvas.particles.removeAll { (nowPhase - $0.bornAt) >= $0.ttl }

        if canvas.overdrive && tickCount % 8 == 0 && !canvas.isMoving {
            canvas.particles.append(
                PixelParticle(
                    x: currentX + Double.random(in: -16.0...16.0),
                    y: currentY + 14.0,
                    vx: Double.random(in: -8.0...8.0),
                    vy: -42.0,
                    color: (tickCount % 16 == 0) ? canvas.activeSkin.primaryAccent : canvas.activeSkin.secondaryAccent,
                    size: 3.0,
                    bornAt: nowPhase,
                    ttl: 0.65,
                    kind: .packet
                )
            )
        }
    }

    private func stepAuxWindows(nowPhase: Double, primaryHeight: Double) {
        // 1. Snack toss arc
        if let snackName = activeSnack {
            let p = (nowPhase - snackStartPhase) / 0.85
            if p >= 1.0 {
                activeSnack = nil
                if activeToy == nil {
                    toyWindow.orderOut(nil)
                }
                canvas.squashX = 1.18
                canvas.squashY = 0.84
                spawnBurst(x: currentX, y: currentY - 6.0, count: 6, kind: .pixel)
                spawnBurst(x: currentX, y: currentY - 14.0, count: 3, kind: .heart, color: canvas.activeSkin.secondaryAccent)
                emitEvent("{\"event\":\"snack_eaten\",\"snack\":\"\(snackName)\"}")
            } else {
                let sx = snackFrom.0 + (currentX - snackFrom.0) * p
                let arc = -68.0 * sin(p * .pi)
                let sy = snackFrom.1 + ((currentY - 6.0) - snackFrom.1) * p + arc
                let w = 56.0
                let ox = sx - w * 0.5
                let oy = primaryHeight - (sy + w * 0.5)
                toyWindow.setFrame(NSRect(x: ox, y: oy, width: w, height: w), display: false)
                toyCanvas.phase = nowPhase
                toyCanvas.needsDisplay = true
            }
        } else if let toyName = activeToy {
            if nowPhase >= toyUntil || canvas.mood == .alert {
                cancelToy(emitDone: nowPhase >= toyUntil)
            } else {
                let wr = winRect ?? (targetX - 240.0, targetY - 180.0, 480.0, 260.0)
                let dt = 1.0 / 45.0
                if toyName == "laser" {
                    if nowPhase >= nextLaserHopAt {
                        toyX = wr.0 + Double.random(in: 50.0...max(60.0, wr.2 - 50.0))
                        toyY = wr.1 + Double.random(in: 60.0...max(70.0, wr.3 - 45.0))
                        nextLaserHopAt = nowPhase + 1.15
                    }
                } else {
                    if toyName == "ball" || toyName == "yarn" {
                        toyVY += 280.0 * dt
                    } else if toyName == "drone" {
                        toyVY = sin(nowPhase * 4.5) * 65.0
                    }
                    toyX += toyVX * dt
                    toyY += toyVY * dt
                    let leftB = wr.0 + 28.0
                    let rightB = wr.0 + wr.2 - 28.0
                    let topB = wr.1 + 42.0
                    let botB = wr.1 + wr.3 - 26.0
                    if toyX < leftB { toyX = leftB; toyVX = abs(toyVX) }
                    if toyX > rightB { toyX = rightB; toyVX = -abs(toyVX) }
                    if toyY < topB { toyY = topB; toyVY = abs(toyVY) }
                    if toyY > botB {
                        toyY = botB
                        toyVY = (toyName == "ball") ? -max(140.0, abs(toyVY) * 0.86) : -abs(toyVY) * 0.65
                        toyVX *= 0.96
                    }
                }
                if hypot(toyX - currentX, toyY - currentY) < 28.0 {
                    toyHits += 1
                    let dir = (toyX >= currentX) ? 1.0 : -1.0
                    toyVX = dir * Double.random(in: 200.0...280.0)
                    toyVY = -Double.random(in: 170.0...240.0)
                    nextLaserHopAt = nowPhase
                    canvas.squashX = 1.22
                    canvas.squashY = 0.82
                    spawnBurst(x: toyX, y: toyY, count: 6, kind: .pixel)
                }
                let w = 56.0
                toyWindow.setFrame(NSRect(x: toyX - w * 0.5, y: primaryHeight - (toyY + w * 0.5), width: w, height: w), display: false)
                toyCanvas.phase = nowPhase
                toyCanvas.needsDisplay = true
            }
        }

        // 2. Scout Bit window
        if scoutMode == "alert" || scoutMode == "orbit" {
            let destX: Double
            let destY: Double
            if scoutMode == "alert" && scoutHasPos {
                destX = scoutTargetX
                destY = scoutTargetY
            } else {
                destX = currentX + cos(nowPhase * 1.9) * 54.0
                destY = currentY - 20.0 + sin(nowPhase * 3.8) * 14.0
                if !scoutHasPos {
                    scoutX = destX
                    scoutY = destY
                    scoutHasPos = true
                }
            }
            scoutX += (destX - scoutX) * 0.16
            scoutY += (destY - scoutY) * 0.16
            let sw = 68.0
            scoutWindow.setFrame(NSRect(x: scoutX - sw * 0.5, y: primaryHeight - (scoutY + sw * 0.5), width: sw, height: sw), display: false)
            if !scoutWindow.isVisible {
                scoutWindow.orderFrontRegardless()
            }
            scoutCanvas.phase = nowPhase
            scoutCanvas.needsDisplay = true
        } else if scoutWindow.isVisible {
            scoutWindow.orderOut(nil)
        }
    }

    private func step() {
        guard !isHidden, hasPosition else { return }

        tickCount += 1
        canvas.phase += 1.0 / 45.0
        let nowPhase = canvas.phase
        let primaryHeight = Double(NSScreen.screens.first?.frame.height ?? NSScreen.main?.frame.height ?? 1080.0)

        if reticleMode {
            if reticleHasPos {
                // 0.5/frame at 45 Hz: ~35 ms glide between 30 Hz gaze samples (was ~80 ms).
                reticleX += (reticleTargetX - reticleX) * 0.5
                reticleY += (reticleTargetY - reticleY) * 0.5
                let rs = 52.0
                reticleWindow.setFrame(
                    NSRect(x: reticleX - rs * 0.5, y: primaryHeight - (reticleY + rs * 0.5), width: rs, height: rs),
                    display: false
                )
                reticleCanvas.dwell = reticleDwell
                reticleCanvas.phase = nowPhase
                reticleWindow.orderFrontRegardless()
                reticleCanvas.needsDisplay = true
            }
            return
        }
        canvas.animElapsed = max(0.0, nowPhase - animStartedAt)
        trail.removeAll { (nowPhase - $0.bornAt) >= trailTTL }

        // Smooth squash-and-stretch decay back to (1, 1)
        canvas.squashX += (1.0 - canvas.squashX) * 0.18
        canvas.squashY += (1.0 - canvas.squashY) * 0.18

        if nowPhase >= nextBlinkAt {
            blinkUntil = nowPhase + 0.16
            nextBlinkAt = nowPhase + Double.random(in: 2.6...6.4)
        }
        canvas.isBlinking = nowPhase < blinkUntil

        if (!hasDaemonAnim || nowPhase >= animSwitchAt) && nowPhase >= forcedTrickUntil {
            if !hasDaemonAnim && nowPhase >= animSwitchAt {
                pickNextAnimation(for: canvas.mood)
            }
        }

        stepCursorPhysics(nowPhase: nowPhase, primaryHeight: primaryHeight)
        stepParticles(nowPhase: nowPhase)
        stepAuxWindows(nowPhase: nowPhase, primaryHeight: primaryHeight)

        if missile.active {
            let mouseLoc = NSEvent.mouseLocation
            missile.overdrive = canvas.overdrive
            missile.workingCount = canvas.workingCount
            if let res = missile.step(nowPhase: nowPhase, mouseCGX: Double(mouseLoc.x), mouseCGY: primaryHeight - Double(mouseLoc.y)) {
                emitEvent("{\"event\":\"game_over\",\"game\":\"missile\",\"score\":\(res.score),\"wave\":\(res.wave),\"intercepts\":\(res.intercepts)}")
                missileWindow.orderOut(nil)
            } else {
                let nsY = primaryHeight - (missile.arenaY + missile.arenaH)
                missileWindow.setFrame(NSRect(x: missile.arenaX, y: nsY, width: missile.arenaW, height: missile.arenaH), display: false)
                missileCanvas.frame = NSRect(x: 0.0, y: 0.0, width: missile.arenaW, height: missile.arenaH)
                missileCanvas.phase = nowPhase
                if !missileWindow.isVisible {
                    missileWindow.orderFrontRegardless()
                }
                missileCanvas.needsDisplay = true

                // CyberPet perches atop the center command bunker
                let desiredX = missile.arenaX + missile.arenaW * 0.5
                let desiredY = missile.arenaY + missile.arenaH - 44.0
                currentX += (desiredX - currentX) * 0.4
                currentY += (desiredY - currentY) * 0.4
                canvas.flipSprite = missile.shotDirX < 0.0
                canvas.isMoving = false
                if missile.petCheerThisTick {
                    canvas.squashX = 1.24
                    canvas.squashY = 0.78
                }
                updateWindowBounds()
                canvas.needsDisplay = true
                return
            }
        } else if missileWindow.isVisible {
            missileWindow.orderOut(nil)
        }

        if breakout.active {
            let mouseLoc = NSEvent.mouseLocation
            if let res = breakout.step(nowPhase: nowPhase, mouseCGX: Double(mouseLoc.x)) {
                emitEvent("{\"event\":\"game_over\",\"game\":\"breakout\",\"score\":\(res.score),\"wave\":\(res.wave),\"bricks\":\(res.bricks)}")
                breakoutWindow.orderOut(nil)
            } else {
                let nsY = primaryHeight - (breakout.arenaY + breakout.arenaH)
                breakoutWindow.setFrame(NSRect(x: breakout.arenaX, y: nsY, width: breakout.arenaW, height: breakout.arenaH), display: false)
                breakoutCanvas.frame = NSRect(x: 0.0, y: 0.0, width: breakout.arenaW, height: breakout.arenaH)
                breakoutCanvas.phase = nowPhase
                breakoutCanvas.alertActive = (canvas.mood == .alert)
                breakoutCanvas.alertText = canvas.labelText
                if !breakoutWindow.isVisible {
                    breakoutWindow.orderFrontRegardless()
                }
                breakoutCanvas.needsDisplay = true

                // CyberPet rides the Breakout paddle!
                let desiredX = breakout.arenaX + breakout.paddleX
                let desiredY = breakout.arenaY + breakout.arenaH - 36.0
                currentX += (desiredX - currentX) * 0.55
                currentY += (desiredY - currentY) * 0.55
                canvas.flipSprite = breakout.ballDirX < 0.0
                canvas.isMoving = abs(desiredX - currentX) > 2.5
                if breakout.paddleHitThisTick {
                    canvas.squashX = 1.24
                    canvas.squashY = 0.78
                }
                updateWindowBounds()
                canvas.needsDisplay = true
                return
            }
        } else if breakoutWindow.isVisible {
            breakoutWindow.orderOut(nil)
        }

        // Handle active travel FX or normal movement
        var goalX = targetX + dodgeOffsetX
        var goalY = targetY
        if activeToy != nil && canvas.mood != .alert {
            goalX = toyX
            goalY = toyY
        }

        if let st = travelStyle {
            let p = min(1.0, (nowPhase - travelStartPhase) / travelDuration)
            let prevX = currentX
            let prevY = currentY
            switch st {
            case .leap:
                let dist = hypot(travelTo.0 - travelFrom.0, travelTo.1 - travelFrom.1)
                currentX = travelFrom.0 + (travelTo.0 - travelFrom.0) * p
                currentY = travelFrom.1 + (travelTo.1 - travelFrom.1) * p
                canvas.travelArcY = CGFloat(-min(90.0, dist * 0.26) * sin(p * .pi))
                if p < 0.2 {
                    canvas.squashX = 0.85; canvas.squashY = 1.22
                } else if p > 0.85 {
                    canvas.squashX = 1.24; canvas.squashY = 0.78
                }
            case .portal:
                canvas.portalProgress = p
                if p < 0.45 {
                    canvas.spriteScale = CGFloat(max(0.05, 1.0 - p / 0.45))
                } else {
                    if !portalMidDone {
                        portalMidDone = true
                        currentX = travelTo.0
                        currentY = travelTo.1
                        spawnBurst(x: currentX, y: currentY, count: 8, kind: .pixel, color: canvas.activeSkin.secondaryAccent)
                    }
                    canvas.spriteScale = CGFloat(min(1.0, (p - 0.45) / 0.45))
                }
            case .grapple:
                canvas.grappleProgress = p
                if p >= 0.28 {
                    let q = (p - 0.28) / 0.72
                    currentX = travelFrom.0 + (travelTo.0 - travelFrom.0) * q
                    currentY = travelFrom.1 + (travelTo.1 - travelFrom.1) * q
                }
            case .jetpack:
                currentX = travelFrom.0 + (travelTo.0 - travelFrom.0) * p
                currentY = travelFrom.1 + (travelTo.1 - travelFrom.1) * p
                canvas.travelArcY = CGFloat(-42.0 * sin(p * .pi))
                if tickCount % 2 == 0 {
                    spawnBurst(x: currentX, y: currentY + 14.0, count: 2, kind: .pixel, color: CGColor(srgbRed: 1.0, green: 0.62, blue: 0.12, alpha: 1.0))
                }
            case .dash:
                currentX = travelFrom.0 + (travelTo.0 - travelFrom.0) * p
                currentY = travelFrom.1 + (travelTo.1 - travelFrom.1) * p
                canvas.squashX = 1.18; canvas.squashY = 0.88
            }
            if abs(travelTo.0 - travelFrom.0) > 3.0 {
                canvas.flipSprite = travelTo.0 < travelFrom.0
            }
            if st != .portal {
                appendTrailSegment(fromX: prevX, fromY: prevY, toX: currentX, toY: currentY, bornAt: nowPhase)
            }
            canvas.isMoving = true
            if p >= 1.0 {
                if st == .leap {
                    spawnBurst(x: currentX, y: currentY + 18.0, count: 5, kind: .dust, color: CGColor(srgbRed: 0.85, green: 0.92, blue: 1.0, alpha: 0.85))
                }
                travelStyle = nil
                canvas.activeTravelStyle = nil
                canvas.travelArcY = 0.0
                canvas.spriteScale = 1.0
                canvas.grappleFromScreen = nil
                canvas.grappleToScreen = nil
                canvas.portalFromScreen = nil
                canvas.portalToScreen = nil
                currentX = travelTo.0
                currentY = travelTo.1
            }
            updateWindowBounds()
            canvas.needsDisplay = true
            return
        }

        let dx = goalX - currentX
        let dy = goalY - currentY
        let dist = hypot(dx, dy)

        if dist > 1.0 {
            let energyBoost = (canvas.mood == .alert || canvas.mood == .celebrate || activeToy != nil) ? 1.0 : canvas.energy
            let mult = (activeToy != nil) ? 0.22 : (0.14 + 0.12 * energyBoost)
            let speed = max(dist * mult, 2.8 + 2.2 * energyBoost)
            let move = min(dist, speed)
            let prevX = currentX
            let prevY = currentY
            currentX += (dx / dist) * move
            currentY += (dy / dist) * move
            appendTrailSegment(fromX: prevX, fromY: prevY, toX: currentX, toY: currentY, bornAt: nowPhase)
            canvas.isMoving = dist > 3.5
            if abs(dx) > 3.0 {
                canvas.flipSprite = dx < 0.0
            }
            updateWindowBounds()
            canvas.needsDisplay = true
            return
        }

        if dist > 0.0 {
            currentX = goalX
            currentY = goalY
        }

        canvas.isMoving = false
        if activeToy == nil, let flip = explicitFlip {
            canvas.flipSprite = flip
        }

        if canvas.currentAnim == .nyanSprint && tickCount % 2 == 0 {
            let dir: Double = canvas.flipSprite ? 1.0 : -1.0
            let t = (nowPhase * 2.0).truncatingRemainder(dividingBy: 1.0)
            trail.append(TrailPoint(x: currentX + dir * (10.0 + t * 18.0), y: currentY + sin(nowPhase * 10.0) * 3.0, bornAt: nowPhase - 0.12))
            if trail.count > maxTrailPoints {
                trail.removeFirst(trail.count - maxTrailPoints)
            }
        }

        updateWindowBounds()
        canvas.needsDisplay = true
    }

    private func updateWindowBounds() {
        let hasWhisper = !canvas.whisperText.isEmpty && canvas.phase < canvas.whisperUntil
        let hasWideAlert = canvas.mood == .alert && canvas.labelText.count > 10
        let padX = (hasWhisper || hasWideAlert) ? max(spritePadX, 144.0) : spritePadX
        let padTop = hasWhisper ? max(spritePadY, 96.0) : spritePadY
        var minX = currentX - padX
        var maxX = currentX + padX
        var minY = currentY - padTop
        var maxY = currentY + spritePadY

        for pt in trail {
            minX = min(minX, pt.x - 16.0)
            maxX = max(maxX, pt.x + 16.0)
            minY = min(minY, pt.y - 24.0)
            maxY = max(maxY, pt.y + 24.0)
        }
        for part in canvas.particles {
            minX = min(minX, part.x - 8.0)
            maxX = max(maxX, part.x + 8.0)
            minY = min(minY, part.y - 8.0)
            maxY = max(maxY, part.y + 8.0)
        }
        if let gFrom = canvas.grappleFromScreen, let gTo = canvas.grappleToScreen, travelStyle == .grapple {
            minX = min(minX, min(gFrom.0, gTo.0) - 24.0)
            maxX = max(maxX, max(gFrom.0, gTo.0) + 24.0)
            minY = min(minY, min(gFrom.1, gTo.1) - 24.0)
            maxY = max(maxY, max(gFrom.1, gTo.1) + 24.0)
        }
        if let pFrom = canvas.portalFromScreen, let pTo = canvas.portalToScreen, travelStyle == .portal {
            minX = min(minX, min(pFrom.0, pTo.0) - 32.0)
            maxX = max(maxX, max(pFrom.0, pTo.0) + 32.0)
            minY = min(minY, min(pFrom.1, pTo.1) - 32.0)
            maxY = max(maxY, max(pFrom.1, pTo.1) + 32.0)
        }

        let width = max(192.0, ceil(maxX - minX))
        let height = max(164.0, ceil(maxY - minY))
        let primaryHeight = Double(NSScreen.screens.first?.frame.height ?? NSScreen.main?.frame.height ?? 1080.0)
        let nsOriginY = primaryHeight - (minY + height)

        canvas.petScreenX = currentX
        canvas.petScreenY = currentY
        canvas.windowOriginTopLeftX = minX
        canvas.windowOriginTopLeftY = minY
        canvas.trail = trail
        window.setFrame(NSRect(x: minX, y: nsOriginY, width: width, height: height), display: false)
        canvas.frame = NSRect(x: 0.0, y: 0.0, width: width, height: height)
    }
}

private func startStdinReader(controller: PetOverlayController) {
    let queue = DispatchQueue(label: "panemog.pet.stdin", qos: .userInteractive)
    queue.async {
        var buffer = Data()
        var chunk = [UInt8](repeating: 0, count: 4096)
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase

        while true {
            let count = Darwin.read(STDIN_FILENO, &chunk, chunk.count)
            if count > 0 {
                buffer.append(chunk, count: count)
                while let newlineIndex = buffer.firstIndex(of: 0x0A) {
                    let lineData = buffer.subdata(in: buffer.startIndex..<newlineIndex)
                    buffer.removeSubrange(buffer.startIndex...newlineIndex)
                    if lineData.isEmpty { continue }
                    if let cmd = try? decoder.decode(PetCommand.self, from: lineData) {
                        DispatchQueue.main.async {
                            controller.apply(cmd)
                        }
                    }
                }
            } else if count == 0 {
                break
            } else if errno != EINTR {
                break
            }
        }

        DispatchQueue.main.async {
            NSApplication.shared.terminate(nil)
        }
    }
}

private func installSignalHandlers() -> [DispatchSourceSignal] {
    var sources: [DispatchSourceSignal] = []
    for sig in [SIGTERM, SIGINT] {
        signal(sig, SIG_IGN)
        let src = DispatchSource.makeSignalSource(signal: sig, queue: .main)
        src.setEventHandler {
            NSApplication.shared.terminate(nil)
        }
        src.resume()
        sources.append(src)
    }
    return sources
}

let app = NSApplication.shared
app.setActivationPolicy(.accessory)

let controller = PetOverlayController()
controller.start()
let signalSources = installSignalHandlers()
_ = signalSources
startStdinReader(controller: controller)

app.run()
