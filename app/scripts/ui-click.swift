// Click one control of a running app with the mouse, as a user does: the control is found by its label in
// the app's accessibility tree, and a left click (mouse moved, button down, button up) is posted at the
// HID event tap, so it reaches the window the way a hand on the mouse does. Panels that never activate
// the app get the click as they get a user's.
//
//   swiftc -O app/scripts/ui-click.swift -o /tmp/ui-click
//   /tmp/ui-click --pid PID --label TEXT [--prefix] [--inside X,Y,W,H] [--edge left|center]
//
// The control is the one element whose title or description is TEXT (starts with TEXT with --prefix),
// that is not hidden and has a frame that is not empty, and, with --inside, whose frame lies in that
// rectangle. Frames are in points with the origin at the top-left corner of the main display, as the
// accessibility API and mouse events give them. The click lands at the centre of the part of the frame a
// display shows, or with --edge left half its height in from its left edge, at mid height. The tree is read
// from the app's windows and from the app element's children, depth first; menus are left out, since a
// click here never opens one.
//
// The tool needs the right to use accessibility and to post events, which the Mac's privacy settings give
// to the process that runs it; it says whether it has them and asks for neither.
//
// Exit codes: 0 clicked; 1 the app's tree could not be read, the element is on no display or the click
// could not be made; 2 bad usage; 3 accessibility or event posting not allowed; 4 no element or several
// elements match (every candidate is printed).
import AppKit
import ApplicationServices
import Foundation

setvbuf(stdout, nil, _IONBF, 0)

let usage = "usage: ui-click --pid PID --label TEXT [--prefix] [--inside X,Y,W,H] [--edge left|center]"
/// The most elements read from the tree, so a deep or changing tree cannot keep the tool busy.
let nodeLimit = 20_000

func fail(_ code: Int32, _ message: String) -> Never {
    print(message)
    exit(code)
}

enum Edge: String {
    case left, center
}

struct Options {
    var pid: pid_t = 0
    var label = ""
    var prefix = false
    var inside: CGRect?
    var edge = Edge.center
}

func parseOptions(_ arguments: [String]) -> Options {
    var options = Options()
    var pid: pid_t?
    var label: String?
    var index = 0
    func value(_ name: String) -> String {
        index += 1
        guard index < arguments.count else { fail(2, "\(name) needs a value\n\(usage)") }
        return arguments[index]
    }
    while index < arguments.count {
        let name = arguments[index]
        switch name {
        case "--pid":
            guard let number = pid_t(value(name)), number > 0 else { fail(2, "--pid needs a process id\n\(usage)") }
            pid = number
        case "--label":
            let text = value(name)
            guard !text.isEmpty else { fail(2, "--label needs a text\n\(usage)") }
            label = text
        case "--prefix":
            options.prefix = true
        case "--inside":
            let parts = value(name).split(separator: ",").map { Double($0.trimmingCharacters(in: .whitespaces)) }
            guard parts.count == 4, let x = parts[0], let y = parts[1], let w = parts[2], let h = parts[3], w > 0, h > 0 else {
                fail(2, "--inside needs X,Y,W,H with a width and a height above 0\n\(usage)")
            }
            options.inside = CGRect(x: x, y: y, width: w, height: h)
        case "--edge":
            guard let edge = Edge(rawValue: value(name)) else { fail(2, "--edge is left or center\n\(usage)") }
            options.edge = edge
        default:
            fail(2, "unknown argument \(name)\n\(usage)")
        }
        index += 1
    }
    guard let pid, let label else { fail(2, usage) }
    options.pid = pid
    options.label = label
    return options
}

// MARK: - The accessibility tree

func attribute(_ element: AXUIElement, _ name: String) -> CFTypeRef? {
    var value: CFTypeRef?
    guard AXUIElementCopyAttributeValue(element, name as CFString, &value) == .success else { return nil }
    return value
}

func text(_ element: AXUIElement, _ name: String) -> String? {
    attribute(element, name) as? String
}

func children(_ element: AXUIElement, _ name: String) -> [AXUIElement] {
    attribute(element, name) as? [AXUIElement] ?? []
}

func frame(_ element: AXUIElement) -> CGRect? {
    guard let position = attribute(element, kAXPositionAttribute), CFGetTypeID(position) == AXValueGetTypeID(),
          let size = attribute(element, kAXSizeAttribute), CFGetTypeID(size) == AXValueGetTypeID()
    else { return nil }
    var origin = CGPoint.zero
    var extent = CGSize.zero
    guard AXValueGetValue(position as! AXValue, .cgPoint, &origin), AXValueGetValue(size as! AXValue, .cgSize, &extent) else { return nil }
    return CGRect(origin: origin, size: extent)
}

struct Element {
    let element: AXUIElement
    let role: String
    let title: String?
    let description: String?
    let frame: CGRect?
}

/// Every element of the app's windows and of the app element's children, menus left out, depth first.
func walk(_ app: AXUIElement) -> (elements: [Element], cut: Bool) {
    var stack = Array((children(app, kAXWindowsAttribute) + children(app, kAXChildrenAttribute)).reversed())
    var seen = Set<AXUIElement>()
    var found: [Element] = []
    while let element = stack.popLast() {
        guard seen.insert(element).inserted else { continue }
        guard found.count < nodeLimit else { return (found, true) }
        let role = text(element, kAXRoleAttribute) ?? "?"
        if role == kAXMenuBarRole || role == kAXMenuRole { continue }
        // A minimized window and an element that says it is hidden are not on screen, nor is what they hold.
        if attribute(element, kAXMinimizedAttribute) as? Bool == true || attribute(element, kAXHiddenAttribute) as? Bool == true { continue }
        found.append(Element(
            element: element, role: role, title: text(element, kAXTitleAttribute),
            description: text(element, kAXDescriptionAttribute), frame: frame(element)
        ))
        stack.append(contentsOf: children(element, kAXChildrenAttribute).reversed())
    }
    return (found, false)
}

