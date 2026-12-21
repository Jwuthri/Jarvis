/// The apps whose contents never leave the Mac in a shared entire screen: their windows are cut out of the
/// frames, and no frame is sent while one is in front. A copy of DENIED_APPS in brain/jarvis/control/guards.py
/// (the control deny list); tests/unit/test_share_kind.py fails when the two differ.
public enum DeniedApps {
    /// Bundle id to app name.
    public static let names: [String: String] = [
        "com.apple.Terminal": "Terminal",
        "com.googlecode.iterm2": "iTerm2",
        "dev.warp.Warp-Stable": "Warp",
        "net.kovidgoyal.kitty": "kitty",
        "org.alacritty": "Alacritty",
        "com.mitchellh.ghostty": "Ghostty",
        "com.github.wez.wezterm": "WezTerm",
        "co.zeit.hyper": "Hyper",
        "com.apple.keychainaccess": "Keychain Access",
        "com.apple.Passwords": "Passwords",
        "com.1password.1password": "1Password",
        "com.agilebits.onepassword7": "1Password 7",
        "com.bitwarden.desktop": "Bitwarden",
        "com.lastpass.LastPass": "LastPass",
        "com.dashlane.Dashlane": "Dashlane",
        "com.apple.systempreferences": "System Settings",
        "com.apple.ScriptEditor2": "Script Editor",
        "com.apple.Automator": "Automator",
        "com.apple.shortcuts": "Shortcuts",
        "com.apple.ActivityMonitor": "Activity Monitor",
        "com.anthropic.claudefordesktop": "Claude",
        "com.microsoft.VSCode": "Visual Studio Code",
        "dev.zed.Zed": "Zed",
        "com.electron.ollama": "Ollama",
        "ai.elementlabs.lmstudio": "LM Studio",
    ]
}
