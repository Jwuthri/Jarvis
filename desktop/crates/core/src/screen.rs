//! Where Jarvis's own cursor is drawn: the pointer and the target window's outline, from the
//! protocol's global points to the frames of the overlay panels.

/// A rectangle in the protocol's global points: origin at the top-left corner of the main display,
/// y down.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct ScreenRect {
    pub x: f64,
    pub y: f64,
    pub w: f64,
    pub h: f64,
}

/// Jarvis's own cursor on screen: the pointer panel (a dot on the point with the label to its right)
/// and in background mode an outline around the target window. Sizes in points.
pub const POINTER_DOT: f64 = 18.0;
pub const LABEL_GAP: f64 = 6.0;
pub const OUTLINE_WIDTH: f64 = 3.0;

/// The pointer panel's frame in global points (top-left origin, y down): the dot centred on (x, y),
/// the label of `label_w` by `label_h` beside it, both centred on the same line.
pub fn pointer_frame(x: f64, y: f64, label_w: f64, label_h: f64) -> ScreenRect {
    let h = POINTER_DOT.max(label_h);
    ScreenRect {
        x: x - POINTER_DOT / 2.0,
        y: y - h / 2.0,
        w: POINTER_DOT + LABEL_GAP + label_w,
        h,
    }
}

/// The outline panel's frame: the target window grown by the line width, so the line is drawn around
/// the window and not over its content.
pub fn outline_frame(window: ScreenRect) -> ScreenRect {
    ScreenRect {
        x: window.x - OUTLINE_WIDTH,
        y: window.y - OUTLINE_WIDTH,
        w: window.w + 2.0 * OUTLINE_WIDTH,
        h: window.h + 2.0 * OUTLINE_WIDTH,
    }
}

/// A rectangle in the protocol's global points (origin at the top-left corner of the main display,
/// y down) in macOS's global coordinates (origin at the bottom-left corner of the main display, y up).
/// Both are anchored to the main display, so the same flip is right on every display, also one above,
/// below or beside it. `main_height` is the main display's height in points.
pub fn flip_to_bottom_left(rect: ScreenRect, main_height: f64) -> ScreenRect {
    ScreenRect {
        y: main_height - rect.y - rect.h,
        ..rect
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn rect(x: f64, y: f64, w: f64, h: f64) -> ScreenRect {
        ScreenRect { x, y, w, h }
    }

    #[test]
    fn global_points_flip_to_the_bottom_left_origin_on_every_display() {
        // Main display 1440 x 900 points.
        assert_eq!(
            flip_to_bottom_left(rect(0.0, 0.0, 100.0, 50.0), 900.0),
            rect(0.0, 850.0, 100.0, 50.0),
            "top-left corner of the main display"
        );
        assert_eq!(
            flip_to_bottom_left(rect(1340.0, 850.0, 100.0, 50.0), 900.0),
            rect(1340.0, 0.0, 100.0, 50.0),
            "bottom-right corner"
        );
        // A second display of 1080 points above the main one: negative y in the protocol, above 900 in
        // macOS's coordinates.
        assert_eq!(
            flip_to_bottom_left(rect(200.0, -1080.0, 300.0, 100.0), 900.0),
            rect(200.0, 1880.0, 300.0, 100.0)
        );
        // One to the left, lower down: x stays negative, y may go below 0.
        assert_eq!(
            flip_to_bottom_left(rect(-1920.0, 1000.0, 40.0, 20.0), 900.0),
            rect(-1920.0, -120.0, 40.0, 20.0)
        );
    }

    #[test]
    fn the_pointer_sits_on_the_point_and_the_outline_around_the_window() {
        assert_eq!(
            pointer_frame(812.0, 344.0, 120.0, 22.0),
            rect(803.0, 333.0, 144.0, 22.0)
        );
        assert_eq!(
            pointer_frame(10.0, 10.0, 50.0, 12.0),
            rect(1.0, 1.0, 74.0, 18.0),
            "a short label: the dot sets the height"
        );
        assert_eq!(
            outline_frame(rect(300.0, 80.0, 900.0, 640.0)),
            rect(297.0, 77.0, 906.0, 646.0)
        );
    }
}
