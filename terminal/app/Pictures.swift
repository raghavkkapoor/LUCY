// Pictures in the window. The program marks a place with characters that nothing else uses, 128 for each picture, and says
// which file goes there (terminal/window/pictures.py). View.swift draws the part of the picture that belongs to each one.
import Cocoa
import ImageIO
import QuickLookThumbnailing
import UniformTypeIdentifiers

final class Picture {
    static let first: UInt32 = 0xF4000, last: UInt32 = 0xFFFFD, places = 128

    let file: URL, columns: Int, rows: Int, round: Bool
    private var wanted = CGSize.zero, loading = false

    private static let images: NSCache<Picture, CGImage> = {
        let cache = NSCache<Picture, CGImage>()
        cache.totalCostLimit = 100_000_000  // bytes. What doesn't fit is read again when it is needed
        return cache
    }()
    private static let line: OperationQueue = {
        let queue = OperationQueue()
        queue.maxConcurrentOperationCount = 3
        queue.qualityOfService = .userInitiated
        return queue
    }()

    init(path: String, columns: Int, rows: Int, round: Bool) {
        (file, self.columns, self.rows, self.round) = (URL(fileURLWithPath: path), columns, rows, round)
    }

    /// The picture, read for a place of this many pixels. If it isn't there yet, ready is called when it is.
    func image(for pixels: CGSize, scale: CGFloat, ready: @escaping () -> Void) -> CGImage? {
        let known = Picture.images.object(forKey: self)
        if !loading, known == nil || wanted != pixels {
            (wanted, loading) = (pixels, true)
            Picture.line.addOperation { [self] in
                let image = Picture.read(file, pixels, scale, fill: round)
                DispatchQueue.main.async { [self] in
                    loading = false
                    if let image = image { Picture.images.setObject(image, forKey: self, cost: image.bytesPerRow * image.height) }
                    ready()
                }
            }
        }
        return known
    }

    /// A picture as it is, other files as Quick Look shows them, and the rest as their icon.
    private static func read(_ file: URL, _ pixels: CGSize, _ scale: CGFloat, fill: Bool) -> CGImage? {
        if let image = photo(file, pixels, fill: fill) { return image }
        let request = QLThumbnailGenerator.Request(fileAt: file, size: CGSize(width: pixels.width / scale, height: pixels.height / scale),
                                                   scale: scale, representationTypes: .thumbnail)
        let done = DispatchSemaphore(value: 0)
        var image: CGImage?
        QLThumbnailGenerator.shared.generateBestRepresentation(for: request) { found, _ in
            image = found?.cgImage
            done.signal()
        }
        if done.wait(timeout: .now() + 10) == .success, let image = image { return image }
        QLThumbnailGenerator.shared.cancel(request)
        let side = min(pixels.width, pixels.height) * 0.8
        var frame = CGRect(x: 0, y: 0, width: side, height: side)
        return NSWorkspace.shared.icon(forFile: file.path).cgImage(forProposedRect: &frame, context: nil, hints: nil)
    }

    private static func photo(_ file: URL, _ pixels: CGSize, fill: Bool) -> CGImage? {
        guard let source = CGImageSourceCreateWithURL(file as CFURL, [kCGImageSourceShouldCache: false] as CFDictionary),
              let kind = CGImageSourceGetType(source), let type = UTType(kind as String), type.conforms(to: .image), !type.conforms(to: .svg),
              let about = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any],
              var wide = about[kCGImagePropertyPixelWidth] as? CGFloat, var high = about[kCGImagePropertyPixelHeight] as? CGFloat,
              wide > 0, high > 0 else { return nil }
        if let turned = about[kCGImagePropertyOrientation] as? Int, turned > 4 { swap(&wide, &high) }
        let across = pixels.width / wide, down = pixels.height / high, part = min(1, fill ? max(across, down) : min(across, down))
        return CGImageSourceCreateThumbnailAtIndex(source, 0, [
            kCGImageSourceCreateThumbnailFromImageAlways: true, kCGImageSourceCreateThumbnailWithTransform: true,
            kCGImageSourceShouldCacheImmediately: true,
            kCGImageSourceThumbnailMaxPixelSize: max(1, Int((max(wide, high) * part).rounded())),
        ] as CFDictionary)
    }
}
