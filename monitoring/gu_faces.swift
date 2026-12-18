import Foundation
import Vision
// Only locate visible faces for manual hairstyle review. No identity or matching.
for path in CommandLine.arguments.dropFirst() {
    autoreleasepool {
        let request = VNDetectFaceRectanglesRequest()
        do {
            try VNImageRequestHandler(url: URL(fileURLWithPath:path), options:[:]).perform([request])
            print("\(path)\t\(request.results?.count ?? 0)")
        } catch {
            print("\(path)\t-1")
        }
    }
}