func show(_ rect: CGRect?) -> String {
    guard let rect else { return "no frame" }
    return "(\(num(rect.minX)), \(num(rect.minY)), \(num(rect.width)) x \(num(rect.height)))"
}

func num(_ value: CGFloat) -> String {
    value == value.rounded() ? String(Int(value)) : String(format: "%.1f", Double(value))
}

func describe(_ element: Element) -> String {
    let title = element.title.map { "title \"\($0)\"" } ?? "no title"
    let description = element.description.map { "description \"\($0)\"" } ?? "no description"
    return "\(element.role), \(title), \(description), frame \(show(element.frame))"
}

// MARK: - Run

let options = parseOptions(Array(CommandLine.arguments.dropFirst()))
let trusted = AXIsProcessTrusted()
let mayPost = CGPreflightPostEventAccess()
print("accessibility trusted: \(trusted); event posting allowed: \(mayPost)")
guard trusted else { fail(3, "this process may not use accessibility, so it cannot read the app's controls (Privacy & Security > Accessibility)") }
guard mayPost else { fail(3, "this process may not post events, so it cannot click (Privacy & Security > Accessibility)") }
guard let running = NSRunningApplication(processIdentifier: options.pid) else { fail(1, "no app runs as process \(options.pid)") }
print("process \(options.pid): \(running.bundleIdentifier ?? "no bundle id"), active \(running.isActive)")

let app = AXUIElementCreateApplication(options.pid)
let (elements, cut) = walk(app)
guard !elements.isEmpty else { fail(1, "the accessibility tree of process \(options.pid) has no window and no element") }
if cut { print("the tree has more than \(nodeLimit) elements; only the first \(nodeLimit) were read") }

func labelMatches(_ label: String?) -> Bool {
    guard let label else { return false }
    return options.prefix ? label.hasPrefix(options.label) : label == options.label
}

let named = elements.filter { labelMatches($0.title) || labelMatches($0.description) }
let matches = named.filter { element in
    guard let frame = element.frame, frame.width > 0, frame.height > 0 else { return false }
    guard let inside = options.inside else { return true }
    return inside.insetBy(dx: -0.5, dy: -0.5).contains(frame)
}
let wanted = "\(options.prefix ? "starting with" : "equal to") \"\(options.label)\"\(options.inside.map { " inside \(show($0))" } ?? "")"
guard matches.count == 1, let target = matches.first, let targetFrame = target.frame else {
    print("\(matches.count) elements with a title or description \(wanted) and a frame that is not empty; exactly one is needed")
    if named.isEmpty {
        print("no element has that label; the \(elements.count) elements read, with a title or a description:")
        for element in elements where element.title?.isEmpty == false || element.description?.isEmpty == false {
            print("  \(describe(element))")
        }
    } else {
        print("elements with that label:")
        for element in named {
            print("  \(matches.contains { $0.element == element.element } ? "match" : "left out"): \(describe(element))")
        }
    }
    exit(4)
}

/// The part of `frame` on the display that shows the most of it, or nil when no display shows any of it.
func onScreen(_ frame: CGRect) -> CGRect? {
    var count: UInt32 = 0
    guard CGGetActiveDisplayList(0, nil, &count) == .success, count > 0 else { return nil }
    var displays = [CGDirectDisplayID](repeating: 0, count: Int(count))
    guard CGGetActiveDisplayList(count, &displays, &count) == .success else { return nil }
    return displays.prefix(Int(count))
        .map { CGDisplayBounds($0).intersection(frame) }
        .filter { !$0.isNull && $0.width > 0 && $0.height > 0 }
        .max { $0.width * $0.height < $1.width * $1.height }
}

// The click goes to the part of the element a display shows, as a user can click only that.
guard let shown = onScreen(targetFrame) else {
    fail(1, "\(target.role) with frame \(show(targetFrame)) is on no display, so it cannot be clicked")
}
if shown != targetFrame { print("only part of the element is on a display: \(show(shown))") }
let point = options.edge == .left
    ? CGPoint(x: shown.minX + min(shown.height / 2, shown.width / 2), y: shown.midY)
    : CGPoint(x: shown.midX, y: shown.midY)
guard let source = CGEventSource(stateID: .hidSystemState) else { fail(1, "no event source for the click") }

/// One mouse event at the point, posted where the mouse's own events enter the system.
func post(_ type: CGEventType) {
    guard let event = CGEvent(mouseEventSource: source, mouseType: type, mouseCursorPosition: point, mouseButton: .left) else {
        fail(1, "the mouse event \(type.rawValue) could not be made")
    }
    // A single click: the button's first press.
    if type != .mouseMoved { event.setIntegerValueField(.mouseEventClickState, value: 1) }
    event.post(tap: .cghidEventTap)
}

post(.mouseMoved)
usleep(150_000)
post(.leftMouseDown)
usleep(80_000)
post(.leftMouseUp)
usleep(100_000)
let label = labelMatches(target.title) ? target.title! : target.description!
print("clicked \(target.role) \"\(label)\" at (\(num(point.x)), \(num(point.y))), frame \(show(targetFrame))")
