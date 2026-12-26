import SwiftUI
#if COMIC_UPDATES
import Sparkle
#endif
import AppKit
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
    var identifiedPublisher = ""
    var identificationWarnings: [String] = []
    var identifiedPreviewPaths: [String] = []
    var colophonPreviewPath: String?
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
    var publisher = ""
    var edition = "電子版"
    var numberKind = "volume"
    var missing = ""
    var metadataWarnings: [String] = []
    var filenameWarnings: [String] = []
    var previewPaths: [String] = []
    var previewIndex = 0
    var selectedSource: UUID?
    var results: [String] = []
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

struct AuthorCandidate: Identifiable {
    let name: String
    let sources: [String]
    var id: String { authorKey(name) }
    var label: String { "\(name)（\(sources.joined(separator: "、"))）" }
}

func authorCandidates(_ group: [Source]) -> [AuthorCandidate] {
    let titled = group.filter { !$0.identifiedTitle.isEmpty && !authorKey($0.identifiedAuthors).isEmpty }
    let credited = group.filter { !authorKey($0.identifiedAuthors).isEmpty }
    let sources = !titled.isEmpty ? titled : (!credited.isEmpty ? credited : group)
    let readings = sources.compactMap { source -> (name: String, source: String)? in
        let name = credited.isEmpty ? source.fallbackAuthors : source.identifiedAuthors
        guard !authorKey(name).isEmpty else { return nil }
        let unit = source.numberKind == "chapter" ? "話" : "卷"
        let label = source.volume.isEmpty ? source.name : "第 \(source.volume) \(unit)"
        return (name, label)
    }
    let groups = Dictionary(grouping: readings, by: { authorKey($0.name) })
    return groups.values.compactMap { readings in
        guard let name = readings.first?.name else { return nil }
        let sources = Set(readings.map(\.source)).sorted { $0.localizedStandardCompare($1) == .orderedAscending }
        return AuthorCandidate(name: name, sources: sources)
    }.sorted { $0.name < $1.name }
}

func seriesAuthors(_ group: [Source]) -> (value: String, warning: String?) {
    let choices = authorCandidates(group).map(\.name)
    guard choices.count > 1 else { return (choices.first ?? "", nil) }
    let filenames = group.map(\.name)
    let detail = choices.prefix(4).joined(separator: "、")
    if let match = choices.first(where: { filenameAuthorsAreConsistent(filenames, with: $0) }) {
        return (match, "各卷作者辨識為「"+detail+"」，已採用與系列檔名一致的「"+match+"」，請核對。")
    }
    return ("", "各卷作者辨識結果不一致。請核對版權頁後選擇候選作者或自行輸入。")
}

