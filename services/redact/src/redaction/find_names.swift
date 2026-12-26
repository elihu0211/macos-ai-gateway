// The names of people in a piece of text, found by Apple's on-device model (Foundation Models, macOS 26).
// The text comes on stdin and {"names": [...]} goes to stdout; nothing is written to disk or logged, and only
// the model of this machine is used, never Private Cloud Compute.
// Exit status: 0 answered, 1 the model refused or failed, 2 there is no model to ask.
import Foundation
import FoundationModels

// The wording was chosen on a set of its own and measured on another (services/redact/evaluate_names.py):
// change it only together with a new measurement.
let instructions = "找出文字中的人名。地名、公司名不是人名。只輸出人名，每行一個，不要其他文字。沒有人名就輸出「無」。"

@main struct FindNames {
  static func main() async {
    guard #available(macOS 26.0, *), case .available = SystemLanguageModel.default.availability else { exit(2) }
    let data = FileHandle.standardInput.readDataToEndOfFile()
    guard let text = String(data: data, encoding: .utf8), !text.isEmpty else { exit(1) }
    do {
      let session = LanguageModelSession(instructions: instructions)
      // `sampling` and not `samplingMode`: it builds with the SDK of macOS 26 too
      let options = GenerationOptions(sampling: .greedy, maximumResponseTokens: 1000)
      let reply = try await session.respond(to: text, options: options)
      let marks = CharacterSet(charactersIn: " -•、，。*0123456789.")
      let names = reply.content.split(separator: "\n").map { $0.trimmingCharacters(in: marks) }
        .filter { !$0.isEmpty && $0 != "無" }
      let answer = try JSONSerialization.data(withJSONObject: ["names": names])
      FileHandle.standardOutput.write(answer)
    } catch {
      exit(1)  // not the description of the error: it may quote the text
    }
  }
}
