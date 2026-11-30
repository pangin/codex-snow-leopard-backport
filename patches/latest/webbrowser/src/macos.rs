use crate::{Browser, BrowserOptions, Error, ErrorKind, Result, TargetType};
use std::path::Path;
use std::process::{Command, Stdio};

const OPEN: &str = "/usr/bin/open";

/// Open a URL through the command-line Launch Services client.
///
/// `NSWorkspace::openURLs:withApplicationAtURL:options:configuration:error:` is
/// unavailable on Snow Leopard and raises an Objective-C exception instead of
/// returning an error. `/usr/bin/open` is part of macOS 10.6, invokes the same
/// Launch Services subsystem, and keeps URL values as argv entries rather than
/// passing them through a shell.
pub(super) fn open_browser_internal(
    browser: Browser,
    target: &TargetType,
    options: &BrowserOptions,
) -> Result<()> {
    if !Path::new(OPEN).is_file() {
        return Err(Error::new(ErrorKind::NotFound, "macOS open command not found"));
    }

    let bundle_id = bundle_id_for_browser(browser)?;
    if options.dry_run {
        return Ok(());
    }

    let mut command = Command::new(OPEN);
    if options.dont_switch {
        command.arg("-g");
    }
    if let Some(bundle_id) = bundle_id {
        command.arg("-b").arg(bundle_id);
    }
    let url: &str = target;
    command.arg(url);
    command.stdin(Stdio::null());
    if options.suppress_output {
        command.stdout(Stdio::null()).stderr(Stdio::null());
    }

    let status = command.status()?;
    if status.success() {
        Ok(())
    } else {
        Err(Error::other(format!(
            "macOS open command exited with {status}"
        )))
    }
}

fn bundle_id_for_browser(browser: Browser) -> Result<Option<&'static str>> {
    let bundle_id = match browser {
        Browser::Default => None,
        Browser::Firefox => Some("org.mozilla.firefox"),
        Browser::Chrome => Some("com.google.Chrome"),
        Browser::Opera => Some("com.operasoftware.Opera"),
        Browser::Safari => Some("com.apple.Safari"),
        Browser::InternetExplorer | Browser::WebPositive => {
            return Err(Error::new(
                ErrorKind::NotFound,
                "browser not supported on macOS",
            ));
        }
    };
    Ok(bundle_id)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn maps_supported_browser_bundle_ids() {
        assert_eq!(bundle_id_for_browser(Browser::Default).unwrap(), None);
        assert_eq!(
            bundle_id_for_browser(Browser::Safari).unwrap(),
            Some("com.apple.Safari")
        );
        assert!(bundle_id_for_browser(Browser::InternetExplorer).is_err());
    }
}
