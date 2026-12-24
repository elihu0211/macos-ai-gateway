import Foundation
import Vision

struct DocumentPayload: Codable {
    let supported: Bool
    let paragraphs: [String]
    let tables: [[[String]]]
    let lists: [[String]]
    let barcodes: [String]
}

@main
struct VisionDocsCLI {
    static func main() async {
        let args = Array(CommandLine.arguments.dropFirst())
        guard let imagePath = args.first else {
            fputs("usage: vision-docs-native <image_path> [--languages zh-Hant,en-US]\n", stderr)
            exit(2)
        }

        var languages: [String] = []
        if let idx = args.firstIndex(of: "--languages"), idx + 1 < args.count {
            languages = args[idx + 1]
                .split(separator: ",")
                .map { $0.trimmingCharacters(in: .whitespaces) }
                .filter { !$0.isEmpty }
        }

        let encoder = JSONEncoder()

        if #available(macOS 26.0, *) {
            do {
                let url = URL(fileURLWithPath: imagePath)
                var request = RecognizeDocumentsRequest()
                request.textRecognitionOptions.useLanguageCorrection = true
                if !languages.isEmpty {
                    request.textRecognitionOptions.recognitionLanguages = languages.map {
                        Locale.Language(identifier: $0)
                    }
                }
                let observations = try await request.perform(on: url)
                let doc = observations.first?.document
                let paragraphs = doc?.paragraphs.map { $0.transcript } ?? []
                let tables = doc?.tables.map { table in
                    table.rows.map { row in
                        row.map { cell in cell.content.text.transcript }
                    }
                } ?? []
                let lists = doc?.lists.map { list in
                    list.items.map { $0.content.text.transcript }
                } ?? []
                let barcodes = doc?.barcodes.compactMap { $0.payloadString } ?? []
                let payload = DocumentPayload(
                    supported: true,
                    paragraphs: paragraphs,
                    tables: tables,
                    lists: lists,
                    barcodes: barcodes
                )
                let data = try encoder.encode(payload)
                if let output = String(data: data, encoding: .utf8) {
                    print(output)
                }
            } catch {
                fputs("vision-docs-native error: \(error)\n", stderr)
                exit(1)
            }
        } else {
            let payload = DocumentPayload(
                supported: false,
                paragraphs: [],
                tables: [],
                lists: [],
                barcodes: []
            )
            if let data = try? encoder.encode(payload), let output = String(data: data, encoding: .utf8) {
                print(output)
            } else {
                print("{\"supported\":false}")
            }
        }
    }
}
