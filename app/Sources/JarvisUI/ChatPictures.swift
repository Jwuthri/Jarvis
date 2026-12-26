import AppKit
import ImageIO
import JarvisCore
import SwiftUI
import UniformTypeIdentifiers

/// Rasterize just the first frame, applying orientation and dropping file metadata.
enum ChatPictures {
    static func thumbnail(_ data: Data, side: Int) -> CGImage? {
        guard !data.isEmpty, data.count <= 32 * 1024 * 1024,
              let source = CGImageSourceCreateWithData(data as CFData, nil) else { return nil }
        let options: [CFString: Any] = [
            kCGImageSourceCreateThumbnailFromImageAlways: true,
            kCGImageSourceThumbnailMaxPixelSize: side,
            kCGImageSourceCreateThumbnailWithTransform: true,
            kCGImageSourceShouldCacheImmediately: true
        ]
        return CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary)
    }

    static func prepare(_ data: Data) -> Data? {
        for (side, quality) in [(1600, 0.82), (1280, 0.72), (960, 0.6), (720, 0.5)] {
            guard let cg = thumbnail(data, side: side) else { return nil }
            let output = NSMutableData()
            guard let destination = CGImageDestinationCreateWithData(output, UTType.jpeg.identifier as CFString, 1, nil) else { return nil }
            CGImageDestinationAddImage(destination, cg, [kCGImageDestinationLossyCompressionQuality: quality] as CFDictionary)
            if CGImageDestinationFinalize(destination), output.length <= SessionModel.chatImageLimit { return output as Data }
        }
        return nil
    }

    static func read(_ url: URL) -> Data? {
        guard url.isFileURL else { return nil }
        let scoped = url.startAccessingSecurityScopedResource()
        defer { if scoped { url.stopAccessingSecurityScopedResource() } }
        guard let info = try? url.resourceValues(forKeys: [.fileSizeKey, .isRegularFileKey]),
              info.isRegularFile == true, let size = info.fileSize, size <= 32 * 1024 * 1024 else { return nil }
        return try? Data(contentsOf: url, options: .mappedIfSafe)
    }
}

struct ChatPreview: Identifiable {
    let id = UUID()
    let data: Data
    let screenshot: String?

    /// The only disk action for a received photo is revealing a recognized basename under Pictures/Jarvis.
    var original: URL? {
        guard let screenshot, screenshot.range(
            of: #"^Screenshot [0-9]{4}-[0-9]{2}-[0-9]{2} at [0-9]{2}\.[0-9]{2}\.[0-9]{2}( \([0-9]+\))?\.png$"#,
            options: .regularExpression
        ) != nil else { return nil }
        return FileManager.default.homeDirectoryForCurrentUser.appending(path: "Pictures/Jarvis").appending(path: screenshot)
    }
}

struct ChatPictureSheet: View {
    let picture: ChatPreview
    @Environment(\.dismiss) private var dismiss
    @State private var copied = false
    @State private var failure: String?

    var body: some View {
        VStack(spacing: 16) {
            HStack {
                Text(picture.screenshot ?? "Attached image").font(Typeface.cardTitle).lineLimit(1)
                Spacer()
                Button("Done") { dismiss() }.keyboardShortcut(.cancelAction)
                    .buttonStyle(JarvisButtonStyle(.secondary, compact: true))
            }
            if let image = ChatPictures.thumbnail(picture.data, side: 1800) {
                Image(decorative: image, scale: 1).resizable().scaledToFit()
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .accessibilityLabel("Image preview")
                HStack {
                    if let original = picture.original {
                        Button("Show in Finder") {
                            if FileManager.default.fileExists(atPath: original.path) {
                                NSWorkspace.shared.activateFileViewerSelecting([original])
                            } else { failure = "The original screenshot is no longer in Pictures/Jarvis." }
                        }
                    }
                    Spacer()
                    Button(copied ? "Copied" : "Copy image") {
                        NSPasteboard.general.clearContents()
                        copied = NSPasteboard.general.writeObjects([NSImage(cgImage: image, size: .zero)])
                    }
                    Button("Save JPEG…") {
                        let panel = NSSavePanel()
                        panel.allowedContentTypes = [.jpeg]
                        panel.nameFieldStringValue = "Jarvis image.jpg"
                        if panel.runModal() == .OK, let url = panel.url {
                            do { try picture.data.write(to: url, options: .atomic) }
                            catch { failure = error.localizedDescription }
                        }
                    }
                }
                .buttonStyle(JarvisButtonStyle(.secondary, compact: true))
            } else { Text("This image could not be opened.") }
            if let failure { Text(failure).foregroundStyle(Palette.warning) }
        }
        .padding(22).frame(width: 795, height: 535).background(Palette.background).foregroundStyle(Palette.text)
    }
}

struct PictureDraft: View {
    let ui: UIState
    let data: Data

    var body: some View {
        HStack(spacing: 12) {
            Button { ui.preview = ChatPreview(data: data, screenshot: nil) } label: {
                if let image = ChatPictures.thumbnail(data, side: 168) {
                    Image(decorative: image, scale: 1).resizable().scaledToFill().frame(width: 68, height: 46)
                        .clipShape(RoundedRectangle(cornerRadius: 6))
                }
            }
            .buttonStyle(.plain).accessibilityLabel("Preview picture")
            VStack(alignment: .leading, spacing: 2) {
                Text("Image attached").font(Typeface.smallStrong)
                Text("Sent with your next message").foregroundStyle(Palette.secondary).font(Typeface.small)
            }
            Spacer()
            IconAction("Remove image", symbol: "xmark") { ui.picture = nil }
        }
        .padding(8).card(radius: Radius.button)
    }
}
