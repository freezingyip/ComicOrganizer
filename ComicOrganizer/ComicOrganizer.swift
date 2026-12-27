import SwiftUI
#if COMIC_UPDATES
import Sparkle
#endif
import AppKit
import CryptoKit
import Darwin
import ImageIO
import UniformTypeIdentifiers

struct Source: Identifiable {
    let id = UUID()
    var path: String
    var name: String
    var kind: String
    var volume: String
    var count: Int?
    var error: String?
    var encrypted: Bool
    var chosen = false
    var password = ""
    var numberKind = "volume"
    var identifiedTitle = ""
    var identifiedAuthors = ""
    var identifiedCredits: [CreatorCredit] = []
    var uncertainCredits: [CreatorCredit] = []
    var identifiedPublisher = ""
    var publisherEvidence: String?
    var identificationWarnings: [String] = []
    var sourceWarnings: [String] = []
    var identifiedPreviewPaths: [String] = []
    var previewPageIDs: [String: String] = [:]
    var creditPages: [CreditPage] = []
    var textEvidencePages: [String: String] = [:]
    var cachedPreviewSignature: String?
    var colophonPreviewPath: String?
    var colophonText: String?
    var identificationAttempted = false
    var manuallyGrouped = false
    var fallbackAuthors = ""
    var fallbackPublisher = ""
    var suggestedSeries = ""
    var suggestedVolume = ""
    var suggestedAuthors = ""
    var suggestedPublisher = ""
}

// A scan can be stopped between sources without interrupting archive writes.
final class ScanControl: @unchecked Sendable {
    private let lock = NSLock()
    private var stopped = false
    func stop() { lock.lock(); stopped = true; lock.unlock() }
    var isStopped: Bool { lock.lock(); defer { lock.unlock() }; return stopped }
}

private func localDigest(_ data: Data) -> String {
    SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
}

private struct SourceStamp {
    let path: String
    let stat: stat

    init?(_ url: URL) {
        var details = Darwin.stat()
        let canonical = url.standardizedFileURL.resolvingSymlinksInPath().path
        guard Darwin.lstat(canonical, &details) == 0 else { return nil }
        path = canonical
        stat = details
    }

    var isDirectory: Bool { stat.st_mode & S_IFMT == S_IFDIR }
    var isFile: Bool { stat.st_mode & S_IFMT == S_IFREG }
    var identity: String { "\(stat.st_dev):\(stat.st_ino):\(stat.st_birthtimespec.tv_sec):\(stat.st_birthtimespec.tv_nsec)" }
    var signature: Data {
        let modified = stat.st_mtimespec
        let changed = stat.st_ctimespec
        return Data("\(path.utf8.count):\(path):\(identity):\(stat.st_size):\(modified.tv_sec):\(modified.tv_nsec):\(changed.tv_sec):\(changed.tv_nsec)\n".utf8)
    }

    static func overwriteStamp(_ path: String) -> String? {
        var entry = Darwin.stat()
        guard Darwin.lstat(path, &entry) == 0, entry.st_mode & S_IFMT == S_IFREG else { return nil }
        let modified = entry.st_mtimespec
        let changed = entry.st_ctimespec
        let modifiedNS = Int64(modified.tv_sec) * 1_000_000_000 + Int64(modified.tv_nsec)
        let changedNS = Int64(changed.tv_sec) * 1_000_000_000 + Int64(changed.tv_nsec)
        return "\(entry.st_dev):\(entry.st_ino):\(entry.st_size):\(modifiedNS):\(changedNS)"
    }
}

private final class RecognitionCache: @unchecked Sendable {
    private struct Preview: Codable {
        let label: String
        let image: Data
        let isEvidence: Bool
        let pageID: String?
    }

    private struct Record: Codable {
        let version: String
        let signature: String
        let result: Data
        let previews: [Preview]
    }

    private let root: URL
    private let version: String
    private let maxRecordSize = 2 * 1024 * 1024
    private static let maximumBytes = 120 * 1024 * 1024
    private static let maximumEntries = 600
    private static let lock = NSLock()
    private static var writesSincePrune = 0

    init(root: URL, resources: URL, applicationVersion: String) {
        self.root = root
        var inputs = Data("v1\n\(applicationVersion)\n\(ProcessInfo.processInfo.operatingSystemVersionString)\n".utf8)
        for name in ["comic_backend.py", "comic_identify.py", "comic_ocr.py", "vision_ocr", "vision_ocr.swift"] {
            inputs.append(Data(name.utf8))
            if let data = try? Data(contentsOf: resources.appendingPathComponent(name)) {
                inputs.append(Data(SHA256.hash(data: data)))
            }
        }
        version = localDigest(inputs)
    }

    func signature(for path: String) -> String? {
        guard let source = SourceStamp(URL(fileURLWithPath: path)) else { return nil }
        if source.isFile { return localDigest(source.signature) }
        guard source.isDirectory else { return nil }
        let root = URL(fileURLWithPath: source.path, isDirectory: true)
        let manager = FileManager.default
        var failed = false
        guard let entries = manager.enumerator(at: root, includingPropertiesForKeys: [.isSymbolicLinkKey],
                                                options: [.skipsHiddenFiles],
                                                errorHandler: { _, _ in failed = true; return false }) else { return nil }
        let imageExtensions: Set<String> = ["jpg", "jpeg", "png", "webp", "gif", "bmp", "avif"]
        var stamps: [SourceStamp] = []
        for case let entry as URL in entries {
            if failed || (try? entry.resourceValues(forKeys: [.isSymbolicLinkKey]).isSymbolicLink) == true { return nil }
            guard imageExtensions.contains(entry.pathExtension.lowercased()),
                  !entry.pathComponents.dropFirst(root.pathComponents.count).contains("__MACOSX") else { continue }
            guard let stamp = SourceStamp(entry) else { return nil }
            if stamp.isFile { stamps.append(stamp) }
            if stamps.count > 4000 { return nil }
        }
        guard !failed, !stamps.isEmpty else { return nil }
        var hash = SHA256()
        hash.update(data: source.signature)
        for stamp in stamps.sorted(by: { $0.path < $1.path }) { hash.update(data: stamp.signature) }
        return hash.finalize().map { String(format: "%02x", $0) }.joined()
    }

    private func recordURL(for path: String) -> URL {
        let canonical = URL(fileURLWithPath: path).standardizedFileURL.resolvingSymlinksInPath().path
        return root.appendingPathComponent(localDigest(Data(canonical.utf8)) + ".json")
    }