func seriesPublishers(_ group: [Source]) -> Set<String> {
    let titled = group.filter { !$0.identifiedTitle.isEmpty }.map(\.identifiedPublisher).filter { !$0.isEmpty }
    if !titled.isEmpty { return Set(titled) }
    let credited = group.map(\.identifiedPublisher).filter { !$0.isEmpty }
    return Set(credited.isEmpty ? group.map(\.fallbackPublisher).filter { !$0.isEmpty } : credited)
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
    @Published var preview: NSImage?
    @Published var previewPaths: [String] = []
    @Published var previewIndex = 0
    @Published var results: [String] = []
    @Published var missing = ""
    @Published var metadataWarnings: [String] = []
    var filenameWarnings: [String] = []
    @Published var titleEdited = false
    @Published var authorsEdited = false
    @Published var publisherEdited = false
    @Published var editionEdited = false
    @Published var selectedSource: UUID?
    @Published var seriesOptions: [SeriesOption] = []
    @Published var selectedSeries = ""
    private var seriesStates: [String: SeriesState] = [:]
    private var recognitionAttempted = false
    var mergeableSeriesOptions: [SeriesOption] {
        seriesOptions.filter { $0.id != selectedSeries && seriesStates[$0.id]?.numberKind == numberKind }
    }
    var authorReviewWarning: String? {
        authorsEdited ? nil : seriesAuthors(sources).warning
    }

    func chooseAuthor(_ candidate: AuthorCandidate) {
        guard !busy else { return }
        authors = candidate.name
        authorsEdited = true
    }

    let python = ["/Library/Frameworks/Python.framework/Versions/3.13/bin/python3", "/opt/homebrew/bin/python3", "/usr/local/bin/python3", "/usr/bin/python3"].first { FileManager.default.isExecutableFile(atPath: $0) } ?? "/usr/bin/python3"
    var resources: URL { Bundle.main.resourceURL ?? URL(fileURLWithPath: FileManager.default.currentDirectoryPath) }

    nonisolated static func run(_ executable: String, _ args: [String]) throws -> [String: Any] {
        let process = Process(); process.executableURL = URL(fileURLWithPath: executable)
        process.arguments = args
        process.environment = ProcessInfo.processInfo.environment.merging(["PYTHONDONTWRITEBYTECODE": "1"]) { _, value in value }
        let output = Pipe(); let err = Pipe(); process.standardOutput = output; process.standardError = err
        try process.run()
        let data = output.fileHandleForReading.readDataToEndOfFile()
        let errors = err.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        guard let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else {
            throw NSError(domain: "ComicOrganizer", code: 1, userInfo: [NSLocalizedDescriptionKey: String(data: errors, encoding: .utf8) ?? "工具沒有回傳可讀結果"])
        }
        if process.terminationStatus != 0 || (obj["error"] as? String) != nil {
            throw NSError(domain: "ComicOrganizer", code: 2, userInfo: [NSLocalizedDescriptionKey: (obj["error"] as? String) ?? (String(data: errors, encoding: .utf8) ?? "處理失敗")])
        }
        return obj
    }
    // Each identify result is compact JSON. Use a bounded wait so a slow or
    // damaged source cannot block the whole folder scan indefinitely.
    nonisolated static func runIdentify(_ executable: String, _ args: [String], control: ScanControl, timeout: TimeInterval = 120) throws -> [String: Any] {
        let process = Process(); process.executableURL = URL(fileURLWithPath: executable); process.arguments = args
        process.environment = ProcessInfo.processInfo.environment.merging(["PYTHONDONTWRITEBYTECODE": "1"]) { _, value in value }
        let output = Pipe(), errors = Pipe(); process.standardOutput = output; process.standardError = errors
        try process.run()
        let deadline = Date().addingTimeInterval(timeout)
        while process.isRunning && Date() < deadline && !control.isStopped { Thread.sleep(forTimeInterval: 0.1) }
        if process.isRunning {
            process.terminate(); process.waitUntilExit()
            throw NSError(domain: "ComicOrganizer", code: 8, userInfo: [NSLocalizedDescriptionKey: control.isStopped ? "已停止辨識" : "版權頁辨識逾時"])
        }
        let data = output.fileHandleForReading.readDataToEndOfFile()
        let stderr = errors.fileHandleForReading.readDataToEndOfFile()
        guard let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else {
            throw NSError(domain: "ComicOrganizer", code: 9, userInfo: [NSLocalizedDescriptionKey: String(data: stderr, encoding: .utf8) ?? "辨識結果無法讀取"])
        }
        guard process.terminationStatus == 0, obj["error"] as? String == nil else {
            throw NSError(domain: "ComicOrganizer", code: 10, userInfo: [NSLocalizedDescriptionKey: (obj["error"] as? String) ?? "版權頁辨識失敗"])
        }
        return obj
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
        status = "正在停止；目前正在辨識的來源完成後，其餘來源會標示為未確認。"
    }
    // Persist all editable and preview state when switching between series.
    func saveCurrentSeries() {
        guard !selectedSeries.isEmpty, seriesStates[selectedSeries] != nil else { return }
        var state = seriesStates[selectedSeries]!
        state.sources = sources; state.title = title; state.authors = authors
        state.publisher = publisher; state.edition = edition; state.numberKind = numberKind; state.missing = missing
        state.metadataWarnings = metadataWarnings; state.filenameWarnings = filenameWarnings
        state.previewPaths = previewPaths; state.previewIndex = previewIndex; state.selectedSource = selectedSource
        state.results = results; state.titleEdited = titleEdited; state.authorsEdited = authorsEdited
        state.publisherEdited = publisherEdited; state.editionEdited = editionEdited
        state.recognitionAttempted = recognitionAttempted
        seriesStates[selectedSeries] = state
    }
    func switchSeries(_ key: String, autoRecognize: Bool = true) {
        guard !busy, key != selectedSeries, let next = seriesStates[key] else { return }
        saveCurrentSeries()
        selectedSeries = key; sources = next.sources; title = next.title; authors = next.authors
        publisher = next.publisher; edition = next.edition; numberKind = next.numberKind; missing = next.missing
        metadataWarnings = next.metadataWarnings; filenameWarnings = next.filenameWarnings
        previewPaths = next.previewPaths; previewIndex = next.previewIndex; selectedSource = next.selectedSource
        preview = previewPaths.indices.contains(previewIndex) ? NSImage(contentsOfFile: previewPaths[previewIndex]) : nil
        results = next.results; titleEdited = next.titleEdited; authorsEdited = next.authorsEdited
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
    func missingVolumes(_ group: [Source]) -> String {
        let volumes = Set(group.compactMap { Int($0.volume) }.filter { $0 > 0 })
        guard let maxVol = volumes.max(), maxVol <= 200 else { return "" }
        let absent = (1...maxVol).filter { !volumes.contains($0) }
        return absent.isEmpty ? "" : "此系列未找到卷號：" + absent.map { String(format:"%02d",$0) }.joined(separator:", ") + "（以目前來源判斷）"
    }
    func moveSource(_ source: Source, to targetKey: String, manual: Bool = true) {
        guard !busy, !selectedSeries.isEmpty, targetKey != selectedSeries,
              var destination = seriesStates[targetKey], let index = sources.firstIndex(where: { $0.id == source.id }) else { return }
        saveCurrentSeries()
        var moved = sources.remove(at: index)
        if manual { moved.manuallyGrouped = true }
        // Regrouping never silently schedules work, particularly if it creates a duplicate.
        moved.chosen = false
        destination.sources.append(moved)
        if !moved.volume.isEmpty {
            let matching = destination.sources.indices.filter { destination.sources[$0].volume == moved.volume }
            if matching.count > 1 { for i in matching { destination.sources[i].chosen = false } }
        }
        destination.sources.sort { $0.name.localizedStandardCompare($1.name) == .orderedAscending }
        destination.missing = missingVolumes(destination.sources)
        if !destination.authorsEdited { destination.authors = seriesAuthors(destination.sources).value }
        seriesStates[targetKey] = destination
        let oldKey = selectedSeries
        missing = missingVolumes(sources)
        if !authorsEdited { authors = seriesAuthors(sources).value }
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
        let byNumber = Dictionary(grouping: target.sources.indices.filter { !target.sources[$0].volume.isEmpty }, by: { target.sources[$0].volume })
        for duplicates in byNumber.values where duplicates.count > 1 { for i in duplicates { target.sources[i].chosen = false } }
        target.missing = missingVolumes(target.sources)
        if !target.authorsEdited { target.authors = seriesAuthors(target.sources).value }
        let notice = "已手動合併系列，請核對書名、作者與卷數。"
        if !target.filenameWarnings.contains(notice) { target.filenameWarnings.append(notice) }
        target.metadataWarnings = target.filenameWarnings
        seriesStates[targetKey] = target
        seriesStates.removeValue(forKey: oldKey)
        seriesOptions.removeAll { $0.id == oldKey }
        selectedSeries = ""
        switchSeries(targetKey, autoRecognize: false)
        status = "已合併至目前系列；請核對來源並選擇要處理的卷。"
    }
    func mergeUnknownSources() {
        guard !busy, !selectedSeries.isEmpty else { return }
        let unknown = seriesOptions.filter { !$0.confident && !$0.inferred && $0.id != selectedSeries }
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
        let byVolume = Dictionary(grouping: current.sources.indices.filter { !current.sources[$0].volume.isEmpty }, by: { current.sources[$0].volume })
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
        seriesStates[selectedSeries] = current
        sources = current.sources; missing = current.missing
        if !authorsEdited {
            authors = seriesAuthors(sources).value
            seriesStates[selectedSeries]?.authors = authors
        }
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
        busy = true; folder = directory ? path : ""; sources = []; results = []; preview = nil; previewPaths = []; missing = ""
        selectedSeries = ""; seriesOptions = []; seriesStates = [:]; recognitionAttempted = false
        title = URL(fileURLWithPath: path).lastPathComponent; authors = ""; publisher = ""; edition = "電子版"; numberKind = "volume"; metadataWarnings = []; filenameWarnings = []; titleEdited = false; authorsEdited = false; publisherEdited = false; editionEdited = false; status = "正在掃描漫畫來源…"
        let script = resources.appendingPathComponent("comic_backend.py").path
        let identify = resources.appendingPathComponent("comic_identify.py").path
        let py = python
        let control = ScanControl(); scanControl = control; identifying = true
        let previewRoot = FileManager.default.temporaryDirectory.appendingPathComponent("comic-organizer-scan-\(UUID().uuidString)")
        DispatchQueue.global(qos: .userInitiated).async {
            do {
                let json = try Self.run(py, [script, "scan"] + paths)
                let raw = json["sources"] as? [[String: Any]] ?? []
                struct Entry { let source: Source; let series: String?; let confident: Bool; let inferred: Bool }
                var loaded: [Entry] = []
                for (index, item) in raw.enumerated() {
                    let volume: String
                    if let chapter = item["chapter"] as? String { volume = chapter } else if let n = item["volume"] as? Int { volume = String(n) } else if let n = item["volume"] as? String { volume = n } else { volume = "" }
                    let name = item["name"] as? String ?? ""
                    var source = Source(path: item["path"] as? String ?? "", name: name, kind: item["kind"] as? String ?? "", volume: volume, count: item["page_count"] as? Int, error: item["error"] as? String, encrypted: item["encrypted"] as? Bool ?? false, numberKind: item["number_kind"] as? String ?? "volume")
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
                            let previewDir = previewRoot.appendingPathComponent(String(index)).path
                            let result = try Self.runIdentify(py, [identify, source.path, "--output", previewDir, "--evidence-only"], control: control)
                            source.identifiedPreviewPaths = (result["preview_pages"] as? [[String: Any]] ?? []).compactMap { $0["path"] as? String }
                            source.colophonPreviewPath = result["evidence_path"] as? String
                            let recognized = (result["title"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                            let verified = (result["identified"] as? Bool ?? false)
                                && (result["confidence"] as? String ?? "") == "high" && !recognized.isEmpty
                            let creditsVerified = result["credits_verified"] as? Bool ?? false
                            if verified || creditsVerified {
                                source.identifiedAuthors = (result["authors"] as? [[String: Any]] ?? []).compactMap { $0["name"] as? String }.joined(separator: "×")
                                source.identifiedPublisher = result["publisher"] as? String ?? ""
                            }
                            if verified {
                                verifiedTitle = recognized
                                source.identifiedTitle = recognized
                                // Chapter numbers come from their explicit chapter evidence.
                                // For books, prefer the volume printed on this copyright page.
                                source.identificationWarnings = result["warnings"] as? [String] ?? []
                                if source.numberKind != "chapter" {
                                    if let number = result["volume"] as? String, !number.isEmpty {
                                        source.volume = number
                                    } else if !source.volume.isEmpty {
                                        source.identificationWarnings.append("此來源卷號來自檔名或資料夾，版權頁未能確認，請核對。")
                                    }
                                }
                            } else {
                                source.identificationWarnings += result["warnings"] as? [String] ?? []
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
                    if verifiedTitle == nil && fallbackTitle == nil && source.numberKind != "chapter" && !source.volume.isEmpty {
                        source.volume = ""
                        source.identificationWarnings.append("未從版權頁確認卷號，請手動輸入。")
                    }
                    loaded.append(Entry(source: source, series: verifiedTitle ?? fallbackTitle, confident: verifiedTitle != nil, inferred: fallbackTitle != nil))
                }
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
                        // Existing archives are never selected for repacking without
                        // an explicit user choice. Duplicate detection is per series.
                        let byVolume = Dictionary(grouping: group.indices.filter { !group[$0].volume.isEmpty }, by: { group[$0].volume })
                        for indices in byVolume.values where indices.count == 1 {
                            let i = indices[0]
                            if group[i].error == nil && !["rar", "cbr"].contains(group[i].kind.lowercased()) { group[i].chosen = true }
                        }
                        state.sources = group
                        state.numberKind = group.first?.numberKind ?? "volume"
                        state.title = option.title ?? ""
                        if let previewSource = group.first(where: { $0.colophonPreviewPath != nil })
                            ?? group.first(where: { !$0.identifiedPreviewPaths.isEmpty }) {
                            state.previewPaths = previewSource.identifiedPreviewPaths
                            if let path = previewSource.colophonPreviewPath {
                                state.previewIndex = state.previewPaths.firstIndex(of: path) ?? 0
                            }
                            state.selectedSource = previewSource.id
                        }
                        state.recognitionAttempted = group.contains(where: { $0.identificationAttempted })
                        let confirmedAuthors = group.map(\.identifiedAuthors).filter { !$0.isEmpty }
                        let confirmedPublishers = group.map(\.identifiedPublisher).filter { !$0.isEmpty }
                        let authorResult = seriesAuthors(group)
                        state.authors = authorResult.value
                        let publisherValues = seriesPublishers(group)
                        if publisherValues.count == 1 { state.publisher = publisherValues.first! }
                        else if publisherValues.count > 1 { state.filenameWarnings.append("此系列版權頁的出版社辨識結果不一致，請核對。") }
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
            } catch { DispatchQueue.main.async { self.busy = false; self.identifying = false; self.scanControl = nil; self.status = "掃描失敗：\(error.localizedDescription)" } }
        }
    }
    func recognize(_ source: Source) {
        guard !busy else { return }
        busy = true; recognitionAttempted = true; selectedSource = source.id; status = "正在擷取並辨識版權頁…"
        let py = python
        let identify = resources.appendingPathComponent("comic_identify.py").path
        let initialTitle = title, initialAuthors = authors, initialPublisher = publisher
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("comic-organizer-preview-\(UUID().uuidString)").path
        var identifyArgs = [identify, source.path, "--output", dir]
        if !source.password.isEmpty { identifyArgs += ["--password", source.password] }
        DispatchQueue.global(qos: .userInitiated).async {
            do {
                let result = try Self.run(py, identifyArgs)
                let pages = result["preview_pages"] as? [[String: Any]] ?? []
                let paths = pages.compactMap { $0["path"] as? String }
                guard !paths.isEmpty else { throw NSError(domain:"ComicOrganizer",code:3,userInfo:[NSLocalizedDescriptionKey:"沒有可供辨識的頁面"]) }
                let recognized = (result["title"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                let identified = (result["identified"] as? Bool ?? false) && (result["confidence"] as? String ?? "") == "high" && !recognized.isEmpty
                let creditsVerified = result["credits_verified"] as? Bool ?? false
                let auth = (result["authors"] as? [[String: Any]] ?? []).compactMap { $0["name"] as? String }.joined(separator: "×")
                let publisher = result["publisher"] as? String ?? ""
                let volume = result["volume"] as? String ?? ""
                let evidence = result["evidence_page"] as? String ?? ""
                let evidencePath = result["evidence_path"] as? String
                let matchingPath = evidencePath.flatMap { paths.firstIndex(of: $0) }
                let matchingLabel = pages.first { ($0["label"] as? String ?? "") == evidence }?["path"] as? String
                let pageIndex = matchingPath ?? matchingLabel.flatMap { paths.firstIndex(of: $0) } ?? paths.count - 1
                let warnings = result["warnings"] as? [String] ?? []
                DispatchQueue.main.async {
                    self.previewPaths = paths; self.previewIndex = pageIndex
                    self.preview = NSImage(contentsOfFile: paths[pageIndex])
                    self.busy = false
                    guard let index = self.sources.firstIndex(where: { $0.id == source.id }) else { return }
                    var updated = self.sources[index]
                    if identified || creditsVerified {
                        updated.identifiedPreviewPaths = paths
                        updated.colophonPreviewPath = evidencePath
                    }
                    guard identified else {
                        let checked = result["pages_checked"] as? Int ?? 0
                        let available = result["pages_available"] as? Int ?? 0
                        if creditsVerified {
                            if !auth.isEmpty && (updated.identifiedTitle.isEmpty || updated.identifiedAuthors.isEmpty) {
                                updated.identifiedAuthors = auth
                            }
                            if !publisher.isEmpty && (updated.identifiedTitle.isEmpty || updated.identifiedPublisher.isEmpty) {
                                updated.identifiedPublisher = publisher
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
                                    newState.publisher = seriesPublishers([updated]).first ?? ""
                                    newState.numberKind = updated.numberKind; newState.previewPaths = paths
                                    newState.previewIndex = pageIndex; newState.recognitionAttempted = true
                                    newState.filenameWarnings = updated.identificationWarnings
                                    newState.metadataWarnings = newState.filenameWarnings
                                    self.seriesStates[desired] = newState
                                }
                                if var target = self.seriesStates[desired] {
                                    target.previewPaths = paths; target.previewIndex = pageIndex
                                    target.selectedSource = updated.id; target.recognitionAttempted = true
                                    let publishers = seriesPublishers(target.sources + [updated])
                                    if !target.publisherEdited { target.publisher = publishers.count == 1 ? publishers.first! : "" }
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
                                self.authors = seriesAuthors(self.sources).value
                            }
                            if !self.publisherEdited && self.publisher == initialPublisher && (creditsVerified || self.publisher.isEmpty) {
                                let publishers = seriesPublishers(self.sources)
                                if !publishers.isEmpty { self.publisher = publishers.count == 1 ? publishers.first! : "" }
                                if publishers.count > 1 {
                                    updated.identificationWarnings.append("此系列版權頁的出版社辨識結果不一致，請核對。")
                                }
                            }
                        }
                        self.metadataWarnings = self.filenameWarnings + updated.identificationWarnings
                        self.status = canUseFilename ? "系列依檔名或資料夾推測，請核對。" : "請核對系列書名及編號。"
                        return
                    }
                    let changedTitle = !updated.identifiedTitle.isEmpty &&
                        copyrightSeriesKey(updated.identifiedTitle) != copyrightSeriesKey(recognized)
                    updated.identifiedTitle = recognized
                    if changedTitle || !auth.isEmpty { updated.identifiedAuthors = auth }
                    if changedTitle || !publisher.isEmpty { updated.identifiedPublisher = publisher }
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
                            newState.publisher = publisher; newState.numberKind = updated.numberKind
                            newState.previewPaths = paths; newState.previewIndex = pageIndex; newState.recognitionAttempted = true
                            self.seriesStates[desired] = newState
                        }
                        if var target = self.seriesStates[desired] {
                            target.previewPaths = paths; target.previewIndex = pageIndex
                            target.selectedSource = updated.id; target.recognitionAttempted = true
                            self.seriesStates[desired] = target
                        }
                        self.moveSource(updated, to: desired, manual: false)
                        self.status = "已依版權頁將來源移到「\(recognized)」。請確認後勾選。"
                        return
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
                            self.authors = seriesAuthors(self.sources).value
                        } else if !auth.isEmpty && authorKey(self.authors) != authorKey(auth) {
                            review.append("作者已手動修改，保留輸入內容；版權頁辨識為「\(auth)」。")
                        }
                    }
                    if !manualConflict && !publisher.isEmpty {
                        if !self.publisherEdited && self.publisher == initialPublisher { self.publisher = publisher }
                        else { review.append("出版社已手動修改，保留輸入內容；版權頁辨識為「\(publisher)」。") }
                    }
                    self.metadataWarnings = review
                    self.status = review.isEmpty && self.authorReviewWarning == nil ? "辨識完成。請查看版權頁並確認資料。" : "請確認辨識結果，詳見欄位下方提醒。"
                }
            } catch { DispatchQueue.main.async { self.busy = false; self.status = "辨識失敗：\(error.localizedDescription)" } }
        }
    }
    func turnPreview(_ delta: Int) {
        guard !previewPaths.isEmpty else { return }
        previewIndex = min(max(0,previewIndex + delta),previewPaths.count-1); preview = NSImage(contentsOfFile: previewPaths[previewIndex])
    }
    func safePart(_ s: String) -> String { s.trimmingCharacters(in:.whitespacesAndNewlines).replacingOccurrences(of:"/",with:"／").replacingOccurrences(of:":",with:"：") }
    // Keep chapter identifiers as strings; decimal extras such as 364.2 must
    // never be parsed as a floating-point value, rounded or confused with 364.
    func chapterKey(_ raw: String) -> String? {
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
        numberKind == "chapter" ? chapterKey(source.volume) :
            Int(source.volume).flatMap { $0 > 0 ? String($0) : nil }
    }
    var numberGroups: [String: [Int]] {
        var groups: [String: [Int]] = [:]
        for (i, source) in sources.enumerated() {
            if let key = selectionKey(source) { groups[key, default: []].append(i) }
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
        return "\(metadata)Vol.\(String(format:"%02d", n)).rar"
    }
    func pack() {
        guard !busy else { return }
        let chosen = sources.filter(\.chosen)
        guard !chosen.isEmpty else { status = "請選擇至少一個來源。"; return }
        if numberKind == "chapter" {
            let keys = chosen.compactMap { chapterKey($0.volume) }
            guard keys.count == chosen.count else { status = "所選來源都需要有效的話數（例如 347 或 364.2）。"; return }
            guard Set(keys).count == keys.count else { status = "同一話選了多個來源，請只選一個。"; return }
        } else {
            guard chosen.allSatisfy({ (Int($0.volume) ?? 0) > 0 }) else { status = "所選來源都需要有效的卷號。"; return }
            guard Set(chosen.map { Int($0.volume)! }).count == chosen.count else { status = "同一卷選了多個來源，請只選一個。"; return }
        }
        struct Job { var source: Source; var destination: String; var overwrite: Bool }
        var jobs: [Job] = []
        for s in chosen {
            let outputFolder = folder.isEmpty ? URL(fileURLWithPath: s.path).deletingLastPathComponent() : URL(fileURLWithPath: folder)
            let destination = outputFolder.appendingPathComponent(target(s)).path
            var output = destination; var overwrite = false
            if FileManager.default.fileExists(atPath: destination) {
                let alert = NSAlert(); alert.messageText = "已存在同名 RAR"; alert.informativeText = "\(URL(fileURLWithPath:destination).lastPathComponent)\n\n選擇要如何處理。"
                alert.addButton(withTitle:"跳過"); alert.addButton(withTitle:"另存新檔")
                if URL(fileURLWithPath:destination).standardizedFileURL == URL(fileURLWithPath:s.path).standardizedFileURL {
                    alert.informativeText = "檔名與來源相同。請另存新檔以保留原檔。\n" + s.name
                } else { alert.addButton(withTitle:"覆蓋") }
                let answer = alert.runModal()
                if answer == .alertFirstButtonReturn { results.append("跳過：\(s.name)"); continue }
                if answer == .alertSecondButtonReturn {
                    let ext = URL(fileURLWithPath:destination).deletingPathExtension().path
                    var i = 2; output = "\(ext) (\(i)).rar"
                    while FileManager.default.fileExists(atPath:output) { i += 1; output = "\(ext) (\(i)).rar" }
                } else if answer == .alertThirdButtonReturn {
                    let confirm = NSAlert(); confirm.alertStyle = .warning; confirm.messageText = "確認覆蓋現有 RAR？"; confirm.informativeText = URL(fileURLWithPath:destination).lastPathComponent; confirm.addButton(withTitle:"覆蓋"); confirm.addButton(withTitle:"取消")
                    if confirm.runModal() != .alertFirstButtonReturn { continue }; overwrite = true
                } else { continue }
            }
            jobs.append(Job(source:s,destination:output,overwrite:overwrite))
        }
        guard !jobs.isEmpty else { status = "沒有需要處理的來源。"; return }
        let unit = numberKind == "chapter" ? "話" : "卷"
        let control = FileManager.default.temporaryDirectory.appendingPathComponent("comic-batch-\(UUID().uuidString)")
        do { try Data("run".utf8).write(to: control, options: .withoutOverwriting) }
        catch { status = "無法建立處理工作：\(error.localizedDescription)"; return }
        packControl = control; packState = "run"
        busy = true; results = []; let py = python; let backend = resources.appendingPathComponent("comic_backend.py").path
        DispatchQueue.global(qos:.userInitiated).async {
            var completed = 0
            func cancelled() -> Bool {
                (try? String(contentsOf: control, encoding: .utf8)) == "cancel"
            }
            for (index,job) in jobs.enumerated() {
                if cancelled() { break }
                DispatchQueue.main.async { self.status = "正在處理 \(index + 1)/\(jobs.count)：\(job.source.name)" }
                var args = [backend,"pack",job.source.path,"--destination",job.destination,"--control",control.path]
                if !job.source.password.isEmpty { args += ["--password",job.source.password] }
                if job.overwrite { args.append("--overwrite") }
                do {
                    let result = try Self.run(py,args); completed += 1
                    let pages = result["page_count"] as? Int ?? 0
                    DispatchQueue.main.async { self.results.append("完成：\(URL(fileURLWithPath:job.destination).lastPathComponent)（\(pages) 頁）") }
                } catch {
                    if cancelled() { break }
                    DispatchQueue.main.async { self.results.append("失敗：\(job.source.name) — \(error.localizedDescription)") } }
            }
            let count = completed
            DispatchQueue.main.async {
                let stopped = self.packState == "cancel"
                self.busy = false; self.packState = ""; self.packControl = nil
                try? FileManager.default.removeItem(at: control)
                self.status = stopped ? "已取消處理，已保留 \(count) \(unit)成功輸出。" : "處理完成：\(count)/\(jobs.count) \(unit)成功。請查看下方結果。"
            }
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
                    if model.seriesOptions.contains(where: { !$0.confident && !$0.inferred && $0.id != model.selectedSeries }) {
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
                                    ForEach(model.seriesOptions.filter { $0.id != model.selectedSeries }) { option in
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
                        TextField("原作×漫畫×角色原案",text:Binding(get: { model.authors }, set: { model.authors = $0; model.authorsEdited = true }))
                        let candidates = authorCandidates(model.sources)
                        if candidates.count > 1 {
                            Menu("候選作者") {
                                ForEach(candidates) { candidate in
                                    Button(candidate.label) { model.chooseAuthor(candidate) }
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
                    ZStack { RoundedRectangle(cornerRadius:6).fill(Color.gray.opacity(0.09)); if let image = model.preview { Image(nsImage:image).resizable().scaledToFit().padding(4) } else { Text("選擇來源旁的「辨識」\n查看版權頁").multilineTextAlignment(.center).foregroundStyle(.secondary) } }.frame(height:260)
                    HStack { Button("上一頁") { model.turnPreview(-1) }.disabled(model.previewPaths.isEmpty || model.previewIndex == 0); Text(model.previewPaths.isEmpty ? "" : "\(model.previewIndex+1) / \(model.previewPaths.count)"); Button("下一頁") { model.turnPreview(1) }.disabled(model.previewPaths.isEmpty || model.previewIndex >= model.previewPaths.count-1) }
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
                    Button("處理目前系列") { model.pack() }.buttonStyle(.borderedProminent).disabled(model.busy || model.sources.isEmpty)
                }
            }
            if !model.results.isEmpty { ScrollView { VStack(alignment:.leading) { ForEach(model.results,id:\.self) { Text($0).font(.caption).textSelection(.enabled) } }.frame(maxWidth:.infinity,alignment:.leading) }.frame(height:90) }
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
