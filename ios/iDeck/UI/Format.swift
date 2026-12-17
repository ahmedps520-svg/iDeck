import Foundation
import SwiftUI
import UIKit

enum Format {
    static func bytes(_ n: Int64) -> String {
        ByteCountFormatter.string(fromByteCount: n, countStyle: .file)
    }

    static func bytes(_ n: UInt64) -> String { bytes(Int64(clamping: n)) }

    static func duration(_ seconds: Double) -> String {
        guard seconds.isFinite, seconds > 0 else { return "—" }
        let f = DateComponentsFormatter()
        f.allowedUnits = seconds >= 3600 ? [.hour, .minute] : [.minute, .second]
        f.unitsStyle = .abbreviated
        return f.string(from: seconds) ?? "—"
    }

    /// Guest RAM: "4 GB", "1.5 GB".
    static func guestMemory(_ mb: UInt64) -> String {
        mb % 1024 == 0 ? "\(mb / 1024) GB" : String(format: "%.1f GB", Double(mb) / 1024)
    }

    static func percent(_ v: Double) -> String { String(format: "%.0f%%", v) }
}

/// Steam CDN artwork (public URLs) with a small in-memory cache.
final class ArtworkCache {
    static let shared = ArtworkCache()
    private let cache = NSCache<NSString, UIImage>()

    /// A share of device RAM: 48 MiB on a 3 GB iPhone, 180 MiB on the M5 iPad.
    init() { cache.totalCostLimit = Int(IDPlatform.physicalMemory / 64) }

    static func url(appid: Int, kind: String) -> URL? {
        // kind: header (460x215), library_600x900, library_hero, capsule_616x353
        URL(string: "https://cdn.cloudflare.steamstatic.com/steam/apps/\(appid)/\(kind).jpg")
    }

    func image(appid: Int, kind: String) async -> UIImage? {
        let key = "\(appid)/\(kind)" as NSString
        if let img = cache.object(forKey: key) { return img }
        guard let url = ArtworkCache.url(appid: appid, kind: kind),
              let (data, resp) = try? await URLSession.shared.data(from: url),
              (resp as? HTTPURLResponse)?.statusCode == 200,
              let img = UIImage(data: data) else { return nil }
        // What it takes once drawn (4 bytes a pixel), not the size of the JPEG.
        let pixels = img.size.width * img.scale * img.size.height * img.scale
        cache.setObject(img, forKey: key, cost: Int(pixels) * 4)
        return img
    }

    func purge() { cache.removeAllObjects() }
}
