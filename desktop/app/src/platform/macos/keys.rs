//! API keys in the macOS Keychain, one generic password per provider. A key is read only to give it to
//! the brain's environment; no function here returns one to the window.

use jarvis_core::keys::Provider;
use security_framework::passwords::{
    PasswordOptions, delete_generic_password, generic_password, set_generic_password,
};

use crate::platform::PlatformError;

const SERVICE: &str = "Jarvis API keys";
/// errSecItemNotFound.
const NOT_FOUND: i32 = -25300;

pub fn load(provider: Provider) -> Result<Option<String>, PlatformError> {
    match generic_password(PasswordOptions::new_generic_password(
        SERVICE,
        provider.variable(),
    )) {
        Ok(bytes) => String::from_utf8(bytes).map(Some).map_err(|_| {
            PlatformError(format!(
                "The {} key in the Keychain is not text. Remove it and save it again.",
                provider.label()
            ))
        }),
        Err(err) if err.code() == NOT_FOUND => Ok(None),
        Err(err) => Err(PlatformError(format!(
            "the Keychain did not give the {} key (code {})",
            provider.label(),
            err.code()
        ))),
    }
}

pub fn save(provider: Provider, key: &str) -> Result<(), PlatformError> {
    set_generic_password(SERVICE, provider.variable(), key.as_bytes()).map_err(|err| {
        PlatformError(format!(
            "The Keychain did not save the {} key (code {}).",
            provider.label(),
            err.code()
        ))
    })
}

pub fn remove(provider: Provider) -> Result<(), PlatformError> {
    match delete_generic_password(SERVICE, provider.variable()) {
        Ok(()) => Ok(()),
        Err(err) if err.code() == NOT_FOUND => Ok(()),
        Err(err) => Err(PlatformError(format!(
            "The Keychain did not remove the {} key (code {}).",
            provider.label(),
            err.code()
        ))),
    }
}
