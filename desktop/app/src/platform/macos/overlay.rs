//! Jarvis's own cursor: two borderless panels drawn over every app. The pointer panel holds an orange
//! dot on the point where a control job acts and the brain's label beside it; the outline panel draws
//! an orange line around the target window of a background job.
//!
//! Both panels are non-activating, ignore the mouse and are left out of screen captures
//! (`NSWindowSharingNone`): they never take the focus from the app Jarvis works in (in background mode
//! the brain ends the job when the app in front changes), clicks go through them, and the brain's
//! screenshots do not show them. They are made on the main thread the first time a cursor is shown
//! and are only moved, shown and hidden after that.

use std::cell::RefCell;

use dispatch2::DispatchQueue;
use jarvis_core::screen::{
    LABEL_GAP, OUTLINE_WIDTH, POINTER_DOT, ScreenRect, flip_to_bottom_left, outline_frame,
    pointer_frame,
};
use jarvis_core::state::CursorDraw;
use objc2::rc::Retained;
use objc2::{MainThreadMarker, MainThreadOnly, msg_send};
use objc2_app_kit::{
    NSAutoresizingMaskOptions, NSBackingStoreType, NSBox, NSBoxType, NSColor, NSFont, NSPanel,
    NSScreen, NSTextField, NSTitlePosition, NSWindowCollectionBehavior, NSWindowSharingType,
    NSWindowStyleMask,
};
use objc2_foundation::{NSPoint, NSRect, NSSize, NSString};

use super::super::PlatformError;

/// Above normal and floating windows and the menu bar (NSPopUpMenuWindowLevel), so the cursor stays
/// visible over the app being driven.
const OVERLAY_LEVEL: isize = 101;
const LABEL_FONT_SIZE: f64 = 12.0;

thread_local! {
    /// The panels, made on the main thread on first use and only touched there.
    static PANELS: RefCell<Option<Panels>> = const { RefCell::new(None) };
}

/// A handle the core holds; every call is carried out on the main thread.
pub struct Overlay {
    _private: (),
}

impl Overlay {
    pub fn new() -> Result<Overlay, PlatformError> {
        Ok(Overlay { _private: () })
    }

    pub fn show(&self, draw: &CursorDraw) {
        let draw = draw.clone();
        DispatchQueue::main().exec_async(move || {
            // SAFETY: blocks on the main queue run on the main thread.
            let mtm = unsafe { MainThreadMarker::new_unchecked() };
            PANELS.with(|panels| {
                panels
                    .borrow_mut()
                    .get_or_insert_with(|| Panels::new(mtm))
                    .show(&draw, mtm);
            });
        });
    }

    pub fn hide(&self) {
        DispatchQueue::main().exec_async(|| {
            PANELS.with(|panels| {
                if let Some(panels) = panels.borrow().as_ref() {
                    panels.hide();
                }
            });
        });
    }
}

struct Panels {
    pointer: Retained<NSPanel>,
    dot: Retained<NSBox>,
    label: Retained<NSTextField>,
    outline: Retained<NSPanel>,
}

impl Panels {
    fn new(mtm: MainThreadMarker) -> Panels {
        let orange = NSColor::colorWithSRGBRed_green_blue_alpha(1.0, 0.45, 0.0, 1.0);
        let white = NSColor::whiteColor();
        let dark = NSColor::colorWithSRGBRed_green_blue_alpha(0.08, 0.08, 0.08, 0.85);
        let clear = NSColor::clearColor();

        let pointer = panel(mtm);
        let outline = panel(mtm);
        let dot = custom_box(mtm, &orange, &white, 2.0, POINTER_DOT / 2.0);
        let line = custom_box(mtm, &clear, &orange, OUTLINE_WIDTH, 6.0);
        let label = NSTextField::labelWithString(&NSString::from_str(""), mtm);
        label.setFont(Some(&NSFont::boldSystemFontOfSize(LABEL_FONT_SIZE)));
        label.setTextColor(Some(&white));
        label.setBackgroundColor(Some(&dark));
        label.setDrawsBackground(true);
        if let Some(view) = pointer.contentView() {
            view.addSubview(&dot);
            view.addSubview(&label);
        }
        if let Some(view) = outline.contentView() {
            line.setFrame(view.bounds());
            // The line follows the panel's size.
            line.setAutoresizingMask(
                NSAutoresizingMaskOptions::ViewWidthSizable
                    | NSAutoresizingMaskOptions::ViewHeightSizable,
            );
            view.addSubview(&line);
        }
        Panels {
            pointer,
            dot,
            label,
            outline,
        }
    }