    func load(path: String, signature: String, previewsAt directory: URL) -> [String: Any]? {
        let file = recordURL(for: path)
        let manager = FileManager.default
        guard let size = try? file.resourceValues(forKeys: [.fileSizeKey]).fileSize, size <= maxRecordSize,
              let data = try? Data(contentsOf: file), let record = try? JSONDecoder().decode(Record.self, from: data),
              record.version == version, record.signature == signature, record.previews.count <= 4,
              var result = (try? JSONSerialization.jsonObject(with: record.result)) as? [String: Any] else { return nil }
        do {
            var previews: [[String: String]] = []
            if !record.previews.isEmpty {
                try manager.createDirectory(at: directory, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
            }
            for (index, preview) in record.previews.enumerated() {
                let image = directory.appendingPathComponent("cached-\(index).jpg")
                try preview.image.write(to: image, options: .atomic)
                var entry = ["path": image.path, "label": preview.label]
                if let pageID = preview.pageID { entry["page_id"] = pageID }
                previews.append(entry)
                if preview.isEvidence { result["evidence_path"] = image.path }
            }
            result["preview_pages"] = previews
            try? manager.setAttributes([.modificationDate: Date()], ofItemAtPath: file.path)
            return result
        } catch {
            try? manager.removeItem(at: directory)
            return nil
        }
    }

    private func thumbnail(at path: String) -> Data? {
        guard let source = CGImageSourceCreateWithURL(URL(fileURLWithPath: path) as CFURL, nil),
              let image = CGImageSourceCreateThumbnailAtIndex(source, 0, [
                kCGImageSourceCreateThumbnailFromImageAlways: true,
                kCGImageSourceCreateThumbnailWithTransform: true,
                kCGImageSourceThumbnailMaxPixelSize: 1200,
              ] as CFDictionary) else { return nil }
        let data = NSMutableData()
        guard let output = CGImageDestinationCreateWithData(data, UTType.jpeg.identifier as CFString, 1, nil) else { return nil }
        CGImageDestinationAddImage(output, image, [kCGImageDestinationLossyCompressionQuality: 0.84] as CFDictionary)
        return CGImageDestinationFinalize(output) ? data as Data : nil
    }

    func save(_ result: [String: Any], path: String, signature: String, control: ScanControl) {
        let warnings = result["warnings"] as? [String] ?? []
        guard !control.isStopped, result["ok"] as? Bool == true,
              let checked = result["pages_checked"] as? Int, checked > 0,
              !warnings.contains(where: { $0.hasPrefix("本機文字辨識錯誤") || $0.hasPrefix("部分版權候選頁無法讀取") }),
              result["identified"] as? Bool == true || result["credits_verified"] as? Bool == true
                || result["fallback_eligible"] as? Bool == true else { return }
        let allowedFields: Set<String> = [
            "ok", "identified", "confidence", "title", "volume", "authors", "author_candidates",
            "publisher", "publisher_evidence", "warnings", "evidence_page", "evidence_text", "credits_verified",
            "pages_checked", "pages_available", "page_count", "fallback_eligible", "credit_pages", "text_evidence_pages",
        ]
        let payload = result.filter { allowedFields.contains($0.key) }
        guard let data = try? JSONSerialization.data(withJSONObject: payload) else { return }
        let evidence = result["evidence_path"] as? String
        let pages = result["preview_pages"] as? [[String: Any]] ?? []
        guard pages.count <= 4 else { return }
        var previews: [Preview] = []
        for page in pages {
            guard let path = page["path"] as? String, let label = page["label"] as? String,
                  let image = thumbnail(at: path) else { return }
            previews.append(Preview(label: label, image: image, isEvidence: path == evidence, pageID: page["page_id"] as? String))
        }
        guard !previews.isEmpty || result["evidence_text"] as? String != nil || result["fallback_eligible"] as? Bool == true,
              let encoded = try? JSONEncoder().encode(Record(version: version, signature: signature, result: data, previews: previews)),
              encoded.count <= maxRecordSize, !control.isStopped else { return }
        let manager = FileManager.default
        do {
            try manager.createDirectory(at: root, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
            try encoded.write(to: recordURL(for: path), options: .atomic)
        } catch { return }
        Self.lock.lock()
        Self.writesSincePrune += 1
        let shouldPrune = Self.writesSincePrune >= 16
        if shouldPrune { Self.writesSincePrune = 0 }
        Self.lock.unlock()
        if shouldPrune { prune() }
    }

    func prune() {
        let manager = FileManager.default
        let keys: Set<URLResourceKey> = [.fileSizeKey, .contentModificationDateKey, .isRegularFileKey]
        guard let urls = try? manager.contentsOfDirectory(at: root, includingPropertiesForKeys: Array(keys), options: [.skipsHiddenFiles]) else { return }
        let files = urls.compactMap { url -> (url: URL, size: Int, modified: Date)? in
            guard url.pathExtension == "json", let values = try? url.resourceValues(forKeys: keys),
                  values.isRegularFile == true, let size = values.fileSize else { return nil }
            return (url, size, values.contentModificationDate ?? .distantPast)
        }.sorted { $0.modified > $1.modified }
        var size = 0
        for (index, file) in files.enumerated() {
            size += file.size
            if index >= Self.maximumEntries || size > Self.maximumBytes { try? manager.removeItem(at: file.url) }
        }
    }
}

private struct SavedAuthorChoice: Codable, Equatable {
    let series: String
    let anchors: Set<String>
    let editedAuthors: String?
    let roles: [String: String]
}

private struct AuthorChoiceStore {
    let url: URL
    private static let lock = NSLock()

    func load() -> [SavedAuthorChoice] {
        guard let size = try? url.resourceValues(forKeys: [.fileSizeKey]).fileSize, size < 2 * 1024 * 1024,
              let data = try? Data(contentsOf: url) else { return [] }
        return (try? JSONDecoder().decode([SavedAuthorChoice].self, from: data)) ?? []
    }

    static func anchors(_ sources: [Source], seriesKey: String) -> Set<String> {
        Set(sources.compactMap { source in
            guard !source.identifiedTitle.isEmpty,
                  "series:\(copyrightSeriesKey(source.identifiedTitle)):\(source.numberKind)" == seriesKey,
                  let stamp = SourceStamp(URL(fileURLWithPath: source.path)) else { return nil }
            return localDigest(Data("\(stamp.path)\n\(stamp.identity)".utf8))
        })
    }

    static func matching(_ preferences: [SavedAuthorChoice], series: String, sources: [Source]) -> SavedAuthorChoice? {
        let matchingTitle = preferences.filter { $0.series == series }
        guard !matchingTitle.isEmpty else { return nil }
        let anchors = anchors(sources, seriesKey: series)
        let matches = matchingTitle.filter { !$0.anchors.isDisjoint(with: anchors) }
        guard let first = matches.first, matches.allSatisfy({
            $0.editedAuthors == first.editedAuthors && $0.roles == first.roles
        }) else { return nil }
        return first
    }

    func save(series: String, anchors: Set<String>, editedAuthors: String?, roles: [String: String]) {
        guard !anchors.isEmpty, (editedAuthors?.utf8.count ?? 0) <= 4096 else { return }
        Self.lock.lock()
        defer { Self.lock.unlock() }
        var preferences = load()
        var retainedAnchors = anchors
        for previous in preferences where previous.series == series && !previous.anchors.isDisjoint(with: anchors) {
            retainedAnchors.formUnion(previous.anchors)
        }
        preferences.removeAll { $0.series == series && !$0.anchors.isDisjoint(with: anchors) }
        if editedAuthors != nil || !roles.isEmpty {
            // Keep current anchors ahead of earlier imports when limiting storage.
            let recent = anchors.sorted() + retainedAnchors.subtracting(anchors).sorted()
            preferences.insert(SavedAuthorChoice(series: series, anchors: Set(recent.prefix(64)), editedAuthors: editedAuthors, roles: roles), at: 0)
        }
        let limited = Array(preferences.prefix(256))
        guard let data = try? JSONEncoder().encode(limited), data.count < 2 * 1024 * 1024 else { return }
        try? FileManager.default.createDirectory(at: url.deletingLastPathComponent(),
                                                 withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        try? data.write(to: url, options: .atomic)
    }
}

// Normalize only harmless typography; subtitles and other title differences
// remain significant so related but distinct works do not get combined.
func copyrightSeriesKey(_ title: String) -> String {
    let folded = title.folding(options: [.widthInsensitive, .caseInsensitive], locale: nil)
        .precomposedStringWithCanonicalMapping
    return String(folded.unicodeScalars.filter { !CharacterSet.whitespacesAndNewlines.contains($0) })
}

// Surface a likely OCR typo without ever merging similar titles automatically.
func copyrightTitlesMayMatch(_ a: String, _ b: String) -> Bool {
    let x = Array(copyrightSeriesKey(a)), y = Array(copyrightSeriesKey(b))
    guard min(x.count, y.count) >= 8, abs(x.count - y.count) <= 1, x != y else { return false }
    var i = 0, j = 0, edits = 0
    while i < x.count && j < y.count {
        if x[i] == y[j] { i += 1; j += 1; continue }
        edits += 1
        if edits > 1 { return false }
        if x.count > y.count { i += 1 } else if y.count > x.count { j += 1 } else { i += 1; j += 1 }
    }
    return edits + (x.count - i) + (y.count - j) == 1
}

// Each series owns its metadata and source choices, so two series can both
// contain Vol.01 without being mistaken for duplicate sources.
struct SeriesOption: Identifiable {
    let id: String
    let label: String
    let confident: Bool
    var inferred = false
    var title: String? = nil
}
struct SeriesState {
    var sources: [Source] = []
    var title = ""
    var authors = ""
    var authorRoleChoices: [String: String] = [:]
    var publisher = ""
    var edition = "電子版"
    var numberKind = "volume"
    var missing = ""
    var metadataWarnings: [String] = []
    var filenameWarnings: [String] = []
    var previewPaths: [String] = []
    var previewIndex = 0
    var previewText: String?
    var selectedSource: UUID?
    var titleEdited = false
    var authorsEdited = false
    var publisherEdited = false
    var editionEdited = false
    var recognitionAttempted = false
}

// Treat bracket contents by meaning, not merely position. Source files in the
// wild may place the volume number before the publisher or omit the edition.
struct FilenameMetadata {
    var title: String?
    var authors: String?
    var publisher: String?
    var edition: String?
}

// A copyright-page title may wrap over several lines. OCR sometimes returns
// only the final line; don't discard a longer matching title from the folder
// or source filename in that case. Ignore punctuation and tolerate an OCR
// character omission when comparing, but require a substantial match.
func ocrTitleIsFragment(_ recognized: String, of existing: String) -> Bool {
    func normalized(_ value: String) -> [Unicode.Scalar] {
        Array(value.folding(options: [.caseInsensitive, .widthInsensitive], locale: nil)
            .precomposedStringWithCanonicalMapping.unicodeScalars
            .filter { CharacterSet.alphanumerics.contains($0) })
    }
    let long = normalized(existing), short = normalized(recognized)
    guard short.count >= 4, long.count <= 300, long.count >= short.count + 4,
          long.count * 4 >= short.count * 5 else { return false }
    var row = Array(repeating: 0, count: short.count + 1)
    for c in long {
        var prev = 0
        for j in 1...short.count {
            let old = row[j]
            row[j] = c == short[j - 1] ? prev + 1 : max(row[j], row[j - 1])
            prev = old
        }
    }
    return Double(row[short.count]) / Double(short.count) >= 0.85
}

func metadataFromFilename(_ name: String) -> FilenameMetadata? {
    let regex = try! NSRegularExpression(pattern: #"\[([^\]]+)\]"#)
    let ns = name as NSString
    let matches = regex.matches(in: name, range: NSRange(location: 0, length: ns.length))
    guard matches.count >= 2, matches[0].range.location == 0 else { return nil }
    // Only contiguous bracketed fields form the metadata prefix.
    var fields: [String] = []
    var nextLocation = 0
    for match in matches {
        guard match.range.location == nextLocation else { break }
        fields.append(ns.substring(with: match.range(at: 1)).trimmingCharacters(in: .whitespacesAndNewlines))
        nextLocation = NSMaxRange(match.range)
    }
    if fields.count >= 4 && fields[0].lowercased() == "comic" { fields.removeFirst() }
    guard fields.count >= 2 else { return nil }
    let volumePattern = try! NSRegularExpression(pattern: #"(?i)^(?:vol(?:ume)?\.?\s*|v\s*)\d+[a-z]?$|^第\s*\d+\s*[卷集冊]$|^\d+$"#)
    func isVolume(_ value: String) -> Bool {
        volumePattern.firstMatch(in: value, range: NSRange(location: 0, length: (value as NSString).length)) != nil
    }
    guard !fields[0].isEmpty, !fields[1].isEmpty, !isVolume(fields[0]), !isVolume(fields[1]) else { return nil }
    let knownPublishers: Set<String> = ["東立", "东立", "長鴻", "长鸿", "青文", "尖端", "台灣角川", "台湾角川", "角川", "知翎文化", "未來數位", "未来数位", "大然", "東販", "台灣東販", "台湾东贩"]
    func isPublisher(_ value: String) -> Bool {
        knownPublishers.contains(value) || value.contains("出版社") || value.contains("出版公司") || value.contains("出版股份有限公司")
    }
    func isEdition(_ value: String) -> Bool {
        // Recognize labels that explicitly describe a version, not publisher names.
        value.hasSuffix("版") || ["電子書", "电子书", "數位", "数位"].contains(value)
    }
    var extra = Array(fields.dropFirst(2)).filter { !$0.isEmpty && !isVolume($0) }
    for field in extra where field.hasSuffix("電子版") {
        let company = String(field.dropLast(3))
        if isPublisher(company) {
            extra.removeAll { $0 == field }
            extra += [company, "電子版"]
        }
    }
    let publishers = Set(extra.filter(isPublisher))
    let editions = Set(extra.filter { !isPublisher($0) && isEdition($0) })
    return FilenameMetadata(title: fields[0], authors: fields[1], publisher: publishers.count == 1 ? publishers.first : nil, edition: editions.count == 1 ? editions.first : nil)
}

// Missing edition labels are normal. Warn only when explicit labels conflict.
func hasConflictingEditionLabels(_ names: [String]) -> Bool {
    Set(names.compactMap { metadataFromFilename($0)?.edition }).count > 1
}

// A series may already have a consistent naming convention. Avoid replacing
// it silently with a different OCR candidate from a cover or advertisement.
// A single existing filename alone is not enough to establish a convention.
func authorKey(_ text: String) -> String {
    let normalized = text.folding(options: [.widthInsensitive, .caseInsensitive], locale: nil)
        .precomposedStringWithCanonicalMapping
    return String(normalized.unicodeScalars.filter { !CharacterSet.whitespacesAndNewlines.contains($0) })
}

func filenameAuthorsAreConsistent(_ names: [String], with existing: String) -> Bool {
    let authors = names.compactMap { metadataFromFilename($0)?.authors }
        .filter { !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
    guard authors.count >= 2, !existing.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return false }
    let keys = Set(authors.map(authorKey))
    return keys.count == 1 && keys.contains(authorKey(existing))
}

func authorResolution(existing: String, recognized: String, manuallyEdited: Bool, filenameConsensus: Bool) -> (value: String, warning: String?) {
    guard !recognized.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return (existing, nil) }
    guard !manuallyEdited else { return (existing, "作者已手動修改，保留輸入內容；OCR 辨識為「\(recognized)」") }
    if filenameConsensus && authorKey(existing) != authorKey(recognized) {
        return (existing, "系列檔名作者為「\(existing)」，OCR 辨識為「\(recognized)」；已保留檔名作者，請核對。")
    }
    return (recognized, nil)
}

struct CreatorCredit {
    let role: String
    let name: String
}

struct CreditPage {
    let role: String
    let name: String
    let page: String
}

struct AuthorEvidence {
    let names: String
    let confirmed: [CreatorCredit]
    let uncertain: [CreatorCredit]

    init(_ result: [String: Any]) {
        let authors = result["authors"] as? [[String: Any]] ?? []
        names = authors.compactMap { $0["name"] as? String }.joined(separator: "×")
        confirmed = Self.credits(authors)
        uncertain = Self.credits(result["author_candidates"] as? [[String: Any]] ?? [])
    }

    private static func credits(_ records: [[String: Any]]) -> [CreatorCredit] {
        records.compactMap { record in
            guard let role = record["role"] as? String, !role.isEmpty,
                  let name = record["name"] as? String, !authorKey(name).isEmpty else { return nil }
            return CreatorCredit(role: role, name: name)
        }
    }

    var isEmpty: Bool { names.isEmpty && uncertain.isEmpty }

    func containsAlternative(for warning: String) -> Bool {
        uncertain.contains { warning.hasPrefix($0.role + "辨識結果不一致") }
    }
}

extension Source {
    var hasAuthorEvidence: Bool { !authorKey(identifiedAuthors).isEmpty || !uncertainCredits.isEmpty }

    var publisherStrength: Int {
        Self.publisherStrength(identifiedPublisher, publisherEvidence)
    }

    static func publisherStrength(_ name: String, _ evidence: String?) -> Int {
        if name.isEmpty { return 0 }
        if evidence == "brand" { return 1 }
        if evidence == "distribution" { return 2 }
        return 3
    }

    mutating func setAuthorEvidence(_ evidence: AuthorEvidence) {
        identifiedAuthors = evidence.names
        identifiedCredits = evidence.confirmed
        uncertainCredits = evidence.uncertain
    }

    mutating func setEvidencePages(_ result: [String: Any], signature: String? = nil) {
        previewPageIDs = [:]
        for item in result["preview_pages"] as? [[String: Any]] ?? [] {
            if let path = item["path"] as? String, let page = item["page_id"] as? String {
                previewPageIDs[path] = page
            }
        }
        creditPages = (result["credit_pages"] as? [[String: String]] ?? []).compactMap {
            guard let role = $0["role"], let name = $0["name"], let page = $0["page"] else { return nil }
            return CreditPage(role: role, name: name, page: page)
        }
        textEvidencePages = result["text_evidence_pages"] as? [String: String] ?? [:]
        cachedPreviewSignature = signature
    }

    var authorSourceLabel: String {
        let unit = numberKind == "chapter" ? "話" : "卷"
        return volume.isEmpty ? name : "第 \(volume) \(unit)"
    }
}

struct AuthorCandidate: Identifiable {
    let name: String
    let sources: [String]
    var role: String? = nil
    var sourceIDs: [UUID] = []
    var id: String { (role ?? "") + ":" + authorKey(name) }
    var label: String { "\(name)（\(sources.joined(separator: "、"))）" }
}

private func authorReadings(_ readings: [(name: String, source: Source)], role: String? = nil) -> [AuthorCandidate] {
    let groups = Dictionary(grouping: readings, by: { authorKey($0.name) })
    return groups.values.compactMap { readings in
        guard let name = readings.first?.name else { return nil }
        let labels = Set(readings.map { $0.source.authorSourceLabel })
            .sorted { $0.localizedStandardCompare($1) == .orderedAscending }
        return AuthorCandidate(name: name, sources: labels, role: role, sourceIDs: readings.map { $0.source.id })
    }.sorted { $0.name < $1.name }
}

struct SeriesAuthorReview {
    var value = ""
    var warning: String?
    var candidates: [AuthorCandidate] = []
}

func seriesAuthors(_ group: [Source], roleChoices: [String: String] = [:]) -> SeriesAuthorReview {
    let titled = group.filter { !$0.identifiedTitle.isEmpty && $0.hasAuthorEvidence }
    let credited = group.filter(\.hasAuthorEvidence)
    let trusted = titled.isEmpty ? credited : titled
    if credited.contains(where: { !$0.identifiedCredits.isEmpty || !$0.uncertainCredits.isEmpty }) || !roleChoices.isEmpty {
        return roleAuthorReview(credited, group: group, roleChoices: roleChoices)
    }

    let candidates = authorReadings((trusted.isEmpty ? group : trusted).compactMap { source in
        let name = trusted.isEmpty ? source.fallbackAuthors : source.identifiedAuthors
        return authorKey(name).isEmpty ? nil : (name, source)
    })
    guard candidates.count > 1 else { return SeriesAuthorReview(value: candidates.first?.name ?? "") }
    if let match = candidates.first(where: { filenameAuthorsAreConsistent(group.map(\.name), with: $0.name) }) {
        return SeriesAuthorReview(value: match.name, warning: "已採用與系列檔名一致的作者，請核對。", candidates: candidates)
    }
    return SeriesAuthorReview(warning: "各卷作者辨識結果不一致。請核對版權頁後選擇候選作者或自行輸入。", candidates: candidates)
}

private func roleAuthorReview(_ credited: [Source], group: [Source], roleChoices: [String: String]) -> SeriesAuthorReview {
    let readings = credited.flatMap { source in
        source.identifiedCredits.map { (credit: $0, source: source, uncertain: false) }
            + source.uncertainCredits.map { (credit: $0, source: source, uncertain: true) }
    }
    let observedRoles = Set(readings.map { $0.credit.role }).union(roleChoices.keys)
    let preferredRoles = observedRoles.contains("原作") ? ["原作", "漫畫", "角色原案", "作者"] : ["作者", "漫畫", "角色原案"]
    let roles = preferredRoles.filter(observedRoles.contains) + observedRoles.subtracting(preferredRoles).sorted()
    let byRole = Dictionary(grouping: readings, by: { $0.credit.role }).mapValues { observations in
        let titled = observations.filter { !$0.source.identifiedTitle.isEmpty }
        return titled.isEmpty ? observations : titled
    }
    let candidates = roles.map { role in
        authorReadings((byRole[role] ?? []).map { ($0.credit.name, $0.source) }, role: role)
    }
    let uncertainRoles = Set(byRole.values.flatMap { $0 }.filter(\.uncertain).map { $0.credit.role })
    let taggedAuthors = group.compactMap { metadataFromFilename($0.name)?.authors }.first ?? ""
    let taggedNames = taggedAuthors.split(separator: "×").map(String.init)
    // Use filenames only if their complete ordered list agrees with the evidence.
    let filenameMatch = taggedNames.count == roles.count
        && filenameAuthorsAreConsistent(group.map(\.name), with: taggedAuthors)
        && zip(candidates, taggedNames).allSatisfy { values, name in
            values.contains { authorKey($0.name) == authorKey(name) }
        }
    var review = SeriesAuthorReview()
    var names: [String] = []
    var pendingRoles: [String] = []
    var usedFilename = false
    for (index, role) in roles.enumerated() {
        let values = candidates[index]
        let needsReview = values.count > 1 || uncertainRoles.contains(role)
        if needsReview { review.candidates += values }
        if let chosen = roleChoices[role] {
            names.append(chosen)
        } else if !needsReview, let accepted = values.first {
            names.append(accepted.name)
        } else if filenameMatch {
            names.append(taggedNames[index].trimmingCharacters(in: .whitespacesAndNewlines))
            usedFilename = true
        } else {
            pendingRoles.append(role)
        }
    }
    var usedNames = Set<String>()
    review.value = names.filter { usedNames.insert(authorKey($0)).inserted }.joined(separator: "×")
    if !pendingRoles.isEmpty {
        review.warning = pendingRoles.joined(separator: "、") + "署名待核對。可選候選或直接修改作者欄。"
    } else if usedFilename {
        review.warning = "已採用與系列檔名一致的署名，請核對。"
    }
    return review
}

func authorCandidates(_ group: [Source]) -> [AuthorCandidate] {
    seriesAuthors(group).candidates
}

// Keep the same evidence priority used during the initial scan: confirmed
// titles first, then other verified credits, and finally filename fallback.
private func isPublisherConflictWarning(_ message: String) -> Bool {
    message.hasPrefix("此系列") && message.contains("出版社辨識結果不一致")
}
private func publisherReview(_ group: [Source]) -> (value: String, warning: String?) {
    let credited = group.filter { !$0.identifiedPublisher.isEmpty }
    let strongest = credited.map(\.publisherStrength).max() ?? 0
    let primary = credited.filter { $0.publisherStrength == strongest }
    let titled = primary.filter { !$0.identifiedTitle.isEmpty }
    let candidates = !titled.isEmpty ? titled : (!primary.isEmpty ? primary : group.filter { !$0.fallbackPublisher.isEmpty })
    let values = Set(candidates.map { !$0.identifiedPublisher.isEmpty ? $0.identifiedPublisher : $0.fallbackPublisher })
    guard values.count > 1 else { return (values.first ?? "", nil) }
    let details = candidates.sorted { $0.name.localizedStandardCompare($1.name) == .orderedAscending }.map { item in
        let number = item.volume.isEmpty ? item.name : "\(item.numberKind == "chapter" ? "第" : "Vol.")\(item.volume)（\(item.name)）"
        let value = item.identifiedPublisher.isEmpty ? item.fallbackPublisher : item.identifiedPublisher
        return "\(number)：\(value)"
    }.joined(separator: "；")
    let evidence = !credited.isEmpty ? "版權頁" : "檔名"
    return ("", "此系列\(evidence)的出版社辨識結果不一致：\(details)。請核對。")
}
private func applyingPublisherReview(_ group: [Source], publisher: inout String, edited: Bool, filenameWarnings: inout [String], metadataWarnings: inout [String]) {
    let review = publisherReview(group)
    if !edited { publisher = review.value }
    filenameWarnings.removeAll(where: isPublisherConflictWarning)
    metadataWarnings.removeAll(where: isPublisherConflictWarning)
    if let warning = review.warning {
        filenameWarnings.append(warning)
        metadataWarnings.append(warning)
    }
}
private func refreshPublisher(_ state: inout SeriesState) {
    applyingPublisherReview(state.sources, publisher: &state.publisher, edited: state.publisherEdited, filenameWarnings: &state.filenameWarnings, metadataWarnings: &state.metadataWarnings)
}

@MainActor final class Model: ObservableObject {
    @Published var folder = ""
    @Published var sources: [Source] = []
    @Published var title = ""
    @Published var authors = ""
    @Published var publisher = ""
    @Published var edition = "電子版"
    @Published var numberKind = "volume"
    @Published var status = "拖入漫畫檔案或資料夾，或按「選擇檔案或資料夾」開始。"
    @Published var busy = false
    @Published private(set) var packState = ""
    private var packControl: URL?
    func changePackState(_ next: String) {
        guard let file = packControl, packState != "cancel" else { return }
        do {
            try Data(next.utf8).write(to: file, options: .atomic)
            packState = next
        } catch { status = "無法變更處理狀態：\(error.localizedDescription)" }
    }
    @Published var identifying = false
    private var scanControl: ScanControl?
    private var previewDirectory: URL?
    @Published var preview: NSImage?
    @Published var enlargedCopyrightImage: NSImage?
    @Published private(set) var originalPreviewStatus: String?
    private var zoomRequest: UUID?
    @Published var previewPaths: [String] = []
    @Published var previewIndex = 0
    @Published var previewText: String?
    @Published private var packResults: [(sourceID: UUID, message: String)] = []
    var results: [String] {
        let currentIDs = Set(sources.map(\.id))
        return packResults.compactMap { currentIDs.contains($0.sourceID) ? $0.message : nil }
    }
    @Published var missing = ""
    @Published var metadataWarnings: [String] = []
    var filenameWarnings: [String] = []
    @Published var titleEdited = false
    @Published var authorsEdited = false
    @Published private var authorRoleChoices: [String: String] = [:]
    @Published var publisherEdited = false
    @Published var editionEdited = false
    @Published var selectedSource: UUID?
    @Published var seriesOptions: [SeriesOption] = []
    @Published var selectedSeries = ""
    private var seriesStates: [String: SeriesState] = [:]
    private var recognitionAttempted = false
    private let recognitionCache: RecognitionCache?
    private let authorChoiceStore: AuthorChoiceStore?

    init(cacheURL: URL? = nil, authorChoicesURL: URL? = nil) {
        let manager = FileManager.default
        let installed = Bundle.main.bundleIdentifier == "local.comic.organizer"
        let cacheRoot = cacheURL ?? (installed ? manager.urls(for: .cachesDirectory, in: .userDomainMask).first?
            .appendingPathComponent("local.comic.organizer/Recognition") : nil)
        let choices = authorChoicesURL ?? (installed ? manager.urls(for: .applicationSupportDirectory, in: .userDomainMask).first?
            .appendingPathComponent("local.comic.organizer/AuthorChoices.json") : nil)
        authorChoiceStore = choices.map { AuthorChoiceStore(url: $0) }
        recognitionCache = cacheRoot.map {
            RecognitionCache(root: $0, resources: Bundle.main.resourceURL ?? URL(fileURLWithPath: manager.currentDirectoryPath),
                             applicationVersion: Bundle.main.object(forInfoDictionaryKey: "CFBundleVersion") as? String ?? "")
        }
    }

    private func persistAuthorChoice() {
        guard let store = authorChoiceStore,
              seriesOptions.first(where: { $0.id == selectedSeries })?.confident == true else { return }
        let anchors = AuthorChoiceStore.anchors(sources, seriesKey: selectedSeries)
        store.save(series: selectedSeries, anchors: anchors, editedAuthors: authorsEdited ? authors : nil,
                   roles: authorRoleChoices)
    }

    var mergeableSeriesOptions: [SeriesOption] {
        seriesOptions.filter { $0.id != selectedSeries && seriesStates[$0.id]?.numberKind == numberKind }
    }
    var mergeableUnknownSeriesOptions: [SeriesOption] {
        mergeableSeriesOptions.filter { !$0.confident && !$0.inferred }
    }
    var authorReview: SeriesAuthorReview { seriesAuthors(sources, roleChoices: authorRoleChoices) }
    var authorReviewWarning: String? { authorsEdited ? nil : authorReview.warning }

    func chooseAuthor(_ candidate: AuthorCandidate) {
        guard !busy else { return }
        if let role = candidate.role {
            guard !authorsEdited else { return }
            authorRoleChoices[role] = candidate.name
            authors = authorReview.value
            persistAuthorChoice()
        } else {
            editAuthors(candidate.name)
        }
    }

    func editAuthors(_ value: String) {
        authors = value
        authorsEdited = true
        authorRoleChoices = [:]
        persistAuthorChoice()
    }

    func useRecognizedAuthors() {
        guard !busy else { return }
        authorRoleChoices = [:]
        authorsEdited = false
        authors = authorReview.value
        persistAuthorChoice()
    }

    func showAuthorEvidence(_ source: Source, candidate: AuthorCandidate? = nil) {
        guard !busy else { return }
        let reading = candidate.flatMap { choice in
            source.creditPages.first { $0.role == choice.role && authorKey($0.name) == authorKey(choice.name) }
        }
        let directPath = reading.flatMap { match in
            source.identifiedPreviewPaths.first { source.previewPageIDs[$0] == match.page }
        }
        let directText = reading.flatMap { source.textEvidencePages[$0.page] }
        let index = (directPath ?? source.colophonPreviewPath).flatMap { source.identifiedPreviewPaths.firstIndex(of: $0) }
        let text = directText ?? (directPath == nil ? source.colophonText : nil)
        guard text != nil || index != nil else { return }
        selectedSource = source.id
        previewPaths = source.identifiedPreviewPaths
        previewText = text
        previewIndex = text == nil ? (index ?? 0) : -1
        preview = previewPaths.indices.contains(previewIndex) ? NSImage(contentsOfFile: previewPaths[previewIndex]) : nil
    }

    func openCopyrightImage(_ image: NSImage) {
        enlargedCopyrightImage = image
        originalPreviewStatus = nil
        guard previewPaths.indices.contains(previewIndex),
              let source = sources.first(where: { $0.id == selectedSource }),
              let page = source.previewPageIDs[previewPaths[previewIndex]],
              let expected = source.cachedPreviewSignature, let cache = recognitionCache else { return }
        let token = UUID()
        zoomRequest = token
        originalPreviewStatus = "正在載入原圖…"
        let py = python
        let script = resources.appendingPathComponent("comic_backend.py").path
        DispatchQueue.global(qos: .userInitiated).async {
            let folder = FileManager.default.temporaryDirectory.appendingPathComponent("comic-zoom-\(token)")
            defer { try? FileManager.default.removeItem(at: folder) }
            var data: Data?
            if cache.signature(for: source.path) == expected,
               (try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: false,
                                                        attributes: [.posixPermissions: 0o700])) != nil {
                let args = [script, "preview", source.path, "--page-id", page, "--output", folder.path]
                if let result = try? Self.run(py, args),
                   cache.signature(for: source.path) == expected,
                   let entry = (result["pages"] as? [[String: Any]])?.first,
                   let path = entry["path"] as? String {
                    data = try? Data(contentsOf: URL(fileURLWithPath: path))
                }
            }
            let original = data
            DispatchQueue.main.async {
                guard self.zoomRequest == token else { return }
                if let original, let image = NSImage(data: original) {
                    self.enlargedCopyrightImage = image
                    self.originalPreviewStatus = nil
                } else {
                    self.originalPreviewStatus = "原圖無法載入，正在顯示縮圖。"
                }
            }
        }
    }

    func closeCopyrightImage() {
        zoomRequest = nil
        enlargedCopyrightImage = nil
        originalPreviewStatus = nil
    }

    let python = ["/Library/Frameworks/Python.framework/Versions/3.13/bin/python3", "/opt/homebrew/bin/python3", "/usr/local/bin/python3", "/usr/bin/python3"].first { FileManager.default.isExecutableFile(atPath: $0) } ?? "/usr/bin/python3"
    var resources: URL { Bundle.main.resourceURL ?? URL(fileURLWithPath: FileManager.default.currentDirectoryPath) }

    deinit {
        if let previewDirectory { try? FileManager.default.removeItem(at: previewDirectory) }
    }

    nonisolated static func run(_ executable: String, _ args: [String],
                                control: ScanControl? = nil, timeout: TimeInterval? = nil,
                                poll: (() -> Void)? = nil) throws -> [String: Any] {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent("comic-process-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
        defer { try? FileManager.default.removeItem(at: directory) }
        let output = directory.appendingPathComponent("stdout")
        let errors = directory.appendingPathComponent("stderr")
        try Data().write(to: output, options: .withoutOverwriting)
        try Data().write(to: errors, options: .withoutOverwriting)
        let outputHandle = try FileHandle(forWritingTo: output)
        defer { try? outputHandle.close() }
        let errorHandle = try FileHandle(forWritingTo: errors)
        defer { try? errorHandle.close() }
        let process = Process()
        process.executableURL = URL(fileURLWithPath: executable)
        process.arguments = args
        process.environment = ProcessInfo.processInfo.environment.merging(["PYTHONDONTWRITEBYTECODE": "1"]) { _, value in value }
        // The subprocess can write both streams without waiting for the parent to drain a pipe.
        process.standardOutput = outputHandle
        process.standardError = errorHandle
        try process.run()
        if timeout != nil || control != nil || poll != nil {
            let deadline = timeout.map { ProcessInfo.processInfo.systemUptime + $0 } ?? .infinity
            while process.isRunning && ProcessInfo.processInfo.systemUptime < deadline && control?.isStopped != true {
                poll?()
                Thread.sleep(forTimeInterval: poll == nil ? 0.05 : 0.15)
            }
            if process.isRunning {
                let cancelled = control?.isStopped == true
                process.terminate()
                let grace = ProcessInfo.processInfo.systemUptime + 0.5
                while process.isRunning && ProcessInfo.processInfo.systemUptime < grace {
                    Thread.sleep(forTimeInterval: 0.05)
                }
                if process.isRunning { Darwin.kill(process.processIdentifier, SIGKILL) }
                process.waitUntilExit()
                throw NSError(domain: "ComicOrganizer", code: 8,
                              userInfo: [NSLocalizedDescriptionKey: cancelled ? "已停止辨識" : "工具執行逾時"])
            }
        }
        process.waitUntilExit()
        poll?()
        let data = try Data(contentsOf: output)
        let stderr = (try? String(contentsOf: errors, encoding: .utf8))?.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else {
            throw NSError(domain: "ComicOrganizer", code: 1, userInfo: [NSLocalizedDescriptionKey: stderr.flatMap { $0.isEmpty ? nil : String($0.suffix(1000)) } ?? "工具沒有回傳可讀結果"])
        }
        if process.terminationStatus != 0 || (obj["error"] as? String) != nil {
            throw NSError(domain: "ComicOrganizer", code: 2, userInfo: [NSLocalizedDescriptionKey: (obj["error"] as? String) ?? stderr.flatMap { $0.isEmpty ? nil : String($0.suffix(1000)) } ?? "處理失敗"])
        }
        return obj
    }
    nonisolated static func runIdentify(_ executable: String, _ args: [String], control: ScanControl, timeout: TimeInterval = 120) throws -> [String: Any] {
        try run(executable, args, control: control, timeout: timeout)
    }
    private let extensions = ["zip", "cbz", "epub", "pdf", "rar", "cbr"]
    @Published var selectionLabel = ""
    @Published var isDropTargeted = false
    func chooseSources() {
        let panel = NSOpenPanel()
        panel.canChooseFiles = true
        panel.canChooseDirectories = true
        panel.allowsMultipleSelection = true
        panel.allowedContentTypes = [.folder] + extensions.compactMap { UTType(filenameExtension: $0) }
        panel.message = "選擇一個資料夾，或一個以上的漫畫檔案"
        if panel.runModal() == .OK { scanSelection(panel.urls) }
    }
    func acceptDrop(_ providers: [NSItemProvider]) -> Bool {
        guard !busy, !providers.isEmpty else { return false }
        busy = true
        let pending = DispatchGroup()
        var urls = [URL?](repeating: nil, count: providers.count)
        for (index, provider) in providers.enumerated() {
            pending.enter()
            // Request every file URL while the drop callback is still active.
            provider.loadDataRepresentation(forTypeIdentifier: UTType.fileURL.identifier) { data, _ in
                let url = data.flatMap { URL(dataRepresentation: $0, relativeTo: nil) }
                DispatchQueue.main.async {
                    urls[index] = url?.isFileURL == true ? url : nil
                    pending.leave()
                }
            }
        }
        pending.notify(queue: .main) {
            self.busy = false
            let files = urls.compactMap { $0 }
            guard files.count == providers.count else {
                self.status = "無法讀取拖入的項目，請重新選擇。"
                return
            }
            self.scanSelection(files)
        }
        return true
    }
    func stopIdentifying() {
        scanControl?.stop()
        status = "正在停止辨識…"
    }
    // Persist all editable and preview state when switching between series.
    func saveCurrentSeries() {
        guard !selectedSeries.isEmpty, seriesStates[selectedSeries] != nil else { return }
        var state = seriesStates[selectedSeries]!
        state.sources = sources; state.title = title; state.authors = authors; state.authorRoleChoices = authorRoleChoices
        state.publisher = publisher; state.edition = edition; state.numberKind = numberKind; state.missing = missing
        state.metadataWarnings = metadataWarnings; state.filenameWarnings = filenameWarnings
        state.previewPaths = previewPaths; state.previewIndex = previewIndex; state.previewText = previewText; state.selectedSource = selectedSource
        state.titleEdited = titleEdited; state.authorsEdited = authorsEdited
        state.publisherEdited = publisherEdited; state.editionEdited = editionEdited
        state.recognitionAttempted = recognitionAttempted
        seriesStates[selectedSeries] = state
    }
    func switchSeries(_ key: String, autoRecognize: Bool = true) {
        guard !busy, key != selectedSeries, let next = seriesStates[key] else { return }
        saveCurrentSeries()
        selectedSeries = key; sources = next.sources; title = next.title; authors = next.authors
        authorRoleChoices = next.authorRoleChoices
        publisher = next.publisher; edition = next.edition; numberKind = next.numberKind; missing = next.missing
        metadataWarnings = next.metadataWarnings; filenameWarnings = next.filenameWarnings
        previewPaths = next.previewPaths; previewIndex = next.previewIndex; previewText = next.previewText; selectedSource = next.selectedSource
        preview = previewPaths.indices.contains(previewIndex) ? NSImage(contentsOfFile: previewPaths[previewIndex]) : nil
        titleEdited = next.titleEdited; authorsEdited = next.authorsEdited
        publisherEdited = next.publisherEdited; editionEdited = next.editionEdited
        recognitionAttempted = next.recognitionAttempted
        if let option = seriesOptions.first(where: { $0.id == key }) {
            status = option.confident ? "目前系列：\(option.label)。只會處理此系列的勾選來源。" : "系列為推測或未確認，請核對來源、書名及編號。"
        }
        if autoRecognize && !recognitionAttempted,
           let first = sources.first(where: { $0.chosen && !$0.encrypted && $0.error == nil }) {
            recognize(first)
        }
    }
    private func refreshCurrentPublisher() {
        applyingPublisherReview(sources, publisher: &publisher, edited: publisherEdited, filenameWarnings: &filenameWarnings, metadataWarnings: &metadataWarnings)
    }
    func missingVolumes(_ group: [Source]) -> String {
        let volumes = Set(group.compactMap { Int($0.volume) }.filter { $0 > 0 })
        guard let maxVol = volumes.max(), maxVol <= 200 else { return "" }
        let absent = (1...maxVol).filter { !volumes.contains($0) }
        return absent.isEmpty ? "" : "此系列未找到卷號：" + absent.map { String(format:"%02d",$0) }.joined(separator:", ") + "（以目前來源判斷）"
    }
    func moveSource(_ source: Source, to targetKey: String, manual: Bool = true) {
        guard !busy, !selectedSeries.isEmpty, targetKey != selectedSeries,
              var destination = seriesStates[targetKey], let index = sources.firstIndex(where: { $0.id == source.id }) else { return }
        guard destination.numberKind == (manual ? numberKind : source.numberKind) else {
            status = "單話與單行本不能合併到同一系列。"
            return
        }
        saveCurrentSeries()
        var moved = sources.remove(at: index)
        if manual { moved.manuallyGrouped = true }
        // Regrouping never silently schedules work, particularly if it creates a duplicate.
        moved.chosen = false
        destination.sources.append(moved)
        if let key = Self.numberKey(moved.volume, kind: destination.numberKind),
           let matching = Self.numberGroups(destination.sources, kind: destination.numberKind)[key], matching.count > 1 {
            for i in matching { destination.sources[i].chosen = false }
        }
        destination.sources.sort { $0.name.localizedStandardCompare($1.name) == .orderedAscending }
        destination.missing = missingVolumes(destination.sources)
        if !destination.authorsEdited {
            destination.authors = seriesAuthors(destination.sources, roleChoices: destination.authorRoleChoices).value
        }
        refreshPublisher(&destination)
        seriesStates[targetKey] = destination
        let oldKey = selectedSeries
        if selectedSource == moved.id {
            selectedSource = nil
            previewPaths = []
            previewText = nil
            previewIndex = 0
            preview = nil
            if let evidence = sources.first(where: { $0.colophonPreviewPath != nil || $0.colophonText != nil }) {
                showAuthorEvidence(evidence)
            }
        }
        missing = missingVolumes(sources)
        if !authorsEdited { authors = authorReview.value }
        refreshCurrentPublisher()
        saveCurrentSeries()
        if sources.isEmpty {
            seriesStates.removeValue(forKey: oldKey)
            seriesOptions.removeAll { $0.id == oldKey }
            selectedSeries = ""
        }
        switchSeries(targetKey, autoRecognize: false)
        status = "已移到目前系列。請核對書名與來源，並勾選要處理的卷。"
    }
    func mergeCurrentSeries(to targetKey: String) {
        guard !busy, !selectedSeries.isEmpty, targetKey != selectedSeries else { return }
        saveCurrentSeries()
        guard let from = seriesStates[selectedSeries], var target = seriesStates[targetKey] else { return }
        guard from.numberKind == target.numberKind else { status = "單話與單行本不能合併到同一系列。"; return }
        let oldKey = selectedSeries
        target.sources.append(contentsOf: from.sources.map { item in
            var copy = item; copy.manuallyGrouped = true; copy.chosen = false; return copy
        })
        target.sources.sort { $0.name.localizedStandardCompare($1.name) == .orderedAscending }
        let byNumber = Self.numberGroups(target.sources, kind: target.numberKind)
        for duplicates in byNumber.values where duplicates.count > 1 { for i in duplicates { target.sources[i].chosen = false } }
        target.missing = missingVolumes(target.sources)
        if !target.authorsEdited {
            target.authors = seriesAuthors(target.sources, roleChoices: target.authorRoleChoices).value
        }
        let notice = "已手動合併系列，請核對書名、作者與卷數。"
        if !target.filenameWarnings.contains(notice) { target.filenameWarnings.append(notice) }
        target.metadataWarnings = target.filenameWarnings
        refreshPublisher(&target)
        seriesStates[targetKey] = target
        seriesStates.removeValue(forKey: oldKey)
        seriesOptions.removeAll { $0.id == oldKey }
        selectedSeries = ""
        switchSeries(targetKey, autoRecognize: false)
        status = "已合併至目前系列；請核對來源並選擇要處理的卷。"
    }
    func mergeUnknownSources() {
        guard !busy, !selectedSeries.isEmpty else { return }
        let unknown = mergeableUnknownSeriesOptions
        guard !unknown.isEmpty else { return }
        saveCurrentSeries()
        guard var current = seriesStates[selectedSeries] else { return }
        var moved = 0
        for option in unknown {
            if let state = seriesStates[option.id] {
                current.sources.append(contentsOf: state.sources.map { item in
                    var copy = item; copy.manuallyGrouped = true; return copy
                }); moved += state.sources.count
            }
            seriesStates.removeValue(forKey: option.id)
        }
        let keys = Set(unknown.map(\.id))
        seriesOptions.removeAll { keys.contains($0.id) }
        current.sources.sort { $0.name.localizedStandardCompare($1.name) == .orderedAscending }
        // When grouping creates duplicate volume numbers, require the user to
        // choose again. Already-built RARs are never auto-selected.
        let byVolume = Self.numberGroups(current.sources, kind: current.numberKind)
        for indices in byVolume.values where indices.count > 1 { for i in indices { current.sources[i].chosen = false } }
        for i in current.sources.indices where ["rar", "cbr"].contains(current.sources[i].kind.lowercased()) { current.sources[i].chosen = false }
        let volumes = Set(current.sources.compactMap { Int($0.volume) }.filter { $0 > 0 })
        if current.numberKind != "chapter", let maxVol = volumes.max(), maxVol <= 200 {
            let absent = (1...maxVol).filter { !volumes.contains($0) }
            current.missing = absent.isEmpty ? "" : "此系列未找到卷號：" + absent.map { String(format:"%02d",$0) }.joined(separator:", ") + "（以目前來源判斷）"
        }
        current.filenameWarnings = current.filenameWarnings.filter { !$0.contains("此來源單獨處理") }
        current.filenameWarnings.append("已合併未確認來源，請核對系列書名及卷數。")
        current.metadataWarnings = current.filenameWarnings
        refreshPublisher(&current)
        seriesStates[selectedSeries] = current
        sources = current.sources; missing = current.missing
        if !authorsEdited {
            authors = authorReview.value
            seriesStates[selectedSeries]?.authors = authors
        }
        publisher = current.publisher
        filenameWarnings = current.filenameWarnings; metadataWarnings = current.metadataWarnings
        status = "已把 \(moved) 個未確認來源移到目前系列。請確認分組及勾選。"
    }
    func separateSource(_ source: Source) {
        guard !busy else { return }
        let key = "manual:" + UUID().uuidString
        var state = SeriesState()
        let fields = metadataFromFilename(source.name)
        state.title = fields?.title ?? title
        state.authors = fields?.authors ?? authors
        state.publisher = fields?.publisher ?? publisher
        state.edition = edition
        state.numberKind = numberKind
        state.filenameWarnings = ["此來源已單獨分組，請確認系列書名與卷數。"]
        state.metadataWarnings = state.filenameWarnings
        seriesOptions.append(SeriesOption(id: key, label: "自訂：" + source.name, confident: false))
        seriesStates[key] = state
        moveSource(source, to: key)
    }
    func scan(_ path: String) {
        scanSelection([URL(fileURLWithPath: path)])
    }
    func scanSelection(_ urls: [URL]) {
        guard !busy, let first = urls.first else { return }
        var directory = false
        for url in urls {
            var isDir: ObjCBool = false
            guard FileManager.default.fileExists(atPath: url.path, isDirectory: &isDir) else {
                status = "找不到「\(url.lastPathComponent)」。"; return
            }
            directory = isDir.boolValue
            if directory && urls.count > 1 { status = "請一次選一個資料夾，或多個漫畫檔案。"; return }
            if !directory && !extensions.contains(url.pathExtension.lowercased()) {
                status = "不支援「\(url.lastPathComponent)」。請選擇 ZIP、CBZ、EPUB、PDF、RAR、CBR 或圖片資料夾。"; return
            }
        }
        let paths = urls.map(\.path)
        let path = directory ? first.path : first.deletingLastPathComponent().path
        selectionLabel = urls.count == 1 ? first.path : "已選取 \(urls.count) 個檔案，輸出至各檔案所在的資料夾"
        busy = true; folder = directory ? path : ""; sources = []; packResults = []; preview = nil; previewPaths = []; previewText = nil; previewIndex = 0; missing = ""
        packOutcomes = [:]
        selectedSeries = ""; seriesOptions = []; seriesStates = [:]; recognitionAttempted = false; authorRoleChoices = [:]
        title = URL(fileURLWithPath: path).lastPathComponent; authors = ""; publisher = ""; edition = "電子版"; numberKind = "volume"; metadataWarnings = []; filenameWarnings = []; titleEdited = false; authorsEdited = false; publisherEdited = false; editionEdited = false; status = "正在掃描漫畫來源…"
        let script = resources.appendingPathComponent("comic_backend.py").path
        let identify = resources.appendingPathComponent("comic_identify.py").path
        let py = python
        let control = ScanControl(); scanControl = control; identifying = true
        let cache = recognitionCache
        let authorStore = authorChoiceStore
        if let previewDirectory { try? FileManager.default.removeItem(at: previewDirectory) }
        let previewRoot = FileManager.default.temporaryDirectory.appendingPathComponent("comic-organizer-scan-\(UUID().uuidString)")
        previewDirectory = previewRoot
        DispatchQueue.global(qos: .userInitiated).async {
            do {
                let savedChoices = authorStore?.load() ?? []
                let json = try Self.run(py, [script, "scan", "--ocr-plans"] + paths, control: control)
                let raw = json["sources"] as? [[String: Any]] ?? []
                struct Entry { let source: Source; let series: String?; let confident: Bool; let inferred: Bool }
                var loaded: [Entry] = []
                for (index, item) in raw.enumerated() {
                    let volume: String
                    if let chapter = item["chapter"] as? String { volume = chapter } else if let n = item["volume"] as? Int { volume = String(n) } else if let n = item["volume"] as? String { volume = n } else { volume = "" }
                    let name = item["name"] as? String ?? ""
                    var source = Source(path: item["path"] as? String ?? "", name: name, kind: item["kind"] as? String ?? "", volume: volume, count: item["page_count"] as? Int, error: item["error"] as? String, encrypted: item["encrypted"] as? Bool ?? false, numberKind: item["number_kind"] as? String ?? "volume")
                    source.sourceWarnings = item["source_warnings"] as? [String] ?? []
                    let filenameFields = metadataFromFilename(name)
                    let detected = (item["series"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                    source.suggestedSeries = detected.isEmpty ? (filenameFields?.title ?? "").trimmingCharacters(in: .whitespacesAndNewlines) : detected
                    source.suggestedVolume = volume
                    source.suggestedAuthors = filenameFields?.authors ?? ""
                    source.suggestedPublisher = filenameFields?.publisher ?? ""
                    var verifiedTitle: String? = nil
                    var fallbackTitle: String? = nil
                    if control.isStopped {
                        source.identificationWarnings.append("已停止辨識，此來源須手動確認系列。")
                    } else if source.encrypted {
                        source.identificationWarnings.append("此來源需要密碼，請輸入密碼後辨識。")
                    } else if source.error != nil {
                        source.identificationWarnings.append("此來源無法讀取，請先確認檔案。")
                    } else {
                        source.identificationAttempted = true
                        DispatchQueue.main.async {
                            self.status = "正在辨識版權頁 \(index + 1)/\(raw.count)：\(name)"
                        }
                        do {
                            let previewDir = previewRoot.appendingPathComponent(String(index))
                            let signature = cache?.signature(for: source.path)
                            let result: [String: Any]
                            if let signature, let saved = cache?.load(path: source.path, signature: signature, previewsAt: previewDir) {
                                result = saved
                                try Self.checkRecognitionSource(source.path, signature: signature, cache: cache)
                                source.setEvidencePages(result, signature: signature)
                            } else {
                                var args = [identify, source.path, "--output", previewDir.path, "--evidence-only"]
                                let planURL = previewRoot.appendingPathComponent("plan-\(index).json")
                                if let plan = item["ocr_plan"] as? [String: Any],
                                   let data = try? JSONSerialization.data(withJSONObject: plan),
                                   (try? FileManager.default.createDirectory(at: previewRoot, withIntermediateDirectories: true,
                                       attributes: [.posixPermissions: 0o700])) != nil,
                                   (try? data.write(to: planURL, options: .atomic)) != nil {
                                    args += ["--ocr-plan", planURL.path]
                                }
                                defer { try? FileManager.default.removeItem(at: planURL) }
                                result = try Self.runIdentify(py, args, control: control)
                                try Self.checkRecognitionSource(source.path, signature: signature, cache: cache)
                                source.setEvidencePages(result)
                                if let signature { cache?.save(result, path: source.path, signature: signature, control: control) }
                            }
                            source.identifiedPreviewPaths = (result["preview_pages"] as? [[String: Any]] ?? []).compactMap { $0["path"] as? String }
                            source.colophonPreviewPath = result["evidence_path"] as? String
                            source.colophonText = Self.textEvidence(result)
                            let recognized = (result["title"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                            let verified = (result["identified"] as? Bool ?? false)
                                && (result["confidence"] as? String ?? "") == "high" && !recognized.isEmpty
                            let creditsVerified = result["credits_verified"] as? Bool ?? false
                            let authorEvidence = AuthorEvidence(result)
                            let warnings = (result["warnings"] as? [String] ?? [])
                                .filter { !authorEvidence.containsAlternative(for: $0) }
                            if verified || creditsVerified {
                                source.setAuthorEvidence(authorEvidence)
                                source.identifiedPublisher = result["publisher"] as? String ?? ""
                                source.publisherEvidence = result["publisher_evidence"] as? String
                            }
                            if verified {
                                verifiedTitle = recognized
                                source.identifiedTitle = recognized
                                // Chapter numbers come from their explicit chapter evidence.
                                // For books, prefer the volume printed on this copyright page.
                                source.identificationWarnings = warnings
                                if source.numberKind != "chapter" {
                                    if let number = result["volume"] as? String, !number.isEmpty {
                                        source.volume = number
                                    } else if !source.volume.isEmpty {
                                        source.identificationWarnings.append("此來源卷號來自檔名或資料夾，版權頁未能確認，請核對。")
                                    }
                                }
                            } else {
                                source.identificationWarnings += warnings
                                let checked = result["pages_checked"] as? Int ?? 0
                                let available = result["pages_available"] as? Int ?? 0
                                if checked > 0 && available > 0 && checked >= available && (result["fallback_eligible"] as? Bool ?? false) && !control.isStopped {
                                    let proposed = source.suggestedSeries
                                    if !proposed.isEmpty {
                                        fallbackTitle = proposed
                                        source.fallbackAuthors = source.suggestedAuthors
                                        source.fallbackPublisher = source.suggestedPublisher
                                        source.identificationWarnings.append("系列及編號使用檔名或資料夾推測，請核對。")
                                    } else {
                                        source.identificationWarnings.append("沒有足夠的版權頁或檔名資料確認系列，請手動核對。")
                                    }
                                } else {
                                    source.identificationWarnings.append("沒有足夠的版權頁證據確認此來源的系列，請手動核對。")
                                }
                            }
                        } catch {
                            source.identificationWarnings.append(control.isStopped ? "已停止辨識，此來源須手動確認系列。" : "版權頁辨識失敗：\(error.localizedDescription)")
                        }
                    }
                    if verifiedTitle == nil && fallbackTitle == nil && !source.encrypted && source.numberKind != "chapter" && !source.volume.isEmpty {
                        source.volume = ""
                        source.identificationWarnings.append("未從版權頁確認卷號，請手動輸入。")
                    }
                    source.identificationWarnings += source.sourceWarnings
                    loaded.append(Entry(source: source, series: verifiedTitle ?? fallbackTitle, confident: verifiedTitle != nil, inferred: fallbackTitle != nil))
                }
                cache?.prune()
                DispatchQueue.main.async {
                    var buckets: [String: [Source]] = [:]; var options: [SeriesOption] = []
                    // Only reuse an exact filename alias if its verified volumes agree.
                    var aliases: [String: Set<String>] = [:]
                    for entry in loaded where entry.confident && entry.source.name.lowercased().hasPrefix("[comic]") {
                        let alias = copyrightSeriesKey(entry.source.suggestedSeries) + ":" + entry.source.numberKind
                        if let title = entry.series, copyrightSeriesKey(entry.source.suggestedSeries).hasSuffix(copyrightSeriesKey(title)) { aliases[alias, default: []].insert(copyrightSeriesKey(title)) }
                    }
                    for entry in loaded {
                        let explicit = entry.series?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
                        let confident = entry.confident && !explicit.isEmpty
                        let inferred = entry.inferred && !explicit.isEmpty
                        let alias = copyrightSeriesKey(explicit) + ":" + entry.source.numberKind
                        let matches = aliases[alias] ?? []
                        let titleKey = inferred && matches.count == 1 ? matches.first! : copyrightSeriesKey(explicit)
                        let key = (confident || inferred) ? "series:" + titleKey + ":" + entry.source.numberKind : "unknown:" + entry.source.path
                        if buckets[key] == nil {
                            let label = confident ? explicit : (inferred ? "推測：" + explicit : "未確認：" + entry.source.name)
                            buckets[key] = []; options.append(SeriesOption(id: key, label: label, confident: confident, inferred: inferred, title: (confident || inferred) ? explicit : nil))
                        } else if confident, let i = options.firstIndex(where: { $0.id == key }), !options[i].confident {
                            options[i] = SeriesOption(id: key, label: explicit, confident: true, title: explicit)
                        }
                        buckets[key]!.append(entry.source)
                    }
                    var states: [String: SeriesState] = [:]
                    for option in options {
                        var state = SeriesState()
                        var group = buckets[option.id] ?? []
                        state.numberKind = group.first?.numberKind ?? "volume"
                        // Existing archives are never selected for repacking without
                        // an explicit user choice. Duplicate detection is per series.
                        let byVolume = Self.numberGroups(group, kind: state.numberKind)
                        for indices in byVolume.values where indices.count == 1 {
                            let i = indices[0]
                            if group[i].error == nil && !group[i].encrypted && !["rar", "cbr"].contains(group[i].kind.lowercased()) { group[i].chosen = true }
                        }
                        state.sources = group
                        state.title = option.title ?? ""
                        if let previewSource = group.first(where: { $0.colophonPreviewPath != nil || $0.colophonText != nil })
                            ?? group.first(where: { !$0.identifiedPreviewPaths.isEmpty }) {
                            state.previewPaths = previewSource.identifiedPreviewPaths
                            state.previewText = previewSource.colophonText
                            if previewSource.colophonText != nil {
                                state.previewIndex = -1
                            } else if let path = previewSource.colophonPreviewPath {
                                state.previewIndex = state.previewPaths.firstIndex(of: path) ?? 0
                            }
                            state.selectedSource = previewSource.id
                        }
                        state.recognitionAttempted = group.contains(where: { $0.identificationAttempted })
                        let confirmedAuthors = group.map(\.identifiedAuthors).filter { !$0.isEmpty }
                        let confirmedPublishers = group.map(\.identifiedPublisher).filter { !$0.isEmpty }
                        if option.confident, let saved = AuthorChoiceStore.matching(savedChoices, series: option.id, sources: group) {
                            state.authorRoleChoices = saved.roles
                            state.authorsEdited = saved.editedAuthors != nil
                            state.authors = saved.editedAuthors ?? seriesAuthors(group, roleChoices: saved.roles).value
                        } else {
                            state.authors = seriesAuthors(group).value
                        }
                        refreshPublisher(&state)
                        if !confirmedAuthors.isEmpty && group.contains(where: { !$0.fallbackAuthors.isEmpty && !confirmedAuthors.map(authorKey).contains(authorKey($0.fallbackAuthors)) }) {
                            state.filenameWarnings.append("檔名推測的作者與版權頁不同，已優先採用版權頁，請核對。")
                        }
                        if !confirmedPublishers.isEmpty && group.contains(where: { !$0.fallbackPublisher.isEmpty && !confirmedPublishers.contains($0.fallbackPublisher) }) {
                            state.filenameWarnings.append("檔名推測的出版社與版權頁不同，已優先採用版權頁，請核對。")
                        }
                        if option.inferred { state.filenameWarnings.append("系列依檔名或資料夾推測，請核對。") }
                        else if !option.confident { state.filenameWarnings.append("無法確認此來源所屬系列，請核對版權頁；此來源單獨處理。") }
                        if let name = option.title,
                           let similar = options.first(where: { $0.id != option.id && $0.confident && $0.title.map { copyrightTitlesMayMatch(name, $0) } == true })?.title {
                            state.filenameWarnings.append("版權頁書名與「\(similar)」很相近，可能是辨識差異；請核對，需要時可手動合併系列。")
                        }
                        for warning in group.flatMap(\.identificationWarnings) where !state.filenameWarnings.contains(warning) { state.filenameWarnings.append(warning) }
                        if state.numberKind == "chapter" { state.filenameWarnings.append("依資料夾辨識為單話；可能沒有版權頁，請核對作者、出版社及版本。") }
                        state.metadataWarnings = state.filenameWarnings
                        let volumes = Set(group.compactMap { Int($0.volume) }.filter { $0 > 0 })
                        if state.numberKind != "chapter", let maxVol = volumes.max(), maxVol <= 200 {
                            let absent = (1...maxVol).filter { !volumes.contains($0) }
                            state.missing = absent.isEmpty ? "" : "此系列未找到卷號：" + absent.map { String(format:"%02d",$0) }.joined(separator:", ") + "（以目前來源判斷）"
                        }
                        states[option.id] = state
                    }
                    self.seriesOptions = options; self.seriesStates = states; self.busy = false; self.identifying = false; self.scanControl = nil
                    if let first = options.first { self.switchSeries(first.id, autoRecognize: !control.isStopped) }
                    else { self.status = "找不到支援的漫畫來源。" }
                }
            } catch { DispatchQueue.main.async { self.busy = false; self.identifying = false; self.scanControl = nil; self.status = control.isStopped ? "已停止掃描。" : "掃描失敗：\(error.localizedDescription)" } }
        }
    }
    nonisolated private static func textEvidence(_ result: [String: Any]) -> String? {
        guard let value = result["evidence_text"] as? String,
              !value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return nil }
        return value
    }

    nonisolated private static func checkRecognitionSource(_ path: String, signature: String?, cache: RecognitionCache?) throws {
        if let signature, cache?.signature(for: path) != signature {
            throw NSError(domain: "ComicOrganizer", code: 9,
                          userInfo: [NSLocalizedDescriptionKey: "辨識期間來源已變更，請重新匯入或辨識。"])
        }
    }

    func recognize(_ source: Source) {
        guard !busy else { return }
        busy = true; recognitionAttempted = true; status = "正在擷取並辨識版權頁…"
        let py = python
        let identify = resources.appendingPathComponent("comic_identify.py").path
        let initialTitle = title, initialAuthors = authors, initialPublisher = publisher
        let cache = source.encrypted || !source.password.isEmpty ? nil : recognitionCache
        let control = ScanControl()
        scanControl = control; identifying = true
        let root = previewDirectory ?? FileManager.default.temporaryDirectory.appendingPathComponent("comic-organizer-scan-\(UUID().uuidString)")
        previewDirectory = root
        let dir = root.appendingPathComponent("retry-\(UUID().uuidString)").path
        var identifyArgs = [identify, source.path, "--output", dir]
        if !source.password.isEmpty { identifyArgs += ["--password", source.password] }
        DispatchQueue.global(qos: .userInitiated).async {
            do {
                let signature = cache?.signature(for: source.path)
                let result = try Self.runIdentify(py, identifyArgs, control: control)
                try Self.checkRecognitionSource(source.path, signature: signature, cache: cache)
                if let signature { cache?.save(result, path: source.path, signature: signature, control: control) }
                let pages = result["preview_pages"] as? [[String: Any]] ?? []
                let paths = pages.compactMap { $0["path"] as? String }
                let text = Self.textEvidence(result)
                let checked = result["pages_checked"] as? Int ?? 0
                let available = result["pages_available"] as? Int ?? 0
                guard !paths.isEmpty || text != nil || available > 0 || checked > 0 else { throw NSError(domain:"ComicOrganizer",code:3,userInfo:[NSLocalizedDescriptionKey:"沒有可供辨識的頁面"]) }
                let recognized = (result["title"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                let identified = (result["identified"] as? Bool ?? false) && (result["confidence"] as? String ?? "") == "high" && !recognized.isEmpty
                let creditsVerified = result["credits_verified"] as? Bool ?? false
                let authorEvidence = AuthorEvidence(result)
                let auth = authorEvidence.names
                let publisher = result["publisher"] as? String ?? ""
                let publisherEvidence = result["publisher_evidence"] as? String
                let publisherStrength = Source.publisherStrength(publisher, publisherEvidence)
                let volume = result["volume"] as? String ?? ""
                let pageCount = result["page_count"] as? Int
                let evidence = result["evidence_page"] as? String ?? ""
                let evidencePath = result["evidence_path"] as? String
                let matchingPath = evidencePath.flatMap { paths.firstIndex(of: $0) }
                let matchingLabel = pages.first { ($0["label"] as? String ?? "") == evidence }?["path"] as? String
                let pageIndex = text != nil ? -1 : (matchingPath ?? matchingLabel.flatMap { paths.firstIndex(of: $0) } ?? paths.count - 1)
                let sourceWarnings = result["source_warnings"] as? [String] ?? source.sourceWarnings
                let warnings = (result["warnings"] as? [String] ?? [])
                    .filter { !authorEvidence.containsAlternative(for: $0) } + sourceWarnings
                DispatchQueue.main.async {
                    self.selectedSource = source.id
                    self.previewPaths = paths; self.previewIndex = pageIndex; self.previewText = text
                    self.preview = paths.indices.contains(pageIndex) ? NSImage(contentsOfFile: paths[pageIndex]) : nil
                    self.busy = false
                    self.identifying = false; self.scanControl = nil
                    guard let index = self.sources.firstIndex(where: { $0.id == source.id }) else { return }
                    var updated = self.sources[index]
                    updated.sourceWarnings = sourceWarnings
                    if let pageCount, pageCount > 0, checked > 0 || !paths.isEmpty || text != nil {
                        updated.count = pageCount
                        updated.error = nil
                        if !source.password.isEmpty { updated.encrypted = false }
                    }
                    if identified || creditsVerified {
                        updated.identifiedPreviewPaths = paths
                        updated.colophonPreviewPath = evidencePath
                        updated.colophonText = text
                        updated.setEvidencePages(result)
                    }
                    guard identified else {
                        if creditsVerified {
                            if !authorEvidence.isEmpty && (updated.identifiedTitle.isEmpty || !updated.hasAuthorEvidence) {
                                updated.setAuthorEvidence(authorEvidence)
                            }
                            if publisherStrength > updated.publisherStrength
                                || (!publisher.isEmpty && updated.identifiedTitle.isEmpty && publisherStrength == updated.publisherStrength) {
                                updated.identifiedPublisher = publisher
                                updated.publisherEvidence = publisherEvidence
                            }
                        }
                        updated.identificationWarnings = warnings
                        let canUseFilename = updated.identifiedTitle.isEmpty && checked > 0 && available > 0
                            && checked >= available && (result["fallback_eligible"] as? Bool ?? false)
                            && !updated.suggestedSeries.isEmpty
                        if canUseFilename {
                            updated.fallbackAuthors = updated.suggestedAuthors
                            updated.fallbackPublisher = updated.suggestedPublisher
                            if updated.volume.isEmpty { updated.volume = updated.suggestedVolume }
                            updated.identificationWarnings.append("系列及編號使用檔名或資料夾推測，請核對。")
                            self.sources[index] = updated
                            let desired = "series:" + copyrightSeriesKey(updated.suggestedSeries) + ":" + updated.numberKind
                            if !updated.manuallyGrouped && desired != self.selectedSeries {
                                if !self.seriesOptions.contains(where: { $0.id == desired }) {
                                    self.seriesOptions.append(SeriesOption(id: desired, label: "推測：" + updated.suggestedSeries, confident: false, inferred: true, title: updated.suggestedSeries))
                                    var newState = SeriesState(); newState.title = updated.suggestedSeries
                                    newState.numberKind = updated.numberKind; newState.previewPaths = paths
                                    newState.previewIndex = pageIndex; newState.previewText = text; newState.recognitionAttempted = true
                                    newState.filenameWarnings = updated.identificationWarnings
                                    newState.metadataWarnings = newState.filenameWarnings
                                    self.seriesStates[desired] = newState
                                }
                                if var target = self.seriesStates[desired] {
                                    target.previewPaths = paths; target.previewIndex = pageIndex; target.previewText = text
                                    target.selectedSource = updated.id; target.recognitionAttempted = true
                                    self.seriesStates[desired] = target
                                }
                                self.moveSource(updated, to: desired, manual: false)
                                self.metadataWarnings = self.filenameWarnings + updated.identificationWarnings
                                self.status = "系列依檔名或資料夾推測，請核對。"
                                return
                            } else if !updated.manuallyGrouped {
                                if !self.titleEdited && self.title == initialTitle { self.title = updated.suggestedSeries }
                            }
                        } else {
                            updated.identificationWarnings.append("此次未能由版權頁確認系列，請核對書名及編號。")
                            self.sources[index] = updated
                        }
                        if creditsVerified || (canUseFilename && !updated.manuallyGrouped) {
                            if !self.authorsEdited && self.authors == initialAuthors {
                                self.authors = self.authorReview.value
                            }
                        }
                        self.metadataWarnings = self.filenameWarnings + updated.identificationWarnings
                        self.refreshCurrentPublisher()
                        self.status = canUseFilename ? "系列依檔名或資料夾推測，請核對。" : "請核對系列書名及編號。"
                        return
                    }
                    let changedTitle = !updated.identifiedTitle.isEmpty &&
                        copyrightSeriesKey(updated.identifiedTitle) != copyrightSeriesKey(recognized)
                    updated.identifiedTitle = recognized
                    if changedTitle || !authorEvidence.isEmpty { updated.setAuthorEvidence(authorEvidence) }
                    if changedTitle || (publisherStrength > 0 && publisherStrength >= updated.publisherStrength) {
                        updated.identifiedPublisher = publisher
                        updated.publisherEvidence = publisherEvidence
                    }
                    let previousNumber = self.selectionKey(updated)
                    if updated.numberKind != "chapter" && !volume.isEmpty { updated.volume = volume }
                    updated.identificationWarnings = warnings
                    self.sources[index] = updated
                    let desired = "series:" + copyrightSeriesKey(recognized) + ":" + updated.numberKind
                    if desired == self.selectedSeries, let optionIndex = self.seriesOptions.firstIndex(where: { $0.id == desired }), !self.seriesOptions[optionIndex].confident {
                        self.seriesOptions[optionIndex] = SeriesOption(id: desired, label: recognized, confident: true, title: recognized)
                    }
                    if !updated.manuallyGrouped && desired != self.selectedSeries {
                        if !self.seriesOptions.contains(where: { $0.id == desired }) {
                            self.seriesOptions.append(SeriesOption(id: desired, label: recognized, confident: true, title: recognized))
                            var newState = SeriesState(); newState.title = recognized; newState.authors = auth
                            newState.numberKind = updated.numberKind
                            newState.previewPaths = paths; newState.previewIndex = pageIndex; newState.previewText = text; newState.recognitionAttempted = true
                            self.seriesStates[desired] = newState
                        }
                        if var target = self.seriesStates[desired] {
                            target.previewPaths = paths; target.previewIndex = pageIndex; target.previewText = text
                            target.selectedSource = updated.id; target.recognitionAttempted = true
                            self.seriesStates[desired] = target
                        }
                        self.moveSource(updated, to: desired, manual: false)
                        self.status = "已依版權頁將來源移到「\(recognized)」。請確認後勾選。"
                        return
                    }
                    if let key = self.selectionKey(updated), key != previousNumber,
                       let duplicates = self.numberGroups[key], duplicates.count > 1 {
                        for duplicate in duplicates { self.sources[duplicate].chosen = false }
                    }
                    var review = self.filenameWarnings + warnings
                    let manualConflict = updated.manuallyGrouped && desired != self.selectedSeries
                    if updated.numberKind != "chapter" && volume.isEmpty && !updated.volume.isEmpty {
                        review.append("此來源卷號來自檔名或資料夾，版權頁未能確認，請核對。")
                    }
                    if manualConflict {
                        review.append("此來源手動分組與版權頁書名「\(recognized)」不同，請核對。")
                    } else if !self.titleEdited && self.title == initialTitle { self.title = recognized }
                    if !manualConflict {
                        if !self.authorsEdited && self.authors == initialAuthors {
                            self.authors = self.authorReview.value
                        } else if !auth.isEmpty && authorKey(self.authors) != authorKey(auth) {
                            review.append("作者已手動修改，保留輸入內容；版權頁辨識為「\(auth)」。")
                        }
                    }
                    if !manualConflict && !publisher.isEmpty && (self.publisherEdited || self.publisher != initialPublisher) {
                        review.append("出版社已手動修改，保留輸入內容；版權頁辨識為「\(publisher)」。")
                    }
                    self.metadataWarnings = review
                    self.refreshCurrentPublisher()
                    self.status = self.metadataWarnings.isEmpty && self.authorReviewWarning == nil ? "辨識完成。請查看版權頁並確認資料。" : "請確認辨識結果，詳見欄位下方提醒。"
                }
            } catch {
                try? FileManager.default.removeItem(atPath: dir)
                DispatchQueue.main.async {
                    self.busy = false; self.identifying = false; self.scanControl = nil
                    self.status = control.isStopped ? "已停止辨識。" : "辨識失敗：\(error.localizedDescription)"
                }
            }
        }
    }
    var firstPreviewIndex: Int { previewText == nil ? 0 : -1 }

    func turnPreview(_ delta: Int) {
        guard !previewPaths.isEmpty else { return }
        previewIndex = min(max(firstPreviewIndex, previewIndex + delta), previewPaths.count - 1)
        preview = previewPaths.indices.contains(previewIndex) ? NSImage(contentsOfFile: previewPaths[previewIndex]) : nil
    }
    func safePart(_ s: String) -> String { s.trimmingCharacters(in:.whitespacesAndNewlines).replacingOccurrences(of:"/",with:"／").replacingOccurrences(of:":",with:"：") }
    // Keep chapter identifiers as strings; decimal extras such as 364.2 must
    // never be parsed as a floating-point value, rounded or confused with 364.
    func chapterKey(_ raw: String) -> String? {
        Self.numberKey(raw, kind: "chapter")
    }

    private static func numberKey(_ raw: String, kind: String) -> String? {
        if kind != "chapter" {
            return Int(raw).flatMap { $0 > 0 ? String($0) : nil }
        }
        let value = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard value.range(of: #"^[0-9]+(?:\.[0-9]+)?$"#, options: .regularExpression) != nil else { return nil }
        let parts = value.split(separator: ".", omittingEmptySubsequences: false).map(String.init)
        let whole = String(parts[0].drop { $0 == "0" })
        var key = whole.isEmpty ? "0" : whole
        if parts.count == 2 {
            let fraction = String(parts[1].reversed().drop { $0 == "0" }.reversed())
            if !fraction.isEmpty { key += "." + fraction }
        }
        return key
    }
    func selectionKey(_ source: Source) -> String? {
        Self.numberKey(source.volume, kind: numberKind)
    }
    var numberGroups: [String: [Int]] {
        Self.numberGroups(sources, kind: numberKind)
    }
    private static func numberGroups(_ sources: [Source], kind: String) -> [String: [Int]] {
        var groups: [String: [Int]] = [:]
        for (i, source) in sources.enumerated() {
            if let key = numberKey(source.volume, kind: kind) { groups[key, default: []].append(i) }
        }
        return groups
    }
    var duplicateSummary: String {
        let duplicates = numberGroups.filter { $0.value.count > 1 }
        guard !duplicates.isEmpty else { return "" }
        let pending = duplicates.keys.filter { key in
            duplicates[key]!.filter { sources[$0].chosen }.count != 1
        }.sorted { $0.localizedStandardCompare($1) == .orderedAscending }
        let summary = "共 \(duplicates.count) 個重複編號"
        return pending.isEmpty ? summary + "，已各選一份。" :
            summary + "，待選：" + pending.joined(separator: "、") + "。每個編號請選一份。"
    }
    func setChosen(_ id: UUID, _ chosen: Bool) {
        guard !busy, let index = sources.firstIndex(where: { $0.id == id }) else { return }
        var updated = sources
        if chosen, let key = selectionKey(updated[index]) {
            for i in updated.indices where selectionKey(updated[i]) == key { updated[i].chosen = false }
        }
        updated[index].chosen = chosen
        sources = updated
        status = "已選取 \(updated.filter(\.chosen).count) 個來源。"
    }
    func selectAllSources() {
        guard !busy else { return }
        let groups = numberGroups
        var updated = sources
        for indices in groups.values {
            if indices.count == 1, let i = indices.first {
                if updated[i].error == nil { updated[i].chosen = true }
            }
        }
        sources = updated
        var message = "已選取 \(updated.filter(\.chosen).count) 個來源。"
        if groups.values.reduce(0, { $0 + $1.count }) < sources.count || sources.contains(where: { $0.error != nil }) {
            message += "請檢查編號或讀取有問題的來源。"
        }
        status = message
    }
    func clearSelection() {
        guard !busy else { return }
        sources = sources.map { var item = $0; item.chosen = false; return item }
        status = "已取消目前系列的所有勾選。"
    }
    func target(_ s: Source) -> String {
        let metadata = [title, authors, publisher, edition]
            .map { safePart($0) }
            .filter { !$0.isEmpty }
            .map { "[\($0)]" }
            .joined()
        if numberKind == "chapter" {
            return "\(metadata)Ch.\(s.volume.trimmingCharacters(in:.whitespacesAndNewlines)).rar"
        }
        let n = Int(s.volume) ?? 0
        return "\(metadata)Vol.\(String(format:"%02lld", Int64(n))).rar"
    }

    struct PackOutputPlan {
        enum Collision: Equatable {
            case source, planned, existingFile, existingDirectory
        }

        private struct FileIdentity: Hashable {
            let device: UInt64
            let inode: UInt64
        }

        private let sourcePaths: Set<String>
        private let sourceIdentities: Set<FileIdentity>
        private var reservedOutputs: Set<String> = []

        init(sourcePaths: [String]) {
            self.sourcePaths = Set(sourcePaths.map(Self.pathKey))
            sourceIdentities = Set(sourcePaths.compactMap(Self.identity))
        }

        private static func pathKey(_ path: String) -> String {
            let target = URL(fileURLWithPath: path).standardizedFileURL
            let parent = target.deletingLastPathComponent().resolvingSymlinksInPath()
            let canonical = parent.appendingPathComponent(target.lastPathComponent).path
                .precomposedStringWithCanonicalMapping
            let volume = try? parent.resourceValues(forKeys: [.volumeSupportsCaseSensitiveNamesKey])
            if volume?.volumeSupportsCaseSensitiveNames == true { return canonical }
            return canonical.folding(options: .caseInsensitive, locale: Locale(identifier: "en_US_POSIX"))
                .precomposedStringWithCanonicalMapping
        }

        private static func identity(_ path: String) -> FileIdentity? {
            let resolved = URL(fileURLWithPath: path).resolvingSymlinksInPath().path
            guard let attributes = try? FileManager.default.attributesOfItem(atPath: resolved),
                  let device = attributes[.systemNumber] as? NSNumber,
                  let inode = attributes[.systemFileNumber] as? NSNumber else { return nil }
            return FileIdentity(device: device.uint64Value, inode: inode.uint64Value)
        }

        func protectsSource(at path: String) -> Bool {
            if sourcePaths.contains(Self.pathKey(path)) { return true }
            return Self.identity(path).map { sourceIdentities.contains($0) } ?? false
        }

        func collision(at path: String) -> Collision? {
            if protectsSource(at: path) { return .source }
            if reservedOutputs.contains(Self.pathKey(path)) { return .planned }
            var isDirectory: ObjCBool = false
            let files = FileManager.default
            if files.fileExists(atPath: path, isDirectory: &isDirectory) {
                return isDirectory.boolValue ? .existingDirectory : .existingFile
            }
            // A dangling symbolic link already occupies this output name.
            return (try? files.destinationOfSymbolicLink(atPath: path)) != nil ? .existingFile : nil
        }

        func availableAlternative(to path: String) -> String {
            let stem = URL(fileURLWithPath: path).deletingPathExtension().path
            var number = 2
            while true {
                let candidate = "\(stem) (\(number)).rar"
                if collision(at: candidate) == nil { return candidate }
                number += 1
            }
        }

        mutating func reserve(_ path: String) {
            reservedOutputs.insert(Self.pathKey(path))
        }
    }

    func packOutputPlan() -> PackOutputPlan {
        let otherSources = seriesStates.filter { $0.key != selectedSeries }.values.flatMap(\.sources)
        return PackOutputPlan(sourcePaths: (sources + otherSources).map(\.path))
    }

    struct PackProgress: Decodable, Equatable {
        var stage: String
        var done: Int?
        var total: Int?

        var label: String {
            switch stage {
            case "extract":
                if let done, let total, total > 0 { return "正在整理圖片 \(done)/\(total) 頁" }
                return "正在解壓或整理圖片"
            case "compress": return "正在壓縮 RAR"
            case "verify": return "正在驗證 RAR"
            case "save": return "正在儲存 RAR"
            default: return "正在處理"
            }
        }
    }

    enum PackAction: String {
        case create = "建立"
        case skip = "跳過"
        case alternate = "另存新檔"
        case overwrite = "覆蓋"
    }

    struct PackRow: Identifiable {
        let source: Source
        let destination: String
        let conflict: PackOutputPlan.Collision?
        let alternate: String?
        let overwriteStamp: String?
        var action: PackAction
        var id: UUID { source.id }
        var output: String { action == .alternate ? (alternate ?? destination) : destination }
        var allowedActions: [PackAction] {
            guard conflict != nil else { return [.create, .skip] }
            return overwriteStamp == nil ? [.skip, .alternate] : [.skip, .alternate, .overwrite]
        }
        var conflictLabel: String? {
            switch conflict {
            case .source: return "與來源同名"
            case .planned: return "與本批輸出同名"
            case .existingFile: return "已有同名檔案"
            case .existingDirectory: return "已有同名資料夾"
            case nil: return nil
            }
        }
    }

    @Published private(set) var pendingPack: [PackRow] = []
    private enum PackOutcome {
        case unfinished, succeeded, failed, skipped
    }
    @Published private var packOutcomes: [UUID: PackOutcome] = [:]
    private var isRetryPreview = false

    private var retryableSources: [Source] {
        sources.filter { packOutcomes[$0.id] == .failed || packOutcomes[$0.id] == .unfinished }
    }

    var retryableCount: Int { retryableSources.count }

    func cancelPackPreview() {
        pendingPack = []
        isRetryPreview = false
    }

    func setPackAction(_ action: PackAction, for id: UUID) {
        if let index = pendingPack.firstIndex(where: { $0.id == id }),
           pendingPack[index].allowedActions.contains(action) {
            pendingPack[index].action = action
        }
    }

    func setPackConflicts(_ action: PackAction) {
        guard action == .skip || action == .alternate else { return }
        for index in pendingPack.indices where pendingPack[index].conflict != nil {
            pendingPack[index].action = action
        }
    }

    func pack() {
        preparePack(sources.filter(\.chosen), retrying: false)
    }

    func retryPack() {
        guard !busy else { return }
        let retryable = retryableSources
        guard !retryable.isEmpty else { return }
        let chosenByNumber = Dictionary(grouping: retryable.filter(\.chosen), by: selectionKey)
        let jobs = retryable.filter { source in
            guard let key = selectionKey(source), let matches = chosenByNumber[key], matches.count == 1 else {
                return true
            }
            return matches[0].id == source.id
        }
        preparePack(jobs, retrying: true)
        if !pendingPack.isEmpty && pendingPack.allSatisfy({ $0.action == .create }) {
            startPack()
        }
    }

    private func preparePack(_ chosen: [Source], retrying: Bool) {
        guard !busy else { return }
        cancelPackPreview()
        guard !chosen.isEmpty else { status = "請選擇至少一個來源。"; return }
        if let locked = chosen.first(where: { $0.encrypted && $0.password.isEmpty }) {
            status = "「\(locked.name)」需要密碼，請輸入後再處理。"; return
        }
        if numberKind == "chapter" {
            let keys = chosen.compactMap { chapterKey($0.volume) }
            guard keys.count == chosen.count else { status = "所選來源都需要有效的話數（例如 347 或 364.2）。"; return }
            guard Set(keys).count == keys.count else { status = "同一話選了多個來源，請只選一個。"; return }
        } else {
            guard chosen.allSatisfy({ (Int($0.volume) ?? 0) > 0 }) else { status = "所選來源都需要有效的卷號。"; return }
            guard Set(chosen.map { Int($0.volume)! }).count == chosen.count else { status = "同一卷選了多個來源，請只選一個。"; return }
        }
        isRetryPreview = retrying
        var outputPlan = packOutputPlan()
        pendingPack = chosen.map { s in
            let outputFolder = folder.isEmpty ? URL(fileURLWithPath: s.path).deletingLastPathComponent() : URL(fileURLWithPath: folder)
            let destination = outputFolder.appendingPathComponent(target(s)).path
            let conflict = outputPlan.collision(at: destination)
            let alternate = conflict == nil ? nil : outputPlan.availableAlternative(to: destination)
            let stamp = conflict == .existingFile ? SourceStamp.overwriteStamp(destination) : nil
            outputPlan.reserve(destination)
            if let alternate { outputPlan.reserve(alternate) }
            return PackRow(source: s, destination: destination, conflict: conflict,
                           alternate: alternate, overwriteStamp: stamp, action: conflict == nil ? .create : .skip)
        }
    }

    func startPack(confirmedOverwrite: Bool = false) {
        guard !busy, !pendingPack.isEmpty else { return }
        let jobs = pendingPack.filter { $0.action != .skip }
        guard confirmedOverwrite || jobs.allSatisfy({ $0.action != .overwrite }) else { return }
        guard !jobs.isEmpty else { status = "沒有需要處理的來源。"; return }
        let unit = numberKind == "chapter" ? "話" : "卷"
        let batchDirectory = FileManager.default.temporaryDirectory.appendingPathComponent("comic-batch-\(UUID().uuidString)")
        let control = batchDirectory.appendingPathComponent("control")
        do {
            try FileManager.default.createDirectory(at: batchDirectory, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
            try Data("run".utf8).write(to: control, options: .withoutOverwriting)
        } catch {
            try? FileManager.default.removeItem(at: batchDirectory)
            status = "無法建立處理工作：\(error.localizedDescription)"; return
        }
        var outcomes = packOutcomes
        let skipped = pendingPack.filter { $0.action == .skip }
        for row in skipped { outcomes[row.id] = .skipped }
        for row in jobs { outcomes[row.id] = .unfinished }
        let previousOutcomes = outcomes
        let replacedIDs = Set(isRetryPreview ? pendingPack.map(\.id) : sources.map(\.id))
        packResults.removeAll { replacedIDs.contains($0.sourceID) }
        packResults += skipped.map { ($0.id, "跳過：\($0.source.name)") }
        cancelPackPreview()
        packControl = control; packState = "run"
        let protectedSources = packOutputPlan()
        busy = true; let py = python; let backend = resources.appendingPathComponent("comic_backend.py").path
        DispatchQueue.global(qos:.userInitiated).async {
            var completed = 0
            var outcomes = previousOutcomes
            func cancelled() -> Bool {
                (try? String(contentsOf: control, encoding: .utf8)) == "cancel"
            }
            for (index,job) in jobs.enumerated() {
                if cancelled() { break }
                // Check again after all confirmation dialogs. A path may
                // have started pointing to a source since planning.
                if protectedSources.protectsSource(at: job.output) {
                    outcomes[job.id] = .failed
                    DispatchQueue.main.async {
                        self.packResults.append((job.id, "失敗：\(job.source.name) — 輸出名稱與已載入的來源相同。"))
                    }
                    continue
                }
                if job.action == .overwrite,
                   SourceStamp.overwriteStamp(job.output) != job.overwriteStamp {
                    outcomes[job.id] = .failed
                    DispatchQueue.main.async {
                        self.packResults.append((job.id, "失敗：\(job.source.name) — 預覽後同名檔案已變更，請重新確認。"))
                    }
                    continue
                }
                let currentJob = "\(index + 1)/\(jobs.count) · \(job.source.name)"
                DispatchQueue.main.async { self.status = "正在處理 \(currentJob)" }
                let progressFile = batchDirectory.appendingPathComponent("progress-\(index).json")
                var lastProgress: PackProgress?
                var args = [backend,"pack",job.source.path,"--destination",job.output,
                            "--control",control.path,"--progress-file",progressFile.path]
                if !job.source.password.isEmpty { args += ["--password",job.source.password] }
                if job.action == .overwrite, let stamp = job.overwriteStamp {
                    args += ["--overwrite", "--expected-destination", stamp]
                }
                do {
                    let result = try Self.run(py, args) {
                        guard let data = try? Data(contentsOf: progressFile),
                              let progress = try? JSONDecoder().decode(PackProgress.self, from: data),
                              progress != lastProgress else { return }
                        lastProgress = progress
                        DispatchQueue.main.async { self.status = "\(progress.label) · \(currentJob)" }
                    }
                    completed += 1
                    outcomes[job.id] = .succeeded
                    let pages = result["page_count"] as? Int ?? 0
                    DispatchQueue.main.async { self.packResults.append((job.id, "完成：\(URL(fileURLWithPath:job.output).lastPathComponent)（\(pages) 頁）")) }
                } catch {
                    if cancelled() { break }
                    outcomes[job.id] = .failed
                    DispatchQueue.main.async {
                        self.packResults.append((job.id, "失敗：\(job.source.name) — \(error.localizedDescription)"))
                    }
                }
            }
            let count = completed
            let batchOutcomes = outcomes
            DispatchQueue.main.async {
                let stopped = self.packState == "cancel"
                self.packOutcomes = batchOutcomes
                if stopped {
                    self.packResults += jobs.filter { batchOutcomes[$0.id] == .unfinished }
                        .map { ($0.id, "未完成：\($0.source.name)") }
                }
                self.busy = false; self.packState = ""; self.packControl = nil
                try? FileManager.default.removeItem(at: batchDirectory)
                self.status = stopped ? "已取消處理，已保留 \(count) \(unit)成功輸出。" : "處理完成：\(count)/\(jobs.count) \(unit)成功。請查看下方結果。"
            }
        }
    }
}

// A separate viewport keeps copyright-page verification readable while leaving
// the original preview, text evidence, and archive contents unchanged.
private final class CopyrightImageView: NSImageView {
    private var dragOrigin: NSPoint?
    private var clipOrigin: NSPoint?

    override func mouseDown(with event: NSEvent) {
        guard let clip = enclosingScrollView?.contentView else { return }
        dragOrigin = event.locationInWindow
        clipOrigin = clip.bounds.origin
        NSCursor.closedHand.push()
    }
    override func mouseDragged(with event: NSEvent) {
        guard let start = dragOrigin, let initial = clipOrigin,
              let clip = enclosingScrollView?.contentView else { return }
        let point = event.locationInWindow
        let scale = max(enclosingScrollView?.magnification ?? 1, 0.001)
        let proposed = NSRect(origin: NSPoint(x: initial.x - (point.x - start.x) / scale,
                                               y: initial.y - (point.y - start.y) / scale),
                              size: clip.bounds.size)
        clip.scroll(to: clip.constrainBoundsRect(proposed).origin)
        enclosingScrollView?.reflectScrolledClipView(clip)
    }
    override func mouseUp(with event: NSEvent) {
        if dragOrigin != nil { NSCursor.pop() }
        dragOrigin = nil; clipOrigin = nil
    }
}

private final class CopyrightScrollView: NSScrollView {
    var fitScale: CGFloat = 1
    var initialized = false
    private var lastViewport: NSSize = .zero
    override func layout() {
        super.layout()
        guard let doc = documentView, doc.frame.width > 0, doc.frame.height > 0,
              contentView.frame.width > 0, contentView.frame.height > 0 else { return }
        let viewport = contentView.frame.size
        guard !initialized || viewport != lastViewport else { return }
        let relative = initialized ? magnification / fitScale : 1
        fitScale = min(viewport.width / doc.frame.width, viewport.height / doc.frame.height)
        minMagnification = fitScale * 0.5; maxMagnification = fitScale * 8
        lastViewport = viewport
        initialized = true
        magnification = min(max(relative, 0.5), 8) * fitScale
    }
}

private struct CopyrightImageViewport: NSViewRepresentable {
    let image: NSImage
    @Binding var zoom: Double

    final class Coordinator {
        var zoom: Binding<Double>
        var observation: NSKeyValueObservation?
        init(zoom: Binding<Double>) { self.zoom = zoom }
    }
    func makeCoordinator() -> Coordinator { Coordinator(zoom: $zoom) }
    func makeNSView(context: Context) -> CopyrightScrollView {
        let scroll = CopyrightScrollView()
        scroll.hasVerticalScroller = true; scroll.hasHorizontalScroller = true
        scroll.autohidesScrollers = true; scroll.allowsMagnification = true
        scroll.drawsBackground = true; scroll.backgroundColor = .windowBackgroundColor
        let imageView = CopyrightImageView(frame: NSRect(origin: .zero, size: image.size))
        imageView.image = image; imageView.imageScaling = .scaleProportionallyUpOrDown
        scroll.documentView = imageView
        context.coordinator.observation = scroll.observe(\.magnification, options: [.new]) { view, _ in
            guard view.initialized, view.fitScale > 0 else { return }
            let value = Double(view.magnification / view.fitScale)
            DispatchQueue.main.async {
                if abs(context.coordinator.zoom.wrappedValue - value) > 0.005 {
                    context.coordinator.zoom.wrappedValue = value
                }
            }
        }
        return scroll
    }
    func updateNSView(_ scroll: CopyrightScrollView, context: Context) {
        context.coordinator.zoom = $zoom
        guard scroll.initialized else { return }
        let target = CGFloat(min(max(zoom, 0.5), 8)) * scroll.fitScale
        if abs(scroll.magnification - target) > 0.001 {
            let clip = scroll.contentView.bounds
            scroll.setMagnification(target, centeredAt: NSPoint(x: clip.midX, y: clip.midY))
        }
    }
}

private final class CopyrightZoomState: ObservableObject {
    @Published var zoom = 1.0
}
private struct CopyrightImageSheet: View {
    let image: NSImage
    let status: String?
    @Environment(\.dismiss) private var dismiss
    @StateObject private var state = CopyrightZoomState()
    var body: some View {
        VStack(spacing: 10) {
            HStack {
                Text("版權頁預覽").font(.headline)
                Spacer()
                Button("縮小") { state.zoom = max(0.5, state.zoom / 1.25) }.disabled(state.zoom <= 0.5)
                Text("\(Int((state.zoom * 100).rounded()))%")
                    .monospacedDigit().frame(width: 55)
                Button("放大") { state.zoom = min(8, state.zoom * 1.25) }.disabled(state.zoom >= 8)
                Button("適合視窗") { state.zoom = 1 }
                Button("關閉") { dismiss() }.keyboardShortcut(.cancelAction)
            }
            CopyrightImageViewport(image: image, zoom: $state.zoom).id(ObjectIdentifier(image))
            if let status {
                Text(status).font(.caption).foregroundStyle(.secondary)
            }
            Text("可用觸控板捏合縮放、捲動，或拖曳圖片查看。")
                .font(.caption).foregroundStyle(.secondary).frame(maxWidth: .infinity, alignment: .leading)
        }
        .padding(16)
        .frame(minWidth: 560, idealWidth: 800, minHeight: 420, idealHeight: 650)
    }
}

private final class BatchPackConfirmation: ObservableObject {
    @Published var confirmingOverwrite = false
}

private struct BatchPackPreview: View {
    @ObservedObject var model: Model
    @StateObject private var confirmation = BatchPackConfirmation()

    private var overwrites: [Model.PackRow] { model.pendingPack.filter { $0.action == .overwrite } }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("批次打包預覽").font(.title2.bold())
            if model.pendingPack.contains(where: { $0.conflict != nil }) {
                HStack {
                    Button("跳過所有衝突") { model.setPackConflicts(.skip) }
                    Button("所有衝突另存新檔") { model.setPackConflicts(.alternate) }
                }
            }
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 0) {
                    ForEach(model.pendingPack) { row in
                        HStack(spacing: 16) {
                            VStack(alignment: .leading, spacing: 4) {
                                Text(row.source.name).font(.headline).lineLimit(2)
                                Text(row.output).font(.caption).foregroundStyle(.secondary)
                                    .textSelection(.enabled)
                                if let conflict = row.conflictLabel {
                                    Text(conflict).font(.caption).foregroundStyle(.orange)
                                }
                            }
                            Spacer()
                            Picker("處理方式", selection: Binding(
                                get: { model.pendingPack.first(where: { $0.id == row.id })?.action ?? row.action },
                                set: { model.setPackAction($0, for: row.id) }
                            )) {
                                ForEach(row.allowedActions, id: \.self) { action in
                                    Text(action.rawValue).tag(action)
                                }
                            }
                            .labelsHidden()
                            .frame(width: 122)
                            .accessibilityLabel("處理方式，\(row.source.name)")
                        }.padding(.vertical, 8)
                        Divider()
                    }
                }.frame(maxWidth: .infinity, alignment: .leading)
            }.frame(minHeight: 230, idealHeight: 390)
            HStack {
                Text("將處理 \(model.pendingPack.filter { $0.action != .skip }.count) 個來源")
                    .foregroundStyle(.secondary)
                Spacer()
                Button("取消") { model.cancelPackPreview() }.keyboardShortcut(.cancelAction)
                Button("開始打包") {
                    if overwrites.isEmpty { model.startPack() }
                    else { confirmation.confirmingOverwrite = true }
                }.buttonStyle(.borderedProminent)
                    .disabled(model.pendingPack.allSatisfy { $0.action == .skip })
            }
        }
        .padding(20)
        .frame(minWidth: 620, idealWidth: 760)
        .alert("確認覆蓋 \(overwrites.count) 個 RAR？", isPresented: $confirmation.confirmingOverwrite) {
            Button("取消", role: .cancel) {}
            Button("確認覆蓋", role: .destructive) { model.startPack(confirmedOverwrite: true) }
        } message: {
            Text(overwrites.prefix(5).map { URL(fileURLWithPath: $0.output).lastPathComponent }.joined(separator: "\n")
                 + (overwrites.count > 5 ? "\n…" : ""))
        }
    }
}

struct ContentView: View {
    @StateObject private var model = Model()

    var body: some View {
        VStack(alignment:.leading,spacing:10) {
            HStack {
                Text("漫畫整理工具").font(.title2.bold()); Spacer()
                if model.identifying { Button("停止辨識") { model.stopIdentifying() } }
                Button("選擇檔案或資料夾") { model.chooseSources() }.disabled(model.busy)
            }.fixedSize(horizontal: false, vertical: true)
            Text(model.selectionLabel.isEmpty ? "將漫畫檔案或資料夾拖入視窗" : "可拖入下一批檔案或資料夾　\(model.selectionLabel)").font(.callout).foregroundStyle(.secondary).lineLimit(1).truncationMode(.middle).frame(maxWidth:.infinity,minHeight:42,alignment:.leading).padding(.horizontal,10).background(Color.accentColor.opacity(0.08)).cornerRadius(8)
            if !model.seriesOptions.isEmpty {
                HStack {
                    Text("系列").font(.headline)
                    Picker("系列", selection: Binding(get: { model.selectedSeries }, set: { model.switchSeries($0) })) {
                        ForEach(model.seriesOptions) { option in Text(option.label).tag(option.id) }
                    }.labelsHidden().disabled(model.busy)
                    Text("共 \(model.seriesOptions.count) 個系列；每次處理目前選擇的系列。").font(.caption).foregroundStyle(.secondary)
                    if !model.mergeableSeriesOptions.isEmpty {
                        Menu("合併目前系列至…") {
                            ForEach(model.mergeableSeriesOptions) { option in
                                Button(option.label) { model.mergeCurrentSeries(to: option.id) }
                            }
                        }.disabled(model.busy)
                    }
                    if !model.mergeableUnknownSeriesOptions.isEmpty {
                        Button("全部未確認來源移到此系列") { model.mergeUnknownSources() }.disabled(model.busy)
                    }
                }
            }
            HStack(alignment:.top,spacing:14) {
                VStack(alignment:.leading,spacing:6) {
                    HStack {
                        Text("來源與編號").font(.headline)
                        Spacer()
                        Picker("編號類型", selection: $model.numberKind) { Text("單行本（卷）").tag("volume"); Text("單話").tag("chapter") }.pickerStyle(.segmented).frame(width:220).disabled(model.busy)
                    }
                    HStack {
                        Button("全選") { model.selectAllSources() }
                            .help("包含已有的 RAR。重複編號保留原有選擇。")
                        Button("取消全選") { model.clearSelection() }
                            .disabled(!model.sources.contains(where: { $0.chosen }))
                        Spacer()
                        Text("已選 \(model.sources.filter(\.chosen).count) / \(model.sources.count)").monospacedDigit().foregroundStyle(.secondary)
                    }.disabled(model.busy || model.sources.isEmpty)
                    Text("全選包含目前系列的 RAR。重複編號請自行選擇一個來源。").font(.caption).foregroundStyle(.secondary)
                    let duplicates = model.numberGroups.filter { $0.value.count > 1 }
                    if !duplicates.isEmpty { Text(model.duplicateSummary).font(.caption).foregroundStyle(.secondary).lineLimit(2) }
                    let missing = model.missingVolumes(model.sources)
                    if model.numberKind != "chapter" && !missing.isEmpty { Text(missing).font(.caption).foregroundStyle(.orange).lineLimit(2) }
                    List {
                        ForEach($model.sources) { $s in
                            HStack(alignment:.center) {
                                Toggle("",isOn:Binding(get: { s.chosen }, set: { model.setChosen(s.id, $0) })).labelsHidden().disabled(model.busy)
                                VStack(alignment:.leading) {
                                    if let key = model.selectionKey(s), let indices = duplicates[key] {
                                        let other = indices.first { model.sources[$0].chosen }
                                        Text(s.chosen ? "同編號 · 已選此份" : (other.map { "同編號已選 " + model.sources[$0].kind + "，勾選可切換" } ?? "同編號有 \(indices.count) 份，請選一份")).font(.caption).foregroundStyle(Color.accentColor)
                                    }
                                    Text(s.name).lineLimit(2).textSelection(.enabled)
                                    Text("\(s.kind) · \(s.count.map { "\($0) 頁" } ?? "頁數待確認")\(s.encrypted ? " · 需要密碼" : "")\(s.error.map { " · \($0)" } ?? "")").font(.caption).foregroundStyle(.secondary)
                                    if s.kind != "folder" { SecureField("密碼（需要時填寫）",text:$s.password).textFieldStyle(.roundedBorder).frame(maxWidth:180) }
                                }
                                Spacer(); Text(model.numberKind == "chapter" ? "話" : "Vol."); TextField(model.numberKind == "chapter" ? "話數" : "卷",text:$s.volume).textFieldStyle(.roundedBorder).frame(width:68)
                                Button("辨識") { model.recognize(s) }.disabled(model.busy)
                                Menu("系列") {
                                    ForEach(model.mergeableSeriesOptions) { option in
                                        Button("移到：\(option.label)") { model.moveSource(s, to: option.id) }
                                    }
                                    Button("獨立成新系列") { model.separateSource(s) }
                                }.disabled(model.busy)
                            }.padding(.vertical,3)
                        }
                    }.frame(minWidth:480,minHeight:0,maxHeight:.infinity)
                }.frame(maxHeight:.infinity,alignment:.top)
                ScrollView(.vertical) {
                VStack(alignment:.leading,spacing:8) {
                    Text("命名與版權頁").font(.headline)
                    HStack { Text("書名").frame(width:48,alignment:.leading); TextField("書名",text:Binding(get: { model.title }, set: { model.title = $0; model.titleEdited = true })) }
                    HStack {
                        Text("作者").frame(width:48,alignment:.leading)
                        TextField("原作×漫畫×角色原案", text: Binding(get: { model.authors }, set: { model.editAuthors($0) }))
                        let candidates = model.authorReview.candidates
                        if !candidates.isEmpty {
                            Menu("核對署名") {
                                if model.authorsEdited {
                                    Button("以辨識結果重設作者") { model.useRecognizedAuthors() }
                                }
                                ForEach(Set(candidates.map { $0.role ?? "作者" }).sorted(), id: \.self) { role in
                                    Section(role) {
                                        ForEach(candidates.filter { ($0.role ?? "作者") == role }) { candidate in
                                            Menu(candidate.label) {
                                                Button("採用「\(candidate.name)」") { model.chooseAuthor(candidate) }
                                                    .disabled(model.authorsEdited && candidate.role != nil)
                                                ForEach(model.sources.filter { source in
                                                    candidate.sourceIDs.contains(source.id)
                                                        && (source.colophonPreviewPath != nil || source.colophonText != nil)
                                                }) { source in
                                                    Button("查看\(source.authorSourceLabel)版權頁") { model.showAuthorEvidence(source, candidate: candidate) }
                                                }
                                            }
                                        }
                                    }
                                }
                            }.fixedSize().disabled(model.busy)
                        }
                    }
                    HStack { Text("出版社").frame(width:48,alignment:.leading); TextField("出版社",text:Binding(get: { model.publisher }, set: { model.publisher = $0; model.publisherEdited = true })) }
                    HStack { Text("版本").frame(width:48,alignment:.leading); TextField("選填，例如電子版",text:Binding(get: { model.edition }, set: { model.edition = $0; model.editionEdited = true })) }
                    Text("所有欄位均可留空，留空不會加入方括號；請核對辨識結果。").font(.caption).foregroundStyle(.secondary)
                    let warnings = model.metadataWarnings + [model.authorReviewWarning].compactMap { $0 }
                    if !warnings.isEmpty {
                        Text(warnings.joined(separator: "；")).font(.caption).foregroundStyle(.orange).textSelection(.enabled)
                    }
                    if let example = model.sources.first(where: { $0.chosen && (model.numberKind == "chapter" ? model.chapterKey($0.volume) != nil : Int($0.volume) != nil) }) { Text("預計檔名：\(model.target(example))").font(.caption).foregroundStyle(.secondary).textSelection(.enabled) }
                    ZStack {
                        RoundedRectangle(cornerRadius: 6).fill(Color.gray.opacity(0.09))
                        if model.previewIndex == -1, let text = model.previewText {
                            ScrollView {
                                Text(text).textSelection(.enabled)
                                    .frame(maxWidth: .infinity, alignment: .leading)
                                    .padding(12)
                            }
                        } else if let image = model.preview {
                            Button { model.openCopyrightImage(image) } label: {
                                Image(nsImage: image).resizable().scaledToFit().padding(4)
                            }
                            .buttonStyle(.plain)
                            .help("點擊放大版權頁")
                            .accessibilityLabel("放大版權頁")
                        } else {
                            Text("選擇來源旁的「辨識」\n查看版權頁")
                                .multilineTextAlignment(.center).foregroundStyle(.secondary)
                        }
                    }.frame(height: 260)
                    if model.previewIndex != -1 && model.preview != nil {
                        Text("點擊圖片放大查看").font(.caption).foregroundStyle(.secondary)
                    }
                    HStack {
                        Button("上一頁") { model.turnPreview(-1) }
                            .disabled(model.previewIndex <= model.firstPreviewIndex)
                        Text(model.previewIndex == -1 ? "文字版權頁" :
                                (model.previewPaths.isEmpty ? "" : "\(model.previewIndex + 1) / \(model.previewPaths.count)"))
                        Button("下一頁") { model.turnPreview(1) }
                            .disabled(model.previewPaths.isEmpty || model.previewIndex >= model.previewPaths.count - 1)
                    }
                }.frame(maxWidth:.infinity,alignment:.leading)
                }.frame(minWidth:330,idealWidth:380,maxHeight:.infinity)
            }.frame(maxHeight:.infinity,alignment:.top)
            HStack {
                if model.busy && model.packState != "pause" { ProgressView().controlSize(.small) }
                Text(model.packState == "cancel" ? "正在取消，清理暫存檔…" :
                     model.packState == "pause" ? "已暫停 · " + model.status : model.status)
                    .font(.callout).lineLimit(2).textSelection(.enabled)
                Spacer()
                if !model.packState.isEmpty {
                    Button(model.packState == "pause" ? "繼續" : "暫停") {
                        model.changePackState(model.packState == "pause" ? "run" : "pause")
                    }.disabled(model.packState == "cancel")
                    Button("取消處理", role: .destructive) { model.changePackState("cancel") }
                        .disabled(model.packState == "cancel")
                } else {
                    if model.retryableCount > 0 {
                        Button("重試失敗或未完成（\(model.retryableCount)）") { model.retryPack() }
                            .disabled(model.busy)
                    }
                    Button("處理目前系列") { model.pack() }.buttonStyle(.borderedProminent).disabled(model.busy || model.sources.isEmpty)
                }
            }
            if !model.results.isEmpty { ScrollView { VStack(alignment:.leading) { ForEach(Array(model.results.enumerated()), id: \.offset) { _, message in Text(message).font(.caption).textSelection(.enabled) } }.frame(maxWidth:.infinity,alignment:.leading) }.frame(height:90) }
        }
        .sheet(isPresented: Binding(get: { model.enlargedCopyrightImage != nil }, set: { if !$0 { model.closeCopyrightImage() } })) {
            if let image = model.enlargedCopyrightImage { CopyrightImageSheet(image: image, status: model.originalPreviewStatus) }
        }
        .sheet(isPresented: Binding(get: { !model.pendingPack.isEmpty }, set: { if !$0 { model.cancelPackPreview() } })) {
            BatchPackPreview(model: model)
        }
        .padding(16)
        .frame(minWidth: 930, maxWidth: .infinity, minHeight: 620, maxHeight: .infinity, alignment: .topLeading)
        .contentShape(Rectangle())
        .onDrop(of: model.busy ? [] : [UTType.fileURL], isTargeted: $model.isDropTargeted) { model.acceptDrop($0) }
        .overlay {
            if model.isDropTargeted && !model.busy {
                RoundedRectangle(cornerRadius: 8)
                    .strokeBorder(Color.accentColor, lineWidth: 2)
                    .padding(3)
                    .allowsHitTesting(false)
                    .accessibilityHidden(true)
            }
        }
    }
}
@main struct ComicOrganizerApp: App {
    #if COMIC_UPDATES
    private let updates = SPUStandardUpdaterController(startingUpdater: true, updaterDelegate: nil, userDriverDelegate: nil)
    #endif
    var body: some Scene {
        WindowGroup { ContentView() }.windowStyle(.titleBar)
        #if COMIC_UPDATES
        .commands {
            CommandGroup(after: .appInfo) {
                Button("檢查更新…") { updates.checkForUpdates(nil) }
                Toggle("自動檢查更新", isOn: Binding(
                    get: { updates.updater.automaticallyChecksForUpdates },
                    set: { updates.updater.automaticallyChecksForUpdates = $0 }
                ))
            }
        }
        #endif
    }
}
