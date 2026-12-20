//! API keys for the providers the brain uses. A key lives only in the operating system's credential
//! store and reaches the brain only as an environment variable of the child process: the variable the
//! provider's own package reads. A key in the environment the app was started with still works.
//! Nothing here ever logs, prints or returns a key to the user interface.

use serde::Serialize;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, serde::Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Provider {
    Openai,
    Anthropic,
    Google,
    Xai,
    Openrouter,
}

impl Provider {
    pub const ALL: [Provider; 5] = [
        Provider::Openai,
        Provider::Anthropic,
        Provider::Google,
        Provider::Xai,
        Provider::Openrouter,
    ];

    pub fn label(self) -> &'static str {
        match self {
            Provider::Openai => "OpenAI",
            Provider::Anthropic => "Anthropic",
            Provider::Google => "Google",
            Provider::Xai => "xAI",
            Provider::Openrouter => "OpenRouter",
        }
    }

    /// The variable the provider's package reads, which the app sets for the brain.
    pub fn variable(self) -> &'static str {
        match self {
            // The openai package reads OPENAI_API_KEY.
            Provider::Openai => "OPENAI_API_KEY",
            // The anthropic package reads ANTHROPIC_API_KEY.
            Provider::Anthropic => "ANTHROPIC_API_KEY",
            // The google-genai package reads GEMINI_API_KEY or GOOGLE_API_KEY (the second wins when both are set).
            Provider::Google => "GEMINI_API_KEY",
            // The brain never reads an xAI key: the user's own --xai-secret-source function does, by this name in the README.
            Provider::Xai => "XAI_API_KEY",
            // The name OpenRouter's documentation uses.
            Provider::Openrouter => "OPENROUTER_API_KEY",
        }
    }

    /// Other variables the provider's package reads instead of `variable`, which a stored key must
    /// override, so the key the user saved in the app is the one used.
    fn competing(self) -> &'static [&'static str] {
        match self {
            Provider::Google => &["GOOGLE_API_KEY"],
            _ => &[],
        }
    }

    /// Every variable that gives this provider a key when the app starts.
    fn environment_variables(self) -> impl Iterator<Item = &'static str> {
        std::iter::once(self.variable()).chain(self.competing().iter().copied())
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum KeySource {
    /// In the credential store; used even when the environment also has one.
    Saved,
    /// Not stored, but the environment the app was started with has one.
    Environment,
    Missing,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct KeyStatus {
    pub provider: Provider,
    pub label: &'static str,
    pub variable: &'static str,
    pub source: KeySource,
}

/// The status of every provider. `stored(p)` says whether the store holds a key for p; `env(name)` is
/// the app's own environment.
pub fn statuses(
    stored: impl Fn(Provider) -> bool,
    env: impl Fn(&str) -> Option<String>,
) -> Vec<KeyStatus> {
    Provider::ALL
        .into_iter()
        .map(|provider| {
            let source = if stored(provider) {
                KeySource::Saved
            } else if provider
                .environment_variables()
                .any(|name| env(name).is_some_and(|v| !v.trim().is_empty()))
            {
                KeySource::Environment
            } else {
                KeySource::Missing
            };
            KeyStatus {
                provider,
                label: provider.label(),
                variable: provider.variable(),
                source,
            }
        })
        .collect()
}

/// Changes to the brain's environment: the stored keys, and the variables that would shadow them.
/// The child inherits the app's environment otherwise, so a key from it keeps working.
#[derive(Debug, Default, PartialEq, Eq)]
pub struct ChildEnv {
    pub set: Vec<(&'static str, String)>,
    pub remove: Vec<&'static str>,
}

/// `load(p)` reads the stored key of p from the credential store.
pub fn child_env<E>(
    mut load: impl FnMut(Provider) -> Result<Option<String>, E>,
) -> Result<ChildEnv, E> {
    let mut env = ChildEnv::default();
    for provider in Provider::ALL {
        if let Some(key) = load(provider)? {
            env.set.push((provider.variable(), key));
            env.remove.extend_from_slice(provider.competing());
        }
    }
    Ok(env)
}

/// Check a key the user typed. Returns it trimmed, or why it cannot be a key; the reason never
/// contains the key.
pub fn validate(value: &str) -> Result<String, &'static str> {
    let key = value.trim();
    if key.is_empty() {
        return Err("The key is empty.");
    }
    if key.len() > 512 {
        return Err("The key is longer than 512 characters.");
    }
    if !key.bytes().all(|b| b.is_ascii_graphic()) {
        return Err("The key has spaces, line breaks or characters outside plain ASCII.");
    }
    Ok(key.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn status_prefers_the_store_then_the_environment() {
        let env = |name: &str| match name {
            "ANTHROPIC_API_KEY" => Some("a".to_string()),
            "GOOGLE_API_KEY" => Some("g".to_string()),
            "XAI_API_KEY" => Some("  ".to_string()),
            _ => None,
        };
        let list = statuses(|p| p == Provider::Openai || p == Provider::Anthropic, env);
        let source = |p: Provider| list.iter().find(|s| s.provider == p).unwrap().source;
        assert_eq!(source(Provider::Openai), KeySource::Saved);
        assert_eq!(source(Provider::Anthropic), KeySource::Saved);
        assert_eq!(
            source(Provider::Google),
            KeySource::Environment,
            "GOOGLE_API_KEY counts for Google"
        );
        assert_eq!(
            source(Provider::Xai),
            KeySource::Missing,
            "blank is missing"
        );
        assert_eq!(source(Provider::Openrouter), KeySource::Missing);
    }

    #[test]
    fn a_stored_google_key_overrides_google_api_key() {
        let env =
            child_env(|p| Ok::<_, ()>((p == Provider::Google).then(|| "k".to_string()))).unwrap();
        assert_eq!(env.set, vec![("GEMINI_API_KEY", "k".to_string())]);
        assert_eq!(env.remove, vec!["GOOGLE_API_KEY"]);
    }

    #[test]
    fn a_store_error_stops_the_whole_env() {
        assert_eq!(
            child_env(|_| Err::<Option<String>, _>("locked")),
            Err("locked")
        );
    }

    #[test]
    fn validation_trims_and_refuses_odd_input_without_echoing_it() {
        assert_eq!(validate("  sk-abc\n"), Ok("sk-abc".to_string()));
        assert!(validate("   ").is_err());
        assert!(validate("sk abc").is_err());
        assert!(validate(&"x".repeat(513)).is_err());
        let reason = validate("secret value").unwrap_err();
        assert!(!reason.contains("secret"));
    }
}
