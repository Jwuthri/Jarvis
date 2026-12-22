import Foundation
import JarvisCore
import Observation

/// OpenRouter's models, read from OpenRouter when Settings shows them and kept until the app quits.
@MainActor
@Observable
public final class OpenRouterList {
    public private(set) var models: [OpenRouterModel]
    public private(set) var problem: String?
    private var loading = false

    public init(models: [OpenRouterModel] = []) { self.models = models }

    func load() async {
        guard models.isEmpty, !loading else { return }
        loading = true
        defer { loading = false }
        problem = nil
        do {
            let (data, response) = try await URLSession.shared.data(from: OpenRouterModel.list)
            guard (response as? HTTPURLResponse)?.statusCode == 200 else { throw URLError(.badServerResponse) }
            models = try OpenRouterModel.read(data)
        } catch where Task.isCancelled {
            // The row closed; the next one asks again.
        } catch {
            problem = "OpenRouter's list did not load: \(error.localizedDescription)"
        }
    }
}
