import JarvisCore
import SwiftUI

/// Uses the details column so opening history never changes line wrapping in the conversation.
struct HistorySidebar: View {
    let model: SessionModel
    let ui: UIState
    let startChat: (_ temporary: Bool) -> Void
    @State private var search = ""
    @State private var selected: ChatSummary?
    @State private var name = ""
    @State private var renaming = false
    @State private var deleting = false
    @State private var opening = false
    private var history: ChatHistory { model.history }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack {
                Text("Chat history").font(Typeface.cardTitle)
                Spacer()
                Button { startChat(false) } label: {
                    Label("New chat", systemImage: "square.and.pencil")
                }
                .buttonStyle(JarvisButtonStyle(.primary, height: 30, compact: true))
                .disabled(!model.canSwitchChat || history.busy)
                .help("Start a new conversation (⌘N)")
                IconAction("Back to session details", symbol: "xmark") {
                    history.cancel()
                    ui.historyOpen = false
                }
            }.frame(height: 72)
            HStack(spacing: 9) {
                Image(systemName: "magnifyingglass").foregroundStyle(Palette.secondary)
                TextField("Search chats and messages", text: $search)
                    .textFieldStyle(.plain).font(Typeface.body)
                    .disabled(history.busy)
                if !search.isEmpty {
                    Button { search = "" } label: { Image(systemName: "xmark.circle.fill") }
                        .buttonStyle(.plain).foregroundStyle(Palette.secondary)
                        .accessibilityLabel("Clear search")
                }
            }
            .padding(11).card(radius: Radius.button)
            .task(id: search) {
                guard search != history.query else { return }
                do { try await Task.sleep(for: .milliseconds(200)) } catch { return }
                model.listChats(search)
            }
            if let error = history.error {
                Text(error).font(Typeface.small).foregroundStyle(Palette.warning).padding(.top, 12)
                Button("Try again") { model.listChats(search) }.buttonStyle(.plain).foregroundStyle(Palette.accent)
            }
            if history.items.isEmpty {
                Spacer()
                VStack(spacing: 10) {
                    if history.pending != nil {
                        ProgressView().controlSize(.small)
                    } else if history.error == nil {
                        Image(systemName: search.isEmpty ? "bubble.left.and.bubble.right" : "magnifyingglass")
                            .font(.system(size: 26)).foregroundStyle(Palette.accent)
                        Text(search.isEmpty ? "No saved chats yet" : "No matching chats").font(Typeface.bodyStrong)
                        Text(search.isEmpty ? "Your first message starts a saved conversation." : "Try a word from a message or title.")
                            .font(Typeface.small).foregroundStyle(Palette.secondary).multilineTextAlignment(.center)
                    }
                }.frame(maxWidth: .infinity)
                Spacer()
            } else {
                HStack {
                    Text(search.isEmpty ? "Recent chats" : "Results").sectionLabel()
                    Spacer()
                    if history.pending != nil { ProgressView().controlSize(.small) }
                }.padding(.top, 22).padding(.bottom, 10)
                ScrollView {
                    LazyVStack(spacing: 6) {
                        ForEach(history.items) { item in row(item) }
                        if history.more {
                            Button("Show older chats") { model.listChats(search, more: true) }
                                .buttonStyle(JarvisButtonStyle(.quiet, compact: true))
                                .disabled(history.pending != nil)
                        }
                    }
                }
            }
            Hairline()
            Button { startChat(true) } label: {
                Label("Temporary chat", systemImage: "bubble.left.and.text.bubble.right")
                    .frame(maxWidth: .infinity)
            }
            .buttonStyle(JarvisButtonStyle(.secondary, height: 36))
            .disabled(!model.canSwitchChat || history.busy)
            .padding(.vertical, 14)
            Text("Saved on this Mac · Up to 300 messages and 12 picture previews per chat.")
                .font(Typeface.small).foregroundStyle(Palette.secondary)
                .fixedSize(horizontal: false, vertical: true).padding(.bottom, 22)
        }
        .padding(.horizontal, Metrics.sidebarPadding)
        .frame(width: Metrics.boardCardColumn).background(Palette.sidebar)
        .alert("Rename chat", isPresented: $renaming) {
            TextField("Chat title", text: $name)
            Button("Cancel", role: .cancel) {}
            Button("Save") { if let selected { model.renameChat(selected.id, title: name) } }
                .disabled(name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
        }
        .alert("Delete this chat?", isPresented: $deleting) {
            Button("Cancel", role: .cancel) {}
            Button("Delete", role: .destructive) { if let selected { model.deleteChat(selected.id) } }
        } message: {
            Text("This removes “\(selected?.title ?? "")” and its previews from history. Saved files and memories are separate.")
        }
        .alert("Open saved chat?", isPresented: $opening) {
            Button("Cancel", role: .cancel) {}
            Button("Open chat") { if let selected { model.openChat(selected.id) } }
        } message: {
            Text((model.temporaryChat ? "This temporary chat will disappear. " : "Your current session will end and drafts will be cleared. ") +
                 "The microphone stays off until you start a session.")
        }
    }

    private func row(_ item: ChatSummary) -> some View {
        let current = model.chatID == item.id
        return HStack(spacing: 6) {
            Button {
                if current { ui.historyOpen = false; return }
                selected = item
                if model.liveRequested || !ui.typed.isEmpty || ui.picture != nil || ui.loadingPicture != nil || model.temporaryChat {
                    opening = true
                } else { model.openChat(item.id) }
            } label: {
                VStack(alignment: .leading, spacing: 6) {
                    Text(item.title).font(Typeface.bodyStrong).lineLimit(2).multilineTextAlignment(.leading)
                    HStack(spacing: 6) {
                        if current { Text("Current").foregroundStyle(Palette.accent) }
                        else { Text(Date(timeIntervalSince1970: item.updated), format: .dateTime.month(.abbreviated).day().hour().minute()) }
                        Text("·")
                        Text("\(item.count) " + (item.count == 1 ? "message" : "messages"))
                        if item.pictures { Image(systemName: "photo").accessibilityLabel("Includes pictures") }
                    }
                    .font(Typeface.small).foregroundStyle(Palette.secondary).lineLimit(1)
                }.frame(maxWidth: .infinity, alignment: .leading).contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            Menu {
                Button("Rename…") { selected = item; name = item.title; renaming = true }
                if current { Text("Switch chats to delete this one") }
                else { Button("Delete…", role: .destructive) { selected = item; deleting = true } }
            } label: { Image(systemName: "ellipsis").frame(width: 24, height: 28) }
            .menuStyle(.borderlessButton).menuIndicator(.hidden).fixedSize()
            .accessibilityLabel("Options for \(item.title)")
        }
        .disabled(!model.canSwitchChat || history.busy)
        .padding(12)
        .background(current ? Palette.accent.opacity(0.13) : Palette.surface, in: RoundedRectangle(cornerRadius: 12))
    }
}
