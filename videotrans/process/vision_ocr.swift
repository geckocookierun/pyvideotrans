// On-device OCR through Apple's Vision framework (macOS only).
//
// usage: vision_ocr <languages,comma separated or "-"> <image> [<image> ...]
// output, one line per image:  <image path>\t<lowest confidence 0..1>\t<recognised text, lines joined by a space>
//
// usage: vision_ocr <languages|-> --boxes <image> [<image> ...]
// output, one line per piece of text found:
//   <image path>\t<confidence 0..1>\t<text>\t<top>\t<bottom>\t<left>\t<right>   (fractions of the image, top-down)
import Foundation
import ImageIO
import Vision

let args = CommandLine.arguments
guard args.count >= 3 else {
    FileHandle.standardError.write("usage: vision_ocr <languages|-> [--boxes] <image>...\n".data(using: .utf8)!)
    exit(2)
}
let languages = args[1] == "-" ? [] : args[1].split(separator: ",").map(String.init)
let boxes = args[2] == "--boxes"

for path in args.dropFirst(boxes ? 3 : 2) {
    guard let src = CGImageSourceCreateWithURL(URL(fileURLWithPath: path) as CFURL, nil),
          let image = CGImageSourceCreateImageAtIndex(src, 0, nil) else {
        print("\(path)\t0\t")
        continue
    }
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.usesLanguageCorrection = true
    if !languages.isEmpty { request.recognitionLanguages = languages }
    try? VNImageRequestHandler(cgImage: image).perform([request])
    if boxes {
        for o in request.results ?? [] {
            guard let best = o.topCandidates(1).first else { continue }
            let b = o.boundingBox
            let text = best.string.replacingOccurrences(of: "\t", with: " ").replacingOccurrences(of: "\n", with: " ")
            print("\(path)\t\(best.confidence)\t\(text)\t\(1 - b.maxY)\t\(1 - b.minY)\t\(b.minX)\t\(b.maxX)")
        }
        continue
    }
    // top-to-bottom reading order
    let observations = (request.results ?? []).sorted { $0.boundingBox.minY > $1.boundingBox.minY }
    var confidence: Float = 1
    var parts: [String] = []
    for o in observations {
        guard let best = o.topCandidates(1).first else { continue }
        confidence = min(confidence, best.confidence)
        parts.append(best.string)
    }
    let text = parts.joined(separator: " ").replacingOccurrences(of: "\t", with: " ").replacingOccurrences(of: "\n", with: " ")
    print("\(path)\t\(parts.isEmpty ? 0 : confidence)\t\(text)")
}