    fn show(&self, draw: &CursorDraw, mtm: MainThreadMarker) {
        let screens = NSScreen::screens(mtm);
        // The first screen is the main display (the one with the menu bar), where global points start.
        let Some(main) = screens.firstObject() else {
            return;
        };
        let main_height = main.frame().size.height;

        self.label
            .setStringValue(&NSString::from_str(&format!(" {} ", draw.label)));
        self.label.sizeToFit();
        let label_size = self.label.frame().size;
        let frame = pointer_frame(draw.x, draw.y, label_size.width, label_size.height);
        self.dot.setFrame(rect(ScreenRect {
            x: 0.0,
            y: (frame.h - POINTER_DOT) / 2.0,
            w: POINTER_DOT,
            h: POINTER_DOT,
        }));
        self.label.setFrameOrigin(NSPoint::new(
            POINTER_DOT + LABEL_GAP,
            (frame.h - label_size.height) / 2.0,
        ));
        self.pointer
            .setFrame_display(rect(flip_to_bottom_left(frame, main_height)), true);
        self.pointer.orderFrontRegardless();

        match draw.window {
            Some(window) => {
                let frame = flip_to_bottom_left(outline_frame(window), main_height);
                self.outline.setFrame_display(rect(frame), true);
                self.outline.orderFrontRegardless();
            }
            None => self.outline.orderOut(None),
        }
    }

    fn hide(&self) {
        self.pointer.orderOut(None);
        self.outline.orderOut(None);
    }
}

fn rect(r: ScreenRect) -> NSRect {
    NSRect::new(NSPoint::new(r.x, r.y), NSSize::new(r.w, r.h))
}

/// A transparent, borderless, non-activating panel that ignores the mouse, joins every Space, stays
/// out of the window cycle and out of screen captures.
fn panel(mtm: MainThreadMarker) -> Retained<NSPanel> {
    let style = NSWindowStyleMask::Borderless | NSWindowStyleMask::NonactivatingPanel;
    let frame = rect(ScreenRect {
        x: 0.0,
        y: 0.0,
        w: POINTER_DOT,
        h: POINTER_DOT,
    });
    // SAFETY: NSPanel's designated initializer with a valid rect, style and backing; the panel is used
    // on the main thread only, and it is not released on close because it is never closed.
    unsafe {
        let panel: Retained<NSPanel> = msg_send![
            NSPanel::alloc(mtm),
            initWithContentRect: frame,
            styleMask: style,
            backing: NSBackingStoreType::Buffered,
            defer: false
        ];
        panel.setReleasedWhenClosed(false);
        panel.setOpaque(false);
        panel.setBackgroundColor(Some(&NSColor::clearColor()));
        panel.setHasShadow(false);
        panel.setIgnoresMouseEvents(true);
        panel.setHidesOnDeactivate(false);
        panel.setLevel(OVERLAY_LEVEL);
        panel.setCollectionBehavior(
            NSWindowCollectionBehavior::CanJoinAllSpaces
                | NSWindowCollectionBehavior::Stationary
                | NSWindowCollectionBehavior::IgnoresCycle
                | NSWindowCollectionBehavior::FullScreenAuxiliary,
        );
        panel.setSharingType(NSWindowSharingType::None);
        panel
    }
}

/// A box drawn by AppKit: `fill` inside a `border` line of `width`, corners rounded by `radius`.
fn custom_box(
    mtm: MainThreadMarker,
    fill: &NSColor,
    border: &NSColor,
    width: f64,
    radius: f64,
) -> Retained<NSBox> {
    let frame = rect(ScreenRect {
        x: 0.0,
        y: 0.0,
        w: POINTER_DOT,
        h: POINTER_DOT,
    });
    // SAFETY: NSView's designated initializer with a valid rect, on the main thread.
    let view: Retained<NSBox> = unsafe { msg_send![NSBox::alloc(mtm), initWithFrame: frame] };
    view.setBoxType(NSBoxType::Custom);
    view.setTitlePosition(NSTitlePosition::NoTitle);
    view.setFillColor(fill);
    view.setBorderColor(border);
    view.setBorderWidth(width);
    view.setCornerRadius(radius);
    view
}

